/* SPDX-License-Identifier: GPL-2.0-only
 * Read-only PipeWire inventory for the Python observer.
 *
 * Request sequencing and value conversion follow pw-dump 1.6.2 (MIT, Wim
 * Taymans), whose JSON the Python decoder already consumes. No card model,
 * policy, remote creation or parameter write belongs here.
 */
#include <errno.h>
#include <math.h>
#include <poll.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/eventfd.h>
#include <time.h>
#include <unistd.h>
#include <pipewire/pipewire.h>
#include <pipewire/extensions/metadata.h>
#include <spa/debug/types.h>
#include <spa/param/format.h>
#include <spa/pod/iter.h>
#include <spa/pod/parser.h>
#include <spa/utils/json.h>
#include <spa/utils/result.h>
#include <spa/utils/string.h>
#include "pipewire_graph.h"

#define BYTES_LIMIT (16u * 1024u * 1024u)
#define OBJECT_LIMIT 10000u
#define DEPTH_LIMIT 64u

/* ---- Bounded JSON text ---- */

struct text {
    char *data;
    size_t size, capacity;
    int error;
    unsigned depth;
    struct { bool map; uint32_t count; } stack[DEPTH_LIMIT + 8];
};

static void append(struct text *t, const void *data, size_t size)
{
    if (t->error)
        return;
    if (size > BYTES_LIMIT - t->size) {
        t->error = -EOVERFLOW;
        return;
    }
    if (t->size + size > t->capacity) {
        size_t capacity = t->capacity ? t->capacity : 65536;
        while (capacity < t->size + size)
            capacity *= 2;
        char *next = realloc(t->data, capacity);
        if (!next) {
            t->error = -ENOMEM;
            return;
        }
        t->data = next;
        t->capacity = capacity;
    }
    if (size)
        memcpy(t->data + t->size, data, size);
    t->size += size;
}

/* Maps alternate keys and values, so the separator follows from the count. */
static void separate(struct text *t)
{
    if (!t->depth)
        return;
    uint32_t count = t->stack[t->depth - 1].count++;
    if (count)
        append(t, t->stack[t->depth - 1].map && (count & 1) ? ":" : ",", 1);
}

static void begin(struct text *t, bool map)
{
    separate(t);
    if (t->error)
        return;
    if (t->depth == SPA_N_ELEMENTS(t->stack)) {
        t->error = -EOVERFLOW;
        return;
    }
    t->stack[t->depth].map = map;
    t->stack[t->depth++].count = 0;
    append(t, map ? "{" : "[", 1);
}

static void end(struct text *t)
{
    if (!t->error)
        append(t, t->stack[--t->depth].map ? "}" : "]", 1);
}

static void literal(struct text *t, const char *value)
{
    separate(t);
    append(t, value, strlen(value));
}

static void string(struct text *t, const char *s)
{
    if (!s) {
        literal(t, "null");
        return;
    }
    separate(t);
    append(t, "\"", 1);
    while (*s) {
        size_t n = 0;
        while ((unsigned char)s[n] >= 0x20 && s[n] != '"' && s[n] != '\\')
            n++;
        append(t, s, n);
        s += n;
        if (*s) {
            char escaped[8];
            snprintf(escaped, sizeof(escaped), "\\u%04x", (unsigned char)*s++);
            append(t, escaped, 6);
        }
    }
    append(t, "\"", 1);
}

static void integer(struct text *t, int64_t value)
{
    char number[24];
    snprintf(number, sizeof(number), "%lld", (long long)value);
    literal(t, number);
}

/* The decoder must not mistake an unreadable value for an absent one. */
static void unknown(struct text *t)
{
    begin(t, true);
    string(t, "$unknown");
    literal(t, "true");
    end(t);
}

static void real(struct text *t, float value)
{
    char number[128];
    if (!isfinite(value)) {
        unknown(t);
        return;
    }
    literal(t, spa_json_format_float(number, sizeof(number), value));
}

/* pw-dump infers scalar types from dictionary text. */
static void typed(struct text *t, const char *s)
{
    int64_t number;
    float decimal;
    if (s && (spa_streq(s, "true") || spa_streq(s, "false")))
        literal(t, s);
    else if (s && spa_atoi64(s, &number, 10))
        integer(t, number);
    else if (s && spa_json_parse_float(s, strlen(s), &decimal))
        real(t, decimal);
    else
        string(t, s);
}

static void key_integer(struct text *t, const char *key, int64_t value)
{
    string(t, key);
    integer(t, value);
}

static void key_typed(struct text *t, const char *key, const char *value)
{
    string(t, key);
    typed(t, value);
}

static void dictionary(struct text *t, const struct spa_dict *dict)
{
    begin(t, true);
    for (uint32_t i = 0; dict && i < dict->n_items; i++)
        key_typed(t, dict->items[i].key, dict->items[i].value);
    end(t);
}

static void pod_value(struct text *t, const struct spa_type_info *info, uint32_t type,
                      const char *body, uint32_t size, unsigned depth);

static bool pod_array(struct text *t, const struct spa_type_info *info, uint32_t type,
                      const char *body, uint32_t size, unsigned depth)
{
    bool array = type == SPA_TYPE_Array;
    uint32_t head = array ? sizeof(struct spa_pod_array_body) : sizeof(struct spa_pod_choice_body);
    struct spa_pod child;
    uint32_t choice = SPA_CHOICE_None;
    if (size < head)
        return false;
    memcpy(&child, body + head - sizeof(child), sizeof(child));
    if (!child.size || (size - head) % child.size)
        return false;
    uint32_t count = (size - head) / child.size;
    const char *item = body + head;
    if (!array) {
        memcpy(&choice, body, sizeof(choice));
        if (choice == SPA_CHOICE_None) {
            if (!count)
                return false;
            pod_value(t, info, child.type, item, child.size, depth + 1);
            return true;
        }
    } else if (info && info->values) {
        info = info->values;
    }
    static const char *const bounds[] = { "default", "min", "max", "step" };
    begin(t, !array);
    for (uint32_t i = 0; i < count && !t->error; i++, item += child.size) {
        if (!array) {
            char label[32] = "default";
            if (i && (choice == SPA_CHOICE_Range || choice == SPA_CHOICE_Step)) {
                if (i >= (choice == SPA_CHOICE_Range ? 3u : 4u))
                    return false;
                snprintf(label, sizeof(label), "%s", bounds[i]);
            } else if (i && (choice == SPA_CHOICE_Enum || choice == SPA_CHOICE_Flags)) {
                snprintf(label, sizeof(label), choice == SPA_CHOICE_Enum ? "alt%u" : "flag%u", i);
            } else if (i) {
                return false;
            }
            string(t, label);
        }
        pod_value(t, info, child.type, item, child.size, depth + 1);
    }
    end(t);
    return true;
}

