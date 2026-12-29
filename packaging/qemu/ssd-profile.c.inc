/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Included in hw/nvme/ctrl.c. The validated profile image is immutable. */
#define SSD_MAX_RULES 16384
#define SSD_MAX_DATA (64 * MiB)
#define SSD_V1 56
#define SSD_V2 60
#define SSD_KEY 44

static bool ssd_profile_v2_1m(Object *obj, Error **errp)
{
    return true;
}

static unsigned ssd_max_transfer(unsigned header)
{
    return header == SSD_V1 ? 64 * KiB : MiB;
}

typedef struct SsdProfile {
    unsigned count, header;
    bool large_transfer;
    const uint8_t *index[SSD_MAX_RULES];
    uint8_t data[];
} SsdProfile;

typedef struct SsdStats {
    uint64_t reads, writes, read_bytes, written_bytes;
} SsdStats;

/* Count successful guest commands, independent of backend I/O splitting. */
static void ssd_account(NvmeCtrl *n, NvmeRequest *req)
{
    uint32_t nsid = le32_to_cpu(req->cmd.nsid);
    NvmeNamespace *ns = nvme_ns(n, nsid);
    SsdStats *s;
    uint64_t len;

    if (!ns) {
        return;
    }
    s = &n->ssd_stats[nsid];
    len = nvme_l2b(ns, (le32_to_cpu(req->cmd.cdw12) & 0xffff) + 1);
    switch (req->cmd.opcode) {
    case NVME_CMD_READ:
    case NVME_CMD_COMPARE:
        s->reads++;
        s->read_bytes += len;
        break;
    case NVME_CMD_WRITE:
        s->writes++;
        s->written_bytes += len;
        break;
    }
}

static const uint8_t *ssd_next(const uint8_t *r, unsigned header)
{
    return r + header + ldl_le_p(r + 48) + ldl_le_p(r + 52);
}

static bool ssd_send(uint32_t op)
{
    return op == NVME_ADM_CMD_SECURITY_SEND || (op >= 0xc0 && (op & 3) == 1);
}

/* A saved SMART baseline occupies the payload slot, but is not command input. */
static unsigned ssd_input_size(const uint8_t *r)
{
    return ssd_send(ldl_le_p(r)) ? ldl_le_p(r + 48) : 0;
}

/* Group by all fields known before DMA. Vendor commands encode state and
 * transfer length after byte 32, neither of which is part of the SQE key. */
static int ssd_compare(const void *lhs, const void *rhs, void *opaque)
{
    const SsdProfile *profile = opaque;
    const uint8_t *a = *(const uint8_t *const *)lhs;
    const uint8_t *b = *(const uint8_t *const *)rhs;
    int order = memcmp(a, b, 32);
    bool vendor = ldl_le_p(a) >= 0xc0;

    if (!order) {
        order = vendor ? memcmp(a + 40, b + 40, 4) : memcmp(a + 32, b + 32, 12);
    }
    if (!order) {
        order = memcmp(a + profile->header, b + profile->header,
                       ssd_input_size(a));
    }
    if (!order && vendor) {
        order = memcmp(a + 32, b + 32, 4);
    }
    return order;
}

static unsigned ssd_lower_bound(const SsdProfile *p, const uint8_t *key,
                                unsigned length)
{
    unsigned low = 0, high = p->count;

    while (low < high) {
        unsigned mid = low + (high - low) / 2;
        if (memcmp(p->index[mid], key, length) < 0) {
            low = mid + 1;
        } else {
            high = mid;
        }
    }
    return low;
}

