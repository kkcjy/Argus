#include "uplink.h"
#include <string.h>

static void put32(uint8_t *p, uint32_t value) {
    for (unsigned i = 0; i < 4; ++i)
        p[i] = value >> (24 - i * 8);
}

static uint32_t get32(const uint8_t *p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

void uplink_init(uplink_t *u, const uint8_t mac[6], uint32_t session) {
    *u = (uplink_t){.share = 8};
    memcpy(u->id, mac, 6);
    put32(u->id + 6, session);
}

// Mesh-Lite owns parent selection. Only nudge a disconnected node and
// stagger retries after a simultaneous power-up or loss of the root.
bool uplink_retry(uplink_t *u, bool associated, int64_t now_us, unsigned jitter_ms) {
    if (associated) {
        u->retry_at = 0;
        u->attempts = 0;
        return false;
    }
    if (u->retry_at && now_us < u->retry_at)
        return false;
    bool retry = u->retry_at != 0;
    if (retry && u->attempts < 3)
        ++u->attempts;
    unsigned seconds = u->attempts == 3 ? 30 : 5u << u->attempts;
    u->retry_at = now_us + seconds * 1000000LL + jitter_ms * 1000LL;
    return retry;
}

bool camera_retry(uplink_t *u, bool associated, bool ready, int64_t now_us, unsigned jitter_ms) {
    if (associated && !ready) {
        // Give DHCP time to finish. Never interrupt a healthy link just
        // because the host, video source or gateway feedback is absent.
        u->retry_at = 0;
        u->attempts = 0;
        if (u->join_deadline && now_us < u->join_deadline)
            return false;
        bool retry = u->join_deadline != 0;
        u->join_deadline = now_us + 20000000LL + jitter_ms * 1000LL;
        return retry;
    }
    u->join_deadline = 0;
    bool retry = uplink_retry(u, associated, now_us, jitter_ms);
    // Limit the delay when a single-hop gateway powers up much later.
    if (retry && u->attempts > 1)
        u->retry_at = now_us + 10000000LL + jitter_ms * 1000LL;
    return retry;
}

// One decision per Apollo exposure, shared across every AV4T/AV4B fragment.
bool uplink_admit(uplink_t *u, const uint8_t *wire) {
    if (!u->have_frame || memcmp(u->frame, wire + 2, 8)) {
        memcpy(u->frame, wire + 2, 8);
        u->have_frame = true;
        u->credit += u->share;
        u->keep = u->credit >= 8;
        if (u->keep)
            u->credit -= 8;
    }
    return u->keep;
}

void uplink_query(uplink_t *u, uint32_t sent, int64_t now_us, uint8_t *query) {
    // Lost feedback can indicate congestion. Keep sending independent frames
    // and probes, but never jump back to full load on a silent path.
    if (u->baseline && now_us - u->last_reply > 6000000) {
        u->baseline = false;
        if (u->share > 2)
            u->share = 2;
        u->healthy = 0;
    }
    memcpy(query, "AGQ1", 4);
    memcpy(query + 4, u->id, FLOW_ID);
    put32(query + 14, sent);
}

bool uplink_feedback(uplink_t *u, const uint8_t *reply, int64_t now_us) {
    if (memcmp(reply, "AGA1", 4) || memcmp(reply + 4, u->id, FLOW_ID))
        return false;
    uint32_t sent = get32(reply + 14), delivered = get32(reply + 18);
    // Unsigned deltas handle a counter wrap. A backwards jump of less than
    // half the counter range means a delayed reply or a reset delivery counter.
    uint32_t offered = sent - u->sent, received = delivered - u->delivered;
    if (u->baseline && offered >= 0x80000000u)
        return false; // stale reply
    u->last_reply = now_us;
    if (u->baseline && offered < 32)
        return true; // accumulate a meaningful sample
    // Measure packet delivery, not frame completion. A 95–99% sample holds
    // the current share and breaks the recovery streak (99% qualifies).
    if (u->baseline && received < 0x80000000u) {
        if ((uint64_t)received * 100 < (uint64_t)offered * 95) {
            u->share = (u->share + 1) / 2;
            u->healthy = 0;
        } else if ((uint64_t)received * 100 >= (uint64_t)offered * 99) {
            if (++u->healthy >= 3) {
                if (u->share < 8)
                    ++u->share;
                u->healthy = 0;
            }
        } else {
            u->healthy = 0;
        }
    } else {
        u->healthy = 0; // initial sample or gateway counter reset
    }
    u->baseline = true;
    u->sent = sent;
    u->delivered = delivered;
    return true;
}

// Bounded accounting only. Eviction never blocks forwarding or admission.
typedef struct {
    uint8_t id[FLOW_ID];
    uint32_t delivered;
    uint64_t touched;
} flow_t;

static flow_t *flow(const uint8_t *id) {
    static flow_t slots[64];
    static uint64_t tick;
    flow_t *oldest = slots;
    for (unsigned i = 0; i < sizeof slots / sizeof slots[0]; ++i) {
        flow_t *f = &slots[i];
        if (f->touched && !memcmp(f->id, id, FLOW_ID)) {
            f->touched = ++tick;
            return f;
        }
        if (f->touched < oldest->touched)
            oldest = f;
    }
    memcpy(oldest->id, id, FLOW_ID);
    oldest->delivered = 0;
    oldest->touched = ++tick;
    return oldest;
}

void gateway_video(const uint8_t *id, bool delivered) {
    if (delivered)
        ++flow(id)->delivered;
}

void gateway_feedback(const uint8_t *query, uint8_t *reply) {
    memcpy(reply, query, QUERY_SIZE);
    reply[2] = 'A';
    put32(reply + QUERY_SIZE, flow(query + 4)->delivered);
}
