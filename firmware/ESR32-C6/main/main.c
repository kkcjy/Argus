#include <stdio.h>
#include <string.h>
#include "driver/usb_serial_jtag.h"
#include "driver/spi_slave.h"
#include "esp_event.h"
#include "esp_mac.h"
#include "esp_wifi.h"
#include "esp_bridge.h"
#include "esp_bridge_config.h"
#include "esp_mesh_lite.h"
#include "esp_rom_crc.h"
#include "lwip/sockets.h"
#include "nvs_flash.h"
#include "esp_timer.h"
#include "lab_key.h"
#include "video.h"
#include "uplink.h"
#include "driver/gpio.h"
#include "esp_random.h"

#define MAX_PKT 1200
_Static_assert(sizeof(LAB_KEY) >= 9 && sizeof(LAB_KEY) <= 64, "LAB_KEY must be 8..63 bytes");
static uint8_t pkt[MAX_PKT + 1];
static uint8_t output[MAX_PKT + 10];
// Source: attempted includes send failures, passed counts successful sends.
// Gateway: passed counts received video packets before checking USB delivery.
static unsigned drops, passed, attempted;

static bool read_exact(uint8_t *p, size_t n) {
    while (n) {
        int got = usb_serial_jtag_read_bytes(p, n, pdMS_TO_TICKS(500));
        if (got <= 0)
            return false;
        p += got;
        n -= got;
    }
    return true;
}

static int from_usb(void) {
    uint8_t c, header[5];
    uint32_t crc;
    if (!read_exact(&c, 1) || c != 'R' || !read_exact(header, 5) || memcmp(header, "MU1", 3))
        return 0;
    unsigned n = header[3] | (header[4] << 8);
    if (!n || n > MAX_PKT || !read_exact(pkt, n) || !read_exact((uint8_t *)&crc, 4) ||
        crc != esp_rom_crc32_le(0, pkt, n)) {
        drops++;
        return 0;
    }
    return n;
}

static bool to_usb(const void *p, int n) {
    memcpy(output, "RMU1", 4);
    output[4] = n;
    output[5] = n >> 8;
    memcpy(output + 6, p, n);
    uint32_t crc = esp_rom_crc32_le(0, p, n);
    memcpy(output + 6 + n, &crc, 4);
    if (usb_serial_jtag_write_bytes(output, n + 10, pdMS_TO_TICKS(50)) != n + 10) {
        drops++;
        return false;
    }
    return true;
}

static uint8_t mac[6];
static void mesh(bool gateway) {
    ESP_ERROR_CHECK(nvs_flash_init());
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_bridge_create_all_netif();
    // Only the UDP sink has a fixed subnet. Bridge handles child AP conflicts.
    if (gateway) {
        esp_netif_ip_info_t ip = {
            .ip.addr = ESP_IP4TOADDR(192, 168, 101, 1),
            .gw.addr = ESP_IP4TOADDR(192, 168, 101, 1),
            .netmask.addr = ESP_IP4TOADDR(255, 255, 255, 0),
        };
        ESP_ERROR_CHECK(esp_bridge_netif_set_ip_info(esp_netif_get_handle_from_ifkey("WIFI_AP_DEF"),
                                                     &ip, false, false));
    }
    wifi_config_t sta = {0}, ap = {0};
    ESP_ERROR_CHECK(esp_bridge_wifi_set_config(WIFI_IF_STA, &sta));
    static char name[32];
    ESP_ERROR_CHECK(esp_wifi_get_mac(WIFI_IF_AP, mac));
    // Argus retains the deployed SSID prefix. The suffix comes from the AP MAC.
    snprintf(name, sizeof name, "MeshVision-%02x%02x%02x", mac[3], mac[4], mac[5]);
    ap.ap.ssid_len = strlen(name);
    memcpy(ap.ap.ssid, name, ap.ap.ssid_len);
    strcpy((char *)ap.ap.password, LAB_KEY);
    ap.ap.channel = 6;
    ap.ap.max_connection = BRIDGE_SOFTAP_MAX_CONNECT_NUMBER;
    ap.ap.authmode = WIFI_AUTH_WPA2_PSK;
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &ap));
    esp_mesh_lite_config_t cfg = ESP_MESH_LITE_DEFAULT_INIT();
    cfg.softap_ssid = name;
    cfg.softap_password = LAB_KEY;
    cfg.join_mesh_ignore_router_status = true;
    cfg.join_mesh_without_configured_wifi = !gateway;
    // All relay boards may originate video and accept children. Mesh-Lite selects the parent.
    cfg.leaf_node = !strcmp(RM_MODE, "camera");
    esp_mesh_lite_init(&cfg);
    ESP_ERROR_CHECK(esp_mesh_lite_set_softap_info(name, LAB_KEY));
    if (!gateway)
        ESP_ERROR_CHECK(esp_mesh_lite_set_disallowed_level(1));
    else
        ESP_ERROR_CHECK(esp_mesh_lite_set_allowed_level(1));
    esp_mesh_lite_start();
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
}

