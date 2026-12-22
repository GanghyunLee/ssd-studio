/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Included in hw/nvme/ctrl.c. The validated SSDFDR01 image is immutable. */
#define SSD_MAX_RULES 128
#define SSD_HEADER 56
#define SSD_KEY 44

static const uint8_t *ssd_next(const uint8_t *r)
{
    return r + SSD_HEADER + ldl_le_p(r + 48) + ldl_le_p(r + 52);
}

static bool ssd_valid(const uint8_t *buf, size_t size)
{
    const uint8_t *end = buf + size, *r;
    uint32_t count;

    if (size < 12 || memcmp(buf, "SSDFDR01", 8)) {
        return false;
    }
    count = ldl_le_p(buf + 8);
    if (!count || count > SSD_MAX_RULES ||
        size > 12 + count * SSD_HEADER + MiB) {
        return false;
    }
    r = buf + 12;
    for (unsigned i = 0; i < count; i++, r = ssd_next(r)) {
        uint32_t op, len, status, in, out;
        uint64_t off;

        if (end - r < SSD_HEADER) {
            return false;
        }
        op = ldl_le_p(r);
        off = ldq_le_p(r + 32);
        len = ldl_le_p(r + 40);
        status = ldl_le_p(r + 44);
        in = ldl_le_p(r + 48);
        out = ldl_le_p(r + 52);
        if (len > 65536 || status > 0x7fff ||
            (off && op != NVME_ADM_CMD_GET_LOG_PAGE)) {
            return false;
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
            return false;
        }
        if (in != (op == NVME_ADM_CMD_SECURITY_SEND ? len : 0) ||
            out != (op == NVME_ADM_CMD_SECURITY_SEND || status ? 0 : len) ||
            end - r < SSD_HEADER + in + out) {
            return false;
        }
        for (const uint8_t *p = buf + 12; p < r; p = ssd_next(p)) {
            if (!memcmp(p, r, SSD_KEY) &&
                !memcmp(p + SSD_HEADER, r + SSD_HEADER, in)) {
                return false;
            }
        }
    }
    return r == end;
}

static uint8_t *ssd_load(const char *path, Error **errp)
{
    g_autofree uint8_t *buf = NULL;
    struct stat st;
    int fd = qemu_open(path, O_RDONLY | O_NONBLOCK | O_BINARY, errp);

    if (fd < 0) {
        return NULL;
    }
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_size >= 12 &&
        st.st_size <= 12 + SSD_MAX_RULES * SSD_HEADER + MiB) {
        buf = g_malloc(st.st_size);
        if (read(fd, buf, st.st_size) == st.st_size &&
            ssd_valid(buf, st.st_size)) {
            qemu_close(fd);
            return g_steal_pointer(&buf);
        }
    }
    qemu_close(fd);
    error_setg(errp, "invalid or incomplete NVMe ssd-profile");
    return NULL;
}

/* Compare CDW10..15 in wire order. NUMD straddles CDW10 and CDW11. */
static uint16_t ssd_admin(NvmeCtrl *n, NvmeRequest *req)
{
    const NvmeCmd *cmd = &req->cmd;
    g_autofree uint8_t *input = NULL;
    uint8_t key[SSD_KEY] = { 0 };
    uint8_t *r = n->ssd_rules + 12;
    uint32_t count = ldl_le_p(n->ssd_rules + 8);
    uint32_t len, numd;

    stl_le_p(key, cmd->opcode);
    memcpy(key + 4, &cmd->nsid, 4);
    memcpy(key + 8, &cmd->cdw10, 24);
    switch (cmd->opcode) {
    case NVME_ADM_CMD_IDENTIFY:
        len = 4096;
        break;
    case NVME_ADM_CMD_GET_LOG_PAGE:
        numd = ldl_le_p(key + 10);
        if (numd >= 16384) {
            return NVME_CMD_ABORT_REQ;
        }
        len = (numd + 1) * 4;
        stl_le_p(key + 10, 0);
        memcpy(key + 32, key + 16, 8);
        stq_le_p(key + 16, 0);
        break;
    case NVME_ADM_CMD_SECURITY_SEND:
    case NVME_ADM_CMD_SECURITY_RECV:
        len = le32_to_cpu(cmd->cdw11);
        stl_le_p(key + 12, 0);
        break;
    default:
        return NVME_CMD_ABORT_REQ;
    }
    stl_le_p(key + 40, len);
    for (unsigned i = 0; i < count; i++, r = (uint8_t *)ssd_next(r)) {
        uint16_t status;

        if (memcmp(r, key, SSD_KEY)) {
            continue;
        }
        /* A matching validated key bounds len. Map a Send buffer only once. */
        if (cmd->opcode == NVME_ADM_CMD_SECURITY_SEND && len) {
            if (!input) {
                input = g_malloc(len);
                status = nvme_h2c(n, input, len, req);
                if (status) {
                    return status;
                }
            }
            if (memcmp(input, r + SSD_HEADER, len)) {
                continue;
            }
        }
        status = ldl_le_p(r + 44);
        return ldl_le_p(r + 52) ? nvme_c2h(n, r + SSD_HEADER, len, req)
                                : status;
    }
    return cmd->opcode == NVME_ADM_CMD_IDENTIFY ? nvme_identify(n, req)
                                                 : NVME_CMD_ABORT_REQ;
}
