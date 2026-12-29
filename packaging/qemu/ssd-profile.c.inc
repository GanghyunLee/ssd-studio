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
    const uint8_t *serial;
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
                      memcmp(buf, "SSDFDR02", 8) &&
                      memcmp(buf, "SSDFDR03", 8))) {
        return false;
    }
    header = buf[7] == '1' ? SSD_V1 : SSD_V2;
    r = buf + 12;
    profile->serial = NULL;
    if (buf[7] == '3') {
        bool nonblank = false;

        if (size < 32) {
            return false;
        }
        for (unsigned i = 0; i < 20; i++) {
            if (r[i] < 0x20 || r[i] > 0x7e) {
                return false;
            }
            nonblank |= r[i] != ' ';
        }
        if (!nonblank) {
            return false;
        }
        profile->serial = r;
        r += 20;
    }
    count = ldl_le_p(buf + 8);
    if (!count || count > (header == SSD_V1 ? 128 : SSD_MAX_RULES) ||
        end - r > count * header + (header == SSD_V1 ? MiB : SSD_MAX_DATA)) {
        return false;
    }
    profile->count = count;
    profile->header = header;
    profile->large_transfer = false;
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
        st.st_size <= 32 + SSD_MAX_RULES * SSD_V2 + SSD_MAX_DATA) {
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
static void ssd_add(void *counter, uint64_t delta, const uint8_t *baseline_start)
{
    uint8_t *p = counter;
    uint64_t lo = ldq_le_p(p), hi = ldq_le_p(p + 8);

    /* A partial capture may omit the low bytes needed to compute carry. */
    if (p < baseline_start) {
        return;
    }
    if (lo + delta < lo) {
        if (hi == UINT64_MAX) {
            stq_le_p(p, UINT64_MAX);
            return;
        }
        stq_le_p(p + 8, hi + 1);
    }
    stq_le_p(p, lo + delta);
}

static uint16_t ssd_smart(NvmeCtrl *n, NvmeRequest *req, const uint8_t *rule,
                          unsigned off, unsigned len)
{
    uint32_t nsid = le32_to_cpu(req->cmd.nsid);
    uint64_t elapsed = qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) - n->starttime_ms;
    SsdStats total = { 0 };
    NvmeSmartLog smart = { .temperature = cpu_to_le16(n->temperature),
                           .available_spare = 100 };
    uint8_t *base = (uint8_t *)&smart;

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
    if (rule) {
        /* Either a complete baseline or the exact, in-bounds partial read. */
        base += ldq_le_p(rule + 32);
        memcpy(base, rule + n->ssd_rules->header, ldl_le_p(rule + 40));
    }
    /* Never mask an active alert with a historical warning byte. */
    smart.critical_warning |= n->smart_critical_warning;
    if (n->temperature >= n->features.temp_thresh_hi ||
        n->temperature <= n->features.temp_thresh_low) {
        smart.critical_warning |= NVME_SMART_TEMPERATURE;
    }
    ssd_add(smart.host_read_commands, total.reads, base);
    ssd_add(smart.host_write_commands, total.writes, base);
    ssd_add(smart.data_units_read, DIV_ROUND_UP(total.read_bytes >> 9, 1000), base);
    ssd_add(smart.data_units_written, DIV_ROUND_UP(total.written_bytes >> 9, 1000), base);
    ssd_add(smart.power_on_hours, elapsed / 3600000, base);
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

static uint16_t ssd_effects(NvmeCtrl *n, NvmeRequest *req, const uint8_t *match,
                            uint64_t off, uint32_t len)
{
    static const uint8_t ops[] = {
        SSD_NS_MANAGEMENT, NVME_ADM_CMD_NS_ATTACHMENT, NVME_ADM_CMD_FORMAT_NVM,
        NVME_ADM_CMD_DBBUF_CONFIG
    };
    g_autofree uint8_t *data = NULL;
    unsigned header = n->ssd_rules->header;
    bool enabled = ssd_capacity(n) != 0;
    /* CSE=2: ssd_namespace_cmd requires all I/O queues to be idle. */
    const uint32_t exclusive = NVME_CMD_EFF_CSUPP | (2u << 16);

    n->cse.acs[SSD_NS_MANAGEMENT] = enabled ?
        exclusive | NVME_CMD_EFF_NIC : 0;
    n->cse.acs[NVME_ADM_CMD_NS_ATTACHMENT] = enabled ?
        exclusive | NVME_CMD_EFF_NIC | NVME_CMD_EFF_CCC : 0;
    n->cse.acs[NVME_ADM_CMD_FORMAT_NVM] = enabled ?
        exclusive | NVME_CMD_EFF_LBCC | NVME_CMD_EFF_NCC : 0;
    n->cse.acs[NVME_ADM_CMD_DBBUF_CONFIG] = 0;
    if (!match) {
        return nvme_get_log(n, req);
    }
    if (header == SSD_V2) {
        req->cqe.result = cpu_to_le32(ldl_le_p(match + SSD_V1));
    }
    /* Keep unrelated captured effects, including vendor opcodes. Both
     * the offset and the transfer length are multiples of a DWORD. */
    data = g_memdup2(match + header, len);
    for (unsigned i = 0; i < ARRAY_SIZE(ops); i++) {
        unsigned pos = 4 * ops[i];

        if (pos >= off && pos - off < len) {
            stl_le_p(data + (pos - off), n->cse.acs[ops[i]]);
        }
    }
    return nvme_c2h(n, data, len, req);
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
    case SSD_NS_MANAGEMENT:
    case NVME_ADM_CMD_NS_ATTACHMENT:
    case NVME_ADM_CMD_FORMAT_NVM:
        return ssd_namespace_cmd(n, req);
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
    /* Captured NSIDs outside the live device have no runtime counters.
     * Leave exact responses (including DW0) to the normal replay path. */
    if (smart_query && match && le32_to_cpu(cmd->nsid) != 1 &&
        le32_to_cpu(cmd->nsid) != NVME_NSID_BROADCAST) {
        smart_query = false;
    }
    if (smart_query && (!match || !ldl_le_p(match + 44))) {
        uint32_t nsid = le32_to_cpu(cmd->nsid);

        if (nsid != NVME_NSID_BROADCAST && !nvme_ns(n, nsid)) {
            return NVME_INVALID_NSID | NVME_DNR;
        }
        smart = ssd_smart_base(profile, key);
        if (!smart && nsid == 1 && ssd_capacity(n)) {
            stl_le_p(key + 4, NVME_NSID_BROADCAST);
            smart = ssd_smart_base(profile, key);
        }
        if (smart || match || (!(ldl_le_p(key + 8) & ~0x8002u) &&
                               !ldl_le_p(key + 12) && !ldq_le_p(key + 24))) {
            const uint8_t *completion = match ? match : smart;

            /* A saved baseline must not carry its error completion's DW0. */
            if (completion && !ldl_le_p(completion + 44) && header == SSD_V2) {
                req->cqe.result = cpu_to_le32(ldl_le_p(completion + SSD_V1));
            }
            return ssd_smart(n, req, smart ? smart : match, ldq_le_p(key + 32), len);
        }
    }
    if (op == NVME_ADM_CMD_GET_LOG_PAGE && (!match || !ldl_le_p(match + 44))) {
        if (key[8] == NVME_LOG_CMD_EFFECTS) {
            return ssd_effects(n, req, match, ldq_le_p(key + 32), len);
        }
        if (key[8] == NVME_LOG_CHANGED_NSLIST) {
            return nvme_get_log(n, req);
        }
    }
    if (op == NVME_ADM_CMD_IDENTIFY && (!match || !ldl_le_p(match + 44))) {
        if (key[8] == NVME_ID_CNS_CTRL) {
            if (match && header == SSD_V2) {
                req->cqe.result = cpu_to_le32(ldl_le_p(match + SSD_V1));
            }
            return ssd_identify_ctrl(n, req, match ? match + header :
                                     (const uint8_t *)&n->id_ctrl, profile->serial);
        }
        if (key[8] == NVME_ID_CNS_NS &&
            le32_to_cpu(cmd->nsid) == NVME_NSID_BROADCAST && ssd_capacity(n)) {
            /* Common format capabilities remain discoverable after delete. */
            NvmeIdNs id = { .nlbaf = n->namespace.id_ns.nlbaf };

            memcpy(id.lbaf, n->namespace.id_ns.lbaf, sizeof(id.lbaf));
            return nvme_c2h(n, (uint8_t *)&id, sizeof(id), req);
        }
        return nvme_identify(n, req);
    }
    if (match) {
        if (header == SSD_V2) {
            req->cqe.result = cpu_to_le32(ldl_le_p(match + SSD_V1));
        }
        uint16_t status = ldl_le_p(match + 52)
            ? nvme_c2h(n, (void *)(match + header), len, req)
            : ldl_le_p(match + 44);

        if (!status && op >= 0xc0 && ldl_le_p(match + 36)) {
            n->ssd_state = ldl_le_p(match + 36) - 1;
        }
        return status;
    }
    return NVME_CMD_ABORT_REQ;
}
