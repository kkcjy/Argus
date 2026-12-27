#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>

typedef bool (*emit_fn)(const uint8_t *, size_t);
typedef struct {
    uint32_t seq, ms, session;
    uint8_t mac[6];
    uint16_t packet_index;
    uint16_t rtp_seq[2];
    unsigned side, index, count, used, zeros;
    bool started, fragmented;
    uint8_t nal[1171], packet[1200];
} video_t;

// Feed one length- and CRC-checked Apollo SPI transfer. Keep the same
// Argus packetizer state across fragments of both halves of a frame.
bool video_feed(video_t *s, const uint8_t *wire, emit_fn emit);
