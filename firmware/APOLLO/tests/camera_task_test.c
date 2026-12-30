/* Run camera.c with simulated peripherals, a virtual tick and a stub encoder.
 * Each scenario starts in its own process. See run_camera_tests.sh. */
#include <stdint.h>
#include <stdlib.h>
#include <assert.h>
#include <stdio.h>
#include <string.h>
#define FEATURE_VD55G1 1
#define APOLLO_VIDEO 1
#define APOLLO_H264 1
#define AVC_WIDTH 804
#define AVC_HALF 352
#define AVC_PITCH 832
#define DPT_PAYLOAD_SIZE 14900
#define DPT_WIRE_SIZE 14920
#define Y8_FORMAT 4
#define Y8_TILE_FORMAT 5
typedef int board_spi_t, frame_stream_t;
typedef struct {
    struct {
        unsigned sent, failed;
    } stats;
} spi_link_t;
typedef struct {
    int format;
    unsigned sequence, timestamp_ms;
} frame_meta_t;
static struct {
    unsigned State, ErrorCode, PipeState[3];
} hdcmipp;
static struct {
    unsigned Instance, State;
} hspi5;
static struct {
    unsigned SR0, SR1, IER0, IER1;
} csi;
#define CSI (&csi)
static unsigned dcmipp_first_sr1;
enum fault {
    NORMAL,
    SPI_INIT,
    I2C_INIT,
    CSI_INIT,
    SENSOR_INIT,
    TIMEOUT_ONCE,
    STOP_FAIL,
    TIMEOUT_TWICE,
    SYNC_LOSS,
    SPI_TX,
    RUN_CTRL, RUN_REPEAT, RUN_PACKET, BOARD_RETRY
};
static enum fault mode;
static int spi, arms, stops, boards, starts, errors, tick, sent;
static uint8_t data[8];
#define HAL_OK 0
#define HAL_ERROR 1
#define SPI5 1
#define HAL_SPI_STATE_RESET 0
#define HAL_DCMIPP_STATE_RESET 0
#define HAL_DCMIPP_PIPE_STATE_RESET 0
#define DCMIPP_PIPE1 1
#define HAL_SPI_DeInit(...) 0
#define __HAL_RCC_SPI5_FORCE_RESET()
#define __HAL_RCC_SPI5_RELEASE_RESET()
#define __DSB()
#define MX_SPI5_Init() (++spi == 1 && mode == SPI_INIT)
#define board_spi_init(...) 0
#define __HAL_RCC_GPIOC_CLK_ENABLE()
#define __HAL_RCC_GPIOE_CLK_ENABLE()
#define HAL_GPIO_ConfigPinAttributes(...)
typedef struct {
    int Pin, Mode, Pull, Speed;
} GPIO_InitTypeDef;
#define GPIO_PIN_1 1
#define GPIO_MODE_OUTPUT_PP 1
#define GPIO_NOPULL 0
#define GPIO_SPEED_FREQ_LOW 0
#define HAL_GPIO_WritePin(...)
#define HAL_GPIO_Init(...)
#define board_csi_select(...) 0
typedef struct {
    int OscillatorType, HSEState;
} RCC_OscInitTypeDef;
#define RCC_OSCILLATORTYPE_HSE 1
#define RCC_HSE_ON 1
#define HAL_RCC_OscConfig(...) 0
#define HAL_RCC_MCOConfig(...)
#define MX_I2C1_Init() (++boards == 1 ? mode == I2C_INIT : boards == 2 && mode == BOARD_RETRY)
#define vd55g1_stm32_pipe_stop() (++stops == 1 && (mode == STOP_FAIL || mode == BOARD_RETRY))
#define vd55g1_stm32_stop() 0
#define vd55g1_stm32_deinit() 0
#define HAL_DCMIPP_DeInit(...) (memset(&hdcmipp, 0, sizeof hdcmipp), 0)
static unsigned masked;
#define __get_PRIMASK() masked
#define __set_PRIMASK(x) (masked = (x))
#define __disable_irq() (masked = 1)
#define __HAL_RCC_CSI_IS_CLK_ENABLED() hdcmipp.State
#define HAL_GetTick() ((unsigned)tick)
#define vd55g1_stm32_bus_fault(...) 0
#define osKernelGetTickFreq() 1000
#define osKernelGetTickCount() HAL_GetTick()
#define osDelay(n)                                                                                 \
    do {                                                                                           \
        assert(!masked);                                                                           \
        tick += (n);                                                                               \
        assert(tick < 10000);                                                                      \
    } while (0)