static void capture(bool live);
static int video_fd;
static struct sockaddr_in video_dest;
static int64_t report_at;
static uplink_t uplink;

static void feedback(void) {
    uint8_t reply[REPLY_SIZE + 1];
    struct sockaddr_in from;
    // Bound work per SPI poll even when several replies are queued.
    for (unsigned i = 0; i < 4; ++i) {
        socklen_t len = sizeof from;
        int n = recvfrom(video_fd, reply, sizeof reply, MSG_DONTWAIT, (struct sockaddr *)&from, &len);
        if (n < 0)
            break;
        if (n == REPLY_SIZE && from.sin_addr.s_addr == video_dest.sin_addr.s_addr &&
            from.sin_port == video_dest.sin_port)
            uplink_feedback(&uplink, reply, esp_timer_get_time());
    }
}

static void report(bool gateway) {
    if (esp_timer_get_time() < report_at)
        return;
    report_at = esp_timer_get_time() + 1000000;
    wifi_ap_record_t ap = {0};
    if (!gateway) {
        unsigned previous = uplink.share;
        feedback();
        // A missing UDP reply alone must not trigger a scan on an associated relay.
        bool associated = esp_wifi_sta_get_ap_info(&ap) == ESP_OK;
        if (uplink_retry(&uplink, associated, esp_timer_get_time(), esp_random() % 1000))
            esp_mesh_lite_connect();
        if (!associated || esp_mesh_lite_get_level() < 2)
            return;
        uint8_t query[QUERY_SIZE];
        uplink_query(&uplink, attempted, esp_timer_get_time(), query);
        if (previous != uplink.share)
            printf("Argus video share %u/8, level %u, RSSI %d\n", uplink.share,
                   (unsigned)esp_mesh_lite_get_level(), ap.rssi);
        sendto(video_fd, query, sizeof query, MSG_DONTWAIT, (struct sockaddr *)&video_dest, sizeof video_dest);
    }
    char msg[128];
    int n = snprintf(msg, sizeof msg, "STAT %02x%02x%02x%02x%02x%02x %s %u "
                     "%02x%02x%02x%02x%02x%02x %d %u %u",
                     mac[0], mac[1], mac[2], mac[3], mac[4], mac[5], RM_MODE,
                     (unsigned)esp_mesh_lite_get_level(), ap.bssid[0], ap.bssid[1],
                     ap.bssid[2], ap.bssid[3], ap.bssid[4], ap.bssid[5],
                     ap.rssi, passed, drops);
    if (gateway)
        to_usb(msg, n);
    else
        sendto(video_fd, msg, n, 0, (struct sockaddr *)&video_dest, sizeof video_dest);
}

static bool send_video(const uint8_t *p, size_t n) {
    ++attempted; // Count local send failures as pressure on the uplink too.
    if (sendto(video_fd, p, n, MSG_DONTWAIT, (struct sockaddr *)&video_dest, sizeof video_dest) != (int)n)
        return false;
    passed++;
    return true;
}

static void bridge(bool gateway) {
    video_fd = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    ESP_ERROR_CHECK(video_fd < 0 ? ESP_FAIL : ESP_OK);
    video_dest = (struct sockaddr_in){.sin_family = AF_INET, .sin_port = htons(5004),
                                    .sin_addr.s_addr = inet_addr("192.168.101.1")};
    if (!gateway) {
        // Mesh-Lite forwards child traffic regardless of SPI; camera is a leaf node.
        capture(true);
        return;
    }
    video_dest.sin_addr.s_addr = INADDR_ANY;
    ESP_ERROR_CHECK(bind(video_fd, (struct sockaddr *)&video_dest, sizeof video_dest) ? ESP_FAIL : ESP_OK);
    struct timeval timeout = {.tv_usec = 250000};
    ESP_ERROR_CHECK(setsockopt(video_fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout) ? ESP_FAIL : ESP_OK);
    for (;;) {
        report(true);
        struct sockaddr_in from;
        socklen_t len = sizeof from;
        int n = recvfrom(video_fd, pkt, sizeof pkt, 0, (struct sockaddr *)&from, &len);
        if (n < 0)
            continue;
        if (n == QUERY_SIZE && !memcmp(pkt, "AGQ1", 4)) {
            // Reply via the NAT mapping that carried the probe, not the AP MAC.
            uint8_t reply[REPLY_SIZE];
            gateway_feedback(pkt, reply);
            sendto(video_fd, reply, sizeof reply, MSG_DONTWAIT, (struct sockaddr *)&from, len);
        } else if (n <= MAX_PKT && n >= 5 && !memcmp(pkt, "STAT ", 5)) {
            to_usb(pkt, n);
        } else if (n > 28 && n <= MAX_PKT && pkt[0] == 0x90 && (pkt[1] & 127) == 96 &&
                   !memcmp(pkt + 12, "RM\0\3", 4)) {
            // USB acceptance is observable here. Only the host can verify complete frames.
            bool written = to_usb(pkt, n);
            gateway_video(pkt + 16, written);
            passed++;
        } else {
            drops++;
        }
    }
}