static bool pod_object(struct text *t, const struct spa_type_info *info, uint32_t type,
                       const char *body, uint32_t size, unsigned depth)
{
    bool object = type == SPA_TYPE_Object;
    uint32_t offset = 0;
    if (object) {
        struct spa_pod_object_body head;
        if (size < sizeof(head))
            return false;
        memcpy(&head, body, sizeof(head));
        const struct spa_type_info *found = spa_debug_type_find(info, head.type);
        if (found)
            info = found->values;
        offset = sizeof(head);
    }
    begin(t, object);
    while (offset < size && !t->error) {
        const struct spa_type_info *child_info = info;
        struct spa_pod child;
        if (object) {
            uint32_t key;
            char fallback[32];
            if (size - offset < 8)
                return false;
            memcpy(&key, body + offset, sizeof(key));
            offset += 8; /* key and flags */
            const struct spa_type_info *found = spa_debug_type_find(info, key);
            snprintf(fallback, sizeof(fallback), "id-%08x", key);
            string(t, found ? spa_debug_type_short_name(found->name) : fallback);
            child_info = found ? found->values : NULL;
        }
        if (size - offset < sizeof(child))
            return false;
        memcpy(&child, body + offset, sizeof(child));
        offset += sizeof(child);
        if (child.size > size - offset)
            return false;
        pod_value(t, child_info, child.type, body + offset, child.size, depth + 1);
        uint64_t padded = ((uint64_t)child.size + 7) & ~7ull;
        if (padded > size - offset)
            return false;
        offset += padded;
    }
    end(t);
    return true;
}

/* Every traversal is bounded by its enclosing payload and by depth. */
static void pod_value(struct text *t, const struct spa_type_info *info, uint32_t type,
                      const char *body, uint32_t size, unsigned depth)
{
    union { uint32_t u; int32_t i; int64_t l; float f; double d; struct spa_fraction pair; } v;
    size_t need = type == SPA_TYPE_Long || type == SPA_TYPE_Fd || type == SPA_TYPE_Double
                      || type == SPA_TYPE_Rectangle || type == SPA_TYPE_Fraction ? 8
                  : type == SPA_TYPE_Bool || type == SPA_TYPE_Id || type == SPA_TYPE_Int
                      || type == SPA_TYPE_Float ? 4 : 0;
    if (t->error)
        return;
    if (depth >= DEPTH_LIMIT) {
        t->error = -EOVERFLOW;
        return;
    }
    if (size < need)
        goto malformed;
    memcpy(&v, body, need);
    switch (type) {
    case SPA_TYPE_None: literal(t, "null"); return;
    case SPA_TYPE_Bool: literal(t, v.i ? "true" : "false"); return;
    case SPA_TYPE_Int: integer(t, v.i); return;
    case SPA_TYPE_Long: case SPA_TYPE_Fd: integer(t, v.l); return;
    case SPA_TYPE_Float: real(t, v.f); return;
    case SPA_TYPE_Double: real(t, (float)v.d); return;
    case SPA_TYPE_Id: {
        char fallback[32];
        const char *name = spa_debug_type_find_short_name(info, v.u);
        snprintf(fallback, sizeof(fallback), "id-%08x", v.u);
        typed(t, name ? name : fallback);
        return;
    }
    case SPA_TYPE_String:
        if (!size || !memchr(body, 0, size))
            goto malformed;
        string(t, body);
        return;
    case SPA_TYPE_Rectangle: case SPA_TYPE_Fraction:
        begin(t, true);
        key_integer(t, type == SPA_TYPE_Rectangle ? "width" : "num", v.pair.num);
        key_integer(t, type == SPA_TYPE_Rectangle ? "height" : "denom", v.pair.denom);
        end(t);
        return;
    case SPA_TYPE_Array: case SPA_TYPE_Choice:
        if (!pod_array(t, info, type, body, size, depth))
            goto malformed;
        return;
    case SPA_TYPE_Object: case SPA_TYPE_Struct:
        if (!pod_object(t, info, type, body, size, depth))
            goto malformed;
        return;
    default: unknown(t); return;
    }
malformed:
    if (!t->error)
        t->error = -EPROTO;
}

static void pod(struct text *t, const struct spa_pod *value)
{
    if (value)
        pod_value(t, SPA_TYPE_ROOT, value->type, SPA_POD_BODY(value), value->size, 0);
    else
        literal(t, "null");
}

/* Metadata may hold relaxed SPA JSON. Convert it as pw-dump does. */
static void json_value(struct text *t, struct spa_json *it, const char *s, int len, unsigned depth)
{
    if (depth >= DEPTH_LIMIT || len < 0) {
        t->error = depth >= DEPTH_LIMIT ? -EOVERFLOW : -EPROTO;
        return;
    }
    if (spa_json_is_container(s, len)) {
        struct spa_json sub;
        bool map = spa_json_is_object(s, len);
        char key[1024];
        begin(t, map);
        spa_json_enter(it, &sub);
        while (!t->error && (len = map ? spa_json_object_next(&sub, key, sizeof(key), &s)
                                       : spa_json_next(&sub, &s)) > 0) {
            if (map)
                string(t, key);
            json_value(t, &sub, s, len, depth + 1);
        }
        if (len < 0 && !t->error)
            t->error = -EPROTO;
        end(t);
        return;
    }
    char *copy = malloc((size_t)len + 1);
    if (!copy) {
        t->error = -ENOMEM;
        return;
    }
    if (!spa_json_is_string(s, len)) {
        memcpy(copy, s, len);
        copy[len] = 0;
        typed(t, copy);
    } else if (spa_json_parse_stringn(s, len, copy, len + 1) < 0) {
        t->error = -EPROTO;
    } else {
        string(t, copy);
    }
    free(copy);
}

/* ---- Registry cache, owned by the PipeWire loop ---- */

enum kind { NODE, DEVICE, PORT, LINK, CLIENT, METADATA, KINDS };
enum state { WAITING, READY, FAILED };
/* Never received, received, or changed to a value that was not received. */
enum format_state { FORMAT_UNSEEN, FORMAT_KNOWN, FORMAT_UNKNOWN };

static const struct { const char *type; uint32_t version; } kinds[] = {
    [NODE] = { PW_TYPE_INTERFACE_Node, PW_VERSION_NODE },
    [DEVICE] = { PW_TYPE_INTERFACE_Device, PW_VERSION_DEVICE },
    [PORT] = { PW_TYPE_INTERFACE_Port, PW_VERSION_PORT },
    [LINK] = { PW_TYPE_INTERFACE_Link, PW_VERSION_LINK },
    [CLIENT] = { PW_TYPE_INTERFACE_Client, PW_VERSION_CLIENT },
    [METADATA] = { PW_TYPE_INTERFACE_Metadata, PW_VERSION_METADATA },
};

