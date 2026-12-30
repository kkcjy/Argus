/* USER CODE BEGIN Header */
/**
  ******************************************************************************
  * @file    dcmipp.c
  * @brief   This file provides code for the configuration
  *          of the DCMIPP instances.
  ******************************************************************************
  * @attention
  *
  * Copyright (c) 2026 STMicroelectronics.
  * All rights reserved.
  *
  * This software is licensed under terms that can be found in the LICENSE file
  * in the root directory of this software component.
  * If no LICENSE file comes with this software, it is provided AS-IS.
  *
  ******************************************************************************
  */
/* USER CODE END Header */
/* Includes ------------------------------------------------------------------*/
#include "dcmipp.h"

/* USER CODE BEGIN 0 */

/* USER CODE END 0 */

DCMIPP_HandleTypeDef hdcmipp;
volatile uint32_t dcmipp_first_sr1;

/* DCMIPP init function */
static HAL_StatusTypeDef configure_dcmipp(void)
{

  /* USER CODE BEGIN DCMIPP_Init 0 */

  /* USER CODE END DCMIPP_Init 0 */

  DCMIPP_CSI_PIPE_ConfTypeDef pCSI_PipeConfig = {0};
  DCMIPP_CSI_ConfTypeDef pCSI_Config = {0};
  DCMIPP_PipeConfTypeDef pPipeConfig = {0};

  /* USER CODE BEGIN DCMIPP_Init 1 */

  /* USER CODE END DCMIPP_Init 1 */
  /* MSP has no return value. Fail before touching unclocked registers. */
  RCC_PeriphCLKInitTypeDef PeriphClkInitStruct = {0};
  PeriphClkInitStruct.PeriphClockSelection = RCC_PERIPHCLK_DCMIPP|RCC_PERIPHCLK_CSI;
  PeriphClkInitStruct.DcmippClockSelection = RCC_DCMIPPCLKSOURCE_IC17;
  PeriphClkInitStruct.ICSelection[RCC_IC17].ClockSelection = RCC_ICCLKSOURCE_PLL4;
  PeriphClkInitStruct.ICSelection[RCC_IC17].ClockDivider = 5;
  PeriphClkInitStruct.ICSelection[RCC_IC18].ClockSelection = RCC_ICCLKSOURCE_PLL4;
  /* CSI cfgclk 20MHz（RM0486 IC18 上限 20MHz）；PFCR.CCFR 用 ST HAL/Apollo_base 的 0x28 */
  PeriphClkInitStruct.ICSelection[RCC_IC18].ClockDivider = 80;
  if (HAL_RCCEx_PeriphCLKConfig(&PeriphClkInitStruct) != HAL_OK)
  {
    return HAL_ERROR;
  }
  hdcmipp.Instance = DCMIPP;
  if (HAL_DCMIPP_Init(&hdcmipp) != HAL_OK)
  {
    return HAL_ERROR;
  }

  /** Pipe 0 Config
  */
  pCSI_PipeConfig.DataTypeMode = DCMIPP_DTMODE_DTIDA;
  pCSI_PipeConfig.DataTypeIDA = DCMIPP_DT_RAW8;
  pCSI_PipeConfig.DataTypeIDB = 0;
  if (HAL_DCMIPP_CSI_PIPE_SetConfig(&hdcmipp, DCMIPP_PIPE0, &pCSI_PipeConfig) != HAL_OK)
  {
    return HAL_ERROR;
  }
  pCSI_Config.PHYBitrate = DCMIPP_CSI_PHY_BT_1000;
  pCSI_Config.DataLaneMapping = DCMIPP_CSI_PHYSICAL_DATA_LANES;
  pCSI_Config.NumberOfLanes = DCMIPP_CSI_ONE_DATA_LANE;
  if (HAL_DCMIPP_CSI_SetConfig(&hdcmipp, &pCSI_Config) != HAL_OK)
  {
    return HAL_ERROR;
  }
  pPipeConfig.FrameRate = DCMIPP_FRAME_RATE_ALL;
  pPipeConfig.PixelPipePitch = 112;
  pPipeConfig.PixelPackerFormat = DCMIPP_PIXEL_PACKER_FORMAT_MONO_Y8_G8_1;
  if (HAL_DCMIPP_PIPE_SetConfig(&hdcmipp, DCMIPP_PIPE0, &pPipeConfig) != HAL_OK)
  {
    return HAL_ERROR;
  }
  return HAL_DCMIPP_CSI_SetVCConfig(&hdcmipp, 0U, DCMIPP_CSI_DT_BPP8);
  /* USER CODE BEGIN DCMIPP_Init 2 */

  /* USER CODE END DCMIPP_Init 2 */

}

void MX_DCMIPP_Init(void)
{
  /* Preserve boot order. Leave the peripheral in RESET on failure so
     the camera task can retry after the sensor and clocks settle. */
  if (configure_dcmipp() != HAL_OK && hdcmipp.State != HAL_DCMIPP_STATE_RESET)
  {
    HAL_DCMIPP_DeInit(&hdcmipp);
  }
}