static bool ssd_valid(SsdProfile *profile, size_t size)
{
    const uint8_t *buf = profile->data;
    const uint8_t *end = buf + size, *r;
    uint32_t count, header;

    if (size < 12 || (memcmp(buf, "SSDFDR01", 8) &&
                      memcmp(buf, "SSDFDR02", 8))) {
        return false;
    }
    header = buf[7] == '2' ? SSD_V2 : SSD_V1;
    count = ldl_le_p(buf + 8);
    if (!count || count > (header == SSD_V1 ? 128 : SSD_MAX_RULES) ||
        size > 12 + count * header + (header == SSD_V1 ? MiB : SSD_MAX_DATA)) {
        return false;
    }
    profile->count = count;
    profile->header = header;
    profile->large_transfer = false;
    r = buf + 12;
    for (unsigned i = 0; i < count; i++, r = ssd_next(r, header)) {
        uint32_t op, len, status, in, out;
        bool saved_smart;
        uint64_t off;

        if (end - r < header) {
            return false;
        }
        op = ldl_le_p(r);
        off = ldq_le_p(r + 32);
        len = ldl_le_p(r + 40);
        status = ldl_le_p(r + 44);
        in = ldl_le_p(r + 48);
        out = ldl_le_p(r + 52);
        if (len > ssd_max_transfer(header) || status > 0x7fff ||
            (off && op < 0xc0 && op != NVME_ADM_CMD_GET_LOG_PAGE)) {
            return false;
        }
        if (len > 512 * KiB) {
            profile->large_transfer = true;
        }
        switch (op) {
        case NVME_ADM_CMD_IDENTIFY:
            if (len != 4096) {
                return false;
            }
            break;
        case NVME_ADM_CMD_GET_LOG_PAGE:
            if (!len || (len & 3) || (off & 3) || off >= (1ULL << 53) ||
                ldl_le_p(r + 10) || ldq_le_p(r + 16)) {
                return false;
            }
            break;
        case NVME_ADM_CMD_SECURITY_SEND:
        case NVME_ADM_CMD_SECURITY_RECV:
            if (ldl_le_p(r + 12)) {
                return false;
            }
            break;
        default:
            if (header != SSD_V2 || op < 0xc0 || op > 0xff ||
                (op & 3) == 3 || (!(op & 3) && len) ||
                ldl_le_p(r + 32) > 65536 || ldl_le_p(r + 36) > 65536 ||
                (status && ldl_le_p(r + 36))) {
                return false;
            }
            break;
        }
        saved_smart = header == SSD_V2 && op == NVME_ADM_CMD_GET_LOG_PAGE &&
                      r[8] == NVME_LOG_SMART_INFO && !off && status &&
                      len == sizeof(NvmeSmartLog) && in == len;
        if ((!saved_smart && in != (ssd_send(op) ? len : 0)) ||
            out != (ssd_send(op) || status ? 0 : len) ||
            end - r < header + in + out) {
            return false;
        }
        profile->index[i] = r;
    }
    if (r != end) {
        return false;
    }
    /* Sorting puts duplicate guards together and wildcard guards first. */
    g_qsort_with_data(profile->index, count, sizeof(profile->index[0]),
                      ssd_compare, profile);
    for (unsigned i = 1; i < count; i++) {
        const uint8_t *p = profile->index[i - 1];
        r = profile->index[i];
        if (ldl_le_p(r) >= 0xc0 && !memcmp(p, r, 32)) {
            if (ldl_le_p(p + 40) != ldl_le_p(r + 40) ||
                ((!ldl_le_p(p + 32) || !memcmp(p + 32, r + 32, 4)) &&
                 !memcmp(p + header, r + header, ssd_input_size(r)))) {
                return false;
            }
        } else if (!memcmp(p, r, SSD_KEY) &&
                   !memcmp(p + header, r + header, ssd_input_size(r))) {
            return false;
        }
    }
    return true;
}

static SsdProfile *ssd_load(const char *path, Error **errp)
{
    g_autofree SsdProfile *profile = NULL;
    struct stat st;
    int fd = qemu_open(path, O_RDONLY | O_NONBLOCK | O_BINARY, errp);

    if (fd < 0) {
        return NULL;
    }
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_size >= 12 &&
        st.st_size <= 12 + SSD_MAX_RULES * SSD_V2 + SSD_MAX_DATA) {
        profile = g_malloc(sizeof(*profile) + st.st_size);
        if (read(fd, profile->data, st.st_size) == st.st_size &&
            ssd_valid(profile, st.st_size)) {
            qemu_close(fd);
            return g_steal_pointer(&profile);
        }
    }
    qemu_close(fd);
    error_setg(errp, "invalid or incomplete NVMe ssd-profile");
    return NULL;
}