struct param {
    struct spa_list link;
    uint32_t id, index;
    size_t bytes;
    struct spa_pod pod;
};

struct entry {
    struct spa_list link;
    uint32_t subject;
    size_t bytes;
    const char *key, *type, *value;
    int64_t number; /* As journaled, when known. */
    uint64_t owner; /* Serial of the subject when the value was set. */
    bool known;
};

struct object {
    struct spa_list link, params, entries;
    struct ob_graph *graph;
    uint32_t id, permissions, version;
    enum kind kind;
    struct pw_proxy *proxy;
    struct spa_hook listener, proxy_listener;
    struct pw_properties *global;
    void *info;
    struct spa_param_info *param_info;
    uint32_t n_params;
    bool dirty;
    uint64_t revision;
    /* Last notified facts, for the journal. IDs are recycled, serials are not. */
    uint64_t serial, peer_serial[2];
    uint32_t peer[2];
    int64_t state, format[3];
    enum format_state format_state;
    bool state_known;
    bool format_pending; /* The value was requested, no answer yet. */
    bool format_changed; /* That request follows a notified change. */
};

struct ob_graph {
    struct pw_thread_loop *loop;
    struct pw_context *context;
    struct pw_core *core;
    struct pw_registry *registry;
    struct spa_hook core_listener, registry_listener, permissions_listener;
    struct spa_list objects;
    uint32_t count;
    size_t bytes; /* params and metadata entries */
    uint64_t revision, waiting_since;
    enum state state;
    int error, seq, notify;
    bool started, syncing, resync, permissions_seen;
    struct ob_journal *journal;
    struct spa_source *expiry;
    uint64_t expiry_step;
    bool expiry_armed;
};

static pthread_once_t init_once = PTHREAD_ONCE_INIT;

static void init_pipewire(void)
{
    pw_init(NULL, NULL);
}

static uint64_t now_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * SPA_NSEC_PER_SEC + t.tv_nsec;
}

static void wake(struct ob_graph *g)
{
    uint64_t one = 1;
    ssize_t written = write(g->notify, &one, sizeof(one));
    (void)written; /* A full counter is already a pending wakeup. */
}

/* Terminal: a handle never recovers, the caller opens a new Core. */
static void fail(struct ob_graph *g, int error)
{
    if (g->state == FAILED)
        return;
    g->state = FAILED;
    g->error = error < 0 ? error : -EPROTO;
    wake(g);
}

static void changed(struct ob_graph *g)
{
    if (g->state == FAILED)
        return;
    if (!g->waiting_since) {
        g->waiting_since = now_ns();
        if (g->state == READY)
            wake(g);
    }
    g->state = WAITING;
    if (g->syncing) {
        g->resync = true;
        return;
    }
    /* A hidden global cannot be checked in registry_global. Read this
     * connection's effective permissions before publishing the next view. */
    g->permissions_seen = false;
    int status = pw_client_get_permissions(pw_core_get_client(g->core), 0, UINT32_MAX);
    if (status < 0) {
        fail(g, status);
        return;
    }
    g->seq = pw_core_sync(g->core, PW_ID_CORE, g->seq);
    if (g->seq < 0)
        fail(g, g->seq);
    else
        g->syncing = true;
}

/* ---- Transition journal, filled before notifications are merged ---- */

static void arm_expiry(struct ob_graph *g, uint64_t next, uint64_t now)
{
    if (!next || g->expiry_armed)
        return;
    /* One wakeup covers a burst. Reads enforce the exact age. */
    uint64_t delay = SPA_MAX(next > now ? next - now : 0, g->expiry_step);
    struct timespec value = { delay / SPA_NSEC_PER_SEC, delay % SPA_NSEC_PER_SEC };
    g->expiry_armed = pw_loop_update_timer(pw_thread_loop_get_loop(g->loop), g->expiry, &value, NULL, false) >= 0;
}

static void journal_expired(void *data, uint64_t expirations)
{
    struct ob_graph *g = data;
    uint64_t now = now_ns();
    (void)expirations;
    g->expiry_armed = false;
    arm_expiry(g, ob_journal_expire_v1(g->journal, now), now);
}

static struct object *find_node(struct ob_graph *g, uint32_t id)
{
    struct object *o;
    spa_list_for_each(o, &g->objects, link)
        if (o->id == id)
            return o->kind == NODE ? o : NULL;
    return NULL;
}

/* A node older than its port or link owns it. A newer one recycled the id. */
static void resolve_peers(struct object *o)
{
    for (unsigned i = 0; i < 2; i++) {
        struct object *node = o->peer_serial[i] || o->peer[i] == SPA_ID_INVALID
            ? NULL : find_node(o->graph, o->peer[i]);
        if (node && node->serial < o->serial)
            o->peer_serial[i] = node->serial;
    }
}

/* Discovering the initial inventory is not a transition. */
static void record(struct object *o, uint16_t change, struct ob_event_v1 e)
{
    static const uint16_t types[] = { [NODE] = OB_EVENT_NODE, [DEVICE] = OB_EVENT_DEVICE, [PORT] = OB_EVENT_PORT,
                                      [LINK] = OB_EVENT_LINK, [METADATA] = OB_EVENT_METADATA };
    struct ob_graph *g = o->graph;
    if (!g->journal || !g->revision || o->kind == CLIENT)
        return;
    resolve_peers(o);
    e.kind = types[o->kind];
    e.change = change;
    e.generation = g->revision + 1;
    if (!e.key) {
        e.id = o->id;
        e.serial = o->serial;
    }
    for (unsigned i = 0; i < 2; i++) {
        e.peer[i] = o->peer[i];
        e.peer_serial[i] = o->peer_serial[i];
    }
    uint64_t now = now_ns();
    ob_journal_append_v1(g->journal, &e, now);
    arm_expiry(g, ob_journal_expire_v1(g->journal, now), now);
}

static void record_removed(struct object *o)
{
    record(o, OB_EVENT_REMOVED, (struct ob_event_v1) {
        .before = { o->state }, .flags = o->state_known ? OB_EVENT_BEFORE : 0 });
}

static void set_state(struct object *o, int64_t state)
{
    if (o->state_known && o->state == state)
        return;
    record(o, OB_EVENT_STATE, (struct ob_event_v1) { .before = { o->state }, .after = { state },
        .flags = OB_EVENT_AFTER | (o->state_known ? OB_EVENT_BEFORE : 0) });
    o->state = state;
    o->state_known = true;
}

