#ifndef CAMERA_RETRY_H
#define CAMERA_RETRY_H

#include <stdint.h>

/* A fresh stream starts at FIRST. Never retry an already retried frame
 * or a frame with packet corruption, sync loss or multiple line faults. */
enum snapshot_phase { SNAP_FIRST, SNAP_RETRY, SNAP_RUNNING };

static inline int camera_can_retry(enum snapshot_phase phase, int timed_out,
                                   uint32_t errors, uint32_t packets)
{
    /* During streaming discard only a completed snapshot with an isolated
     * control fault. A timeout may still have DMA in progress. */
    if (phase == SNAP_RUNNING)
        return !timed_out && !packets && errors == HAL_DCMIPP_CSI_ERROR_DPHY_CTRL;
    return phase == SNAP_FIRST && !packets &&
           (errors == HAL_DCMIPP_CSI_ERROR_DPHY_CTRL || (timed_out && !errors));
}
#endif
