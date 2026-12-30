/* SPDX-License-Identifier: GPL-2.0-only
 * Fixed ring behind event_journal.h. All memory is reserved on opening.
 */
#include <errno.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include "event_journal.h"

struct ob_journal {
    uint64_t session, first, next, max_age_ns, expired, overflowed;
    uint32_t capacity;
    struct ob_event_v1 events[];
};

_Static_assert(sizeof(struct ob_event_v1) == 120, "The event layout is part of the ABI");

uint32_t ob_journal_abi_v1(void)
{
    return OB_JOURNAL_VERSION << 16 | sizeof(struct ob_event_v1);
}

int ob_journal_open_v1(const struct ob_journal_policy_v1 *policy, uint64_t session, struct ob_journal **out)
{
    if (!policy || !session || !out || *out)
        return -EINVAL;
    uint64_t capacity = policy->max_bytes / sizeof(struct ob_event_v1);
    if (capacity > policy->max_events)
        capacity = policy->max_events;
    if (!capacity || capacity > OB_JOURNAL_CAPACITY)
        return -EINVAL;
    struct ob_journal *j = calloc(1, sizeof(*j) + capacity * sizeof(j->events[0]));
    if (!j)
        return -ENOMEM;
    j->session = session;
    j->first = j->next = 1;
    j->max_age_ns = policy->max_age_ns;
    j->capacity = capacity;
    *out = j;
    return 0;
}

void ob_journal_close_v1(struct ob_journal **slot)
{
    if (slot) {
        free(*slot);
        *slot = NULL;
    }
}

uint64_t ob_journal_expire_v1(struct ob_journal *j, uint64_t now_ns)
{
    while (j->max_age_ns && j->first < j->next) {
        uint64_t time = j->events[j->first % j->capacity].time_ns;
        if (now_ns < time || now_ns - time < j->max_age_ns)
            return time + j->max_age_ns;
        j->first++;
        j->expired++;
    }
    return 0;
}

void ob_journal_append_v1(struct ob_journal *j, const struct ob_event_v1 *event, uint64_t now_ns)
{
    ob_journal_expire_v1(j, now_ns);
    if (j->next - j->first == j->capacity) {
        j->first++;
        j->overflowed++;
    }
    struct ob_event_v1 *slot = &j->events[j->next % j->capacity];
    *slot = *event;
    slot->time_ns = now_ns;
    slot->sequence = j->next++;
}

int ob_journal_read_v1(struct ob_journal *j, const struct ob_journal_cursor_v1 *cursor, uint64_t now_ns,
                       struct ob_event_v1 *out, uint32_t capacity, struct ob_journal_status_v1 *status)
{
    if (!j || !cursor || !status || (capacity && !out))
        return -EINVAL;
    bool known = cursor->session == j->session;
    uint64_t next = known && cursor->next ? cursor->next : 1;
    if (next > j->next)
        return -EINVAL;
    ob_journal_expire_v1(j, now_ns);
    memset(status, 0, sizeof(*status));
    if (next < j->first) {
        status->lost = j->first - next;
        next = j->first;
    }
    uint64_t available = j->next - next;
    uint32_t count = available < capacity ? available : capacity;
    for (uint32_t i = 0; i < count; i++)
        out[i] = j->events[(next + i) % j->capacity];
    status->session = j->session;
    status->first = j->first;
    status->next = j->next;
    status->expired = j->expired;
    status->overflowed = j->overflowed;
    status->now_ns = now_ns;
    status->cursor = (struct ob_journal_cursor_v1) { j->session, next + count };
    if (cursor->session && !known)
        status->flags |= OB_JOURNAL_SESSION_CHANGED;
    if (count < available)
        status->flags |= OB_JOURNAL_MORE;
    return count;
}