static struct ob_event_v1 format_event(const struct object *o)
{
    struct ob_event_v1 e = { 0 };
    if (o->format_state == FORMAT_KNOWN) {
        e.flags = OB_EVENT_BEFORE;
        memcpy(e.before, o->format, sizeof(e.before));
    }
    return e;
}

/* Something changed, but the new value was superseded or is unreadable. The
 * former value no longer describes the object: the next one is an event, even
 * when it is the same or empty. */
static void format_unknown(struct object *o)
{
    record(o, OB_EVENT_FORMAT, format_event(o));
    o->format_state = FORMAT_UNKNOWN;
}

static void set_format(struct object *o, const struct spa_pod *pod)
{
    int32_t rate = 0, channels = 0;
    uint32_t encoding = 0;
    bool changed = o->format_changed;
    o->format_pending = o->format_changed = false;
    if (pod && spa_pod_parse_object(pod, SPA_TYPE_OBJECT_Format, NULL,
                                    SPA_FORMAT_AUDIO_format, SPA_POD_OPT_Id(&encoding),
                                    SPA_FORMAT_AUDIO_rate, SPA_POD_OPT_Int(&rate),
                                    SPA_FORMAT_AUDIO_channels, SPA_POD_OPT_Int(&channels)) < 0) {
        if (changed || o->format_state != FORMAT_UNKNOWN)
            format_unknown(o);
        return;
    }
    int64_t format[3] = { rate, channels, encoding };
    if (o->format_state == FORMAT_KNOWN && !memcmp(format, o->format, sizeof(format)))
        return;
    struct ob_event_v1 e = format_event(o);
    e.flags |= OB_EVENT_AFTER;
    memcpy(e.after, format, sizeof(e.after));
    if (o->format_state != FORMAT_UNSEEN || pod)
        record(o, OB_EVENT_FORMAT, e);
    memcpy(o->format, format, sizeof(format));
    o->format_state = FORMAT_KNOWN;
}

/* A second change arrived before the first value: that value stays unknown.
 * Repeating a request without any change loses nothing. */
static void format_notified(struct object *o)
{
    if (o->format_changed)
        format_unknown(o);
    o->format_changed = true;
}

static uint16_t metadata_key(const struct object *o, const char *key)
{
    static const struct { const char *owner, *key; uint16_t code; } keys[] = {
        { "settings", "clock.rate", OB_KEY_RATE },
        { "settings", "clock.force-rate", OB_KEY_FORCE_RATE },
        { "settings", "clock.quantum", OB_KEY_QUANTUM },
        { "settings", "clock.force-quantum", OB_KEY_FORCE_QUANTUM },
        { "settings", "clock.min-quantum", OB_KEY_MIN_QUANTUM },
        { "settings", "clock.max-quantum", OB_KEY_MAX_QUANTUM },
        { "settings", "clock.allowed-rates", OB_KEY_ALLOWED_RATES },
        { "default", "default.audio.sink", OB_KEY_DEFAULT_SINK },
        { "default", "default.audio.source", OB_KEY_DEFAULT_SOURCE },
        { "default", "default.configured.audio.sink", OB_KEY_CONFIGURED_SINK },
        { "default", "default.configured.audio.source", OB_KEY_CONFIGURED_SOURCE },
        { "default", "target.object", OB_KEY_TARGET } };
    const char *owner = pw_properties_get(o->global, PW_KEY_METADATA_NAME);
    for (unsigned i = 0; owner && i < SPA_N_ELEMENTS(keys); i++)
        if (spa_streq(key, keys[i].key) && spa_streq(owner, keys[i].owner))
            return keys[i].code;
    return OB_KEY_NONE;
}

/* Names stay here. The journal carries the serial of the one matching node. */
static bool metadata_number(struct ob_graph *g, uint16_t key, const char *value, int64_t *number)
{
    char name[512];
    struct object *o;
    unsigned matches = 0;
    if (key == OB_KEY_ALLOWED_RATES)
        return false;
    if (spa_atoi64(value, number, 10))
        return key < OB_KEY_DEFAULT_SINK || key == OB_KEY_TARGET;
    if (key < OB_KEY_DEFAULT_SINK)
        return false;
    if (key != OB_KEY_TARGET) {
        if (spa_json_str_object_find(value, strlen(value), "name", name, sizeof(name)) <= 0)
            return false;
        value = name;
    }
    spa_list_for_each(o, &g->objects, link)
        if (o->kind == NODE && o->serial && spa_streq(pw_properties_get(o->global, PW_KEY_NODE_NAME), value)) {
            *number = o->serial;
            matches++;
        }
    return matches == 1;
}

static void record_value(struct object *o, uint32_t subject, const struct entry *old, const struct entry *new)
{
    uint16_t key = metadata_key(o, new ? new->key : old->key);
    bool target = key == OB_KEY_TARGET;
    if (!key || (!target && subject))
        return;
    /* A recycled id does not inherit the destination of the former stream. */
    bool same = old && (!new || !target || old->owner == new->owner);
    if (same && new && spa_streq(old->value, new->value))
        return;
    bool before = same && old->known && (!target || old->owner), after = new && new->known;
    record(o, OB_EVENT_VALUE, (struct ob_event_v1) {
        .key = key, .id = target ? subject : o->id,
        .serial = target ? (new ? new : old)->owner : o->serial,
        .before = { before ? old->number : 0 }, .after = { after ? new->number : 0 },
        .flags = (before ? OB_EVENT_BEFORE : 0) | (after ? OB_EVENT_AFTER : 0) });
}

static void *allocate(struct ob_graph *g, size_t bytes)
{
    if (bytes > BYTES_LIMIT - g->bytes) {
        fail(g, -EOVERFLOW);
        return NULL;
    }
    void *data = calloc(1, bytes);
    if (!data)
        fail(g, -ENOMEM);
    else
        g->bytes += bytes;
    return data;
}

static void clear_params(struct object *o, uint32_t id)
{
    struct param *p, *next;
    spa_list_for_each_safe(p, next, &o->params, link)
        if (id == SPA_ID_INVALID || p->id == id) {
            spa_list_remove(&p->link);
            o->graph->bytes -= p->bytes;
            free(p);
        }
}

/* Only the parameters read by graph.decode_session, never a port's formats. */
static bool wanted(const struct object *o, uint32_t id)
{
    switch (id) {
    case SPA_PARAM_Props: case SPA_PARAM_Format:
        return o->kind == NODE;
    case SPA_PARAM_Route: case SPA_PARAM_EnumRoute:
    case SPA_PARAM_Profile: case SPA_PARAM_EnumProfile:
        return o->kind == DEVICE;
    default:
        return false;
    }
}

