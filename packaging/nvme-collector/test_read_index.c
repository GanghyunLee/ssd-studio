// SPDX-License-Identifier: GPL-2.0-only
/* Userspace test against Linux tools/lib/rbtree.c. Does not load the module. */
#include <assert.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <linux/types.h>
#include "read_index.h"

static struct read_index index_data;
static struct capture *cap;

static struct record *write_record(struct record rec, u8 fill)
{
	struct read_slot *slot = reserve_record(&index_data, cap, &rec);

	if (!slot)
		return NULL;
	*slot->record = rec;
	if (rec.length != OBSERVATION && !rec.status)
		memset(slot->record + 1, fill, rec.length);
	slot->busy = false;
	return slot->record;
}

static void reset_capture(void)
{
	memset(&index_data, 0, sizeof(index_data));
	memset(cap, 0, sizeof(*cap));
}

static struct record *finish_send(struct pending_send *pending, const void *rq,
				  const struct record *reply, const u8 *input)
{
	struct read_slot *slot = complete_send(&index_data, cap, pending, rq, reply,
					       reply->length <= MAX_COMMAND_BYTES);

	if (!slot)
		return NULL;
	memcpy(slot->record + 1, input, reply->length);
	slot->busy = false;
	return slot->record;
}

static void test_send_completion_order(void)
{
	struct record send = { .opcode = 0xc1, .cid = 3, .nsid = 7, .length = 5 };
	struct record retry = send;
	unsigned int rq[2] = {};
	struct pending_send a = { &rq[0], send, true };
	struct pending_send b = { &rq[1], send, true };
	struct record *one, *two;
	u8 input[] = { 1, 2, 3, 4, 5 }, staged[5];

	reset_capture();
	memcpy(staged, input, sizeof(input));
	input[0] = 9;
	b.record.cid = retry.cid = 4;
	retry.status = 14;
	retry.result = 9;
	two = finish_send(&b, &rq[1], &retry, input);
	one = finish_send(&a, &rq[0], &send, staged);
	assert(one && two);
	assert(index_snapshot(&index_data, cap) == 76 + 2 * (sizeof(send) + 5));
	assert(!cap->dropped && cap->count == 2);
	assert(index_data.spans[1].data == (u8 *)two);
	assert(index_data.spans[1].data[sizeof(send)] == 9);
	assert(index_data.spans[2].data[sizeof(send)] == 1);
	assert(two->status == 14 && two->result == 9);
}

static void test_send_loss(void)
{
	struct record send = { .opcode = 0xc1, .cid = 1, .length = 4 };
	struct pending_send pending = {};
	unsigned int rq[2] = {}, i;
	u8 input[] = { 1, 2, 3, 4 };

	for (i = 0; i < 9; i++) {
		struct record reply = send;

		reset_capture();
		pending = (struct pending_send){ &rq[0], send, i != 0 };
		if (i == 1)
			reply.cid++;
		if (i == 2)
			reply.length++;
		if (i == 3)
			reply.cdw[5]++;
		if (i == 4)
			reply.nsid++;
		if (i == 5)
			reply.opcode = 0xc5;
		if (i == 6)
			cap->missed = 1;
		if (i != 7)
			finish_send(&pending, &rq[i == 8], &reply, input);
		expire_send(cap, &pending);
		assert(index_snapshot(&index_data, cap) == 76);
		assert(!cap->count && cap->dropped == 1);
	}
	reset_capture();
	assert(!finish_send(&pending, &rq[0], &send, input));
	assert(cap->dropped == 1 && !cap->count);
}

static void test_send_requeue(void)
{
	struct record send = { .opcode = 0xc1, .cid = 5, .length = 4 };
	struct pending_send pending = {};
	unsigned int rq[2] = {}, i;
	u8 input[] = { 9, 8, 7, 6 };

	reset_capture();
	for (i = 0; i < MAX_RECORDS + 1; i++) {
		expire_send(cap, &pending);
		pending = (struct pending_send){ &rq[0], send, true };
		abandon_send(&pending, &rq[1], send.cid);
		abandon_send(&pending, &rq[0], send.cid + 1);
		assert(pending.ready);
		abandon_send(&pending, &rq[0], send.cid);
	}
	assert(!cap->count && !cap->dropped && !index_data.total_data);
	pending = (struct pending_send){ &rq[0], send, true };
	assert(finish_send(&pending, &rq[0], &send, input));
	abandon_send(&pending, &rq[0], send.cid);
	expire_send(cap, &pending);
	assert(index_snapshot(&index_data, cap) == 76 + sizeof(send) + 4);
	assert(!cap->dropped && cap->count == 1);
	assert(index_data.spans[1].data[sizeof(send)] == 9);

	reset_capture();
	send.length = MAX_COMMAND_BYTES + 1;
	pending = (struct pending_send){ &rq[0], send, false };
	assert(!finish_send(&pending, &rq[0], &send, input));
	abandon_send(&pending, &rq[0], send.cid);
	expire_send(cap, &pending);
	assert(cap->dropped == 1 && !cap->count);
}

