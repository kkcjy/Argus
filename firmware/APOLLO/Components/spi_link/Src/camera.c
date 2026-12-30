/* Argus: send VD55G1 frames over Apollo SPI. AV4 halves share one capture timestamp. */
#include "board_sensor.h"
#if FEATURE_VD55G1
#include "board_csi.h"
#include "board_bus.h"
#include "cmsis_os2.h"
#include "dcmipp.h"
#include "camera_retry.h"
#include "dpt_codec.h"
#include "frame_stream.h"
#include "i2c.h"
#include "spi.h"
#include "vd55g1_stm32.h"
#include <string.h>

#ifndef APOLLO_VIDEO
#define APOLLO_VIDEO 0
#endif
#if APOLLO_VIDEO
#if APOLLO_H264
#include "apollo_h264.h"
__asm__(".ident \"ApolloAVC=804x704\"");
__asm__(".ident \"ApolloVideo=H264\"");
#else
#include "y8_preview.h"
__asm__(".ident \"ApolloVideo=Y8\"");
#endif
#define PREVIEW_PERIOD_MS 50U
#endif

#define WIDTH 804U
#define HEIGHT 704U
#define STRIDE 832U
#define TILE_ROWS 18U
#define TILE_COUNT ((HEIGHT + TILE_ROWS - 1U) / TILE_ROWS)
/* No MISO on Power Deck. Leave time for C6 USB output between tiles. */
#ifndef CAMERA_TILE_PERIOD_MS
#define CAMERA_TILE_PERIOD_MS 30U
#endif
_Static_assert(4U + WIDTH * TILE_ROWS <= DPT_PAYLOAD_SIZE, "tile too large");
_Static_assert(STRIDE == ((WIDTH + 31U) & ~31U), "Pipe1 pitch mismatch");

#if APOLLO_H264
_Static_assert(AVC_WIDTH == WIDTH && 2 * AVC_HALF == HEIGHT && AVC_PITCH == STRIDE,
               "VENC strips must cover the complete snapshot");
#endif
static uint8_t image[HEIGHT][STRIDE] __attribute__((aligned(32)));
static uint8_t payload[DPT_PAYLOAD_SIZE];
static uint8_t wire[DPT_WIRE_SIZE] __attribute__((aligned(32)));
static board_spi_t bus;
static spi_link_t link;
static frame_stream_t stream;
static frame_meta_t meta = { .format = Y8_TILE_FORMAT };

/* SPI5 belongs to this task. Keep the existing link mutex and statistics
 * across peripheral resets. Do not send until clock and SCK checks pass. */
static int reset_spi(void)
{
    if (hspi5.Instance == SPI5 && hspi5.State != HAL_SPI_STATE_RESET &&
        HAL_SPI_DeInit(&hspi5) != HAL_OK) return -1;
    __HAL_RCC_SPI5_FORCE_RESET();
    __DSB();
    __HAL_RCC_SPI5_RELEASE_RESET();
    if (MX_SPI5_Init() != HAL_OK) return -2;
    return board_spi_init(&bus);
}

static int camera_board_init(void)
{
    __HAL_RCC_GPIOC_CLK_ENABLE();
    __HAL_RCC_GPIOE_CLK_ENABLE();
    HAL_GPIO_ConfigPinAttributes(GPIOA, GPIO_PIN_1 | GPIO_PIN_8, GPIO_PIN_SEC | GPIO_PIN_NPRIV);
    HAL_GPIO_ConfigPinAttributes(GPIOC, GPIO_PIN_1, GPIO_PIN_SEC | GPIO_PIN_NPRIV);
    HAL_GPIO_ConfigPinAttributes(GPIOE, GPIO_PIN_5, GPIO_PIN_SEC | GPIO_PIN_NPRIV);
    GPIO_InitTypeDef reset = { .Pin = GPIO_PIN_1, .Mode = GPIO_MODE_OUTPUT_PP,
                               .Pull = GPIO_NOPULL, .Speed = GPIO_SPEED_FREQ_LOW };
    HAL_GPIO_WritePin(GPIOA, GPIO_PIN_1, GPIO_PIN_RESET);
    HAL_GPIO_Init(GPIOA, &reset);
    (void)board_csi_select(BOARD_SENSOR_CAM0);

    /* Keep the existing FSBL usable. MCO1 routes the 48 MHz HSE to PA8. */
    RCC_OscInitTypeDef osc = {0};
    osc.OscillatorType = RCC_OSCILLATORTYPE_HSE;
    osc.HSEState = RCC_HSE_ON;
    if (HAL_RCC_OscConfig(&osc) != HAL_OK) return -1;
    HAL_RCC_MCOConfig(RCC_MCO1, RCC_MCO1SOURCE_HSE, RCC_MCODIV_4);
    return MX_I2C1_Init() == HAL_OK ? 0 : -2;
}

