/* SPDX-License-Identifier: GPL-2.0-only
 * Bounded in-memory journal of graph transitions.
 *
 * It depends neither on PipeWire nor on a user interface. The caller serializes
 * every call and supplies the clock, so a simulated clock can drive it.
 *
 * Reading never consumes. Each consumer keeps its own cursor, and learns what
 * it missed from the status. An event is a received notification: it becomes a
 * confirmed fact once a complete view of its generation has been published.
 * Losing a link or changing a format does not measure the sound.
 *
 * What an absent event means:
 * - A notification repeating the known value is not recorded.
 * - Port formats are not followed. They describe the DSP side, without a rate.
 * - The server merges its own changes before sending them. That is undetectable.
 * - A change without OB_EVENT_AFTER was received, but its value is unknown.
 *   The next value is then always recorded, without OB_EVENT_BEFORE.
 * - No format is a known value: OB_EVENT_AFTER with zeros.
 * - A destination without OB_EVENT_BEFORE had none, or the former value was
 *   unknown or belonged to another stream whose id was recycled.
 * - Events evicted before being read are counted in ob_journal_status_v1.lost.
 */
#ifndef OB_EVENT_JOURNAL_H
#define OB_EVENT_JOURNAL_H

#include <stdint.h>

#define OB_JOURNAL_VERSION 1u
#define OB_JOURNAL_CAPACITY 65536u /* Upper bound for any policy. */

enum ob_event_kind { OB_EVENT_NODE = 1, OB_EVENT_DEVICE, OB_EVENT_PORT, OB_EVENT_LINK, OB_EVENT_METADATA };

enum ob_event_change {
    OB_EVENT_ADDED = 1,
    OB_EVENT_REMOVED,   /* before[0] is the last state, when known */
    OB_EVENT_STATE,     /* [0] is the pw_node_state or pw_link_state value */
    OB_EVENT_FORMAT,    /* rate, channels, spa_audio_format. Zeros for no format */
    OB_EVENT_VALUE,     /* metadata, see ob_event_key */
};

enum ob_event_key {
    OB_KEY_NONE,
    /* Clock settings of the server. A setting never measures a cycle. */
    OB_KEY_RATE, OB_KEY_FORCE_RATE, OB_KEY_QUANTUM, OB_KEY_FORCE_QUANTUM,
    OB_KEY_MIN_QUANTUM, OB_KEY_MAX_QUANTUM, OB_KEY_ALLOWED_RATES,
    /* Destinations. The value is an object serial, never a name. */
    OB_KEY_DEFAULT_SINK, OB_KEY_DEFAULT_SOURCE,
    OB_KEY_CONFIGURED_SINK, OB_KEY_CONFIGURED_SOURCE, OB_KEY_TARGET,
};

enum ob_event_flag { OB_EVENT_BEFORE = 1, OB_EVENT_AFTER = 2 }; /* The values are known. */

struct ob_event_v1 {
    uint64_t sequence;       /* From 1, local to the session, never reused */
    uint64_t time_ns;        /* CLOCK_MONOTONIC at reception */
    uint64_t generation;     /* View that confirms this event */
    uint64_t serial;         /* object.serial, 0 if unknown */
    uint64_t peer_serial[2]; /* Link: output and input node. Port: owner. */
    int64_t before[3], after[3];
    uint32_t id;             /* Recyclable. For OB_KEY_TARGET, the stream. */
    uint32_t peer[2];        /* Same objects as peer_serial, UINT32_MAX if unknown */
    uint16_t kind, change, key, flags;
    uint32_t reserved;
};

/* The first limit reached evicts the oldest events. Zero selects no age limit. */
struct ob_journal_policy_v1 { uint64_t max_age_ns, max_bytes; uint32_t max_events, reserved; };

/* {0, 0} is the beginning of the session, not the oldest available event:
 * whatever was evicted before this first read is counted as lost. To start
 * from now on, read with no capacity and set next to status.next. */
struct ob_journal_cursor_v1 { uint64_t session, next; };

enum ob_journal_flag {
    OB_JOURNAL_SESSION_CHANGED = 1, /* The cursor belonged to another session. */
    OB_JOURNAL_MORE = 2,            /* The output was too small. */
    OB_JOURNAL_INCOMPLETE = 4,      /* A barrier is pending: no event is not silence. */
    OB_JOURNAL_FAILED = 8,          /* The connection is lost, see error. */
};

struct ob_journal_status_v1 {
    uint64_t session, first, next;  /* first == next when the journal is empty */
    uint64_t lost;                  /* Between the cursor and first, evicted unread */
    uint64_t expired, overflowed;   /* Session totals, by age and by size */
    uint64_t generation;            /* Last published view */
    uint64_t now_ns;
    struct ob_journal_cursor_v1 cursor; /* For the next call */
    uint32_t flags;
    int32_t error;
};

struct ob_journal;

uint32_t ob_journal_abi_v1(void);
int ob_journal_open_v1(const struct ob_journal_policy_v1 *policy, uint64_t session, struct ob_journal **out);
void ob_journal_close_v1(struct ob_journal **slot);
/* No allocation. Assigns the sequence. Amortized constant time: every event is
 * evicted once, so one call may drop up to a full journal of expired events. */
void ob_journal_append_v1(struct ob_journal *j, const struct ob_event_v1 *event, uint64_t now_ns);
/* Evicts by age. Returns when the next event expires, 0 if none will. */
uint64_t ob_journal_expire_v1(struct ob_journal *j, uint64_t now_ns);
/* Copies at most capacity events. Returns their number or -EINVAL. */
int ob_journal_read_v1(struct ob_journal *j, const struct ob_journal_cursor_v1 *cursor, uint64_t now_ns,
                       struct ob_event_v1 *out, uint32_t capacity, struct ob_journal_status_v1 *status);

#endif
