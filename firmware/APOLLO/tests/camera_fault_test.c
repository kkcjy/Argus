/* Host test. Link with Drivers/vd55g1/vd55g1.c. */
#include <assert.h>
#include <stdint.h>
#include <stdarg.h>
#include "vd55g1.h"
#define HAL_DCMIPP_CSI_ERROR_DPHY_CTRL 0x8000U
#include "camera_retry.h"

static int fail_error_read, diagnostics;
static void reset(VD55G1_Ctx_t *ctx, int value) { (void)ctx; (void)value; }
static void delay(VD55G1_Ctx_t *ctx, uint32_t ms) { (void)ctx; (void)ms; }

static int ready(VD55G1_Ctx_t *ctx, uint16_t addr, uint8_t *v)
{
    (void)ctx; (void)addr;
    *v = 1;
    return 0;
}

static int model_id(VD55G1_Ctx_t *ctx, uint16_t addr, uint32_t *v)
{
    (void)ctx; (void)addr; (void)v;
    return -7;
}

static int error_code(VD55G1_Ctx_t *ctx, uint16_t addr, uint16_t *v)
{
    (void)ctx; (void)addr;
    ++diagnostics;
    if (fail_error_read) return -1;
    *v = 0;
    return 0;
}

int main(void)
{
    for (fail_error_read = 0; fail_error_read <= 1; ++fail_error_read) {
        VD55G1_Ctx_t ctx = {.shutdown_pin = reset, .delay = delay, .read8 = ready,
                            .read16 = error_code, .read32 = model_id};
        VD55G1_Config_t cfg = {.frame_rate = 30, .resolution = VD55G1_RES_FULL_804_704};
        assert(VD55G1_Init(&ctx, &cfg) == -7);
    }
    assert(diagnostics == 2);
    assert(camera_can_retry(SNAP_FIRST, -1, 0, 0));
    assert(camera_can_retry(SNAP_FIRST, -1, 0x8000, 0));
    assert(camera_can_retry(SNAP_FIRST, 0, 0x8000, 0));
    assert(!camera_can_retry(SNAP_FIRST, 0, 0, 0));
    assert(!camera_can_retry(SNAP_FIRST, -1, 0x48000, 0));
    assert(!camera_can_retry(SNAP_FIRST, -1, 0x8000, 1));
    assert(!camera_can_retry(SNAP_RETRY, -1, 0x8000, 0));
    assert(!camera_can_retry(SNAP_RUNNING, -1, 0, 0));
    assert(camera_can_retry(SNAP_RUNNING, 0, 0x8000, 0));
    assert(!camera_can_retry(SNAP_RUNNING, -1, 0x8000, 0));
    assert(!camera_can_retry(SNAP_RUNNING, 0, 0x48000, 0));
    assert(!camera_can_retry(SNAP_RUNNING, 0, 0x8000, 1));
    return 0;
}
