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

#include "flight_link.h"
#include "freertos/queue.h"
#ifdef FC_RX
void flight_start(const uint8_t id[10], struct sockaddr_in peer);
#endif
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

static int from_usb(uint8_t *buffer) {
    uint8_t c, header[5];
    uint32_t crc;
    if (!read_exact(&c, 1) || c != 'R' || !read_exact(header, 5) || memcmp(header, "MU1", 3))
        return 0;
    unsigned n = header[3] | (header[4] << 8);
    if (!n || n > MAX_PKT || !read_exact(buffer, n) || !read_exact((uint8_t *)&crc, 4) ||
        crc != esp_rom_crc32_le(0, buffer, n)) {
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
static bool video_ready;
static int64_t spi_at;
static unsigned spi_fault;
static int32_t spi_code;
static spi_sample_t sample;
static unsigned spi_flags;
static bool camera_usb;

static uint32_t wire_crc(const uint8_t *data, size_t size) {
    return esp_rom_crc32_le(0, data, size);
}

// Local USB only, at most once per heartbeat. Never wait for a USB reader.
static void log_spi_fault(void) {
    char line[112];
    if (spi_flags & SPI_BAD_LENGTH)
        snprintf(line, sizeof line, "SPI flags=1 bits=%u tail=NA received=NA calculated=NA\n", sample.bits);
    else
        snprintf(line, sizeof line, "SPI flags=%u bits=%u tail=%04x received=%08x calculated=%08x\n",
                 spi_flags, sample.bits, sample.tail, (unsigned)sample.received, (unsigned)sample.calculated);
    usb_serial_jtag_write_bytes(line, strlen(line), 0);
}

// Format 5 carries two little-endian snapshots after the stage and code.
static void log_apollo_fault(const uint8_t *raw) {
    uint32_t errors, sr0;
    memcpy(&errors, raw + 22, sizeof errors);
    memcpy(&sr0, raw + 26, sizeof sr0);
    char line[256];
    snprintf(line, sizeof line, "Apollo stage=%u code=%d DCMIPP=%08x CSI_SR0=%08x\n",
             spi_fault, (int)spi_code, (unsigned)errors, (unsigned)sr0);
    if (!memcmp(raw + 30, "G1D1", 4)) {
        uint32_t d[10];
        memcpy(d, raw + 34, sizeof d);
        snprintf(line, sizeof line,
                 "Apollo stage=%u code=%d DCMIPP=%08x CSI_SR0=%08x SR1=%08x IER0=%08x IER1=%08x "
                 "i2c=%08x hal=%08x retry=%08x cleanup=%02x frames=%u tx=%u failed=%u\n",
                 spi_fault, (int)spi_code, (unsigned)errors, (unsigned)sr0,
                 (unsigned)d[0], (unsigned)d[1], (unsigned)d[2], (unsigned)d[3], (unsigned)d[4],
                 (unsigned)d[5], (unsigned)d[6], (unsigned)d[7], (unsigned)d[8], (unsigned)d[9]);
    }
    usb_serial_jtag_write_bytes(line, strlen(line), 0);
}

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
    if (camera_usb && spi_fault == 12 && esp_timer_get_time() - spi_at <= 2500000)
        log_spi_fault();
    if (!gateway) {
        unsigned previous = uplink.share;
        feedback();
        // A missing UDP reply alone must not trigger a scan on an associated relay.
        bool associated = esp_wifi_sta_get_ap_info(&ap) == ESP_OK;
        bool ready = associated && esp_mesh_lite_get_level() >= 2;
        int64_t now = esp_timer_get_time();
        unsigned jitter = esp_random() % 1000;
        bool retry;
        if (!strcmp(RM_MODE, "camera")) {
            esp_netif_t *sta = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
            esp_netif_ip_info_t ip;
            bool known = associated && sta && esp_netif_get_ip_info(sta, &ip) == ESP_OK;
            ready = ready && known && ip.ip.addr != 0 && esp_netif_is_netif_up(sta);
            retry = camera_retry(&uplink, associated, ready, now, jitter);
            // A scan alone can leave a leaf associated without a usable IP.
            if (retry && known && ip.ip.addr == 0)
                esp_wifi_disconnect();
        } else {
            retry = uplink_retry(&uplink, associated, now, jitter);
        }
        video_ready = ready;
        if (retry)
            esp_mesh_lite_connect();
        if (!ready)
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
    else {
        sendto(video_fd, msg, n, MSG_DONTWAIT, (struct sockaddr *)&video_dest, sizeof video_dest);
        // One diagnostic per heartbeat, never per video fragment.
        unsigned stage = !spi_at || esp_timer_get_time() - spi_at > 2500000 ? 11 : spi_fault;
        if (stage) {
            n = snprintf(msg, sizeof msg, "DIAG %02x%02x%02x%02x%02x%02x %u %d",
                         mac[0], mac[1], mac[2], mac[3], mac[4], mac[5], stage,
                         stage <= 10 ? (int)spi_code : stage == 12 ? (int)spi_flags : (int)spi_fault);
            sendto(video_fd, msg, n, MSG_DONTWAIT, (struct sockaddr *)&video_dest, sizeof video_dest);
        }
    }
}

static bool send_video(const uint8_t *p, size_t n) {
    ++attempted; // Count local send failures as pressure on the uplink too.
    if (sendto(video_fd, p, n, MSG_DONTWAIT, (struct sockaddr *)&video_dest, sizeof video_dest) != (int)n)
        return false;
    passed++;
    return true;
}

static QueueHandle_t requests;

// Gateway learns each aircraft's Mesh return address from its telemetry so a
// queued command can be sent immediately, without waiting for the next report.
typedef struct {
    uint8_t id[10];
    struct sockaddr_in addr;
    bool used;
} flight_peer_t;
static flight_peer_t peers[8];
static unsigned next_peer;

static bool peer_lookup(const uint8_t id[10], struct sockaddr_in *addr) {
    for (unsigned i = 0; i < sizeof peers / sizeof peers[0]; i++) {
        if (peers[i].used && !memcmp(peers[i].id, id, 10)) {
            *addr = peers[i].addr;
            return true;
        }
    }
    return false;
}

static void peer_learn(const uint8_t id[10], const struct sockaddr_in *addr) {
    for (unsigned i = 0; i < sizeof peers / sizeof peers[0]; i++) {
        if (peers[i].used && !memcmp(peers[i].id, id, 10)) {
            peers[i].addr = *addr;
            return;
        }
    }
    flight_peer_t *peer = &peers[next_peer++ % (sizeof peers / sizeof peers[0])];
    memcpy(peer->id, id, 10);
    peer->addr = *addr;
    peer->used = true;
}

static void commands(void *arg) {
    static uint8_t input[MAX_PKT];
    for (;;) {
        if (from_usb(input)==sizeof(flight_request_t) && !memcmp(input,"AFC1",4))
            xQueueOverwrite(requests,input);
    }
}

// Use the identity actually dequeued. A higher-priority USB task can
// overwrite the single slot between a peek and a receive.
static void forward_command(void) {
    flight_request_t request;
    struct sockaddr_in peer;
    if (xQueuePeek(requests, &request, 0) && peer_lookup(request.id, &peer) &&
        xQueueReceive(requests, &request, 0) && peer_lookup(request.id, &peer))
        sendto(video_fd, &request, sizeof request, MSG_DONTWAIT, (struct sockaddr *)&peer, sizeof peer);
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
    requests = xQueueCreate(1,sizeof(flight_request_t));
    ESP_ERROR_CHECK(requests && xTaskCreate(commands,"commands",3072,NULL,4,NULL)==pdPASS ? ESP_OK : ESP_FAIL);
    video_dest.sin_addr.s_addr = INADDR_ANY;
    ESP_ERROR_CHECK(bind(video_fd, (struct sockaddr *)&video_dest, sizeof video_dest) ? ESP_FAIL : ESP_OK);
    struct timeval timeout = {.tv_usec = 10000};
    ESP_ERROR_CHECK(setsockopt(video_fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout) ? ESP_FAIL : ESP_OK);
    for (;;) {
        report(true);
        forward_command();
        struct sockaddr_in from;
        socklen_t len = sizeof from;
        int n = recvfrom(video_fd, pkt, sizeof pkt, 0, (struct sockaddr *)&from, &len);
        if (n < 0)
            continue;
        if (n == sizeof(flight_report_t) && !memcmp(pkt,"AFT1",4)) {
            uint8_t *id = pkt + sizeof(flight_status_t);
            peer_learn(id,&from);
            forward_command();
            to_usb(pkt,n);
        } else if (n == QUERY_SIZE && !memcmp(pkt, "AGQ1", 4)) {
            // Reply via the NAT mapping that carried the probe, not the AP MAC.
            uint8_t reply[REPLY_SIZE];
            gateway_feedback(pkt, reply);
            sendto(video_fd, reply, sizeof reply, MSG_DONTWAIT, (struct sockaddr *)&from, len);
        } else if (n <= MAX_PKT && n >= 5 && (!memcmp(pkt, "STAT ", 5) || !memcmp(pkt, "DIAG ", 5))) {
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
#ifdef FC_RX
    if (live) flight_start(uplink.id,video_dest);
#endif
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
    // Swap ownership before CRC, packetization or network I/O. On low
    // memory keep the original three descriptors and requeue after use.
    uint8_t *spare = live ? heap_caps_malloc(14924, MALLOC_CAP_DMA) : NULL;
    for (;;) {
        spi_slave_transaction_t *t;
        if (live)
            report(false);
        esp_err_t err = spi_slave_get_trans_result(SPI2_HOST, &t, pdMS_TO_TICKS(200));
        if (err == ESP_ERR_TIMEOUT)
            continue;
        ESP_ERROR_CHECK(err);
        uint8_t *raw = t->rx_buffer;
        unsigned bits = t->trans_len;
        if (spare) {
            t->rx_buffer = spare;
            ESP_ERROR_CHECK(spi_slave_queue_trans(SPI2_HOST, t, portMAX_DELAY));
            spare = raw;
        }
        spi_at = esp_timer_get_time();
        spi_fault = 0;
        spi_flags = video_check_spi(raw, bits, wire_crc, &sample);
        if (spi_flags) {
            spi_fault = 12;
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
        } else if ((spi_fault = video_error(raw, &spi_code)) != 0) {
            if (camera_usb)
                log_apollo_fault(raw);
            drops++;
        } else if (!video_ready || esp_mesh_lite_get_level() < 2 ||
                   (uplink_admit(&uplink, raw) && !video_feed(&state, raw, send_video))) {
            drops++;
        }
        if (!spare)
            ESP_ERROR_CHECK(spi_slave_queue_trans(SPI2_HOST, t, portMAX_DELAY));
    }
}

void app_main(void) {
    bool gateway = !strcmp(RM_MODE, "gateway");
    bool debug = !strcmp(RM_MODE, "debug");
    if (!strcmp(RM_MODE, "camera")) {
        usb_serial_jtag_driver_config_t usb = {.rx_buffer_size = 256, .tx_buffer_size = 512};
        camera_usb = usb_serial_jtag_driver_install(&usb) == ESP_OK;
    }
    if (gateway || debug) {
        usb_serial_jtag_driver_config_t usb = {.rx_buffer_size = 16384, .tx_buffer_size = 24576};
        ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&usb));
    }
    if (debug) {
        while (from_usb(pkt) != 5 || memcmp(pkt, "BOOT\0", 5))
            continue;
        capture(false);
        return;
    }
    mesh(gateway);
    bridge(gateway);
}
