// Exercise the Argus SPI-to-RTP path with one Annex B access unit on stdin.
#include "video.h"
#include <stdio.h>
#include <assert.h>
#include <string.h>

static bool emit(const uint8_t *p, size_t n) {
    if (n > 1200)
        return false;
    putchar(n >> 8);
    putchar(n & 255);
    return fwrite(p, 1, n, stdout) == n;
}

static uint32_t test_crc(const uint8_t *data, size_t len) {
    assert(data && len == 14914);
    return 0x12345678;
}

static void check_spi(void) {
    uint8_t raw[14920] = {0};
    unsigned bits = sizeof raw * 8;
    spi_sample_t sample;
    memcpy(raw + 14914, "\x78\x56\x34\x12", 4);
    assert(video_check_spi(raw, bits, test_crc, &sample) == 0);
    raw[14918] = 0xab;
    raw[14919] = 0xcd;
    assert(video_check_spi(raw, bits, test_crc, &sample) == SPI_BAD_TAIL);
    assert(sample.tail == 0xabcd);
    raw[14914] ^= 1;
    assert(video_check_spi(raw, bits, test_crc, &sample) == (SPI_BAD_TAIL | SPI_BAD_CRC));
    assert(sample.received == 0x12345679 && sample.calculated == 0x12345678);
    raw[14918] = raw[14919] = 0;
    assert(video_check_spi(raw, bits, test_crc, &sample) == SPI_BAD_CRC);
    assert(video_check_spi(NULL, bits - 1, NULL, &sample) == SPI_BAD_LENGTH);
    assert(sample.bits == bits - 1 && !sample.received && !sample.calculated && !sample.tail);
    assert(video_check_spi(NULL, bits + 32, NULL, &sample) == SPI_BAD_LENGTH);
}

int main(void) {
    check_spi();
    uint8_t data[14892 * 7], wire[14920] = {1, 4, 1, 0, 0, 0, 11, 0, 0, 0, 0x34, 0x3a};
    int32_t code;
    wire[1] = 5;
    wire[14] = 0xff;
    wire[15] = 5;
    memset(wire + 18, 0xff, 4);
    assert(video_error(wire, &code) == 5 && code == -1);
    wire[1] = 4;
    assert(!video_error(wire, &code));
    size_t len = fread(data, 1, sizeof data, stdin);
    if (!len || getchar() != EOF)
        return 1;
    video_t state = {.mac = {2, 3, 4, 5, 6, 7}, .session = 1, .rtp_seq = {65535, 65535}};
    uint8_t *foot = wire + 14 + 14892;
    for (int side = 0; side < 2; side++) {
        memcpy(foot + 4, side ? "AV4B" : "AV4T", 4);
        foot[3] = (len + 14891) / 14892;
        for (size_t off = 0; off < len; off += 14892) {
            size_t n = len - off < 14892 ? len - off : 14892;
            memcpy(wire + 14, data + off, n);
            foot[0] = n;
            foot[1] = n >> 8;
            foot[2] = off / 14892;
            if (!video_feed(&state, wire, emit))
                return 2;
        }
    }
    return 0;
}
