/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Included in hw/nvme/ctrl.c immediately before ssd-profile.c.inc. */
#define SSD_NS_MANAGEMENT 0x0d
#define SSD_NS_INSUFFICIENT_CAPACITY 0x115
#define SSD_NS_ID_UNAVAILABLE 0x116

static void nvme_update_sq_tail(NvmeSQueue *sq);

/* The built-in drive survives deletion. The subsystem table tracks allocation
 * and the controller table tracks attachment, as in native Identify and I/O. */
static uint64_t ssd_capacity(NvmeCtrl *n)
{
    NvmeNamespace *ns = &n->namespace;
    BlockDriverState *bs;
    int64_t size;

    /* Only the controller's own null-co drive. No file, raw wrapper, shared
     * namespace, or additional namespace may participate in a format. */
    if (!ns->blkconf.blk || !n->subsys || ns->ctrl != n ||
        (nvme_ns(n, 1) && nvme_ns(n, 1) != ns) ||
        (n->subsys->namespaces[1] && n->subsys->namespaces[1] != ns) ||
        ns->params.zoned || ns->lbaf.ms || ns->id_ns.dps) {
        return 0;
    }
    /* Local queue checks are sufficient only for a private subsystem.
     * Reject reserved slots too, since a VF can appear there later. */
    if (nvme_subsys_ctrl(n->subsys, n->cntlid) != n ||
        ns->attached != (nvme_ns(n, 1) != NULL)) {
        return 0;
    }
    for (unsigned i = 0; i < ARRAY_SIZE(n->subsys->ctrls); i++) {
        if (n->subsys->ctrls[i] && n->subsys->ctrls[i] != n) {
            return 0;
        }
    }
    for (unsigned i = 2; i <= NVME_MAX_NAMESPACES; i++) {
        if (nvme_ns(n, i) || n->subsys->namespaces[i]) {
            return 0;
        }
    }
    bs = blk_bs(ns->blkconf.blk);
    if (!bs || g_strcmp0(bdrv_get_format_name(bs), "null-co")) {
        return 0;
    }
    size = blk_getlength(ns->blkconf.blk);
    return size > 0 && size <= BDRV_REQUEST_MAX_BYTES ? size : 0;
}

static bool ssd_valid_lbaf(NvmeNamespace *ns, uint32_t lbaf)
{
    return (lbaf == 0 || lbaf == 4) && !ns->id_ns.lbaf[lbaf].ms &&
           ns->id_ns.lbaf[lbaf].ds == (lbaf ? 12 : 9);
}

static void ssd_namespace_changed(NvmeCtrl *n)
{
    n->dmrsl = 0;
    nvme_update_dsm_limits(n, NULL);
    if (!test_and_set_bit(1, n->changed_nsids)) {
        nvme_enqueue_event(n, NVME_AER_TYPE_NOTICE,
                           NVME_AER_INFO_NOTICE_NS_ATTR_CHANGED,
                           NVME_LOG_CHANGED_NSLIST);
    }
}

static uint16_t ssd_create_ns(NvmeCtrl *n, NvmeRequest *req, uint64_t capacity)
{
    NvmeNamespace *ns = &n->namespace;
    NvmeIdNs input;
    uint64_t blocks;
    unsigned shift;
    uint16_t status;

    if (n->subsys->namespaces[1]) {
        return SSD_NS_ID_UNAVAILABLE | NVME_DNR;
    }
    status = nvme_h2c(n, (uint8_t *)&input, sizeof(input), req);
    if (status) {
        return status;
    }
    if (!ssd_valid_lbaf(ns, input.flbas) || input.dps || input.nmic) {
        return NVME_INVALID_FORMAT | NVME_DNR;
    }
    blocks = le64_to_cpu(input.nsze);
    shift = ns->id_ns.lbaf[input.flbas].ds;
    if (!blocks || input.ncap != input.nsze) {
        return NVME_INVALID_FIELD | NVME_DNR;
    }
    if (blocks > (capacity >> shift)) {
        return SSD_NS_INSUFFICIENT_CAPACITY | NVME_DNR;
    }
    ns->size = blocks << shift;
    nvme_format_set(ns, input.flbas, 0, 0, 0);
    ns->params.detached = true;
    n->subsys->namespaces[1] = ns;
    req->cqe.result = cpu_to_le32(1);
    return NVME_SUCCESS;
}