#define spi_link_init(...) 0
#define spi_link_start(...) 0
#define frame_stream_init(...) 0
#define Error_Handler() abort()
#define apollo_h264_init() 0
#define HAL_I2C_DeInit(...) 0
#define __HAL_RCC_I2C1_FORCE_RESET()
#define __HAL_RCC_I2C1_RELEASE_RESET()
#define board_reset_pulse_ms(...) 10
#define HAL_GPIO_ReadPin(...) 1
#define board_csi_mux_level(...) 1
#define MX_DCMIPP_Init() (hdcmipp.State = !(mode == CSI_INIT && !errors))
#define vd55g1_stm32_init(...) (mode == SENSOR_INIT && !errors)
#define DCMIPP_ReinitCSI() 0
#define vd55g1_stm32_set_resume_enabled(...)
#define vd55g1_stm32_set_stop_poll_ms(...)
#define SCB_CleanInvalidateDCache_by_Addr(...)
#define SCB_InvalidateDCache_by_Addr(...)
static int arm_snapshot(void) {
    hdcmipp.PipeState[1] = 1;
    ++arms;
    if (mode >= RUN_CTRL && mode <= BOARD_RETRY && starts == 1 &&
        (arms == 2 || (arms == 3 && mode == RUN_REPEAT))) {
        hdcmipp.ErrorCode = 0x8000;
        if (mode == RUN_PACKET || mode == BOARD_RETRY) csi.SR0 = 32;
    }
    return 0;
}
#define vd55g1_stm32_pipe_start(...) arm_snapshot()
static int start(void) {
    starts++;
    if (starts == 1 && mode >= TIMEOUT_ONCE && mode <= 8)
        hdcmipp.ErrorCode = mode == SYNC_LOSS ? 0x48000 : 0x8000;
    return 0;
}
#define vd55g1_stm32_start start
#define vd55g1_stm32_take_frame()                                                                  \
    (starts > 1 || mode < TIMEOUT_ONCE || mode > SYNC_LOSS || (mode == TIMEOUT_ONCE && arms > 1))
#define DCMIPP_CSI_FLAG_SYNCERR 1
#define DCMIPP_CSI_FLAG_WDERR 2
#define DCMIPP_CSI_FLAG_SPKTERR 4
#define DCMIPP_CSI_FLAG_IDERR 8
#define DCMIPP_CSI_FLAG_ECCERR 16
#define DCMIPP_CSI_FLAG_CRCERR 32
#define HAL_DCMIPP_CSI_ERROR_CECC 1
#define HAL_DCMIPP_CSI_ERROR_DPHY_CTRL 0x8000
#define __HAL_DCMIPP_CSI_CLEAR_DPHY_FLAG(...)
#define __HAL_DCMIPP_CSI_DPHY_ENABLE_IT(...)
#define apollo_h264_encode(a, b) (*(b) = data, 8)
// End the test after a top/bottom pair. Diagnostics must precede recovery.
static int send_packet(uint8_t *p, frame_meta_t *m) {
    assert(!masked);
    if (mode >= RUN_CTRL) {
        if (m->format == 5) {
            assert(sent == 2 && mode != RUN_CTRL);
            assert(p[1] == (errors ? 1 : 5));
            if (mode == RUN_REPEAT) assert(arms == 3 && (p[43] & 0x80));
            if (mode == RUN_PACKET) assert(arms == 2 && p[12] == 32);
            csi.SR0 = 0;
            ++errors;
            return 0;
        }
        assert(!memcmp(p + 14896, sent % 2 ? "AV4B" : "AV4T", 4));
        assert(m->sequence == 1 + sent / 2);
        if (++sent == 4) {
            assert(starts == (mode == RUN_CTRL ? 1 : 2));
            if (mode == RUN_CTRL) assert(arms == 4 && !stops && !errors);
            if (mode == BOARD_RETRY) assert(boards == 3 && errors == 2);
            printf("case %d passed\n", mode);
            exit(0);
        }
        return 0;
    }
    if (m->format == 5) {
        int stage[] = {0, 0, 1, 8, 2, 0, 5, 5, 5, 6};
        assert(errors == 0 && p[1] == stage[mode] && !memcmp(p + 16, "G1D1", 4));
        errors++;
        if (mode == STOP_FAIL)
            assert((p[44] & 1) && stops == 1);
        if (mode == TIMEOUT_TWICE)
            assert(arms == 2);
        if (mode == SYNC_LOSS)
            assert(arms == 1);
        return 0;
    }
    if (mode == SPI_TX && !errors)
        return -3;
    assert(!memcmp(p + 14896, sent ? "AV4B" : "AV4T", 4));
    if (++sent == 2) {
        assert(errors == (mode >= I2C_INIT && mode != TIMEOUT_ONCE));
        if (mode == TIMEOUT_ONCE)
            assert(starts == 1 && arms == 3 && stops == 1);
        if (mode == STOP_FAIL)
            assert(boards == 2);
        if (mode == SPI_TX || mode == SPI_INIT)
            assert(spi == 2);
        printf("case %d passed\n", mode);
        exit(0);
    }
    return 0;
}
#define frame_stream_send(a, p, n, m) send_packet(p, m)
#include "camera.c"
int main(int argc, char **argv) {
    assert(argc == 2);
    mode = atoi(argv[1]);
    assert(mode <= BOARD_RETRY);
    camera_task(NULL);
    return 1;
}
