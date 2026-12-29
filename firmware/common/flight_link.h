#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

// Bee UART2: AA sequence type length, little endian payload, CRC16/XMODEM (MSB first).
enum { BEE_STATE=1, BEE_FLAGS=3, BEE_STATUS=5, BEE_COMMAND=6 };
enum { FC_LOCKED=1, FC_CRTP=2, FC_FLYING=4, FC_ARMED=8, FC_CRASH=16,
       FC_LOW=32, FC_VALID=64, FC_FLOW=128, FC_OWNED=256, FC_CAN_ARM=512,
       FC_READ_ONLY=1024, FC_LANDING=2048, FC_LEGACY=4096 };
enum { KEEP, ARM, TAKEOFF, LAND, XP, XM, YP, YM, UP, DOWN, LEFT, RIGHT, DISARM, STOP };

typedef struct __attribute__((packed)) {
    uint8_t magic[4];
    uint32_t tick;
    uint16_t flags, mv, z;
    int16_t vx, vy, vz, yaw, rate, pitch, roll;
    uint32_t ack;
    uint8_t result;
    uint16_t crc;
} flight_status_t;

typedef struct __attribute__((packed)) {
    uint8_t magic[4];
    uint32_t tick, owner;
    uint8_t op;
    uint16_t crc;
} flight_cmd_t;

// Mesh and USB use AFT1/AFC1 and LE CRC. ID is AP MAC + big-endian RTP session.
#define FC_RECORD(type) struct __attribute__((packed)) { type body; uint8_t id[10], nonce[8], tag[32]; }
typedef FC_RECORD(flight_status_t) flight_report_t;
typedef FC_RECORD(flight_cmd_t) flight_request_t;
_Static_assert(sizeof(flight_report_t)==85 && sizeof(flight_request_t)==65, "Host ABI");

static inline uint16_t flight_crc(const void *buf, unsigned n) {
    const uint8_t *p = buf;
    uint16_t crc = 0;
    while (n--) {
        crc ^= *p++ << 8;
        for (int i=0; i<8; i++)
            crc = (crc << 1) ^ ((crc & 0x8000) ? 0x1021 : 0);
    }
    return crc;
}

static inline void flight_wrap(void *buf, unsigned size, uint8_t type, uint8_t seq) {
    uint8_t *p = buf;
    p[0] = 0xaa;
    p[1] = seq;
    p[2] = type;
    p[3] = size - 6;
    uint16_t crc = flight_crc(buf, size-2);
    p[size-2] = crc >> 8;
    p[size-1] = crc;
}

// Independent sliding windows tolerate noise and incomplete frames.
static inline bool flight_feed(void *buf, unsigned *used, unsigned size, uint8_t type, uint8_t byte) {
    uint8_t *p = buf;
    p[(*used)++] = byte;
    if (*used < size) return false;
    if (p[0] == 0xaa && p[2] == type && p[3] == size-6 &&
        flight_crc(buf, size-2) == (p[size-2]<<8 | p[size-1])) {
        *used = 0;
        return true;
    }
    memmove(p, p+1, --*used);
    return false;
}