static void request_params(struct object *o, bool all)
{
    for (uint32_t i = 0; i < o->n_params; i++) {
        struct spa_param_info *p = &o->param_info[i];
        if (!wanted(o, p->id) || (!all && !p->user))
            continue;
        bool format = p->id == SPA_PARAM_Format, readable = p->flags & SPA_PARAM_INFO_READ;
        if (format && p->user)
            format_notified(o);
        p->user = 0;
        clear_params(o, p->id);
        o->dirty = true;
        if (!readable) {
            if (format)
                set_format(o, NULL);
            continue;
        }
        if (format)
            o->format_pending = true;
        int seq = o->kind == NODE
            ? pw_node_enum_params((struct pw_node *)o->proxy, ++p->seq, p->id, 0, UINT32_MAX, NULL)
            : pw_device_enum_params((struct pw_device *)o->proxy, ++p->seq, p->id, 0, UINT32_MAX, NULL);
        if (seq < 0) {
            fail(o->graph, seq);
            return;
        }
        if (SPA_RESULT_IS_ASYNC(seq))
            p->seq = seq;
    }
}

static struct spa_param_info *request(struct object *o, int seq)
{
    for (uint32_t i = 0; i < o->n_params; i++)
        if (SPA_RESULT_ASYNC_SEQ(o->param_info[i].seq) == SPA_RESULT_ASYNC_SEQ(seq))
            return &o->param_info[i];
    return NULL;
}

static void param_event(void *data, int seq, uint32_t id, uint32_t index, uint32_t next,
                        const struct spa_pod *pod)
{
    struct object *o = data;
    struct ob_graph *g = o->graph;
    (void)next;
    if (g->state == FAILED || !pod)
        return;
    bool current = false;
    for (uint32_t i = 0; i < o->n_params; i++)
        current |= o->param_info[i].id == id
                   && SPA_RESULT_ASYNC_SEQ(o->param_info[i].seq) == SPA_RESULT_ASYNC_SEQ(seq);
    if (!current)
        return; /* A superseded request cannot fill the new revision. */
    struct param *p;
    spa_list_for_each(p, &o->params, link)
        if (p->id == id && p->index == index) {
            fail(g, -EPROTO);
            return;
        }
    size_t size = SPA_POD_SIZE(pod);
    if (size > BYTES_LIMIT) {
        fail(g, -EOVERFLOW);
        return;
    }
    size_t bytes = SPA_MAX(sizeof(*p), offsetof(struct param, pod) + size);
    if (!(p = allocate(g, bytes)))
        return;
    p->id = id;
    p->index = index;
    p->bytes = bytes;
    memcpy(&p->pod, pod, size);
    spa_list_append(&o->params, &p->link);
    o->dirty = true;
    if (id == SPA_PARAM_Format && !index)
        set_format(o, &p->pod);
}

static void node_notified(struct object *o, const struct pw_node_info *info)
{
    if (info->change_mask & PW_NODE_CHANGE_MASK_STATE)
        set_state(o, info->state);
}

static void link_notified(struct object *o, const struct pw_link_info *info)
{
    if (info->change_mask & PW_LINK_CHANGE_MASK_STATE)
        set_state(o, info->state);
    if (info->change_mask & PW_LINK_CHANGE_MASK_FORMAT)
        set_format(o, info->format);
}

static void not_journaled(struct object *o, const void *info)
{
    (void)o;
    (void)info;
}

