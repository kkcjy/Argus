// Simulate independent video sources, a shared gateway and a changing path.
#include "uplink.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static uint8_t query[QUERY_SIZE], reply[REPLY_SIZE];

static void sample(uplink_t *u, uint32_t sent, int64_t now) {
    uplink_query(u, sent, now, query);
    assert(!memcmp(query, "AGQ1", 4));
    gateway_feedback(query, reply);
    assert(uplink_feedback(u, reply, now));
}

int main(void) {
    uplink_t a, b;
    const uint8_t mac[6] = {2, 3, 4, 5, 6, 7};
    uplink_init(&a, mac, 1);
    uplink_init(&b, mac, 2);
    assert(!uplink_retry(&a, false, 0, 500));
    assert(!uplink_retry(&a, false, 5499999, 0));
    assert(uplink_retry(&a, false, 5500000, 0));
    assert(a.retry_at == 15500000);
    assert(uplink_retry(&a, false, 15500000, 0));
    assert(uplink_retry(&a, false, 35500000, 0));
    assert(a.retry_at == 65500000);
    assert(!uplink_retry(&a, true, 36000000, 0));
    assert(!uplink_retry(&a, false, 37000000, 0));
    assert(a.retry_at == 42000000);

    // Camera before gateway, followed by Wi-Fi association without DHCP.
    uplink_t camera = {0};
    assert(!camera_retry(&camera, false, false, 0, 0));
    for (int second = 5; second <= 105; second += 10)
        assert(camera_retry(&camera, false, false, second * 1000000LL, 0));
    assert(!camera_retry(&camera, true, false, 106000000, 0));
    assert(!camera_retry(&camera, true, false, 125999999, 0));
    assert(camera_retry(&camera, true, false, 126000000, 0));
    assert(!camera_retry(&camera, true, true, 127000000, 0));
    assert(!camera_retry(&camera, true, true, 500000000, 0));
    assert(!camera_retry(&camera, false, false, 501000000, 0));
    assert(camera_retry(&camera, false, false, 506000000, 0));

    sample(&a, 0, 0);
    assert(!uplink_feedback(&b, reply, 0));
    sample(&b, 0, 0);
    for (unsigned i = 0; i < 100; ++i) {
        gateway_video(a.id, i < 80);
        gateway_video(b.id, true);
    }
    sample(&a, 100, 1000000);
    sample(&b, 100, 1000000);
    assert(a.share == 4 && b.share == 8);
    uint8_t stale[REPLY_SIZE];
    memcpy(stale, reply, sizeof stale);
    uint8_t wire[16] = {0};
    unsigned admitted = 0;
    for (unsigned frame = 0; frame < 16; ++frame) {
        wire[2] = frame;
        bool keep = uplink_admit(&a, wire);
        admitted += keep;
        for (unsigned tile = 0; tile < 14; ++tile) {
            wire[14] = tile;
            assert(uplink_admit(&a, wire) == keep);
        }
    }
    assert(admitted == 8);
    for (unsigned t = 2; t <= 4; ++t) {
        for (unsigned i = 0; i < 100; ++i)
            gateway_video(a.id, true);
        sample(&a, t * 100, t * 1000000);
        sample(&b, t * 100, t * 1000000);
    }
    assert(a.share == 5 && b.share == 1);
    assert(!uplink_feedback(&b, stale, 5000000));
    uplink_query(&a, 500, 11000000, query);
    assert(!a.baseline && a.share == 2);
    // Expire the baseline, then cross the 32-bit source counter boundary.
    a.delivered = 0;
    sample(&a, UINT32_MAX - 49, 12000000);
    sample(&a, 50, 13000000);
    assert(a.share == 1);
    // Eviction resets gateway accounting; the next reply should establish a new baseline.
    for (unsigned i = 0; i < 70; ++i) {
        uplink_t other;
        uplink_init(&other, mac, i + 100);
        gateway_video(other.id, true);
    }
    sample(&a, 150, 14000000);
    assert(a.share == 1 && a.delivered == 0);
    puts("uplink tests passed");
}