/* Owned by camera_task. Keep the original fault across a bounded retry.
 * Bits 31/30 indicate a retry and a snapshot timeout respectively. */
static uint32_t retry_cause;
static unsigned cleanup_failed;
static int stream_requested;

static void shutdown_capture(void)
{
    if (!(cleanup_failed & 1U) &&
        hdcmipp.PipeState[DCMIPP_PIPE1] != HAL_DCMIPP_PIPE_STATE_RESET &&
        vd55g1_stm32_pipe_stop()) cleanup_failed |= 1U;
    if (stream_requested && vd55g1_stm32_stop()) cleanup_failed |= 2U;
    stream_requested = 0;
    if (vd55g1_stm32_deinit()) cleanup_failed |= 4U;
    if (hdcmipp.State != HAL_DCMIPP_STATE_RESET &&
        HAL_DCMIPP_DeInit(&hdcmipp) != HAL_OK) cleanup_failed |= 8U;
    HAL_GPIO_WritePin(board_reset_port(cam0), board_reset_pin(cam0), GPIO_PIN_RESET);
}

static void report_error(uint8_t stage, int32_t code)
{
    memset(payload, 0, sizeof(payload));
    payload[0] = 0xff;
    payload[1] = stage;
    memcpy(payload + 4, &code, sizeof(code));
    uint32_t diag[10] = {0};
    const uint32_t mask = __get_PRIMASK();
    __disable_irq();
    uint32_t errors = hdcmipp.ErrorCode;
    uint32_t sr0 = 0;
    if (__HAL_RCC_CSI_IS_CLK_ENABLED()) {
        sr0 = CSI->SR0;
        diag[0] = dcmipp_first_sr1 ? dcmipp_first_sr1 : CSI->SR1;
        diag[1] = CSI->IER0;
        diag[2] = CSI->IER1;
    }
    __set_PRIMASK(mask);
    memcpy(payload + 8, &errors, sizeof(errors));
    memcpy(payload + 12, &sr0, sizeof(sr0));
    meta.timestamp_ms = HAL_GetTick();

    /* Stop DMA before touching the image again. A failed stop must not
     * leave the next init dependent on the state of a previous stream. */
    if ((stage >= 2 && stage <= 6) || stage == 8 || stage == 10) {
        shutdown_capture();
        if (stage != 8) diag[3] = vd55g1_stm32_bus_fault(&diag[4]);
    }
    diag[5] = retry_cause;
    diag[6] = cleanup_failed;
    diag[7] = meta.sequence;
    diag[8] = link.stats.sent;
    diag[9] = link.stats.failed;
    memcpy(payload + 16, "G1D1", 4);
    memcpy(payload + 20, diag, sizeof diag);
    /* Allow the slave to requeue after a failed video transaction. */
    if (stage == 6) {
        while (reset_spi()) osDelay(osKernelGetTickFreq());
        osDelay((CAMERA_TILE_PERIOD_MS * osKernelGetTickFreq() + 999U) / 1000U);
    }
    if (frame_stream_send(&stream, payload, sizeof(payload), &meta)) {
        while (reset_spi()) osDelay(osKernelGetTickFreq());
        osDelay((CAMERA_TILE_PERIOD_MS * osKernelGetTickFreq() + 999U) / 1000U);
        (void)frame_stream_send(&stream, payload, sizeof(payload), &meta);
    }
    osDelay(osKernelGetTickFreq() / 4U + 1U);
}

