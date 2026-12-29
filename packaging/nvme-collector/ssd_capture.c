// SPDX-License-Identifier: GPL-2.0-only
/* One-shot, passive recorder for Linux v6.12 nvme-pci. No device commands. */
#include <linux/debugfs.h>
#include <linux/highmem.h>
#include <linux/kprobes.h>
#include <linux/module.h>
#include <linux/pci.h>
#include <linux/random.h>
#include <linux/version.h>
#include <linux/vmalloc.h>
#include "nvme.h"
#include "read_index.h"

#if !defined(CONFIG_X86_64) || !defined(CONFIG_KPROBES) || !defined(CONFIG_DEBUG_FS) || \
	LINUX_VERSION_CODE < KERNEL_VERSION(6, 12, 0) || LINUX_VERSION_CODE >= KERNEL_VERSION(6, 13, 0)
#error "Requires Linux 6.12 x86-64 with CONFIG_KPROBES and CONFIG_DEBUG_FS"
#endif

static char *bdf;
module_param(bdf, charp, 0400);
MODULE_PARM_DESC(bdf, "Required PCI address, including domain");
static bool vendor;
module_param(vendor, bool, 0400);
MODULE_PARM_DESC(vendor, "Include vendor Send inputs, responses and telemetry. May contain secrets.");

static_assert(sizeof(struct record) == 84);
static_assert(offsetof(struct capture, records) == 76);

#define CAPACITY (sizeof(struct capture) + MAX_RECORDS * sizeof(struct record) + MAX_PAYLOAD)
#define STAGING_SIZE (NVME_AQ_DEPTH * MAX_COMMAND_BYTES)

static struct device *target;
static struct nvme_ctrl *bound_ctrl;
static bool replaced;
static u8 session[16];
static u64 oversize_count;
static u32 max_payload_bytes;
static struct dentry *snapshot;
static struct capture *capture;
static struct read_index *read_index;
static struct pending_send sends[NVME_AQ_DEPTH];
static u8 *send_data;
static size_t snapshot_size;
static DEFINE_RAW_SPINLOCK(admin_lock);
static DEFINE_MUTEX(stop_lock);
static bool stopped;
static DEFINE_PER_CPU(u64, reads);
static DEFINE_PER_CPU(u64, writes);
static DEFINE_PER_CPU(u64, other);

static int show_session(char *buf, const struct kernel_param *kp)
{
	return sysfs_emit(buf, "%16phN\n", session);
}

static int show_stopped(char *buf, const struct kernel_param *kp)
{
	return sysfs_emit(buf, "%c\n", READ_ONCE(stopped) ? 'Y' : 'N');
}

static int show_oversize_count(char *buf, const struct kernel_param *kp)
{
	return sysfs_emit(buf, "%llu\n", READ_ONCE(oversize_count));
}

static int show_max_payload_bytes(char *buf, const struct kernel_param *kp)
{
	return sysfs_emit(buf, "%u\n", READ_ONCE(max_payload_bytes));
}

static const struct kernel_param_ops session_ops = { .get = show_session };
static const struct kernel_param_ops oversize_ops = { .get = show_oversize_count };
static const struct kernel_param_ops max_payload_ops = { .get = show_max_payload_bytes };
module_param_cb(oversize_count, &oversize_ops, NULL, 0400);
module_param_cb(max_payload_bytes, &max_payload_ops, NULL, 0400);
static const struct kernel_param_ops stopped_ops = { .get = show_stopped };
module_param_cb(session_id, &session_ops, NULL, 0400);
module_param_cb(stopped, &stopped_ops, NULL, 0400);

enum handling { SKIP_ADMIN, OBSERVE, REPLAY, SEND_INPUT };

static enum handling classify(const struct nvme_common_command *cmd)
{
	u8 selector = le32_to_cpu(cmd->cdw10) & 0xff;