static void capture(bool live) {
    static video_t state;
    memcpy(state.mac, mac, sizeof mac);
    state.session = esp_random();
    uplink_init(&uplink, state.mac, state.session);
    state.rtp_seq[0] = esp_random();
    state.rtp_seq[1] = esp_random();
    spi_bus_config_t bus = {.mosi_io_num = 7,
                            .miso_io_num = -1,
                            .sclk_io_num = 6,
                            .quadwp_io_num = -1,
                            .quadhd_io_num = -1,
                            .max_transfer_sz = 14924,
                            .flags = SPICOMMON_BUSFLAG_GPIO_PINS};
    spi_slave_interface_config_t dev = {.spics_io_num = 4, .queue_size = 3, .mode = 0};
    ESP_ERROR_CHECK(spi_slave_initialize(SPI2_HOST, &bus, &dev, SPI_DMA_CH_AUTO));
    ESP_ERROR_CHECK(gpio_set_pull_mode(4, GPIO_PULLUP_ONLY));
    ESP_ERROR_CHECK(gpio_set_pull_mode(6, GPIO_PULLDOWN_ONLY));
    ESP_ERROR_CHECK(gpio_set_pull_mode(7, GPIO_PULLDOWN_ONLY));
    static spi_slave_transaction_t trans[3];
    for (int i = 0; i < 3; i++) {
        trans[i].rx_buffer = heap_caps_malloc(14924, MALLOC_CAP_DMA);
        ESP_ERROR_CHECK(trans[i].rx_buffer ? ESP_OK : ESP_ERR_NO_MEM);
        trans[i].length = 14924 * 8;
        ESP_ERROR_CHECK(spi_slave_queue_trans(SPI2_HOST, &trans[i], portMAX_DELAY));
    }
    for (;;) {
        spi_slave_transaction_t *t;
        if (live)
            report(false);
        esp_err_t err = spi_slave_get_trans_result(SPI2_HOST, &t, pdMS_TO_TICKS(200));
        if (err == ESP_ERR_TIMEOUT)
            continue;
        ESP_ERROR_CHECK(err);
        uint8_t *raw = t->rx_buffer;
        uint32_t crc;
        memcpy(&crc, raw + 14914, 4);
        if (t->trans_len != 14920 * 8 || raw[14918] || raw[14919] ||
            crc != esp_rom_crc32_le(0, raw, 14914)) {
            drops++;
        } else if (!live) {
            for (int off = 0; off < 14918;) {
                int n = usb_serial_jtag_write_bytes(raw + off, 14918 - off, pdMS_TO_TICKS(100));
                if (n <= 0) {
                    drops++;
                    break;
                }
                off += n;
            }
        } else if (esp_mesh_lite_get_level() < 2 ||
                   (uplink_admit(&uplink, raw) && !video_feed(&state, raw, send_video))) {
            drops++;
        }
        ESP_ERROR_CHECK(spi_slave_queue_trans(SPI2_HOST, t, portMAX_DELAY));
    }
}

void app_main(void) {
    bool gateway = !strcmp(RM_MODE, "gateway");
    bool debug = !strcmp(RM_MODE, "debug");
    if (gateway || debug) {
        usb_serial_jtag_driver_config_t usb = {.rx_buffer_size = 16384, .tx_buffer_size = 24576};
        ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&usb));
    }
    if (debug) {
        while (from_usb() != 5 || memcmp(pkt, "BOOT\0", 5))
            continue;
        capture(false);
        return;
    }
    mesh(gateway);
    bridge(gateway);
}