#if APOLLO_VIDEO
#if APOLLO_H264
/* Keep format 4 for existing C6 bridges. A trailer identifies each piece of
 * the Annex B access unit, including SPS/PPS on every IDR. */
static int send_avc(const uint8_t *data, unsigned length, unsigned half, uint32_t *last_send, int have_sent)
{
    const unsigned chunk = DPT_PAYLOAD_SIZE - 8U;
    const unsigned count = (length + chunk - 1U) / chunk;
    frame_meta_t preview = meta;
    preview.format = Y8_FORMAT;
    for (unsigned i = 0; i < count; ++i) {
        unsigned n = length < chunk ? length : chunk;
        memcpy(payload, data, n);
        memset(payload + n, 0, chunk - n);
        payload[chunk] = (uint8_t)n;
        payload[chunk + 1] = (uint8_t)(n >> 8);
        payload[chunk + 2] = i;
        payload[chunk + 3] = count;
        memcpy(payload + chunk + 4, half ? "AV4B" : "AV4T", 4);
        if (i || have_sent) {
            const uint32_t period = (CAMERA_TILE_PERIOD_MS * osKernelGetTickFreq() + 999U) / 1000U;
            uint32_t elapsed = osKernelGetTickCount() - *last_send;
            if (elapsed < period) osDelay(period - elapsed);
        }
        *last_send = osKernelGetTickCount();
        int rc = frame_stream_send(&stream, payload, sizeof(payload), &preview);
        if (rc) return rc;
        data += n;
        length -= n;
    }
    return 0;
}
#else
static int send_image(void)
{
    /* One independently decodable image per existing format-4 packet.
     * Keep meta.format at 5 for stage error reports. */
    frame_meta_t preview = meta;
    preview.format = Y8_FORMAT;
    /* Payload is independent of the DMA buffer while SPI is active. */
    return frame_stream_send(&stream, payload, sizeof(payload), &preview);
}
#endif
#else
static int send_image(void)
{
    for (unsigned i = 0; i < TILE_COUNT; ++i) {
#ifndef CAMERA_TILE_INTERVAL_MS
        uint32_t start = osKernelGetTickCount();
#endif
        const unsigned first = i * TILE_ROWS;
        const unsigned left = HEIGHT - first;
        const unsigned rows = left < TILE_ROWS ? left : TILE_ROWS;
        memset(payload, 0, sizeof(payload));
        payload[0] = i;
        payload[1] = TILE_COUNT;
        payload[2] = rows;
        for (unsigned j = 0; j < rows; ++j) {
            memcpy(payload + 4U + j * WIDTH, image[first + j], WIDTH);
        }
        int rc = frame_stream_send(&stream, payload, sizeof(payload), &meta);
        if (rc) return rc;
#ifdef CAMERA_TILE_INTERVAL_MS
        /* Preserve the legacy post-transfer delay override. */
        osDelay((CAMERA_TILE_INTERVAL_MS * osKernelGetTickFreq() + 999U) / 1000U);
#else
        /* Count encoding and blocking SPI time toward the period. Never
         * burst to catch up if a transfer exceeds its budget. */
        uint32_t period = (CAMERA_TILE_PERIOD_MS * osKernelGetTickFreq() + 999U) / 1000U;
        uint32_t elapsed = osKernelGetTickCount() - start;
        osDelay(elapsed < period ? period - elapsed : 1U);
#endif
    }
    return 0;
}

#endif

