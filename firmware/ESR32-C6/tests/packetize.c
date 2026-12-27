// Exercise the Argus SPI-to-RTP path with one Annex B access unit on stdin.
#include "video.h"
#include <stdio.h>
#include <string.h>

static bool emit(const uint8_t *p, size_t n) {
    if (n > 1200)
        return false;
    putchar(n >> 8);
    putchar(n & 255);
    return fwrite(p, 1, n, stdout) == n;
}

int main(void) {
    uint8_t data[14892 * 7], wire[14920] = {1, 4, 1, 0, 0, 0, 11, 0, 0, 0, 0x34, 0x3a};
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
