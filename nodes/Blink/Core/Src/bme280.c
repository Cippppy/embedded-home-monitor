/**
 * bme280.c - Minimal BME280 driver for STM32 HAL (I2C)
 */
#include "bme280.h"

/* Registers */
#define REG_CALIB_00    0x88    /* 0x88..0xA1: T and P calibration, H1 */
#define REG_CHIP_ID     0xD0
#define REG_RESET       0xE0
#define REG_CALIB_26    0xE1    /* 0xE1..0xE7: H2..H6 calibration */
#define REG_CTRL_HUM    0xF2
#define REG_STATUS      0xF3
#define REG_CTRL_MEAS   0xF4
#define REG_CONFIG      0xF5
#define REG_DATA        0xF7    /* 0xF7..0xFE: press, temp, hum */

#define CHIP_ID_BME280  0x60
#define RESET_CMD       0xB6
#define I2C_TIMEOUT_MS  100

static HAL_StatusTypeDef rd(BME280_t *d, uint8_t reg, uint8_t *buf, uint16_t len)
{
    return HAL_I2C_Mem_Read(d->hi2c, d->addr, reg, I2C_MEMADD_SIZE_8BIT,
                            buf, len, I2C_TIMEOUT_MS);
}

static HAL_StatusTypeDef wr(BME280_t *d, uint8_t reg, uint8_t val)
{
    return HAL_I2C_Mem_Write(d->hi2c, d->addr, reg, I2C_MEMADD_SIZE_8BIT,
                             &val, 1, I2C_TIMEOUT_MS);
}

#define U16(b, i)  ((uint16_t)((b)[(i) + 1] << 8 | (b)[i]))   /* little-endian */
#define S16(b, i)  ((int16_t)U16(b, i))

HAL_StatusTypeDef BME280_Init(BME280_t *dev, I2C_HandleTypeDef *hi2c, uint8_t addr7)
{
    uint8_t id, status, c[26], h[7];

    dev->hi2c = hi2c;
    dev->addr = (uint16_t)(addr7 << 1);

    if (rd(dev, REG_CHIP_ID, &id, 1) != HAL_OK || id != CHIP_ID_BME280)
        return HAL_ERROR;

    /* Soft reset, then wait for the calibration data to finish copying (im_update) */
    if (wr(dev, REG_RESET, RESET_CMD) != HAL_OK) return HAL_ERROR;
    HAL_Delay(5);
    do {
        if (rd(dev, REG_STATUS, &status, 1) != HAL_OK) return HAL_ERROR;
    } while (status & 0x01);

    /* Calibration */
    if (rd(dev, REG_CALIB_00, c, 26) != HAL_OK) return HAL_ERROR;
    if (rd(dev, REG_CALIB_26, h, 7)  != HAL_OK) return HAL_ERROR;

    dev->dig_T1 = U16(c, 0);   dev->dig_T2 = S16(c, 2);   dev->dig_T3 = S16(c, 4);
    dev->dig_P1 = U16(c, 6);   dev->dig_P2 = S16(c, 8);   dev->dig_P3 = S16(c, 10);
    dev->dig_P4 = S16(c, 12);  dev->dig_P5 = S16(c, 14);  dev->dig_P6 = S16(c, 16);
    dev->dig_P7 = S16(c, 18);  dev->dig_P8 = S16(c, 20);  dev->dig_P9 = S16(c, 22);
    dev->dig_H1 = c[25];                                   /* 0xA1 */
    dev->dig_H2 = S16(h, 0);                               /* 0xE1..0xE2 */
    dev->dig_H3 = h[2];                                    /* 0xE3 */
    dev->dig_H4 = (int16_t)(((int16_t)(int8_t)h[3] * 16) | (h[4] & 0x0F));   /* 0xE4, 0xE5[3:0] */
    dev->dig_H5 = (int16_t)(((int16_t)(int8_t)h[5] * 16) | (h[4] >> 4));     /* 0xE6, 0xE5[7:4] */
    dev->dig_H6 = (int8_t)h[6];                            /* 0xE7 */

    /* Configure (sensor is in sleep mode after reset, so config is accepted):
       - humidity oversampling x1 (only takes effect after writing ctrl_meas)
       - standby 125 ms between measurements, IIR filter off
       - temp x1, pressure x1, normal (continuous) mode                    */
    if (wr(dev, REG_CTRL_HUM,  0x01) != HAL_OK) return HAL_ERROR;
    if (wr(dev, REG_CONFIG,    0x40) != HAL_OK) return HAL_ERROR;
    if (wr(dev, REG_CTRL_MEAS, 0x27) != HAL_OK) return HAL_ERROR;

    HAL_Delay(20);  /* let the first measurement complete */
    return HAL_OK;
}