void camera_task(void *argument)
{
    (void)argument;
    while (reset_spi() || spi_link_init(&link, &bus)) osDelay(osKernelGetTickFreq());
    while (spi_link_start(&link)) osDelay(osKernelGetTickFreq());
    if (frame_stream_init(&stream, &link, &g_dpt_codec, NULL, wire, sizeof(wire), sizeof(payload)))
        Error_Handler(); /* Static buffer size or codec configuration error. */
    int board_rc;
    while ((board_rc = camera_board_init()) != 0) report_error(1, board_rc);
#if APOLLO_H264
    int restart_encoder = 1;
#endif
    unsigned failed_starts = 0;
    for (;;) {
#if APOLLO_H264
        if (restart_encoder) {
            int venc_rc = apollo_h264_init();
            if (venc_rc) { report_error(9, venc_rc); continue; }
            restart_encoder = 0;
        }
#endif
        /* VD55G1_Init already pulses reset. After three attempts without
         * a full frame, also reset the control bus and reselect the CSI mux. */
        retry_cause = 0;
        if (failed_starts >= 3 || cleanup_failed) {
            HAL_GPIO_WritePin(board_reset_port(cam0), board_reset_pin(cam0), GPIO_PIN_RESET);
            cleanup_failed = HAL_I2C_DeInit(board_bus_i2c_port(cam0)) == HAL_OK ? 0U : 16U;
            __HAL_RCC_I2C1_FORCE_RESET();
            __HAL_RCC_I2C1_RELEASE_RESET();
            osDelay((board_reset_pulse_ms(cam0) * osKernelGetTickFreq() + 999U) / 1000U);
            board_rc = camera_board_init();
            if (board_rc) {
                /* DeInit may have cleared cleanup_failed. Keep board init
                 * mandatory until the bus is usable again. */
                failed_starts = 3;
                report_error(1, board_rc);
                continue;
            }
            cleanup_failed = 0;
            failed_starts = 0;
        }
        ++failed_starts;
        if (HAL_GPIO_ReadPin(board_csi_mux_port(cam0), board_csi_mux_pin(cam0)) !=
            board_csi_mux_level(cam0)) {
            report_error(7, -1);
            continue;
        }
        if (hdcmipp.State == HAL_DCMIPP_STATE_RESET) {
            MX_DCMIPP_Init();
            if (hdcmipp.State == HAL_DCMIPP_STATE_RESET) {
                report_error(8, HAL_ERROR);
                continue;
            }
        }
        int rc = vd55g1_stm32_init(0, VD55G1_STM32_RES_FULL_804_704, 30, VD55G1_STM32_FLIP_NONE);
        if (rc) {
            report_error(2, rc);
            continue;
        }
        /* Sensor reset can latch a D-PHY control error while the data lane
         * changes state. Re-arm CSI in standby, before requesting any frame.
         * Keep all errors raised during streaming visible to the frame check. */
        rc = DCMIPP_ReinitCSI();
        if (rc != HAL_OK) {
            report_error(8, rc);
            continue;
        }
        vd55g1_stm32_set_resume_enabled(1);
        vd55g1_stm32_set_stop_poll_ms(2);
        int started = 0;
        enum snapshot_phase phase = SNAP_FIRST;
#if APOLLO_VIDEO
        uint32_t last_send = 0;
        int have_sent = 0;
#endif
        for (;;) {
#if APOLLO_VIDEO
            if (phase != SNAP_RUNNING)
#endif
            {
                SCB_CleanInvalidateDCache_by_Addr((uint32_t *)image, sizeof(image));
                rc = vd55g1_stm32_pipe_start(&image[0][0], STRIDE, WIDTH, HEIGHT);
                if (rc) { report_error(3, rc); break; }
            }
            if (!started) {
                stream_requested = 1;
                rc = vd55g1_stm32_start();
                if (rc) { report_error(4, rc); break; }
                started = 1;
            }
            const uint32_t begin = HAL_GetTick();
            while (!vd55g1_stm32_take_frame()) {
                if (HAL_GetTick() - begin >= 500U) { rc = -1; break; }
                osDelay(1);
            }
            const uint32_t packet_errors = DCMIPP_CSI_FLAG_SYNCERR | DCMIPP_CSI_FLAG_WDERR |
                DCMIPP_CSI_FLAG_SPKTERR | DCMIPP_CSI_FLAG_IDERR |
                DCMIPP_CSI_FLAG_ECCERR | DCMIPP_CSI_FLAG_CRCERR;
            /* A timed-out snapshot may still own the DMA buffer. Only
             * retry once, after stopping the pipe and VC successfully. */
            const uint32_t mask = __get_PRIMASK();
            __disable_irq();
            const uint32_t errors = hdcmipp.ErrorCode & ~HAL_DCMIPP_CSI_ERROR_CECC;
            const uint32_t packets = CSI->SR0 & packet_errors;
            __set_PRIMASK(mask);
            if (camera_can_retry(phase, rc, errors, packets)) {
                retry_cause = 0x80000000U | (rc ? 0x40000000U : 0U) | errors;
                if (rc && vd55g1_stm32_pipe_stop()) {
                    cleanup_failed |= 1U;
                    report_error(5, rc);
                    break;
                }
                const uint32_t primask = __get_PRIMASK();
                __disable_irq();
                if ((hdcmipp.ErrorCode & ~(HAL_DCMIPP_CSI_ERROR_DPHY_CTRL |
                                            HAL_DCMIPP_CSI_ERROR_CECC)) || (CSI->SR0 & packet_errors)) {
                    __set_PRIMASK(primask);
                    report_error(5, rc);
                    break;
                }
                hdcmipp.ErrorCode &= ~HAL_DCMIPP_CSI_ERROR_DPHY_CTRL;
                dcmipp_first_sr1 = 0;
                __HAL_DCMIPP_CSI_CLEAR_DPHY_FLAG(CSI, DCMIPP_CSI_FLAG_ECTRLDL0);
                __HAL_DCMIPP_CSI_DPHY_ENABLE_IT(CSI, DCMIPP_CSI_IT_ECTRLDL0);
                __set_PRIMASK(primask);
                phase = SNAP_RETRY;
                continue;
            }
            if (rc || errors || packets) {
                report_error(5, phase == SNAP_RETRY && !rc ? -2 : rc);
                break;
            }
            phase = SNAP_RUNNING;
            retry_cause = 0;
            meta.timestamp_ms = HAL_GetTick();
            ++meta.sequence;
            SCB_InvalidateDCache_by_Addr((uint32_t *)image, sizeof(image));
#if APOLLO_VIDEO
#if APOLLO_H264
            const uint8_t *access_unit;
            /* The two IDRs share one output buffer. Send the top before
             * encoding the bottom, and rearm DMA only after both reads. */
            int bytes = apollo_h264_encode(image, &access_unit);
            if (bytes <= 0) { restart_encoder = 1; report_error(10, bytes); break; }
            rc = send_avc(access_unit, (unsigned)bytes, 0, &last_send, have_sent);
            if (rc) { report_error(6, rc); break; }
            bytes = apollo_h264_encode(image + AVC_HALF, &access_unit);
            if (bytes <= 0) { restart_encoder = 1; report_error(10, bytes); break; }
#else
            y8_preview(payload, image);
            const uint32_t period = (PREVIEW_PERIOD_MS * osKernelGetTickFreq() + 999U) / 1000U;
            const uint32_t elapsed = osKernelGetTickCount() - last_send;
            if (have_sent && elapsed < period) osDelay(period - elapsed);
            last_send = osKernelGetTickCount();
#endif
            /* Snapshot memory is now free for DMA during the final send. */
            int arm_rc = vd55g1_stm32_pipe_start(&image[0][0], STRIDE, WIDTH, HEIGHT);
            have_sent = 1;
#endif
#if APOLLO_H264
            rc = send_avc(access_unit, (unsigned)bytes, 1, &last_send, 1);
#else
            rc = send_image();
#endif
            if (rc) { report_error(6, rc); break; }
            failed_starts = 0;
#if APOLLO_VIDEO
            if (arm_rc) { report_error(3, arm_rc); break; }
#endif
        }
    }
}
#endif