int main(void)
{
	struct record read = { .opcode = 0xc2, .length = 65536 };
	struct record format = { .opcode = 0x80, .length = OBSERVATION };
	struct record *first, *next;
	struct read_slot *active;
	size_t size;
	unsigned int i;

	assert(sizeof(struct record) == 84 && offsetof(struct capture, records) == 76);
	cap = calloc(1, sizeof(*cap) + MAX_RECORDS * sizeof(read) + MAX_PAYLOAD);
	assert(cap);
	first = write_record(read, 0xf0);
	assert(first);
	assert(write_record(format, 0) && write_record(format, 0));
	for (i = 0; i < 8192; i++) {
		read.cid = i;
		read.status = i % 2 ? 0 : 4;
		assert(write_record(read, i) == first);
	}
	assert(cap->count == 3 && !first->status && *((u8 *)(first + 1)) == 255);
	for (i = 1; i < MAX_PAYLOAD / 65536; i++) {
		read.cdw[2] = i;
		assert(write_record(read, i));
	}
	read.cdw[2]++;
	assert(!write_record(read, 0));
	read.cdw[2] = 0;
	assert(write_record(read, 3) == first);
	while (cap->count < MAX_RECORDS)
		assert(write_record(format, 0));
	assert(!write_record(format, 0));
	read.status = 6;
	assert(write_record(read, 0) == first);
	size = index_snapshot(&index_data, cap);
	assert(size == 76 + MAX_RECORDS * sizeof(read) + MAX_PAYLOAD - 65536);
	assert(first->status == 6);
	assert(index_data.spans[MAX_RECORDS].data == (u8 *)first);
	assert(index_data.spans[MAX_RECORDS].length == sizeof(read));
	for (i = 0; i <= cap->count; i++) {
		const struct snapshot_span *s = &index_data.spans[i];

		assert(find_span(&index_data, cap->count, s->start) == s);
		assert(find_span(&index_data, cap->count, s->start + s->length - 1) == s);
	}
	next = (struct record *)index_data.spans[3].data;
	assert(next->cdw[2] == 1 && *((u8 *)(next + 1)) == 1);

	memset(&index_data, 0, sizeof(index_data));
	cap->count = 0;
	read.opcode = 2;
	read.length = 512;
	read.cdw[0] = (127 << 16) | 7;
	first = write_record(read, 0); /* First completion failed. */
	assert(first && first->status == 6);
	read.status = 0;
	assert(write_record(read, 4) == first);
	read.nsid = 1;
	assert(write_record(read, 5) != first);
	read.opcode = 0xc2;
	assert(write_record(read, 6) != first);
	read.length = 1024;
	assert(write_record(read, 7) != first);
	read.opcode = 6;
	read.length = 4096;
	read.cdw[0] = 1;
	next = write_record(read, 8);
	assert(next && write_record(read, 9) == next && *((u8 *)(next + 1)) == 9);
	assert(cap->count == 5 && *((u8 *)(first + 1)) == 4);

	memset(&index_data, 0, sizeof(index_data));
	cap->count = 0;
	read.opcode = 2;
	read.cdw[0] = 0xffff0007;
	read.cdw[1] = 3;
	read.length = MAX_COMMAND_BYTES + 1;
	assert(!write_record(read, 1));
	read.length = MAX_COMMAND_BYTES;
	active = reserve_record(&index_data, cap, &read);
	assert(active && active->busy);
	*active->record = read;
	assert(!write_record(read, 1));
	read.cdw[2] = MAX_COMMAND_BYTES;
	assert(write_record(read, 2));
	active->busy = false;
	read.cdw[2] = 0;
	assert(write_record(read, 3) == active->record);
	assert(*((u8 *)(active->record + 1) + MAX_COMMAND_BYTES - 1) == 3);
	assert(cap->count == 2 && index_data.total_data == 2 * MAX_COMMAND_BYTES);

	/* RAE=0, RAE=1, RAE=0. The final SMART baseline must be emitted last. */
	memset(&index_data, 0, sizeof(index_data));
	cap->count = 0;
	assert(index_snapshot(&index_data, cap) == 76);
	read.length = 512;
	read.cdw[0] = (127 << 16) | 2;
	read.cdw[1] = 0;
	first = write_record(read, 1);
	read.cdw[0] |= 0x8000;
	next = write_record(read, 2);
	read.cdw[0] &= ~0x8000;
	assert(write_record(read, 3) == first);
	assert(index_snapshot(&index_data, cap) == 76 + 2 * (sizeof(read) + 512));
	assert(index_data.spans[1].data == (u8 *)next);
	assert(index_data.spans[2].data == (u8 *)first);
	assert(index_data.spans[2].data[sizeof(read)] == 3);

	/* A failed full SMART repeat must not destroy the last healthy sample. */
	read.status = 6;
	next = write_record(read, 0);
	assert(next && next != first && cap->count == 3);
	read.status = 14;
	assert(write_record(read, 0) == next);
	assert(index_snapshot(&index_data, cap) == 76 + 3 * sizeof(read) + 1024);
	assert(index_data.spans[2].data[sizeof(read)] == 3);
	assert(index_data.spans[3].data == (u8 *)next && next->status == 14);
	assert(index_data.spans[3].length == sizeof(read));
	read.status = 0;
	assert(write_record(read, 4) == first && cap->count == 3);
	index_snapshot(&index_data, cap);
	assert(index_data.spans[2].data == (u8 *)next);
	assert(index_data.spans[3].data[sizeof(read)] == 4);

	/* Nonzero offsets and short reads still use one slot for all statuses. */
	read.cdw[3] = 1;
	first = write_record(read, 5);
	read.status = 2;
	assert(first && write_record(read, 0) == first);
	read.cdw[3] = 0;
	read.cdw[0] = (63 << 16) | 2;
	read.length = 256;
	first = write_record(read, 0);
	read.status = 0;
	assert(first && write_record(read, 6) == first);
	test_send_completion_order();
	test_send_loss();
	test_send_requeue();
	free(cap);
	return 0;
}