/* ---- Compensation (Bosch datasheet, integer versions) ---- */

static int32_t comp_temp(BME280_t *d, int32_t adc_T)
{
    int32_t var1 = ((((adc_T >> 3) - ((int32_t)d->dig_T1 << 1))) * (int32_t)d->dig_T2) >> 11;
    int32_t var2 = (((((adc_T >> 4) - (int32_t)d->dig_T1) *
                      ((adc_T >> 4) - (int32_t)d->dig_T1)) >> 12) * (int32_t)d->dig_T3) >> 14;
    d->t_fine = var1 + var2;
    return (d->t_fine * 5 + 128) >> 8;                  /* 0.01 °C */
}

static uint32_t comp_press(BME280_t *d, int32_t adc_P)
{
    int64_t var1 = (int64_t)d->t_fine - 128000;
    int64_t var2 = var1 * var1 * (int64_t)d->dig_P6;
    var2 += (var1 * (int64_t)d->dig_P5) << 17;
    var2 += (int64_t)d->dig_P4 << 35;
    var1 = ((var1 * var1 * (int64_t)d->dig_P3) >> 8) + ((var1 * (int64_t)d->dig_P2) << 12);
    var1 = ((((int64_t)1) << 47) + var1) * (int64_t)d->dig_P1 >> 33;
    if (var1 == 0) return 0;                            /* avoid divide by zero */

    int64_t p = 1048576 - adc_P;
    p = (((p << 31) - var2) * 3125) / var1;
    var1 = ((int64_t)d->dig_P9 * (p >> 13) * (p >> 13)) >> 25;
    var2 = ((int64_t)d->dig_P8 * p) >> 19;
    p = ((p + var1 + var2) >> 8) + ((int64_t)d->dig_P7 << 4);
    return (uint32_t)(p >> 8);                          /* Q24.8 -> Pa */
}

static uint32_t comp_hum(BME280_t *d, int32_t adc_H)
{
    int32_t v = d->t_fine - 76800;
    v = (((((adc_H << 14) - ((int32_t)d->dig_H4 << 20) - ((int32_t)d->dig_H5 * v)) +
           16384) >> 15) *
         (((((((v * (int32_t)d->dig_H6) >> 10) *
              (((v * (int32_t)d->dig_H3) >> 11) + 32768)) >> 10) + 2097152) *
           (int32_t)d->dig_H2 + 8192) >> 14));
    v -= ((((v >> 15) * (v >> 15)) >> 7) * (int32_t)d->dig_H1) >> 4;
    if (v < 0) v = 0;
    if (v > 419430400) v = 419430400;
    uint32_t h1024 = (uint32_t)(v >> 12);              /* %RH * 1024 */
    return (h1024 * 100 + 512) / 1024;                 /* 0.01 %RH */
}

HAL_StatusTypeDef BME280_Read(BME280_t *dev, BME280_Data_t *out)
{
    uint8_t b[8];
    if (rd(dev, REG_DATA, b, 8) != HAL_OK) return HAL_ERROR;

    int32_t adc_P = ((int32_t)b[0] << 12) | ((int32_t)b[1] << 4) | (b[2] >> 4);
    int32_t adc_T = ((int32_t)b[3] << 12) | ((int32_t)b[4] << 4) | (b[5] >> 4);
    int32_t adc_H = ((int32_t)b[6] << 8)  |  b[7];

    out->temp_c100  = comp_temp(dev, adc_T);   /* must run first: sets t_fine */
    out->press_pa   = comp_press(dev, adc_P);
    out->hum_pct100 = comp_hum(dev, adc_H);
    return HAL_OK;
}