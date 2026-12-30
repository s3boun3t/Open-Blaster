/* SPDX-License-Identifier: GPL-2.0-only
 * Collector callbacks driven directly, without any server or connection. */
#undef NDEBUG
#include <assert.h>
#include "../../../event_journal.c"
#include "../../../pipewire_graph.c"
#include <spa/pod/builder.h>

static struct ob_graph g;
static struct ob_journal_cursor_v1 cursor;
static struct ob_event_v1 rows[16];
static int asked;

static int enumerate(void *data, int seq, uint32_t id, uint32_t start, uint32_t num, const struct spa_pod *filter)
{
    (void)data, (void)seq, (void)id, (void)start, (void)num, (void)filter;
    return SPA_RESULT_RETURN_ASYNC(++asked);
}

static int events(void)
{
    struct ob_journal_status_v1 status;
    int count = ob_journal_read_v1(g.journal, &cursor, now_ns(), rows, SPA_N_ELEMENTS(rows), &status);
    assert(count >= 0 && !status.lost && !(status.flags & OB_JOURNAL_MORE));
    cursor = status.cursor;
    return count;
}

/* The barrier that follows every callback, answered by the server. */
static void barrier(void)
{
    g.syncing = g.resync = false;
    g.permissions_seen = true;
    g.waiting_since = 0;
    core_done(&g, PW_ID_CORE, g.seq);
    assert(g.state == READY);
    g.syncing = true; /* changed() then only takes note. */
}

static void add(struct object *o, enum kind kind, uint32_t id, uint64_t serial, const char *key, const char *value)
{
    static int info;
    *o = (struct object) { .graph = &g, .kind = kind, .id = id, .serial = serial, .info = &info,
                           .peer = { SPA_ID_INVALID, SPA_ID_INVALID } };
    spa_list_init(&o->params);
    spa_list_init(&o->entries);
    spa_list_append(&g.objects, &o->link);
    o->global = pw_properties_new(key, value, NULL);
}

static void answer(struct object *o, int rate)
{
    uint8_t buffer[256];
    struct spa_pod_builder b = SPA_POD_BUILDER_INIT(buffer, sizeof(buffer));
    const struct spa_pod *pod = spa_pod_builder_add_object(&b,
        SPA_TYPE_OBJECT_Format, SPA_PARAM_Format, SPA_FORMAT_AUDIO_format, SPA_POD_Id(SPA_AUDIO_FORMAT_S32),
        SPA_FORMAT_AUDIO_rate, SPA_POD_Int(rate), SPA_FORMAT_AUDIO_channels, SPA_POD_Int(2));
    param_event(o, SPA_RESULT_RETURN_ASYNC(asked), SPA_PARAM_Format, 0, 0, pod);
}

static void check(int row, unsigned flags, int64_t before, int64_t after)
{
    assert(rows[row].change == OB_EVENT_FORMAT && rows[row].flags == flags);
    assert(rows[row].before[0] == before && rows[row].after[0] == after);
}

static void formats(void)
{
    enum { BEFORE = OB_EVENT_BEFORE, AFTER = OB_EVENT_AFTER };
    struct pw_node_methods methods = { PW_VERSION_NODE_METHODS, .enum_params = enumerate };
    struct spa_interface proxy = SPA_INTERFACE_INIT(PW_TYPE_INTERFACE_Node, PW_VERSION_NODE, &methods, NULL);
    struct spa_param_info format = SPA_PARAM_INFO(SPA_PARAM_Format, SPA_PARAM_INFO_READ);
    struct object o;
    add(&o, NODE, 40, 400, PW_KEY_NODE_NAME, "stream");
    o.proxy = (struct pw_proxy *)&proxy;
    o.param_info = &format;
    o.n_params = 1;
#define NOTIFY() (format.user = 1, request_params(&o, false))
    NOTIFY();
    barrier();
    assert(events() == 0); /* No format yet is not a transition. */
    NOTIFY(), answer(&o, 44100), barrier();
    assert(events() == 1);
    check(0, BEFORE | AFTER, 0, 44100);

    /* A, superseded, then A again: the last value is confirmed. */
    NOTIFY(), NOTIFY(), answer(&o, 44100), barrier();
    assert(events() == 2);
    check(0, BEFORE, 44100, 0);
    check(1, AFTER, 0, 44100);

    /* A late answer to a superseded request is ignored. */
    NOTIFY();
    int late = asked;
    NOTIFY();
    int current = asked;
    asked = late, answer(&o, 96000), asked = current, answer(&o, 48000), barrier();
    assert(events() == 2);
    check(0, BEFORE, 44100, 0);
    check(1, AFTER, 0, 48000);

    /* Unknown, then no format at all: empty is a known value. */
    NOTIFY(), NOTIFY(), barrier();
    assert(events() == 2);
    check(0, BEFORE, 48000, 0);
    check(1, AFTER, 0, 0);
    NOTIFY(), answer(&o, 48000), barrier();
    assert(events() == 1);

    /* Reconciliation: the same value is silent, an empty answer is not. */
    request_params(&o, true), answer(&o, 48000), barrier();
    assert(events() == 0);
    request_params(&o, true), NOTIFY(), answer(&o, 48000), barrier();
    assert(events() == 0); /* No change was missed in between. */
    request_params(&o, true), barrier();
    assert(events() == 1);
    check(0, BEFORE | AFTER, 48000, 0);
    clear_params(&o, SPA_ID_INVALID);
    pw_properties_free(o.global);
    spa_list_remove(&o.link);
    puts("Formats : inconnu, vide, identique, supplanté et réconcilié sont distincts.");
}