	switch (cmd->opcode) {
	case nvme_admin_security_send:
	case nvme_admin_security_recv:
		return SKIP_ADMIN;
	case nvme_admin_identify:
		return selector <= NVME_ID_CNS_NS_DESC_LIST ? REPLAY : OBSERVE;
	case nvme_admin_get_log_page:
		if (selector >= 0xc0 || selector == NVME_LOG_TELEMETRY_HOST ||
		    selector == NVME_LOG_TELEMETRY_CTRL)
			return vendor ? REPLAY : SKIP_ADMIN;
		return (selector == NVME_LOG_SMART || selector == NVME_LOG_FW_SLOT) ?
			REPLAY : OBSERVE;
	case nvme_admin_get_features:
	case nvme_admin_set_features:
		return !vendor && selector >= 0xc0 ? SKIP_ADMIN : OBSERVE;
	default:
		if (cmd->opcode < 0xc0)
			return OBSERVE;
		if (!vendor)
			return SKIP_ADMIN;
		if (vendor_send(cmd->opcode))
			return SEND_INPUT;
		return cmd->opcode & 1 ? OBSERVE : REPLAY;
	}
}

/* Only before DMA mapping (Send) or after nvme_pci_complete_rq /
 * nvme_pci_complete_batch unmap DMA (Receive). Reject P2P/device memory.
 */
static bool valid_payload(struct request *rq, u32 size)
{
	struct req_iterator iter;
	struct bio_vec bv;
	unsigned int segments = 0;

	rq_for_each_segment(bv, rq, iter) {
		if (++segments > 1024 || bv.bv_len > size || is_zone_device_page(bv.bv_page))
			return false;
		size -= bv.bv_len;
	}
	return !size;
}

/* The caller checked every segment. Keep the global lock released during
 * the copy. The arena is fixed and a busy slot cannot be recycled.
 */
static void copy_payload(struct request *rq, u8 *p)
{
	struct req_iterator iter;
	struct bio_vec bv;

	rq_for_each_segment(bv, rq, iter) {
		memcpy_from_bvec(p, &bv);
		p += bv.bv_len;
	}
}

static bool supported_key(const struct nvme_common_command *cmd)
{
	return !cmd->cdw2[0] && !cmd->cdw2[1] && !cmd->metadata && !(cmd->flags & 3);
}

static void fill_command(struct record *rec, const struct nvme_common_command *cmd,
			 u16 cid, u32 size)
{
	/* Never export DMA addresses, metadata pointers or CDW2..3. */
	rec->opcode = cmd->opcode;
	rec->flags = cmd->flags;
	rec->cid = cid;
	rec->nsid = le32_to_cpu(cmd->nsid);
	memcpy(rec->cdw, &cmd->cdws, sizeof(rec->cdw));
	rec->length = size;
}

static bool within_limit(u32 size)
{
	if (size > max_payload_bytes)
		WRITE_ONCE(max_payload_bytes, size);
	if (size <= MAX_COMMAND_BYTES)
		return true;
	WRITE_ONCE(oversize_count, oversize_count + 1);
	return false;
}

