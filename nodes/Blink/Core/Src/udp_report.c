/**
 * udp_report.c - Send sensor readings to the Raspberry Pi over UDP (LwIP raw API)
 */
#include "udp_report.h"

#include "lwip/udp.h"
#include "lwip/pbuf.h"
#include "lwip/ip_addr.h"
#include "lwip/netif.h"
#include <string.h>

extern struct netif gnetif;          /* defined by CubeMX in LWIP/App/lwip.c */

static struct udp_pcb *s_pcb;
static ip_addr_t       s_dest;
static uint16_t        s_port;

int UdpReport_Init(const char *dest_ip, uint16_t dest_port)
{
    if (!ipaddr_aton(dest_ip, &s_dest))
        return -1;
    s_port = dest_port;

    s_pcb = udp_new();
    return s_pcb ? 0 : -1;
}

int UdpReport_NetworkReady(void)
{
    return netif_is_up(&gnetif)
        && netif_is_link_up(&gnetif)
        && !ip4_addr_isany(netif_ip4_addr(&gnetif));   /* DHCP has finished */
}

const char *UdpReport_LocalIP(void)
{
    return ip4addr_ntoa(netif_ip4_addr(&gnetif));
}

int UdpReport_Send(const void *data, uint16_t len)
{
    if (!s_pcb || !UdpReport_NetworkReady())
        return -1;

    struct pbuf *p = pbuf_alloc(PBUF_TRANSPORT, len, PBUF_RAM);
    if (!p)
        return -1;

    memcpy(p->payload, data, len);
    err_t err = udp_sendto(s_pcb, p, &s_dest, s_port);
    pbuf_free(p);                    /* udp_sendto does not take ownership */

    return (err == ERR_OK) ? 0 : -1;
}