static void targets(void)
{
    struct object metadata, first, second;
    add(&metadata, METADATA, 30, 300, PW_KEY_METADATA_NAME, "default");
    add(&first, NODE, 60, 600, PW_KEY_NODE_NAME, "first");
#define TARGET(value) metadata_property(&metadata, 60, "target.object", "Spa:Id", value)
    TARGET("44"), TARGET("44"), TARGET("51");
    assert(events() == 2);
    assert(rows[0].serial == 600 && rows[0].flags == OB_EVENT_AFTER && rows[0].after[0] == 44);
    assert(rows[1].serial == 600 && rows[1].flags == (OB_EVENT_BEFORE | OB_EVENT_AFTER) && rows[1].before[0] == 44);

    /* The id returns with another stream, and the same value is set again. */
    spa_list_remove(&first.link);
    add(&second, NODE, 60, 700, PW_KEY_NODE_NAME, "second");
    TARGET("51"), TARGET("44"), TARGET(NULL);
    assert(events() == 3);
    assert(rows[0].serial == 700 && rows[0].flags == OB_EVENT_AFTER && rows[0].after[0] == 51);
    assert(rows[1].serial == 700 && rows[1].before[0] == 51 && rows[1].after[0] == 44);
    assert(rows[2].serial == 700 && rows[2].flags == OB_EVENT_BEFORE && rows[2].before[0] == 44);

    /* Erasing a value left by a former stream does not concern the new one. */
    TARGET("51");
    second.serial = 800;
    TARGET(NULL);
    assert(events() == 2 && rows[1].serial == 700 && rows[1].before[0] == 51);

    /* Without its node, a subject cannot be identified. */
    spa_list_remove(&second.link);
    TARGET("44"), TARGET("51");
    assert(events() == 2 && !rows[1].serial && rows[1].flags == OB_EVENT_AFTER);
    TARGET(NULL);
    assert(events() == 1);
    spa_list_remove(&metadata.link);
    pw_properties_free(first.global), pw_properties_free(second.global), pw_properties_free(metadata.global);
    puts("Destinations : un ID recyclé ne reprend pas l’ancienne valeur.");
}

/* Nothing reads the journal here: only the timer can evict. */
static void timer(void)
{
    const struct timespec wait = { .tv_nsec = 700 * SPA_NSEC_PER_MSEC };
    struct object o;
    add(&o, NODE, 70, 710, PW_KEY_NODE_NAME, "timer");
    pw_thread_loop_lock(g.loop);
    g.journal->max_age_ns = 400 * SPA_NSEC_PER_MSEC;
    g.expiry_armed = false;
    uint64_t next = g.journal->next, expired_before = g.journal->expired;
    set_state(&o, PW_NODE_STATE_RUNNING);
    set_state(&o, PW_NODE_STATE_IDLE);
    assert(g.journal->next == next + 2 && g.journal->first < g.journal->next && g.expiry_armed);
    pw_thread_loop_unlock(g.loop);
    nanosleep(&wait, NULL);
    pw_thread_loop_lock(g.loop);
    assert(g.journal->first == g.journal->next && g.journal->expired >= expired_before + 2 && !g.expiry_armed);
    pw_thread_loop_unlock(g.loop);
    spa_list_remove(&o.link);
    pw_properties_free(o.global);
    puts("Minuterie : expiration sans lecture ni nouvel événement, puis repos.");
}

int main(void)
{
    const struct ob_journal_policy_v1 policy = { 3600 * SPA_NSEC_PER_SEC, 1 << 20, 64, 0 };
    pw_init(NULL, NULL);
    spa_list_init(&g.objects);
    g.revision = 1;
    g.syncing = true;
    assert((g.notify = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC)) >= 0);
    assert(!ob_journal_open_v1(&policy, new_session(), &g.journal));
    assert((g.loop = pw_thread_loop_new("probe", NULL)));
    g.expiry_step = 10 * SPA_NSEC_PER_MSEC;
    assert((g.expiry = pw_loop_add_timer(pw_thread_loop_get_loop(g.loop), journal_expired, &g)));
    formats();
    targets();
    assert(!g.bytes && g.state != FAILED);
    assert(!pw_thread_loop_start(g.loop));
    timer();
    pw_thread_loop_stop(g.loop);
    pw_loop_destroy_source(pw_thread_loop_get_loop(g.loop), g.expiry);
    ob_journal_close_v1(&g.journal);
    pw_thread_loop_destroy(g.loop);
    close(g.notify);
    return 0;
}
