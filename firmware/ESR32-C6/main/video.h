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

// Decode a CRC-checked Apollo format 5 error report. Zero means no report.
unsigned video_error(const uint8_t *wire, int32_t *code);

// Stage 12 bit flags. Never inspect the DMA buffer on a length mismatch.
enum { SPI_BAD_LENGTH = 1, SPI_BAD_TAIL = 2, SPI_BAD_CRC = 4 };
typedef struct {
    unsigned bits, tail;
    uint32_t received, calculated;
} spi_sample_t;

unsigned video_check_spi(const uint8_t *wire, unsigned bits,
                         uint32_t (*crc32)(const uint8_t *, size_t), spi_sample_t *sample);