void HAL_DCMIPP_MspInit(DCMIPP_HandleTypeDef* dcmippHandle)
{

  if(dcmippHandle->Instance==DCMIPP)
  {
  /* USER CODE BEGIN DCMIPP_MspInit 0 */

  /* USER CODE END DCMIPP_MspInit 0 */

  /** Initializes the peripherals clock
  */
    /* DCMIPP clock enable */
    __HAL_RCC_DCMIPP_CLK_ENABLE();
    __HAL_RCC_DCMIPP_CLK_SLEEP_DISABLE();
    __HAL_RCC_DCMIPP_FORCE_RESET();
    __HAL_RCC_DCMIPP_RELEASE_RESET();
    __HAL_RCC_CSI_CLK_ENABLE();
    __HAL_RCC_CSI_CLK_SLEEP_DISABLE();
    __HAL_RCC_CSI_FORCE_RESET();
    __HAL_RCC_CSI_RELEASE_RESET();

    /* DCMIPP interrupt Init */
    dcmipp_first_sr1 = 0;
    HAL_NVIC_SetPriority(DCMIPP_IRQn, 0, 0);
    HAL_NVIC_EnableIRQ(DCMIPP_IRQn);
    HAL_NVIC_SetPriority(CSI_IRQn, 0, 0);
    HAL_NVIC_EnableIRQ(CSI_IRQn);
  /* USER CODE BEGIN DCMIPP_MspInit 1 */

  /* USER CODE END DCMIPP_MspInit 1 */
  }
}

void HAL_DCMIPP_MspDeInit(DCMIPP_HandleTypeDef* dcmippHandle)
{

  if(dcmippHandle->Instance==DCMIPP)
  {
  /* USER CODE BEGIN DCMIPP_MspDeInit 0 */

  /* USER CODE END DCMIPP_MspDeInit 0 */
    HAL_NVIC_DisableIRQ(DCMIPP_IRQn);
    HAL_NVIC_DisableIRQ(CSI_IRQn);
    __HAL_RCC_DCMIPP_FORCE_RESET();
    __HAL_RCC_CSI_FORCE_RESET();
    __DSB();
    __HAL_RCC_CSI_RELEASE_RESET();
    __HAL_RCC_DCMIPP_RELEASE_RESET();
    __DSB();
    HAL_NVIC_ClearPendingIRQ(DCMIPP_IRQn);
    HAL_NVIC_ClearPendingIRQ(CSI_IRQn);
    __HAL_RCC_CSI_CLK_DISABLE();
  /* USER CODE BEGIN DCMIPP_MspDeInit 1 */

  /* USER CODE END DCMIPP_MspDeInit 1 */
  }
}

/* USER CODE BEGIN 1 */
HAL_StatusTypeDef DCMIPP_ReinitCSI(void)
{
  const DCMIPP_CSI_ConfTypeDef config = {
    .PHYBitrate = DCMIPP_CSI_PHY_BT_1000,
    .DataLaneMapping = DCMIPP_CSI_PHYSICAL_DATA_LANES,
    .NumberOfLanes = DCMIPP_CSI_ONE_DATA_LANE,
  };
  HAL_StatusTypeDef ret;

  if (hdcmipp.PipeState[DCMIPP_PIPE0] != HAL_DCMIPP_PIPE_STATE_READY ||
      (hdcmipp.PipeState[DCMIPP_PIPE1] != HAL_DCMIPP_PIPE_STATE_READY &&
       hdcmipp.PipeState[DCMIPP_PIPE1] != HAL_DCMIPP_PIPE_STATE_RESET))
  {
    return HAL_BUSY;
  }
  if (hdcmipp.State != HAL_DCMIPP_STATE_READY &&
      hdcmipp.State != HAL_DCMIPP_STATE_ERROR)
  {
    return HAL_BUSY;
  }

  HAL_NVIC_DisableIRQ(CSI_IRQn);
  __HAL_RCC_CSI_FORCE_RESET();
  __DSB();
  __HAL_RCC_CSI_RELEASE_RESET();
  __DSB();
  HAL_NVIC_ClearPendingIRQ(CSI_IRQn);
  dcmipp_first_sr1 = 0;
  hdcmipp.ErrorCode = HAL_DCMIPP_ERROR_NONE;
  if (hdcmipp.State == HAL_DCMIPP_STATE_ERROR)
  {
    hdcmipp.State = HAL_DCMIPP_STATE_READY;
  }

  ret = HAL_DCMIPP_CSI_SetConfig(&hdcmipp, &config);
  if (ret == HAL_OK)
  {
    ret = HAL_DCMIPP_CSI_SetVCConfig(&hdcmipp, DCMIPP_VIRTUAL_CHANNEL0, DCMIPP_CSI_DT_BPP8);
  }
  if (ret == HAL_OK)
  {
    HAL_NVIC_EnableIRQ(CSI_IRQn);
  }
  return ret;
}
/* USER CODE END 1 */

