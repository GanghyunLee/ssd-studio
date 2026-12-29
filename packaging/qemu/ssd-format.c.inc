/* SPDX-License-Identifier: GPL-2.0-or-later */
/* Included in hw/nvme/ctrl.c immediately before ssd-profile.c.inc. */
static bool ssd_can_format(NvmeCtrl *n)
{
    NvmeNamespace *ns = &n->namespace;
    BlockDriverState *bs;

    /* Only the controller's own null-co drive. No file, raw wrapper, shared
     * namespace, or additional namespace may participate in a format. */
    if (nvme_ns(n, 1) != ns || !ns->blkconf.blk || !n->subsys ||
        n->subsys->namespaces[1] != ns || ns->params.zoned || ns->lbaf.ms ||
        ns->id_ns.dps || ns->size > BDRV_REQUEST_MAX_BYTES) {
        return false;
    }
    for (unsigned i = 2; i <= NVME_MAX_NAMESPACES; i++) {
        if (nvme_ns(n, i) || n->subsys->namespaces[i]) {
            return false;
        }
    }
    bs = blk_bs(ns->blkconf.blk);
    return bs && !g_strcmp0(bdrv_get_format_name(bs), "null-co");
}

static uint16_t ssd_format(NvmeCtrl *n, NvmeRequest *req)
{
    NvmeCmd *cmd = &req->cmd;
    uint32_t nsid = le32_to_cpu(cmd->nsid);
    uint32_t lbaf = le32_to_cpu(cmd->cdw10);

    if (!ssd_can_format(n)) {
        return NVME_INVALID_OPCODE | NVME_DNR;
    }
    if (nsid != 1 && nsid != NVME_NSID_BROADCAST) {
        return NVME_INVALID_NSID | NVME_DNR;
    }
    /* Reject all other bits, including metadata, PI, secure erase and LBAFU. */
    if ((lbaf != 0 && lbaf != 4) || cmd->cdw11 || cmd->cdw12 || cmd->cdw13 ||
        cmd->cdw14 || cmd->cdw15 || n->namespace.id_ns.lbaf[lbaf].ms ||
        n->namespace.id_ns.lbaf[lbaf].ds != (lbaf ? 12 : 9)) {
        return NVME_INVALID_FORMAT | NVME_DNR;
    }
    if (n->namespace.status) {
        return n->namespace.status;
    }
    for (unsigned i = 1; i <= n->params.max_ioqpairs; i++) {
        if (n->sq[i] && !QTAILQ_EMPTY(&n->sq[i]->out_req_list)) {
            return NVME_CMD_SEQ_ERROR | NVME_DNR;
        }
    }
    /* Pin the sole namespace even for broadcast. The native asynchronous
     * completion must never walk new namespaces added after this check. */
    cmd->nsid = cpu_to_le32(1);
    return nvme_format(n, req);
}

static uint16_t ssd_identify_ctrl(NvmeCtrl *n, NvmeRequest *req,
                                  const uint8_t *data)
{
    NvmeIdCtrl id;

    memcpy(&id, data, sizeof(id));
    if (ssd_can_format(n)) {
        id.oacs |= cpu_to_le16(NVME_OACS_FORMAT);
        id.nn = cpu_to_le32(1);
    } else {
        id.oacs &= ~cpu_to_le16(NVME_OACS_FORMAT);
        id.nn = n->id_ctrl.nn;
    }
    id.fna = 0;
    return nvme_c2h(n, (uint8_t *)&id, sizeof(id), req);
}
