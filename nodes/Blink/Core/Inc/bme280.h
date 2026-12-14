/**
 * bme280.h - Minimal BME280 driver for STM32 HAL (I2C)
 *
 * Integer-only (no float needed for printf). Compensation formulas are the
 * integer versions from the Bosch BME280 datasheet.
 *
 * Usage:
 *   BME280_t bme;
 *   if (BME280_Init(&bme, &hi2c1, BME280_ADDR_DEFAULT) == HAL_OK) {
 *       BME280_Data_t d;
 *       BME280_Read(&bme, &d);   // d.temp_c100, d.press_pa, d.hum_pct100
 *   }
 */
#ifndef BME280_H
#define BME280_H

#include "main.h"   /* pulls in the STM32 HAL */
#include <stdint.h>

/* 7-bit I2C addresses. Adafruit board defaults to 0x77 (SDO pulled high);
   tie SDO to GND for 0x76. */
#define BME280_ADDR_DEFAULT  0x77
#define BME280_ADDR_ALT      0x76

typedef struct {
    I2C_HandleTypeDef *hi2c;
    uint16_t addr;          /* 8-bit HAL address (7-bit << 1) */

    /* factory calibration, read once at init */
    uint16_t dig_T1; int16_t dig_T2, dig_T3;
    uint16_t dig_P1; int16_t dig_P2, dig_P3, dig_P4, dig_P5,
                             dig_P6, dig_P7, dig_P8, dig_P9;
    uint8_t  dig_H1; int16_t dig_H2; uint8_t dig_H3;
    int16_t  dig_H4, dig_H5; int8_t dig_H6;

    int32_t  t_fine;        /* shared between T, P and H compensation */
} BME280_t;

typedef struct {
    int32_t  temp_c100;     /* temperature in 0.01 °C   (2345  = 23.45 °C)   */
    uint32_t press_pa;      /* pressure in Pa           (101325 = 1013.25 hPa) */
    uint32_t hum_pct100;    /* humidity in 0.01 %RH     (4512  = 45.12 %)    */
} BME280_Data_t;

/* Resets the sensor, checks the chip ID, loads calibration and starts
   continuous measurement. Returns HAL_ERROR if no BME280 answers
   (a BMP280, chip ID 0x58, also fails: it has no humidity sensor). */
HAL_StatusTypeDef BME280_Init(BME280_t *dev, I2C_HandleTypeDef *hi2c, uint8_t addr7);

/* Reads the latest temperature, pressure and humidity. */
HAL_StatusTypeDef BME280_Read(BME280_t *dev, BME280_Data_t *out);

#endif /* BME280_H */