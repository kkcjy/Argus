#include "flight_link.h"
#ifdef FC_RX
#include "driver/uart.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "lwip/sockets.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static flight_report_t report;
static int fd;
static struct sockaddr_in dest;

#ifdef FC_TX
#include "flight_key.h"
#include "psa/crypto.h"
#define FC_ALG PSA_ALG_HMAC(PSA_ALG_SHA_256)
static psa_key_id_t signing;
typedef struct {
    uint32_t tick;
    uint8_t nonce[8];
    int64_t expires;
} challenge_t;
static challenge_t challenges[5];

static void authorize(void) {
    flight_request_t cmd;
    uint8_t data[sizeof cmd + 1];
    for (int i=0; i<4; i++) {
        int n = recv(fd,data,sizeof data,MSG_DONTWAIT);
        if (n<0) return;
        if (n!=sizeof cmd) continue;
        memcpy(&cmd,data,n);
        if (memcmp(cmd.body.magic,"AFC1",4) || memcmp(cmd.id,report.id,10) ||
            cmd.body.crc!=flight_crc(&cmd.body,sizeof cmd.body-2) ||
            psa_mac_verify(signing,FC_ALG,data,n-32,cmd.tag,32)!=PSA_SUCCESS) continue;
        for (unsigned j=0; j<5; j++) {
            challenge_t *c = &challenges[j];
            if (c->expires <= esp_timer_get_time() || c->tick != cmd.body.tick ||
                memcmp(c->nonce,cmd.nonce,8)) continue;
            c->expires = 0;
            flight_wrap(&cmd.body,sizeof cmd.body,BEE_COMMAND,cmd.body.tick);
            uart_write_bytes(UART_NUM_1,&cmd.body,sizeof cmd.body);
            break;
        }
    }
}
#else
#define FC_TX UART_PIN_NO_CHANGE
#endif

static void publish(flight_status_t state) {
    memcpy(state.magic,"AFT1",4);
    if (FC_TX<0 || (state.flags & FC_LEGACY)) state.flags |= FC_READ_ONLY;
    state.crc = flight_crc(&state,sizeof state-2);
    report.body = state;
    esp_fill_random(report.nonce,8);
    memset(report.tag,0,32);
#ifdef FC_ALG
    if (!(state.flags & FC_READ_ONLY)) {
        static unsigned next;
        challenge_t *c = &challenges[next++ % 5];
        c->tick = state.tick;
        c->expires = esp_timer_get_time()+200000;
        memcpy(c->nonce,report.nonce,8);
        size_t length;
        if (psa_mac_compute(signing,FC_ALG,(uint8_t *)&report,sizeof report-32,
                            report.tag,32,&length)!=PSA_SUCCESS || length!=32) return;
    }
#endif
    sendto(fd,&report,sizeof report,MSG_DONTWAIT,(struct sockaddr *)&dest,sizeof dest);
}

static void receive_task(void *arg) {
    flight_status_t state, legacy = {0};
    uint8_t motion[22], flags[8], data[128];
    unsigned a=0,b=0,c=0;
    int64_t sent=-50000, flag_time=-500000;
    for (;;) {
        int n = uart_read_bytes(UART_NUM_1,data,sizeof data,pdMS_TO_TICKS(5));
        for (int i=0; i<n; i++) {
            if (flight_feed(&state,&a,sizeof state,BEE_STATUS,data[i])) publish(state);
            if (flight_feed(flags,&b,sizeof flags,BEE_FLAGS,data[i])) {
                legacy.flags = ((flags[4]<<8 | flags[5]) & 31);
                flag_time = esp_timer_get_time();
            }
            if (flight_feed(motion,&c,sizeof motion,BEE_STATE,data[i])) {
                int64_t now = esp_timer_get_time();
                if (now-sent < 50000) continue;
                sent = now;
                legacy.tick = now/1000;
                if (now-flag_time > 350000) legacy.flags = 0;
                legacy.flags |= FC_LEGACY | FC_VALID;
                memcpy(&legacy.z,motion+4,16);
                publish(legacy);
            }
        }
#ifdef FC_ALG
        authorize();
#endif
    }
}

void flight_start(const uint8_t id[10], struct sockaddr_in peer) {
    memcpy(report.id,id,10);
    dest = peer;
    fd = socket(AF_INET,SOCK_DGRAM,IPPROTO_UDP);
    ESP_ERROR_CHECK(fd<0 ? ESP_FAIL : ESP_OK);
#ifdef FC_ALG
    psa_key_attributes_t attr = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_type(&attr,PSA_KEY_TYPE_HMAC);
    psa_set_key_usage_flags(&attr,PSA_KEY_USAGE_SIGN_MESSAGE | PSA_KEY_USAGE_VERIFY_MESSAGE);
    psa_set_key_algorithm(&attr,FC_ALG);
    ESP_ERROR_CHECK(psa_crypto_init()==PSA_SUCCESS &&
        psa_import_key(&attr,key,sizeof key,&signing)==PSA_SUCCESS ? ESP_OK : ESP_FAIL);
#endif
    uart_config_t cfg = {.baud_rate=115200,.data_bits=UART_DATA_8_BITS,
        .parity=UART_PARITY_DISABLE,.stop_bits=UART_STOP_BITS_1,.source_clk=UART_SCLK_DEFAULT};
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_1,1024,0,0,NULL,0));
    ESP_ERROR_CHECK(uart_param_config(UART_NUM_1,&cfg));
    ESP_ERROR_CHECK(uart_set_pin(UART_NUM_1,FC_TX,FC_RX,-1,-1));
    ESP_ERROR_CHECK(xTaskCreate(receive_task,"flight",5120,NULL,4,NULL)==pdPASS ? ESP_OK : ESP_FAIL);
}
#endif