static uint16_t ssd_namespace_cmd(NvmeCtrl *n, NvmeRequest *req)
{
    NvmeCmd *cmd = &req->cmd;
    NvmeNamespace *ns = &n->namespace;
    uint64_t capacity = ssd_capacity(n);
    uint32_t nsid = le32_to_cpu(cmd->nsid);
    uint32_t sel = le32_to_cpu(cmd->cdw10);

    if (!capacity) {
        return NVME_INVALID_OPCODE | NVME_DNR;
    }
    if (cmd->cdw11 || cmd->cdw12 || cmd->cdw13 || cmd->cdw14 || cmd->cdw15) {
        return NVME_INVALID_FIELD | NVME_DNR;
    }
    if (n->namespace.status) {
        return n->namespace.status;
    }
    for (unsigned i = 1; i <= n->params.max_ioqpairs; i++) {
        NvmeSQueue *sq = n->sq[i];

        /* Include submissions whose doorbell arrived before the queue BH ran. */
        if (sq && n->dbbuf_enabled) {
            nvme_update_sq_tail(sq);
        }
        if ((sq && (!nvme_sq_empty(sq) || !QTAILQ_EMPTY(&sq->out_req_list))) ||
            (n->cq[i] && !QTAILQ_EMPTY(&n->cq[i]->req_list))) {
            return NVME_CMD_SEQ_ERROR | NVME_DNR;
        }
    }
    if (cmd->opcode == SSD_NS_MANAGEMENT && sel == 0) {
        return nsid ? NVME_INVALID_NSID | NVME_DNR :
                      ssd_create_ns(n, req, capacity);
    }
    if (!n->subsys->namespaces[1] ||
        (nsid != 1 && !(nsid == NVME_NSID_BROADCAST &&
                        cmd->opcode != NVME_ADM_CMD_NS_ATTACHMENT))) {
        return NVME_INVALID_NSID | NVME_DNR;
    }
    if (cmd->opcode == NVME_ADM_CMD_FORMAT_NVM) {
        /* null-co retains no data. Update geometry atomically while idle. */
        if (!ssd_valid_lbaf(ns, sel) || ns->size % (1 << ns->id_ns.lbaf[sel].ds)) {
            return NVME_INVALID_FORMAT | NVME_DNR;
        }
        nvme_format_set(ns, sel, 0, 0, 0);
    } else if (cmd->opcode == NVME_ADM_CMD_NS_ATTACHMENT) {
        uint16_t list[NVME_CONTROLLER_LIST_SIZE];
        uint16_t status = nvme_h2c(n, (uint8_t *)list, sizeof(list), req);

        if (status) {
            return status;
        }
        if (le16_to_cpu(list[0]) != 1 || le16_to_cpu(list[1]) != n->cntlid) {
            return NVME_NS_CTRL_LIST_INVALID | NVME_DNR;
        }
        if (sel == NVME_NS_ATTACHMENT_ATTACH) {
            if (nvme_ns(n, 1)) {
                return NVME_NS_ALREADY_ATTACHED | NVME_DNR;
            }
            nvme_attach_ns(n, ns);
            ns->params.detached = false;
        } else if (sel == NVME_NS_ATTACHMENT_DETACH) {
            if (!nvme_ns(n, 1)) {
                return NVME_NS_NOT_ATTACHED | NVME_DNR;
            }
            nvme_detach_ns(n, ns);
            ns->params.detached = true;
        } else {
            return NVME_INVALID_FIELD | NVME_DNR;
        }
    } else {
        if (sel != 1) {
            return NVME_INVALID_FIELD | NVME_DNR;
        }
        if (nvme_ns(n, 1)) {
            nvme_detach_ns(n, ns);
        }
        n->subsys->namespaces[1] = NULL;
    }
    ssd_namespace_changed(n);
    return NVME_SUCCESS;
}

static uint16_t ssd_identify_ctrl(NvmeCtrl *n, NvmeRequest *req,
                                  const uint8_t *data, const uint8_t *serial)
{
    NvmeIdCtrl id;
    uint64_t capacity = ssd_capacity(n);

    memcpy(&id, data, sizeof(id));
    id.oacs &= ~cpu_to_le16(NVME_OACS_DBCS);
    if (serial) {
        memcpy(id.sn, serial, sizeof(id.sn));
    }
    if (capacity) {
        id.oacs |= cpu_to_le16(NVME_OACS_FORMAT | NVME_OACS_NMS);
        id.oaes |= cpu_to_le32(NVME_OAES_NS_ATTR);
        id.cntlid = n->id_ctrl.cntlid;
        id.lpa |= NVME_LPA_NS_SMART | NVME_LPA_CSE | NVME_LPA_EXTENDED;
        id.nn = cpu_to_le32(1);
        memset(id.tnvmcap, 0, sizeof(id.tnvmcap));
        memset(id.unvmcap, 0, sizeof(id.unvmcap));
        stq_le_p(id.tnvmcap, capacity);
        stq_le_p(id.unvmcap, capacity - (n->subsys->namespaces[1] ?
                                        n->namespace.size : 0));
    } else {
        id.oacs &= ~cpu_to_le16(NVME_OACS_FORMAT | NVME_OACS_NMS);
        id.nn = n->id_ctrl.nn;
    }
    id.fna = 0;
    return nvme_c2h(n, (uint8_t *)&id, sizeof(id), req);
}
