/**
 * udp_report.h - Send sensor readings to the Raspberry Pi over UDP (LwIP raw API)
 *
 * Requires LwIP enabled in CubeMX (no RTOS, DHCP on) and MX_LWIP_Process()
 * called continuously from the main loop.
 */
#ifndef UDP_REPORT_H
#define UDP_REPORT_H

#include <stdint.h>

/* Create the UDP socket and set the destination (e.g. "192.168.1.50", 5005).
   Returns 0 on success, -1 on error (bad IP string or out of memory). */
int UdpReport_Init(const char *dest_ip, uint16_t dest_port);

/* 1 once the cable is plugged in and the router has given us an IP address. */
int UdpReport_NetworkReady(void);

/* Our IP address as a string (e.g. "192.168.1.73"), for printing. */
const char *UdpReport_LocalIP(void);

/* Send one datagram. Returns 0 on success, -1 on error. */
int UdpReport_Send(const void *data, uint16_t len);

#endif /* UDP_REPORT_H */
