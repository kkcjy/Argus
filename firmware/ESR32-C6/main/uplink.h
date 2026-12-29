#pragma once
#include <stdbool.h>
#include <stdint.h>

// AP MAC + random boot session, identical to bytes 16..25 of Argus RTP.
// A probe carries the count of attempted video datagrams. The reply echoes
// that watermark and adds the count accepted by the gateway USB driver.
enum { FLOW_ID = 10, QUERY_SIZE = 18, REPLY_SIZE = 22 };
typedef struct {
    uint8_t id[FLOW_ID];
    uint32_t sent, delivered;
    // share is in eighths of incoming frames. credit carries fractional
    // frames forward; healthy counts consecutive high-delivery samples.
    unsigned share, healthy, credit;
    bool baseline, keep, have_frame;
    uint8_t frame[8]; // Apollo sequence and capture time, identical across both halves.
    int64_t retry_at, last_reply, join_deadline;
    unsigned attempts;
} uplink_t;

void uplink_init(uplink_t *u, const uint8_t mac[6], uint32_t session);
// Poll on the status timer, including SPI timeouts. True requests one scan.
bool uplink_retry(uplink_t *u, bool associated, int64_t now_us, unsigned jitter_ms);
// Camera only: association may precede both DHCP and Mesh level assignment.
bool camera_retry(uplink_t *u, bool associated, bool ready, int64_t now_us, unsigned jitter_ms);
// Call only after SPI length and CRC validation. False skips this exposure.
bool uplink_admit(uplink_t *u, const uint8_t *wire);
void uplink_query(uplink_t *u, uint32_t sent, int64_t now_us, uint8_t *query);
bool uplink_feedback(uplink_t *u, const uint8_t *reply, int64_t now_us);
// The single gateway receive loop owns the flow table. Validate incoming
// packet lengths and magic before passing fixed-size buffers to these helpers.
void gateway_video(const uint8_t *id, bool delivered);
void gateway_feedback(const uint8_t *query, uint8_t *reply);
