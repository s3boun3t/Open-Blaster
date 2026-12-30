/* SPDX-License-Identifier: GPL-2.0-only
 * Read-only PipeWire graph collector. No GTK, card model, policy or command.
 *
 * One handle is one Core connection and one session. Its loop thread fills an
 * exact inventory, published after a complete barrier, and an optional journal
 * of the notifications received in between. A handle never recovers from an
 * error: close it and open another one. Closing discards the journal.
 *
 * Functions return a negative errno value on error. Every function may be
 * called from any thread, except that closing must be the last call.
 */
#ifndef OB_PIPEWIRE_GRAPH_H
#define OB_PIPEWIRE_GRAPH_H

#include "event_journal.h"

struct ob_graph;

/* Followed by size bytes of JSON: [[changed objects], [live ids]]. */
struct ob_graph_blob { uint64_t revision, size; };

uint32_t ob_graph_abi_v1(void);
/* Takes ownership of a connected socket, whatever the outcome. */
int ob_graph_open_v1(int fd, struct ob_graph **out);
/* Same, with a journal unless policy is NULL. */
int ob_graph_open_v2(int fd, const struct ob_journal_policy_v1 *policy, struct ob_graph **out);
void ob_graph_close_v1(struct ob_graph **slot);
/* Readable when a view, a pending barrier or an error is worth a read. */
int ob_graph_fd_v1(struct ob_graph *g);
int ob_graph_client_v1(struct ob_graph *g);
/* 0: blob holds the objects changed since last. 1: unchanged. 2: a barrier is
 * pending at the deadline, or immediately without deadline. */
int ob_graph_read_v1(struct ob_graph *g, uint64_t last, uint64_t deadline, struct ob_graph_blob **out);
void ob_graph_release_v1(struct ob_graph_blob *blob);
/* Enumerate every parameter again on the same Core. */
int ob_graph_reconcile_v1(struct ob_graph *g);
/* Never waits for the server and still answers after the connection is lost.
 * Events up to status->generation are confirmed. Recording starts with the
 * first complete view, since discovering an object is not a transition.
 * Returns the number of events, or -ENOTSUP without a journal. */
int ob_graph_journal_v1(struct ob_graph *g, const struct ob_journal_cursor_v1 *cursor,
                        struct ob_event_v1 *out, uint32_t capacity, struct ob_journal_status_v1 *status);

#endif
