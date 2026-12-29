/* SPDX-License-Identifier: GPL-2.0-only */
/* Shared with the userspace stress test. The snapshot ABI is little endian x86-64. */
#include <linux/list.h>
#include <linux/rbtree.h>

#define MAX_RECORDS 16384
#define MAX_COMMAND_BYTES (1024U * 1024)
#define MAX_PAYLOAD (32U * MAX_COMMAND_BYTES)
#define OBSERVATION (1U << 31)

struct capture {
	char magic[8];
	u64 reads, writes, other, skipped, dropped, missed;
	u32 count;
	u8 session[16];
	u8 records[];
};

struct record {
	u8 opcode, flags;
	u16 cid;
	u32 nsid;
	u8 reserved[32];
	u32 cdw[6];
	u64 result;
	u32 sq;
	u16 completed, status;
	u32 length;
} __packed;

struct read_slot {
	struct rb_node node;
	struct list_head order;
	struct record *record;
	bool busy;
};

/* One active submission per admin tag on the pinned controller. Request
 * addresses are compared for identity only and are never exported.
 */
struct pending_send {
	const void *request;
	struct record record;
	bool ready;
};

struct snapshot_span {
	const u8 *data;
	u32 start, length;
};

struct read_index {
	struct rb_root root;
	struct list_head order;
	u32 total_data;
	struct read_slot slots[MAX_RECORDS];
	struct snapshot_span spans[MAX_RECORDS + 1];
};

static int compare_read(const struct record *a, const struct record *b)
{
	int cmp = a->opcode - b->opcode;

	if (cmp)
		return cmp;
	if (a->nsid != b->nsid)
		return a->nsid < b->nsid ? -1 : 1;
	if (a->length != b->length)
		return a->length < b->length ? -1 : 1;
	cmp = memcmp(a->cdw, b->cdw, sizeof(a->cdw));
	/* Preserve one successful full SMART baseline alongside the latest
	 * error for this exact key. Status already excludes the phase bit.
	 */
	if (!cmp && a->opcode == 2 && (a->cdw[0] & 0xff) == 2 &&
	    a->length == 512 && !a->cdw[2] && !a->cdw[3])
		return !!a->status - !!b->status;
	return cmp;
}

/* The caller validates every DMA segment before claiming the slot. A read
 * reserves its requested length even on failure, so any later completion
 * (including a retry) can replace it without moving bytes in IRQ context.
 */
static struct read_slot *reserve_record(struct read_index *index, struct capture *cap,
					const struct record *rec)
{
	bool read = rec->length != OBSERVATION && (rec->opcode & 3) == 2;
	u32 size = rec->length == OBSERVATION ? 0 : rec->length;
	struct rb_node **link = &index->root.rb_node, *parent = NULL;
	struct read_slot *slot;

	if (size > MAX_COMMAND_BYTES)
		return NULL;
	while (read && *link) {
		int cmp;

		slot = rb_entry(*link, struct read_slot, node);
		cmp = compare_read(rec, slot->record);
		if (!cmp) {
			/* Never wait in IRQ context for a concurrent payload copy. */
			if (slot->busy)
				return NULL;
			list_move_tail(&slot->order, &index->order);
			slot->busy = true;
			return slot;
		}
		parent = *link;
		link = cmp < 0 ? &parent->rb_left : &parent->rb_right;
	}
	if (cap->count >= MAX_RECORDS || size > MAX_PAYLOAD - index->total_data)
		return NULL;
	slot = &index->slots[cap->count];
	if (!cap->count)
		INIT_LIST_HEAD(&index->order);
	list_add_tail(&slot->order, &index->order);
	slot->record = (struct record *)(cap->records + cap->count * sizeof(*rec) +
					 index->total_data);
	slot->busy = true;
	if (read) {
		rb_link_node(&slot->node, parent, link);
		rb_insert_color(&slot->node, &index->root);
	}
	index->total_data += size;
	cap->count++;
	return slot;
}

static bool vendor_send(u8 opcode)
{
	return opcode >= 0xc0 && (opcode & 3) == 1;
}

/* A pending submission consumes only its tag's staging area. On a DMA
 * mapping failure nvme_prep_rq calls cleanup before requeueing the request.
 */
static void abandon_send(struct pending_send *pending, const void *request, u16 cid)
{
	if (pending->request == request && pending->record.cid == cid)
		*pending = (struct pending_send){};
}

/* Expire a tag on reuse or shutdown. An unmatched attempt is a real loss. */
static void expire_send(struct capture *cap, struct pending_send *pending)
{
	if (pending->request) {
		cap->dropped++;
		*pending = (struct pending_send){};
	}
}

static struct read_slot *complete_send(struct read_index *index, struct capture *cap,
				       struct pending_send *pending, const void *request,
				       const struct record *rec, bool valid)
{
	struct read_slot *slot = NULL;

	if (valid && pending->ready && pending->request == request &&
	    pending->record.cid == rec->cid && !compare_read(&pending->record, rec))
		slot = reserve_record(index, cap, rec);
	*pending = (struct pending_send){};
	if (!slot) {
		cap->dropped++;
		return NULL;
	}
	*slot->record = *rec;
	return slot;
}

/* After both probes retire, describe the snapshot in last-completion order.
 * Skip failed reads' stale payloads without allocating a second data arena.
 */
static size_t index_snapshot(struct read_index *index, struct capture *cap)
{
	struct snapshot_span *span = index->spans;
	struct read_slot *slot;
	u32 pos = offsetof(struct capture, records);

	span->data = (const u8 *)cap;
	span->start = 0;
	span->length = pos;
	if (!cap->count)
		return pos;
	cap->count = 0;
	list_for_each_entry(slot, &index->order, order) {
		const struct record *rec = slot->record;
		u32 size = rec->length == OBSERVATION ? 0 : rec->length;
		bool failed_read = rec->status && (rec->opcode & 3) == 2;

		/* A missed probe could conceal tag reuse. Fail closed even if a
		 * caller explicitly accepts a partial session.
		 */
		if (slot->busy || (cap->missed && vendor_send(rec->opcode))) {
			cap->dropped++;
			continue;
		}
		cap->count++;
		span++;
		span->data = (const u8 *)rec;
		span->start = pos;
		span->length = sizeof(*rec) + (failed_read ? 0 : size);
		pos += span->length;
	}
	return pos;
}

/* The caller checks the file offset against index_snapshot's total. */
static const struct snapshot_span *find_span(const struct read_index *index, u32 count, u32 pos)
{
	u32 first = 0, end = count + 1;

	while (first + 1 < end) {
		u32 mid = (first + end) / 2;

		if (index->spans[mid].start <= pos)
			first = mid;
		else
			end = mid;
	}
	return &index->spans[first];
}