static void record_admin(struct request *rq, const struct nvme_request *nr)
{
	const struct nvme_common_command *cmd = &nr->cmd->common;
	enum handling mode = classify(cmd);
	u32 size = blk_rq_bytes(rq);
	u32 len = 0;
	struct record rec = {};
	struct read_slot *slot;
	unsigned long flags;

	raw_spin_lock_irqsave(&admin_lock, flags);
	if (stopped)
		goto out;
	if (mode == SKIP_ADMIN) {
		capture->skipped++;
		goto out;
	}
	if (mode == SEND_INPUT) {
		bool valid = within_limit(size) && !(nr->flags & NVME_REQ_CANCELLED) &&
			     supported_key(cmd) && req_op(rq) == REQ_OP_DRV_OUT;

		if ((unsigned int)rq->tag >= ARRAY_SIZE(sends))
			goto drop;
		fill_command(&rec, cmd, cmd->command_id, size);
		rec.result = le64_to_cpu(nr->result.u64);
		rec.completed = cmd->command_id;
		rec.status = nr->status << 1;
		slot = complete_send(read_index, capture, &sends[rq->tag], rq, &rec, valid);
		if (!slot)
			goto out;
		if (size) {
			/* blk-mq owns this tag until the completion handler returns. */
			raw_spin_unlock_irqrestore(&admin_lock, flags);
			memcpy(slot->record + 1, send_data + rq->tag * MAX_COMMAND_BYTES, size);
			raw_spin_lock_irqsave(&admin_lock, flags);
		}
		slot->busy = false;
		goto out;
	}
	if (mode == REPLAY && !within_limit(size))
		goto drop;
	if (nr->flags & NVME_REQ_CANCELLED)
		goto drop;
	if (mode == OBSERVE)
		goto metadata;

	/* Drop requests the replay key cannot represent faithfully. */
	len = nr->status ? 0 : size;
	if (!supported_key(cmd) ||
	    ((cmd->opcode & 3) == 0 && size) ||
	    (cmd->opcode == nvme_admin_identify && size != 4096))
		goto drop;
	if (cmd->opcode == nvme_admin_get_log_page) {
		u32 numd = (le32_to_cpu(cmd->cdw10) >> 16) | (le32_to_cpu(cmd->cdw11) << 16);

		if (numd >= MAX_COMMAND_BYTES / 4 || size != (numd + 1) * 4 ||
		    (le32_to_cpu(cmd->cdw12) & 3) || le32_to_cpu(cmd->cdw13) >= BIT(21))
			goto drop;
	}

	if (len && !valid_payload(rq, len))
		goto drop;
metadata:
	fill_command(&rec, cmd, cmd->command_id, mode == OBSERVE ? OBSERVATION : size);
	rec.result = le64_to_cpu(nr->result.u64);
	rec.completed = cmd->command_id;
	rec.status = nr->status << 1;
	slot = reserve_record(read_index, capture, &rec);
	if (!slot)
		goto drop;
	*slot->record = rec;
	if (len) {
		raw_spin_unlock_irqrestore(&admin_lock, flags);
		copy_payload(rq, (u8 *)(slot->record + 1));
		raw_spin_lock_irqsave(&admin_lock, flags);
	}
	slot->busy = false;
	goto out;
drop:
	capture->dropped++;
out:
	raw_spin_unlock_irqrestore(&admin_lock, flags);
}

static bool matches_target(const struct nvme_request *nr)
{
	unsigned long flags;

	if (nr->ctrl->dev != target)
		return false;
	/* Hold the first controller (and its release callback) across unbind.
	 * PCI identity alone would allow a fresh binding into the same session.
	 */
	if (unlikely(!READ_ONCE(bound_ctrl))) {
		raw_spin_lock_irqsave(&admin_lock, flags);
		if (!bound_ctrl && try_module_get(nr->ctrl->ops->module)) {
			nvme_get_ctrl(nr->ctrl);
			WRITE_ONCE(bound_ctrl, nr->ctrl);
		}
		raw_spin_unlock_irqrestore(&admin_lock, flags);
	}
	if (unlikely(READ_ONCE(bound_ctrl) != nr->ctrl)) {
		WRITE_ONCE(replaced, true);
		return false;
	}
	return true;
}

/* Linux 6.12 nvme_setup_cmd(ns, rq) assigns nvme_cid(rq) to an already
 * populated passthrough command. nvme_prep_rq maps the pages afterwards.
 */