#define PARAM_INFO(kind, KIND, notified)                                                     \
static void kind##_info(void *data, const struct pw_##kind##_info *info)            \
{                                                                                   \
    struct object *o = data;                                                        \
    if (o->graph->state == FAILED)                                                  \
        return;                                                                     \
    struct pw_##kind##_info *merged = pw_##kind##_info_update(o->info, info);       \
    if (!merged) {                                                                  \
        fail(o->graph, -ENOMEM);                                                    \
        return;                                                                     \
    }                                                                               \
    o->info = merged;                                                               \
    o->param_info = merged->params;                                                 \
    o->n_params = merged->n_params;                                                 \
    o->dirty = true;                                                                \
    notified(o, info);                                                              \
    if (info->change_mask & PW_##KIND##_CHANGE_MASK_PARAMS)                         \
        request_params(o, false);                                                   \
    changed(o->graph); /* The barrier follows the requests above. */                \
}                                                                                   \
static const struct pw_##kind##_events kind##_events = {                            \
    PW_VERSION_##KIND##_EVENTS, .info = kind##_info, .param = param_event };
PARAM_INFO(node, NODE, node_notified)
PARAM_INFO(device, DEVICE, not_journaled)

#define PLAIN_INFO(kind, KIND, notified)                                                     \
static void kind##_info(void *data, const struct pw_##kind##_info *info)            \
{                                                                                   \
    struct object *o = data;                                                        \
    if (o->graph->state == FAILED)                                                  \
        return;                                                                     \
    void *merged = pw_##kind##_info_update(o->info, info);                          \
    if (!merged) {                                                                  \
        fail(o->graph, -ENOMEM);                                                    \
        return;                                                                     \
    }                                                                               \
    o->info = merged;                                                               \
    o->dirty = true;                                                                \
    notified(o, info);                                                              \
    changed(o->graph);                                                              \
}                                                                                   \
static const struct pw_##kind##_events kind##_events = {                            \
    PW_VERSION_##KIND##_EVENTS, .info = kind##_info };
PLAIN_INFO(port, PORT, not_journaled)
PLAIN_INFO(link, LINK, link_notified)
PLAIN_INFO(client, CLIENT, not_journaled)

static int metadata_property(void *data, uint32_t subject, const char *key, const char *type, const char *value)
{
    struct object *o = data;
    struct ob_graph *g = o->graph;
    struct entry *e, *next, *old = NULL;
    if (g->state == FAILED)
        return 0;
    spa_list_for_each_safe(e, next, &o->entries, link)
        if (e->subject == subject && (!key || spa_streq(key, e->key))) {
            spa_list_remove(&e->link);
            g->bytes -= e->bytes;
            if (key && value && !old) {
                old = e; /* Compared below. */
                continue;
            }
            record_value(o, subject, e, NULL);
            free(e);
        }
    if (key && value) {
        size_t keys = strlen(key) + 1, values = strlen(value) + 1, types = type ? strlen(type) + 1 : 0;
        size_t bytes = sizeof(*e) + keys + values + types;
        if (!(e = allocate(g, bytes))) {
            free(old);
            return 0;
        }
        char *store = (char *)(e + 1);
        e->subject = subject;
        e->bytes = bytes;
        e->key = memcpy(store, key, keys);
        e->value = memcpy(store + keys, value, values);
        e->type = type ? memcpy(store + keys + values, type, types) : NULL;
        spa_list_append(&o->entries, &e->link);
        uint16_t code = metadata_key(o, key);
        if (code && g->journal) {
            struct object *node = subject ? find_node(g, subject) : NULL;
            e->owner = node ? node->serial : 0;
            e->known = metadata_number(g, code, value, &e->number);
        }
        record_value(o, subject, old, e);
        free(old);
    }
    o->dirty = true;
    changed(g);
    return 0;
}
static const struct pw_metadata_events metadata_events = {
    PW_VERSION_METADATA_EVENTS, .property = metadata_property };

static const void *const object_events[] = {
    [NODE] = &node_events, [DEVICE] = &device_events, [PORT] = &port_events,
    [LINK] = &link_events, [CLIENT] = &client_events, [METADATA] = &metadata_events };

static void object_free(struct object *o)
{
    struct entry *e, *next;
    spa_list_remove(&o->link);
    o->graph->count--;
    if (o->proxy) {
        spa_hook_remove(&o->listener);
        spa_hook_remove(&o->proxy_listener);
        pw_proxy_destroy(o->proxy);
    }
    if (o->info)
        switch (o->kind) {
        case NODE: pw_node_info_free(o->info); break;
        case DEVICE: pw_device_info_free(o->info); break;
        case PORT: pw_port_info_free(o->info); break;
        case LINK: pw_link_info_free(o->info); break;
        case CLIENT: pw_client_info_free(o->info); break;
        default: break;
        }
    clear_params(o, SPA_ID_INVALID);
    spa_list_for_each_safe(e, next, &o->entries, link) {
        o->graph->bytes -= e->bytes;
        free(e);
    }
    pw_properties_free(o->global);
    free(o);
}

static void proxy_removed(void *data)
{
    struct object *o = data;
    struct ob_graph *g = o->graph;
    record_removed(o);
    object_free(o);
    changed(g);
}

static void proxy_error(void *data, int seq, int res, const char *message)
{
    struct object *o = data;
    (void)message;
    /* A readable parameter can have no current value: an empty list is a fact. */
    struct spa_param_info *info = res == -ENOENT ? request(o, seq) : NULL;
    if (!info) {
        fail(o->graph, res);
        return;
    }
    struct param *p;
    spa_list_for_each(p, &o->params, link)
        if (p->id == info->id) {
            fail(o->graph, -EPROTO);
            return;
        }
}
static const struct pw_proxy_events proxy_events = {
    PW_VERSION_PROXY_EVENTS, .removed = proxy_removed, .error = proxy_error };

static void registry_global(void *data, uint32_t id, uint32_t permissions, const char *type,
                            uint32_t version, const struct spa_dict *props)
{
    struct ob_graph *g = data;
    struct object *o;
    unsigned kind = 0;
    if (g->state == FAILED)
        return;
    while (kind < KINDS && !spa_streq(type, kinds[kind].type))
        kind++;
    if (kind == KINDS)
        return;
    if (id >= INT32_MAX || g->count >= OBJECT_LIMIT) {
        fail(g, -EOVERFLOW);
        return;
    }
    if (!PW_PERM_IS_R(permissions) || !PW_PERM_IS_X(permissions)) {
        fail(g, -EACCES);
        return;
    }
    spa_list_for_each(o, &g->objects, link)
        if (o->id == id) {
            fail(g, -EPROTO);
            return;
        }
    if (!(o = calloc(1, sizeof(*o)))) {
        fail(g, -ENOMEM);
        return;
    }
    o->graph = g;
    o->id = id;
    o->kind = kind;
    o->permissions = permissions;
    o->version = version;
    o->dirty = true;
    spa_list_init(&o->params);
    spa_list_init(&o->entries);
    spa_list_append(&g->objects, &o->link);
    g->count++;
    o->global = props ? pw_properties_new_dict(props) : pw_properties_new(NULL, NULL);
    o->proxy = o->global ? pw_registry_bind(g->registry, id, type,
                                            SPA_MIN(version, kinds[kind].version), 0) : NULL;
    if (!o->proxy) {
        fail(g, -ENOMEM);
        return;
    }
    pw_proxy_add_listener(o->proxy, &o->proxy_listener, &proxy_events, o);
    pw_proxy_add_object_listener(o->proxy, &o->listener, object_events[kind], o);
    const char *serial = pw_properties_get(o->global, PW_KEY_OBJECT_SERIAL);
    if (!serial || !spa_atou64(serial, &o->serial, 10))
        o->serial = 0;
    o->peer[0] = o->peer[1] = SPA_ID_INVALID;
    if (kind == LINK) {
        pw_properties_fetch_uint32(o->global, PW_KEY_LINK_OUTPUT_NODE, &o->peer[0]);
        pw_properties_fetch_uint32(o->global, PW_KEY_LINK_INPUT_NODE, &o->peer[1]);
    } else if (kind == PORT) {
        pw_properties_fetch_uint32(o->global, PW_KEY_NODE_ID, &o->peer[0]);
    }
    record(o, OB_EVENT_ADDED, (struct ob_event_v1) { 0 });
    changed(g);
}

static void registry_global_remove(void *data, uint32_t id)
{
    struct ob_graph *g = data;
    struct object *o, *next;
    spa_list_for_each_safe(o, next, &g->objects, link)
        if (o->id == id) {
            record_removed(o);
            object_free(o);
            changed(g);
            return;
        }
}
static const struct pw_registry_events registry_events = {
    PW_VERSION_REGISTRY_EVENTS, .global = registry_global, .global_remove = registry_global_remove };

static void client_permissions(void *data, uint32_t index, uint32_t count,
                               const struct pw_permission *permissions)
{
    struct ob_graph *g = data;
    (void)index;
    for (uint32_t i = 0; i < count; i++) {
        uint32_t mask = permissions[i].permissions;
        if (mask == PW_PERM_INVALID)
            continue;
        if (!PW_PERM_IS_R(mask) || !PW_PERM_IS_X(mask)) {
            fail(g, -EACCES);
            return;
        }
        if (permissions[i].id == PW_ID_ANY)
            g->permissions_seen = true;
    }
}
static const struct pw_client_events permissions_events = {
    PW_VERSION_CLIENT_EVENTS, .permissions = client_permissions };

static bool expired(struct ob_graph *g)
{
    return g->waiting_since && now_ns() - g->waiting_since >= 3 * SPA_NSEC_PER_SEC;
}

static void core_done(void *data, uint32_t id, int seq)
{
    struct ob_graph *g = data;
    struct object *o;
    if (id != PW_ID_CORE || seq != g->seq || g->state == FAILED)
        return;
    if (expired(g)) {
        fail(g, -ETIMEDOUT);
        return;
    }
    if (!g->permissions_seen) {
        fail(g, -EACCES);
        return;
    }
    g->syncing = false;
    if (g->resync) {
        g->resync = false;
        changed(g);
        return;
    }
    spa_list_for_each(o, &g->objects, link)
        if (o->kind != METADATA && !o->info) {
            fail(g, -EACCES);
            return;
        }
    spa_list_for_each(o, &g->objects, link)
        if (o->format_pending)
            set_format(o, NULL); /* The complete answer was empty. */
    g->revision++;
    spa_list_for_each(o, &g->objects, link)
        if (o->dirty) {
            o->dirty = false;
            o->revision = g->revision;
        }
    g->waiting_since = 0;
    g->state = READY;
    wake(g);
}

static void core_error(void *data, uint32_t id, int seq, int res, const char *message)
{
    (void)seq;
    (void)message;
    /* Requests can cross the removal of their object. As in pw-dump, the
     * registry then reports the removal. Losing the Core is terminal. */
    if (res == -EPIPE || (id == PW_ID_CORE && res != -ENOENT))
        fail(data, res);
}
static const struct pw_core_events core_events = {
    PW_VERSION_CORE_EVENTS, .done = core_done, .error = core_error };

/* ---- Inventory ---- */

static void output_params(struct text *t, struct object *o)
{
    string(t, "params");
    begin(t, true);
    for (uint32_t i = 0; i < o->n_params; i++) {
        struct param *p;
        uint32_t id = o->param_info[i].id;
        if (!wanted(o, id))
            continue;
        string(t, spa_debug_type_find_short_name(spa_type_param, id));
        begin(t, false);
        spa_list_for_each(p, &o->params, link)
            if (p->id == id)
                pod(t, &p->pod);
        end(t);
    }
    end(t);
}

static void output_metadata(struct text *t, struct object *o)
{
    struct entry *e;
    string(t, "props");
    dictionary(t, &o->global->dict);
    string(t, "metadata");
    begin(t, false);
    spa_list_for_each(e, &o->entries, link) {
        begin(t, true);
        key_integer(t, "subject", e->subject);
        key_typed(t, "key", e->key);
        key_typed(t, "type", e->type);
        string(t, "value");
        if (e->type && spa_streq(e->type, "Spa:String:JSON")) {
            struct spa_json it;
            const char *value;
            int len = spa_json_begin(&it, e->value, strlen(e->value), &value);
            json_value(t, &it, value, len, 0);
        } else {
            typed(t, e->value);
        }
        end(t);
    }
    end(t);
}

static void output_info(struct text *t, struct object *o)
{
    const struct spa_dict *props = NULL;
    string(t, "info");
    begin(t, true);
    switch (o->kind) {
    case NODE: {
        struct pw_node_info *i = o->info;
        props = i->props;
        key_integer(t, "max-input-ports", i->max_input_ports);
        key_integer(t, "max-output-ports", i->max_output_ports);
        key_integer(t, "n-input-ports", i->n_input_ports);
        key_integer(t, "n-output-ports", i->n_output_ports);
        key_typed(t, "state", pw_node_state_as_string(i->state));
        key_typed(t, "error", i->error);
        break;
    }
    case DEVICE:
        props = ((struct pw_device_info *)o->info)->props;
        break;
    case PORT: {
        struct pw_port_info *i = o->info;
        props = i->props;
        key_typed(t, "direction", pw_direction_as_string(i->direction));
        break;
    }
    case LINK: {
        struct pw_link_info *i = o->info;
        props = i->props;
        key_integer(t, "output-node-id", i->output_node_id);
        key_integer(t, "output-port-id", i->output_port_id);
        key_integer(t, "input-node-id", i->input_node_id);
        key_integer(t, "input-port-id", i->input_port_id);
        key_typed(t, "state", pw_link_state_as_string(i->state));
        key_typed(t, "error", i->error);
        string(t, "format");
        pod(t, i->format);
        break;
    }
    default:
        props = ((struct pw_client_info *)o->info)->props;
        break;
    }
    string(t, "props");
    dictionary(t, props);
    if (o->kind == NODE || o->kind == DEVICE)
        output_params(t, o);
    end(t);
}

static void output_object(struct text *t, struct object *o)
{
    static const struct { uint32_t bit; const char *name; } bits[] = {
        { PW_PERM_R, "r" }, { PW_PERM_W, "w" }, { PW_PERM_X, "x" }, { PW_PERM_M, "m" }, { PW_PERM_L, "l" } };
    begin(t, true);
    key_integer(t, "id", o->id);
    string(t, "type");
    string(t, kinds[o->kind].type);
    key_integer(t, "version", o->version);
    string(t, "permissions");
    begin(t, false);
    for (unsigned i = 0; i < SPA_N_ELEMENTS(bits); i++)
        if (o->permissions & bits[i].bit)
            string(t, bits[i].name);
    end(t);
    if (o->kind == METADATA)
        output_metadata(t, o);
    else
        output_info(t, o);
    end(t);
}

/* ---- Interface ---- */

uint32_t ob_graph_abi_v1(void)
{
    return 1u << 16 | sizeof(struct ob_graph_blob);
}

/* No callback runs after the loop has stopped. Clears the caller's handle. */
void ob_graph_close_v1(struct ob_graph **slot)
{
    struct ob_graph *g = slot ? *slot : NULL;
    struct object *o, *next;
    if (!g)
        return;
    *slot = NULL;
    if (g->started)
        pw_thread_loop_stop(g->loop);
    spa_list_for_each_safe(o, next, &g->objects, link)
        object_free(o);
    if (g->registry) {
        spa_hook_remove(&g->registry_listener);
        pw_proxy_destroy((struct pw_proxy *)g->registry);
    }
    if (g->core) {
        spa_hook_remove(&g->permissions_listener);
        spa_hook_remove(&g->core_listener);
        pw_core_disconnect(g->core);
    }
    if (g->context)
        pw_context_destroy(g->context);
    if (g->expiry)
        pw_loop_destroy_source(pw_thread_loop_get_loop(g->loop), g->expiry);
    ob_journal_close_v1(&g->journal);
    if (g->loop)
        pw_thread_loop_destroy(g->loop);
    if (g->notify >= 0)
        close(g->notify);
    free(g);
}

/* Unique on this machine until the next boot, and increasing in this process. */
static uint64_t new_session(void)
{
    static uint64_t last;
    uint64_t previous = __atomic_load_n(&last, __ATOMIC_RELAXED), next;
    do
        next = SPA_MAX(now_ns(), previous + 1);
    while (!__atomic_compare_exchange_n(&last, &previous, next, false, __ATOMIC_RELAXED, __ATOMIC_RELAXED));
    return next;
}

int ob_graph_open_v1(int fd, struct ob_graph **out)
{
    return ob_graph_open_v2(fd, NULL, out);
}

int ob_graph_open_v2(int fd, const struct ob_journal_policy_v1 *policy, struct ob_graph **out)
{
    bool valid = fd >= 0 && out && !*out;
    struct ob_graph *g = valid ? calloc(1, sizeof(*g)) : NULL;
    int error = -ENOMEM;
    if (!g) {
        if (fd >= 0)
            close(fd);
        return valid ? -ENOMEM : -EINVAL;
    }
    spa_list_init(&g->objects);
    pthread_once(&init_once, init_pipewire);
    g->notify = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    if (g->notify < 0)
        goto failed;
    if (!(g->loop = pw_thread_loop_new("ob-graph", NULL))
        || !(g->context = pw_context_new(pw_thread_loop_get_loop(g->loop), NULL, 0)))
        goto failed;
    if (policy) {
        if ((error = ob_journal_open_v1(policy, new_session(), &g->journal)) < 0)
            goto failed;
        error = -ENOMEM;
        g->expiry_step = SPA_CLAMP(policy->max_age_ns / 100, (uint64_t)10 * SPA_NSEC_PER_MSEC, (uint64_t)SPA_NSEC_PER_SEC);
        if (!(g->expiry = pw_loop_add_timer(pw_thread_loop_get_loop(g->loop), journal_expired, g)))
            goto failed;
    }
    g->core = pw_context_connect_fd(g->context, fd, NULL, 0);
    fd = -1; /* Closed by PipeWire on failure as well. */
    if (!g->core) {
        error = errno ? -errno : -EPIPE;
        goto failed;
    }
    pw_core_add_listener(g->core, &g->core_listener, &core_events, g);
    struct pw_client *client = pw_core_get_client(g->core);
    if (!client) {
        error = -EACCES;
        goto failed;
    }
    error = pw_client_add_listener(client, &g->permissions_listener, &permissions_events, g);
    if (error < 0)
        goto failed;
    error = -ENOMEM;
    if (!(g->registry = pw_core_get_registry(g->core, PW_VERSION_REGISTRY, 0)))
        goto failed;
    pw_registry_add_listener(g->registry, &g->registry_listener, &registry_events, g);
    changed(g);
    if ((error = pw_thread_loop_start(g->loop)) < 0)
        goto failed;
    g->started = true;
    *out = g;
    return 0;
failed:
    if (fd >= 0)
        close(fd);
    ob_graph_close_v1(&g);
    return error;
}

int ob_graph_fd_v1(struct ob_graph *g)
{
    return g ? g->notify : -EINVAL;
}

int ob_graph_client_v1(struct ob_graph *g)
{
    if (!g)
        return -EINVAL;
    pw_thread_loop_lock(g->loop);
    struct pw_client *client = pw_core_get_client(g->core);
    uint32_t id = client ? pw_proxy_get_bound_id((struct pw_proxy *)client) : SPA_ID_INVALID;
    pw_thread_loop_unlock(g->loop);
    return id < INT32_MAX ? (int)id : -EACCES;
}

/* 0: blob holds the objects changed since last. 1: unchanged. 2: a barrier is
 * pending at the deadline, or immediately without deadline. */
int ob_graph_read_v1(struct ob_graph *g, uint64_t last, uint64_t deadline, struct ob_graph_blob **out)
{
    struct object *o;
    uint64_t counter;
    if (!g || !out || *out)
        return -EINVAL;
    for (;;) {
        ssize_t drained = read(g->notify, &counter, sizeof(counter));
        (void)drained;
        pw_thread_loop_lock(g->loop);
        if (expired(g))
            fail(g, -ETIMEDOUT);
        if (g->state == FAILED) {
            int error = g->error;
            pw_thread_loop_unlock(g->loop);
            return error;
        }
        if (deadline && now_ns() >= deadline) {
            pw_thread_loop_unlock(g->loop);
            return 2;
        }
        if (g->state == READY)
            break;
        pw_thread_loop_unlock(g->loop);
        uint64_t now = now_ns();
        if (now >= deadline)
            return 2;
        struct pollfd ready = { g->notify, POLLIN, 0 };
        int wait = SPA_MIN((deadline - now) / SPA_NSEC_PER_MSEC + 1, 1000u);
        if (poll(&ready, 1, wait) < 0 && errno != EINTR)
            return -errno;
    }
    if (last == g->revision) {
        pw_thread_loop_unlock(g->loop);
        return 1;
    }
    struct text t = { 0 };
    struct ob_graph_blob head = { g->revision, 0 };
    append(&t, &head, sizeof(head));
    begin(&t, false);
    begin(&t, false);
    spa_list_for_each(o, &g->objects, link)
        if (o->revision > last && !t.error)
            output_object(&t, o);
    end(&t);
    begin(&t, false);
    spa_list_for_each(o, &g->objects, link)
        integer(&t, o->id);
    end(&t);
    end(&t);
    if (t.error)
        fail(g, t.error);
    pw_thread_loop_unlock(g->loop);
    if (t.error) {
        free(t.data);
        return t.error;
    }
    head.size = t.size - sizeof(head);
    memcpy(t.data, &head, sizeof(head));
    *out = (struct ob_graph_blob *)t.data;
    return 0;
}

void ob_graph_release_v1(struct ob_graph_blob *blob)
{
    free(blob);
}

/* Enumerate every parameter again on the same Core. */
int ob_graph_reconcile_v1(struct ob_graph *g)
{
    struct object *o;
    if (!g)
        return -EINVAL;
    pw_thread_loop_lock(g->loop);
    if (g->state == FAILED) {
        int error = g->error;
        pw_thread_loop_unlock(g->loop);
        return error;
    }
    spa_list_for_each(o, &g->objects, link)
        if ((o->kind == NODE || o->kind == DEVICE) && o->info)
            request_params(o, true);
    changed(g);
    pw_thread_loop_unlock(g->loop);
    return 0;
}

int ob_graph_journal_v1(struct ob_graph *g, const struct ob_journal_cursor_v1 *cursor,
                        struct ob_event_v1 *out, uint32_t capacity, struct ob_journal_status_v1 *status)
{
    if (!g || !cursor || !status)
        return -EINVAL;
    if (!g->journal)
        return -ENOTSUP;
    pw_thread_loop_lock(g->loop);
    int count = ob_journal_read_v1(g->journal, cursor, now_ns(), out, capacity, status);
    if (count >= 0) {
        status->generation = g->revision;
        if (g->state == WAITING)
            status->flags |= OB_JOURNAL_INCOMPLETE;
        if (g->state == FAILED) {
            status->flags |= OB_JOURNAL_FAILED;
            status->error = g->error;
        }
    }
    pw_thread_loop_unlock(g->loop);
    return count;
}