/* Carry into the upper half of the little-endian 128-bit SMART fields. */
static void ssd_add(void *counter, uint64_t delta)
{
    uint8_t *p = counter;
    uint64_t lo = ldq_le_p(p), hi = ldq_le_p(p + 8);

    if (lo + delta < lo) {
        if (hi == UINT64_MAX) {
            stq_le_p(p, UINT64_MAX);
            return;
        }
        stq_le_p(p + 8, hi + 1);
    }
    stq_le_p(p, lo + delta);
}

static uint16_t ssd_smart(NvmeCtrl *n, NvmeRequest *req, const uint8_t *base,
                          unsigned off, unsigned len)
{
    uint32_t nsid = le32_to_cpu(req->cmd.nsid);
    uint64_t elapsed = qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) - n->starttime_ms;
    SsdStats total = { 0 };
    NvmeSmartLog smart;

    for (unsigned i = 1; i <= NVME_MAX_NAMESPACES; i++) {
        SsdStats *s = &n->ssd_stats[i];

        if (nsid != NVME_NSID_BROADCAST && nsid != i) {
            continue;
        }
        total.reads += s->reads;
        total.writes += s->writes;
        total.read_bytes += s->read_bytes;
        total.written_bytes += s->written_bytes;
    }
    memcpy(&smart, base, sizeof(smart));
    ssd_add(smart.host_read_commands, total.reads);
    ssd_add(smart.host_write_commands, total.writes);
    ssd_add(smart.data_units_read, DIV_ROUND_UP(total.read_bytes >> 9, 1000));
    ssd_add(smart.data_units_written, DIV_ROUND_UP(total.written_bytes >> 9, 1000));
    ssd_add(smart.power_on_hours, elapsed / 3600000);
    if (!(le32_to_cpu(req->cmd.cdw10) & 0x8000)) {
        nvme_clear_events(n, NVME_AER_TYPE_SMART);
    }
    return nvme_c2h(n, (uint8_t *)&smart + off, len, req);
}

static const uint8_t *ssd_smart_base(const SsdProfile *p, const uint8_t *key)
{
    const uint8_t *latest = NULL;
    uint8_t full[SSD_KEY] = { 0 };

    memcpy(full, key, 32);
    stl_le_p(full + 40, sizeof(NvmeSmartLog));
    for (unsigned rae = 0; rae < 2; rae++) {
        unsigned i;

        full[9] = (full[9] & 0x7f) | (rae << 7);
        i = ssd_lower_bound(p, full, SSD_KEY);
        if (i < p->count && !memcmp(p->index[i], full, SSD_KEY) &&
            (!ldl_le_p(p->index[i] + 44) || ldl_le_p(p->index[i] + 48)) &&
            (!latest || p->index[i] > latest)) {
            latest = p->index[i];
        }
    }
    return latest;
}

