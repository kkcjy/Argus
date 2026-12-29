#include "video.h"
#include <string.h>

static uint32_t little(const uint8_t *p) {
    return p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static bool flush_nal(video_t *s, bool last, bool marker, emit_fn emit) {
    if (!s->used)
        return false;
    uint8_t *p = s->packet;
    uint16_t seq = s->rtp_seq[s->side]++;
    uint32_t ts = s->ms * 90u;
    p[0] = 0x90;
    p[1] = 96 | (marker ? 128 : 0);
    p[2] = seq >> 8;
    p[3] = seq;
    p[4] = ts >> 24;
    p[5] = ts >> 16;
    p[6] = ts >> 8;
    p[7] = ts;
    // Argus uses the SSRC low byte for the half and the RM extension for
    // the full AP MAC, boot session and packet index within this half.
    memcpy(p + 8, s->mac + 3, 3);
    p[11] = s->side;
    memcpy(p + 12, "RM\0\3", 4);
    memcpy(p + 16, s->mac, 6);
    for (unsigned i = 0; i < 4; i++)
        p[22 + i] = s->session >> (24 - 8 * i);
    p[26] = s->packet_index >> 8;
    p[27] = s->packet_index++;
    uint8_t *payload = p + 28;
    unsigned len;
    if (last && !s->fragmented) {
        memcpy(payload, s->nal, s->used);
        len = 28 + s->used;
    } else {
        payload[0] = (s->nal[0] & 224) | 28;
        payload[1] = (s->nal[0] & 31) | (s->fragmented ? 0 : 128) | (last ? 64 : 0);
        memcpy(payload + 2, s->nal + 1, s->used - 1);
        len = 29 + s->used;
    }
    s->fragmented = !last;
    s->used = last ? 0 : 1;
    return emit(p, len);
}

static bool add(video_t *s, uint8_t b, emit_fn emit) {
    if (s->used == sizeof s->nal && !flush_nal(s, false, false, emit))
        return false;
    s->nal[s->used++] = b;
    return true;
}

// Hold zero bytes until the next nonzero byte, even across SPI boundaries.
static bool annex(video_t *s, const uint8_t *p, unsigned n, emit_fn emit) {
    for (unsigned i = 0; i < n; i++) {
        if (!p[i]) {
            s->zeros++;
            continue;
        }
        if (p[i] == 1 && s->zeros >= 2) {
            if (s->used && !flush_nal(s, true, false, emit))
                return false;
            s->started = true;
        } else {
            if (!s->started)
                return false;
            for (unsigned j = 0; j < s->zeros; j++)
                if (!add(s, 0, emit))
                    return false;
            if (!add(s, p[i], emit))
                return false;
        }
        s->zeros = 0;
    }
    return true;
}

bool video_feed(video_t *s, const uint8_t *w, emit_fn emit) {
    const uint8_t *f = w + 14 + 14892;
    unsigned n = f[0] + 256u * f[1], i = f[2], count = f[3];
    unsigned side = f[7] == 'B';
    if (w[0] != 1 || w[1] != 4 || little(w + 10) != 14900 || memcmp(f + 4, "AV4", 3) ||
        (!side && f[7] != 'T') || !n || n > 14892 || i >= count || count > 7 ||
        (i + 1 < count && n != 14892))
        return false;
    if (i == 0) {
        s->seq = little(w + 2);
        s->ms = little(w + 6);
        s->side = side;
        s->index = s->packet_index = 0;
        s->count = count;
        s->started = s->fragmented = false;
        s->used = s->zeros = 0;
    }
    if (!s->count || i != s->index || count != s->count || s->seq != little(w + 2) ||
        s->ms != little(w + 6) || s->side != side)
        return false;
    if (!annex(s, w + 14, n, emit)) {
        s->count = 0;
        return false;
    }
    if (++s->index == count) {
        s->count = 0;
        return flush_nal(s, true, true, emit);
    }
    return true;
}

unsigned video_error(const uint8_t *w, int32_t *code) {
    if (w[0] != 1 || w[1] != 5 || little(w + 10) != 14900 ||
        w[14] != 0xff || !w[15] || w[15] > 10)
        return 0;
    *code = (int32_t)little(w + 18);
    return w[15];
}

unsigned video_check_spi(const uint8_t *wire, unsigned bits,
                         uint32_t (*crc32)(const uint8_t *, size_t), spi_sample_t *sample) {
    *sample = (spi_sample_t){.bits = bits};
    if (bits != 14920U * 8)
        return SPI_BAD_LENGTH;
    sample->tail = ((unsigned)wire[14918] << 8) | wire[14919];
    sample->received = little(wire + 14914);
    sample->calculated = crc32(wire, 14914);
    return (sample->tail ? SPI_BAD_TAIL : 0) |
           (sample->received != sample->calculated ? SPI_BAD_CRC : 0);
}