static int on_setup(struct kprobe *probe, struct pt_regs *regs)
{
	struct request *rq = (void *)regs_get_kernel_argument(regs, 1);
	const struct nvme_request *nr = nvme_req(rq);
	const struct nvme_common_command *cmd;
	struct pending_send *pending;
	unsigned long flags;
	u32 size;

	if (!nr->ctrl || rq->q != nr->ctrl->admin_q || !matches_target(nr) ||
	    (unsigned int)rq->tag >= ARRAY_SIZE(sends))
		return 0;
	cmd = &nr->cmd->common;
	raw_spin_lock_irqsave(&admin_lock, flags);
	if (stopped)
		goto out;
	pending = &sends[rq->tag];
	expire_send(capture, pending);
	if (!vendor_send(cmd->opcode))
		goto out;
	size = blk_rq_bytes(rq);
	pending->request = rq;
	fill_command(&pending->record, cmd, nvme_cid(rq), size);
	/* Charge limits and report errors only on completion. A failed
	 * pre-submission mapping can be retried any number of times.
	 */
	if (size > MAX_COMMAND_BYTES || req_op(rq) != REQ_OP_DRV_OUT ||
	    !supported_key(cmd) || (size && !valid_payload(rq, size)))
		goto out;
	if (size) {
		raw_spin_unlock_irqrestore(&admin_lock, flags);
		copy_payload(rq, send_data + rq->tag * MAX_COMMAND_BYTES);
		raw_spin_lock_irqsave(&admin_lock, flags);
	}
	if (pending->request == rq)
		pending->ready = true;
out:
	raw_spin_unlock_irqrestore(&admin_lock, flags);
	return 0;
}
NOKPROBE_SYMBOL(on_setup);

/* PCI mapping failure calls this without a completion. Normal completions
 * already consumed the pending state before nvme_cleanup_cmd is called.
 */
static int on_cleanup(struct kprobe *probe, struct pt_regs *regs)
{
	struct request *rq = (void *)regs_get_kernel_argument(regs, 0);
	const struct nvme_request *nr = nvme_req(rq);
	unsigned long flags;

	if (!nr->ctrl || nr->ctrl != READ_ONCE(bound_ctrl) || rq->q != nr->ctrl->admin_q ||
	    (unsigned int)rq->tag >= ARRAY_SIZE(sends))
		return 0;
	raw_spin_lock_irqsave(&admin_lock, flags);
	if (!stopped)
		abandon_send(&sends[rq->tag], rq, nr->cmd->common.command_id);
	raw_spin_unlock_irqrestore(&admin_lock, flags);
	return 0;
}
NOKPROBE_SYMBOL(on_cleanup);

static int on_completion(struct kprobe *probe, struct pt_regs *regs)
{
	struct request *rq = (void *)regs_get_kernel_argument(regs, 0);
	const struct nvme_request *nr = nvme_req(rq);

	if (!matches_target(nr))
		return 0;
	if (rq->q != nr->ctrl->admin_q) {
		switch (nr->cmd->common.opcode) {
		case nvme_cmd_read:
			this_cpu_inc(reads);
			break;
		case nvme_cmd_write:
			this_cpu_inc(writes);
			break;
		default:
			this_cpu_inc(other);
		}
		return 0;
	}
	record_admin(rq, nr);
	return 0;
}
NOKPROBE_SYMBOL(on_completion);

/* Direct references keep nvme-core loaded for the lifetime of the probes. */
static struct kprobe single = {
	.addr = (kprobe_opcode_t *)nvme_complete_rq, .pre_handler = on_completion,
};
static struct kprobe batch = {
	.addr = (kprobe_opcode_t *)nvme_complete_batch_req, .pre_handler = on_completion,
};
static struct kprobe setup = {
	.addr = (kprobe_opcode_t *)nvme_setup_cmd, .pre_handler = on_setup,
};
static struct kprobe cleanup = {
	.addr = (kprobe_opcode_t *)nvme_cleanup_cmd, .pre_handler = on_cleanup,
};
static struct kprobe *probes[] = { &single, &batch, &cleanup, &setup };
static int probe_count;