/* Compare CDW10..15 in wire order. NUMD straddles CDW10 and CDW11. */
static uint16_t ssd_admin(NvmeCtrl *n, NvmeRequest *req)
{
    const NvmeCmd *cmd = &req->cmd;
    g_autofree uint8_t *input = NULL;
    uint8_t key[SSD_KEY] = { 0 };
    const SsdProfile *profile = n->ssd_rules;
    const uint8_t *match = NULL, *smart = NULL;
    unsigned header = profile->header, prefix;
    uint32_t len, numd, op = cmd->opcode;
    bool smart_query = false;

    stl_le_p(key, cmd->opcode);
    memcpy(key + 4, &cmd->nsid, 4);
    memcpy(key + 8, &cmd->cdw10, 24);
    switch (cmd->opcode) {
    case NVME_ADM_CMD_FORMAT_NVM:
        return ssd_format(n, req);
    case NVME_ADM_CMD_IDENTIFY:
        len = 4096;
        break;
    case NVME_ADM_CMD_GET_LOG_PAGE:
        numd = ldl_le_p(key + 10);
        if (numd >= ssd_max_transfer(header) / 4 || (ldl_le_p(key + 16) & 3)) {
            return NVME_CMD_ABORT_REQ;
        }
        len = (numd + 1) * 4;
        stl_le_p(key + 10, 0);
        memcpy(key + 32, key + 16, 8);
        stq_le_p(key + 16, 0);
        smart_query = key[8] == NVME_LOG_SMART_INFO &&
                      len <= sizeof(NvmeSmartLog) &&
                      ldq_le_p(key + 32) <= sizeof(NvmeSmartLog) - len;
        break;
    case NVME_ADM_CMD_SECURITY_SEND:
    case NVME_ADM_CMD_SECURITY_RECV:
        len = le32_to_cpu(cmd->cdw11);
        stl_le_p(key + 12, 0);
        break;
    default:
        if (op < 0xc0 || (op & 3) == 3) {
            return NVME_CMD_ABORT_REQ;
        }
        len = 0;
    }
    stl_le_p(key + 40, len);
    prefix = op >= 0xc0 ? 32 : SSD_KEY;
    for (unsigned i = ssd_lower_bound(profile, key, prefix);
         i < profile->count; i++) {
        const uint8_t *r = profile->index[i];
        uint16_t status;

        if (memcmp(r, key, prefix)) {
            break;
        }
        if (op >= 0xc0) {
            uint32_t guard = ldl_le_p(r + 32);

            if (guard && guard != n->ssd_state + 1) {
                continue;
            }
            len = ldl_le_p(r + 40);
        }
        /* A matching validated key bounds len. Map a Send buffer only once. */
        if (ssd_send(op) && len) {
            if (!input) {
                input = g_malloc(len);
                status = nvme_h2c(n, input, len, req);
                if (status) {
                    return status;
                }
            }
            if (memcmp(input, r + header, len)) {
                continue;
            }
        }
        match = r;
        break;
    }
    if (smart_query && (!match || !ldl_le_p(match + 44))) {
        smart = ssd_smart_base(profile, key);
        if (smart && !match) {
            match = smart;
        }
    }
    if (match) {
        if (op == NVME_ADM_CMD_IDENTIFY && !ldl_le_p(match + 44)) {
            if ((le32_to_cpu(cmd->cdw10) & 0xff) != NVME_ID_CNS_CTRL) {
                return nvme_identify(n, req);
            }
            if (header == SSD_V2) {
                req->cqe.result = cpu_to_le32(ldl_le_p(match + SSD_V1));
            }
            return ssd_identify_ctrl(n, req, match + header);
        }
        if (match == smart && ldl_le_p(match + 44)) {
            /* The error completion's DW0 does not belong to the saved data. */
            req->cqe.result = 0;
        } else if (header == SSD_V2) {
            req->cqe.result = cpu_to_le32(ldl_le_p(match + SSD_V1));
        }
        if (smart) {
            return ssd_smart(n, req, smart + header, ldq_le_p(key + 32), len);
        }
        uint16_t status = ldl_le_p(match + 52)
            ? nvme_c2h(n, (void *)(match + header), len, req)
            : ldl_le_p(match + 44);

        if (!status && op >= 0xc0 && ldl_le_p(match + 36)) {
            n->ssd_state = ldl_le_p(match + 36) - 1;
        }
        return status;
    }
    if (op == NVME_ADM_CMD_IDENTIFY &&
        (le32_to_cpu(cmd->cdw10) & 0xff) == NVME_ID_CNS_CTRL) {
        return ssd_identify_ctrl(n, req, (const uint8_t *)&n->id_ctrl);
    }
    return cmd->opcode == NVME_ADM_CMD_IDENTIFY ? nvme_identify(n, req)
                                                 : NVME_CMD_ABORT_REQ;
}