static void stop_capture(void)
{
	unsigned long flags;
	int cpu;
	unsigned int i;

	mutex_lock(&stop_lock);
	if (!stopped) {
		/* Close all admin paths together. Otherwise cleanup could erase
		 * an in-flight Send after its completion probe was removed.
		 */
		raw_spin_lock_irqsave(&admin_lock, flags);
		WRITE_ONCE(stopped, true);
		raw_spin_unlock_irqrestore(&admin_lock, flags);
		unregister_kprobes(probes, probe_count);
		if (replaced)
			capture->dropped++;
		for_each_possible_cpu(cpu) {
			capture->reads += per_cpu(reads, cpu);
			capture->writes += per_cpu(writes, cpu);
			capture->other += per_cpu(other, cpu);
		}
		for (i = 0; i < ARRAY_SIZE(sends); i++)
			expire_send(capture, &sends[i]);
		capture->missed = single.nmissed + batch.nmissed + setup.nmissed +
				  cleanup.nmissed;
		snapshot_size = index_snapshot(read_index, capture);
	}
	mutex_unlock(&stop_lock);
}

static ssize_t snapshot_read(struct file *file, char __user *dst, size_t size, loff_t *pos)
{
	const struct snapshot_span *span;
	loff_t at = *pos;
	ssize_t copied = 0;

	if (!capable(CAP_SYS_ADMIN))
		return -EPERM;
	if (at < 0)
		return -EINVAL;
	stop_capture();
	if (at >= snapshot_size)
		return 0;
	span = find_span(read_index, capture->count, at);
	while (size && at < snapshot_size) {
		loff_t offset = at - span->start;
		ssize_t n = simple_read_from_buffer(dst + copied, size, &offset,
						    span->data, span->length);

		if (n <= 0)
			return copied ? copied : n;
		size -= n;
		copied += n;
		at += n;
		*pos = at;
		if (offset < span->length)
			break;
		span++;
	}
	return copied;
}

static const struct file_operations snapshot_fops = {
	.owner = THIS_MODULE,
	.read = snapshot_read,
};

static void release_capture(void)
{
	if (bound_ctrl) {
		struct module *owner = bound_ctrl->ops->module;

		nvme_put_ctrl(bound_ctrl);
		module_put(owner);
	}
	vfree(read_index);
	if (send_data) {
		memzero_explicit(send_data, STAGING_SIZE);
		vfree(send_data);
	}
	if (capture) {
		memzero_explicit(capture, CAPACITY);
		vfree(capture);
	}
	put_device(target);
}

static int __init capture_init(void)
{
	int ret = -ENODEV;

	if (!bdf || !*bdf)
		return -EINVAL;
	target = bus_find_device_by_name(&pci_bus_type, NULL, bdf);
	if (!target)
		return -ENODEV;
	if (to_pci_dev(target)->class != PCI_CLASS_STORAGE_EXPRESS)
		goto out;
	capture = vzalloc(CAPACITY);
	read_index = vzalloc(sizeof(*read_index));
	if (vendor)
		send_data = vzalloc(STAGING_SIZE);
	if (!capture || !read_index || (vendor && !send_data)) {
		ret = -ENOMEM;
		goto out;
	}
	get_random_bytes(session, sizeof(session));
	memcpy(capture->session, session, sizeof(session));
	memcpy(capture->magic, "SSDTRC04", 8);
	probe_count = vendor ? ARRAY_SIZE(probes) : 2;
	ret = register_kprobes(probes, probe_count);
	if (ret)
		goto out;
	snapshot = debugfs_create_file("ssd_capture", 0400, NULL, NULL, &snapshot_fops);
	if (!IS_ERR(snapshot))
		return 0;
	ret = PTR_ERR(snapshot);
	stop_capture();
out:
	release_capture();
	return ret;
}

static void __exit capture_exit(void)
{
	debugfs_remove(snapshot);
	stop_capture();
	release_capture();
}

module_init(capture_init);
module_exit(capture_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("SSD Studio passive NVMe completion recorder");
