#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/task.h"

#include "driver/gpio.h"
#include "driver/i2c_master.h"
#include "esp_adc/adc_oneshot.h"
#include "esp_err.h"
#include "esp_event.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_rom_sys.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "mqtt_client.h"
#include "nvs_flash.h"
#include "lwip/inet.h"
#include "lwip/netdb.h"

#define DEVICE_ID "desk-1"
#define PROXY_HOST "172.18.115.121"
#define PROXY_HTTP_URL "http://172.18.115.121:8088/telemetry"
#define PROXY_COAP_PORT 5683
#define PROXY_COAP_PATH "telemetry"

#define MQTT_BROKER_URI "mqtt://172.18.115.121:1883"

#define WIFI_SSID "Redmi 14C"
#define WIFI_PASS "m12345678"

#define LCD_RS 23
#define LCD_E 22
#define LCD_D4 21
#define LCD_D5 19
#define LCD_D6 18
#define LCD_D7 17

#define PIR_PIN 32

#define SOUND_AO_CHANNEL ADC_CHANNEL_6
#define SOUND_DO_PIN GPIO_NUM_27

#define I2C_SDA 25
#define I2C_SCL 26
#define BH1750_ADDR 0x23

#define LIGHT_THRESHOLD 100.0f
#define SOUND_THRESHOLD 720.0f
#define SAMPLE_PERIOD_MS 2000

#define TELEMETRY_TRANSPORT_HTTP 1
#define TELEMETRY_TRANSPORT_COAP 2
#define TELEMETRY_TRANSPORT_BOTH 3
#define TELEMETRY_TRANSPORT_ADAPTIVE 4

#define ADAPTIVE_PROBE_INTERVAL 5
#define ADAPTIVE_EWMA_ALPHA 0.35f
#define ADAPTIVE_HTTP_BASE_OVERHEAD 180.0f
#define ADAPTIVE_COAP_BASE_OVERHEAD 16.0f
#define ADAPTIVE_OVERHEAD_WEIGHT 0.35f
#define ADAPTIVE_FAILURE_PENALTY_MS 2500.0f

/*
 * Switch this constant to compare the two ingestion paths in the dashboard.
 * - TELEMETRY_TRANSPORT_HTTP: only HTTP telemetry
 * - TELEMETRY_TRANSPORT_COAP: only CoAP telemetry
 * - TELEMETRY_TRANSPORT_BOTH: send both intentionally for lab comparison
 * - TELEMETRY_TRANSPORT_ADAPTIVE: choose HTTP or CoAP from runtime measurements
 */
#define TELEMETRY_TRANSPORT_MODE TELEMETRY_TRANSPORT_ADAPTIVE

typedef struct {
    bool success;
    float rtt_ms;
    float overhead_bytes;
} telemetry_result_t;

typedef struct {
    const char *label;
    float ewma_latency_ms;
    float last_rtt_ms;
    float estimated_overhead_bytes;
    uint32_t success_count;
    uint32_t failure_count;
    bool initialized;
} transport_metrics_t;

static const char *TAG = "smart_desk";
static EventGroupHandle_t wifi_event_group;
static const int WIFI_CONNECTED_BIT = BIT0;

static esp_mqtt_client_handle_t mqtt_client = NULL;
static i2c_master_bus_handle_t i2c_bus = NULL;
static i2c_master_dev_handle_t bh1750_dev = NULL;
static adc_oneshot_unit_handle_t adc1_handle;
static uint16_t coap_message_id = 1;
static uint32_t adaptive_sample_counter = 0;
static int adaptive_preferred_transport = TELEMETRY_TRANSPORT_COAP;
static transport_metrics_t http_metrics = {
    .label = "http",
    .estimated_overhead_bytes = ADAPTIVE_HTTP_BASE_OVERHEAD,
};
static transport_metrics_t coap_metrics = {
    .label = "coap",
    .estimated_overhead_bytes = ADAPTIVE_COAP_BASE_OVERHEAD,
};


static void wifi_event_handler(void *arg, esp_event_base_t event_base, int32_t event_id, void *event_data)
{
    (void)arg;

    if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
        ESP_LOGI(TAG, "Wi-Fi station started, connecting...");
        return;
    }

    if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupClearBits(wifi_event_group, WIFI_CONNECTED_BIT);
        ESP_LOGW(TAG, "Wi-Fi disconnected, retrying...");
        esp_wifi_connect();
        return;
    }

    if (event_base == IP_EVENT && event_id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *event = (ip_event_got_ip_t *)event_data;
        ESP_LOGI(
            TAG,
            "Wi-Fi connected with IP: " IPSTR ", gateway: " IPSTR,
            IP2STR(&event->ip_info.ip),
            IP2STR(&event->ip_info.gw)
        );
        xEventGroupSetBits(wifi_event_group, WIFI_CONNECTED_BIT);
    }
}


static void wifi_init(void)
{
    esp_err_t ret = nvs_flash_init();

    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
    ESP_ERROR_CHECK(nvs_flash_erase());
        ESP_ERROR_CHECK(nvs_flash_init());
    } else {
        ESP_ERROR_CHECK(ret);
    }

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();
    wifi_event_group = xEventGroupCreate();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &wifi_event_handler, NULL));

    wifi_config_t wifi_config = {
        .sta = {
            .ssid = WIFI_SSID,
            .password = WIFI_PASS,
        },
    };

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi_config));
    ESP_ERROR_CHECK(esp_wifi_start());

    ESP_LOGI(TAG, "Waiting for Wi-Fi connection and IP address...");
    xEventGroupWaitBits(wifi_event_group, WIFI_CONNECTED_BIT, pdFALSE, pdTRUE, portMAX_DELAY);
}


static void mqtt_init(void)
{
    esp_mqtt_client_config_t mqtt_cfg = {
        .broker.address.uri = MQTT_BROKER_URI,
    };

    mqtt_client = esp_mqtt_client_init(&mqtt_cfg);
    esp_mqtt_client_start(mqtt_client);

    ESP_LOGI(TAG, "MQTT client started");
}


static void mqtt_publish_event(const char *event_name, const char *message)
{
    if (mqtt_client == NULL) {
        return;
    }

    char topic[128];
    char payload[256];

    snprintf(topic, sizeof(topic), "smartdesk/events/%s/%s", DEVICE_ID, event_name);
    snprintf(
        payload,
        sizeof(payload),
        "{\"device_id\":\"%s\",\"event\":\"%s\",\"severity\":\"info\",\"message\":\"%s\"}",
        DEVICE_ID,
        event_name,
        message
    );

    esp_mqtt_client_publish(mqtt_client, topic, payload, 0, 1, 0);
    ESP_LOGI(TAG, "MQTT event sent: %s", event_name);
}


static const char *transport_mode_label(int transport_mode)
{
    switch (transport_mode) {
    case TELEMETRY_TRANSPORT_HTTP:
        return "http";
    case TELEMETRY_TRANSPORT_COAP:
        return "coap";
    case TELEMETRY_TRANSPORT_BOTH:
        return "both";
    case TELEMETRY_TRANSPORT_ADAPTIVE:
        return "adaptive";
    default:
        return "unknown";
    }
}


static void build_telemetry_json(char *buffer, size_t size, int pir, float light, int noise, const char *mode_label)
{
    unsigned long long sample_ms = (unsigned long long)(esp_timer_get_time() / 1000ULL);

    snprintf(
        buffer,
        size,
        "{\"device_id\":\"%s\",\"pir\":%d,\"light\":%.2f,\"noise\":%d,\"firmware_mode\":\"%s\",\"sample_ms\":%llu}",
        DEVICE_ID,
        pir,
        light,
        noise,
        mode_label,
        sample_ms
    );
}


static void update_transport_metrics(transport_metrics_t *metrics, telemetry_result_t result)
{
    metrics->estimated_overhead_bytes = result.overhead_bytes;

    if (result.success) {
        if (!metrics->initialized) {
            metrics->ewma_latency_ms = result.rtt_ms;
            metrics->initialized = true;
        } else {
            metrics->ewma_latency_ms =
                (ADAPTIVE_EWMA_ALPHA * result.rtt_ms) +
                ((1.0f - ADAPTIVE_EWMA_ALPHA) * metrics->ewma_latency_ms);
        }
        metrics->last_rtt_ms = result.rtt_ms;
        metrics->success_count += 1;
        return;
    }

    metrics->failure_count += 1;
    if (!metrics->initialized) {
        metrics->ewma_latency_ms = ADAPTIVE_FAILURE_PENALTY_MS;
        metrics->initialized = true;
    } else {
        metrics->ewma_latency_ms =
            (ADAPTIVE_EWMA_ALPHA * ADAPTIVE_FAILURE_PENALTY_MS) +
            ((1.0f - ADAPTIVE_EWMA_ALPHA) * metrics->ewma_latency_ms);
    }
}


static float transport_score(const transport_metrics_t *metrics)
{
    float latency_component = metrics->initialized ? metrics->ewma_latency_ms : ADAPTIVE_FAILURE_PENALTY_MS;
    return latency_component + (metrics->estimated_overhead_bytes * ADAPTIVE_OVERHEAD_WEIGHT);
}


static int adaptive_best_transport(void)
{
    if (http_metrics.success_count == 0 && coap_metrics.success_count == 0) {
        return TELEMETRY_TRANSPORT_COAP;
    }

    if (http_metrics.success_count == 0 && http_metrics.failure_count == 0) {
        return TELEMETRY_TRANSPORT_HTTP;
    }

    if (coap_metrics.success_count == 0 && coap_metrics.failure_count == 0) {
        return TELEMETRY_TRANSPORT_COAP;
    }

    return (transport_score(&http_metrics) <= transport_score(&coap_metrics))
        ? TELEMETRY_TRANSPORT_HTTP
        : TELEMETRY_TRANSPORT_COAP;
}


static int choose_adaptive_transport(void)
{
    int best = adaptive_best_transport();

    if ((adaptive_sample_counter % ADAPTIVE_PROBE_INTERVAL) == 0) {
        return (best == TELEMETRY_TRANSPORT_HTTP) ? TELEMETRY_TRANSPORT_COAP : TELEMETRY_TRANSPORT_HTTP;
    }

    return best;
}


static void maybe_publish_protocol_switch(int previous_preferred, int new_preferred)
{
    if (previous_preferred == new_preferred) {
        return;
    }

    char message[192];
    snprintf(
        message,
        sizeof(message),
        "Adaptive telemetry switched from %s to %s (HTTP score=%.2f, CoAP score=%.2f)",
        transport_mode_label(previous_preferred),
        transport_mode_label(new_preferred),
        transport_score(&http_metrics),
        transport_score(&coap_metrics)
    );
    mqtt_publish_event("protocol_switch", message);
}


static telemetry_result_t send_telemetry_http(const char *json_payload)
{
    telemetry_result_t result = {
        .success = false,
        .rtt_ms = ADAPTIVE_FAILURE_PENALTY_MS,
        .overhead_bytes = ADAPTIVE_HTTP_BASE_OVERHEAD + (float)strlen(PROXY_HOST),
    };
    esp_http_client_config_t config = {
        .url = PROXY_HTTP_URL,
        .timeout_ms = 5000,
    };

    esp_http_client_handle_t client = esp_http_client_init(&config);
    if (client == NULL) {
        ESP_LOGE(TAG, "HTTP client init failed");
        return result;
    }

    int64_t started_at = esp_timer_get_time();
    esp_http_client_set_method(client, HTTP_METHOD_POST);
    esp_http_client_set_header(client, "Content-Type", "application/json");
    esp_http_client_set_post_field(client, json_payload, strlen(json_payload));

    esp_err_t err = esp_http_client_perform(client);
    if (err == ESP_OK) {
        result.success = true;
        result.rtt_ms = (float)((esp_timer_get_time() - started_at) / 1000.0);
        ESP_LOGI(TAG, "HTTP telemetry sent in %.2f ms", result.rtt_ms);
    } else {
        ESP_LOGE(TAG, "HTTP POST failed: %s", esp_err_to_name(err));
    }

    esp_http_client_cleanup(client);
    return result;
}


static size_t coap_append_option(
    uint8_t *buffer,
    size_t offset,
    uint8_t delta,
    const uint8_t *value,
    size_t value_len
)
{
    if (delta > 12 || value_len > 12) {
        return 0;
    }

    buffer[offset++] = (uint8_t)((delta << 4) | (value_len & 0x0F));
    if (value_len > 0 && value != NULL) {
        memcpy(&buffer[offset], value, value_len);
        offset += value_len;
    }
    return offset;
}


static telemetry_result_t send_telemetry_coap(const char *json_payload)
{
    telemetry_result_t result = {
        .success = false,
        .rtt_ms = ADAPTIVE_FAILURE_PENALTY_MS,
        .overhead_bytes = ADAPTIVE_COAP_BASE_OVERHEAD,
    };
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock < 0) {
        ESP_LOGE(TAG, "CoAP socket creation failed: errno=%d", errno);
        return result;
    }

    struct timeval timeout = {
        .tv_sec = 2,
        .tv_usec = 0,
    };
    setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));

    struct sockaddr_in dest_addr = {
        .sin_family = AF_INET,
        .sin_port = htons(PROXY_COAP_PORT),
        .sin_addr.s_addr = inet_addr(PROXY_HOST),
    };

    uint8_t packet[512];
    const uint8_t *path = (const uint8_t *)PROXY_COAP_PATH;
    size_t path_len = strlen(PROXY_COAP_PATH);
    size_t payload_len = strlen(json_payload);
    uint16_t message_id = coap_message_id++;
    uint8_t token[2] = {
        (uint8_t)(message_id >> 8),
        (uint8_t)(message_id & 0xFF),
    };
    uint8_t content_format_json = 50;

    size_t offset = 0;
    packet[offset++] = 0x42; /* Ver=1, Type=CON, TKL=2 */
    packet[offset++] = 0x02; /* POST */
    packet[offset++] = (uint8_t)(message_id >> 8);
    packet[offset++] = (uint8_t)(message_id & 0xFF);
    packet[offset++] = token[0];
    packet[offset++] = token[1];

    offset = coap_append_option(packet, offset, 11, path, path_len);
    if (offset == 0) {
        ESP_LOGE(TAG, "CoAP URI path is too long for the minimal encoder");
        close(sock);
        return result;
    }

    offset = coap_append_option(packet, offset, 1, &content_format_json, 1);
    if (offset == 0) {
        ESP_LOGE(TAG, "CoAP content-format encoding failed");
        close(sock);
        return result;
    }

    if ((offset + 1 + payload_len) >= sizeof(packet)) {
        ESP_LOGE(TAG, "CoAP payload too large");
        close(sock);
        return result;
    }

    packet[offset++] = 0xFF;
    memcpy(&packet[offset], json_payload, payload_len);
    offset += payload_len;
    result.overhead_bytes = (float)(offset - payload_len);

    int64_t started_at = esp_timer_get_time();
    int sent = sendto(sock, packet, offset, 0, (struct sockaddr *)&dest_addr, sizeof(dest_addr));
    if (sent < 0) {
        ESP_LOGE(TAG, "CoAP send failed: errno=%d", errno);
        close(sock);
        return result;
    }

    uint8_t response[128];
    int received = recvfrom(sock, response, sizeof(response), 0, NULL, NULL);
    if (received < 0) {
        ESP_LOGE(TAG, "CoAP response timeout or error: errno=%d", errno);
        close(sock);
        return result;
    }

    if (received >= 2 && ((response[1] >> 5) == 2)) {
        result.success = true;
        result.rtt_ms = (float)((esp_timer_get_time() - started_at) / 1000.0);
        ESP_LOGI(TAG, "CoAP telemetry sent in %.2f ms", result.rtt_ms);
    } else {
        uint8_t response_code = (received >= 2) ? response[1] : 0;
        ESP_LOGE(TAG, "Unexpected CoAP response code: 0x%02X", response_code);
    }

    close(sock);
    return result;
}


static void send_telemetry_sample(int pir, float light, int noise)
{
    char telemetry_json[256];
    telemetry_result_t result;

    switch (TELEMETRY_TRANSPORT_MODE) {
    case TELEMETRY_TRANSPORT_HTTP:
        build_telemetry_json(telemetry_json, sizeof(telemetry_json), pir, light, noise, "http");
        result = send_telemetry_http(telemetry_json);
        update_transport_metrics(&http_metrics, result);
        break;

    case TELEMETRY_TRANSPORT_COAP:
        build_telemetry_json(telemetry_json, sizeof(telemetry_json), pir, light, noise, "coap");
        result = send_telemetry_coap(telemetry_json);
        update_transport_metrics(&coap_metrics, result);
        break;

    case TELEMETRY_TRANSPORT_BOTH:
        build_telemetry_json(telemetry_json, sizeof(telemetry_json), pir, light, noise, "http");
        result = send_telemetry_http(telemetry_json);
        update_transport_metrics(&http_metrics, result);
        vTaskDelay(pdMS_TO_TICKS(300));
        build_telemetry_json(telemetry_json, sizeof(telemetry_json), pir, light, noise, "coap");
        result = send_telemetry_coap(telemetry_json);
        update_transport_metrics(&coap_metrics, result);
        break;

    case TELEMETRY_TRANSPORT_ADAPTIVE: {
        int previous_preferred = adaptive_preferred_transport;
        int chosen_transport;

        adaptive_sample_counter += 1;
        chosen_transport = choose_adaptive_transport();
        build_telemetry_json(
            telemetry_json,
            sizeof(telemetry_json),
            pir,
            light,
            noise,
            transport_mode_label(chosen_transport)
        );

        if (chosen_transport == TELEMETRY_TRANSPORT_HTTP) {
            result = send_telemetry_http(telemetry_json);
            update_transport_metrics(&http_metrics, result);
        } else {
            result = send_telemetry_coap(telemetry_json);
            update_transport_metrics(&coap_metrics, result);
        }

        adaptive_preferred_transport = adaptive_best_transport();
        maybe_publish_protocol_switch(previous_preferred, adaptive_preferred_transport);
        ESP_LOGI(
            TAG,
            "Adaptive choice=%s preferred=%s http_score=%.2f coap_score=%.2f",
            transport_mode_label(chosen_transport),
            transport_mode_label(adaptive_preferred_transport),
            transport_score(&http_metrics),
            transport_score(&coap_metrics)
        );
        break;
    }

    default:
        ESP_LOGW(TAG, "Unknown transport mode, defaulting to HTTP");
        build_telemetry_json(telemetry_json, sizeof(telemetry_json), pir, light, noise, "http");
        result = send_telemetry_http(telemetry_json);
        update_transport_metrics(&http_metrics, result);
        break;
    }
}


static void lcd_pulse_enable(void)
{
    gpio_set_level(LCD_E, 0);
    esp_rom_delay_us(5);
    gpio_set_level(LCD_E, 1);
    esp_rom_delay_us(5);
    gpio_set_level(LCD_E, 0);
    esp_rom_delay_us(200);
}


static void lcd_send_nibble(uint8_t data)
{
    gpio_set_level(LCD_D4, (data >> 0) & 1);
    gpio_set_level(LCD_D5, (data >> 1) & 1);
    gpio_set_level(LCD_D6, (data >> 2) & 1);
    gpio_set_level(LCD_D7, (data >> 3) & 1);
    lcd_pulse_enable();
}


static void lcd_send_byte(uint8_t data, int rs)
{
    gpio_set_level(LCD_RS, rs);
    lcd_send_nibble(data >> 4);
    lcd_send_nibble(data & 0x0F);
}


static void lcd_cmd(uint8_t cmd)
{
    lcd_send_byte(cmd, 0);
    if (cmd == 0x01 || cmd == 0x02) {
        vTaskDelay(pdMS_TO_TICKS(3));
    } else {
        esp_rom_delay_us(100);
    }
}


static void lcd_data(uint8_t data)
{
    lcd_send_byte(data, 1);
    esp_rom_delay_us(100);
}


static void lcd_clear(void)
{
    lcd_cmd(0x01);
    vTaskDelay(pdMS_TO_TICKS(3));
}


static void lcd_set_cursor(uint8_t col, uint8_t row)
{
    uint8_t row_offsets[] = {0x00, 0x40};
    lcd_cmd(0x80 | (col + row_offsets[row]));
}


static void lcd_print(const char *str)
{
    while (*str) {
        lcd_data((uint8_t)*str++);
    }
}


static void lcd_print_line(uint8_t row, const char *text)
{
    char line[17];
    snprintf(line, sizeof(line), "%-16s", text);
    lcd_set_cursor(0, row);
    lcd_print(line);
}


static void lcd_init(void)
{
    gpio_set_direction(LCD_RS, GPIO_MODE_OUTPUT);
    gpio_set_direction(LCD_E, GPIO_MODE_OUTPUT);
    gpio_set_direction(LCD_D4, GPIO_MODE_OUTPUT);
    gpio_set_direction(LCD_D5, GPIO_MODE_OUTPUT);
    gpio_set_direction(LCD_D6, GPIO_MODE_OUTPUT);
    gpio_set_direction(LCD_D7, GPIO_MODE_OUTPUT);

    gpio_set_level(LCD_RS, 0);
    gpio_set_level(LCD_E, 0);

    vTaskDelay(pdMS_TO_TICKS(100));

    lcd_send_nibble(0x03);
    vTaskDelay(pdMS_TO_TICKS(5));
    lcd_send_nibble(0x03);
    vTaskDelay(pdMS_TO_TICKS(5));
    lcd_send_nibble(0x03);
    vTaskDelay(pdMS_TO_TICKS(5));
    lcd_send_nibble(0x02);
    vTaskDelay(pdMS_TO_TICKS(5));

    lcd_cmd(0x28);
    lcd_cmd(0x0C);
    lcd_cmd(0x06);
    lcd_clear();
}


static void bh1750_init(void)
{
    i2c_master_bus_config_t bus_config = {
        .i2c_port = I2C_NUM_0,
        .sda_io_num = I2C_SDA,
        .scl_io_num = I2C_SCL,
        .clk_source = I2C_CLK_SRC_DEFAULT,
        .glitch_ignore_cnt = 7,
        .flags.enable_internal_pullup = true,
    };

    ESP_ERROR_CHECK(i2c_new_master_bus(&bus_config, &i2c_bus));

    i2c_device_config_t dev_config = {
        .dev_addr_length = I2C_ADDR_BIT_LEN_7,
        .device_address = BH1750_ADDR,
        .scl_speed_hz = 100000,
    };

    ESP_ERROR_CHECK(i2c_master_bus_add_device(i2c_bus, &dev_config, &bh1750_dev));

    uint8_t cmd = 0x10;
    ESP_ERROR_CHECK(i2c_master_transmit(bh1750_dev, &cmd, 1, pdMS_TO_TICKS(100)));
    vTaskDelay(pdMS_TO_TICKS(200));
}


static float bh1750_read_lux(void)
{
    uint8_t data[2];
    esp_err_t ret = i2c_master_receive(bh1750_dev, data, 2, pdMS_TO_TICKS(100));
    if (ret != ESP_OK) {
        return -1.0f;
    }

    uint16_t raw = ((uint16_t)data[0] << 8) | data[1];
    return raw / 1.2f;
}


static void sound_sensor_init(void)
{
    adc_oneshot_unit_init_cfg_t init_config = {
        .unit_id = ADC_UNIT_1,
    };
    ESP_ERROR_CHECK(adc_oneshot_new_unit(&init_config, &adc1_handle));

    adc_oneshot_chan_cfg_t config = {
        .bitwidth = ADC_BITWIDTH_DEFAULT,
        .atten = ADC_ATTEN_DB_12,
    };
    ESP_ERROR_CHECK(adc_oneshot_config_channel(adc1_handle, SOUND_AO_CHANNEL, &config));

    gpio_set_direction(SOUND_DO_PIN, GPIO_MODE_INPUT);
}


static int sound_read_analog(void)
{
    int adc_raw = 0;
    esp_err_t ret = adc_oneshot_read(adc1_handle, SOUND_AO_CHANNEL, &adc_raw);
    if (ret != ESP_OK) {
        return -1;
    }
    return adc_raw;
}


static int sound_read_digital(void)
{
    return gpio_get_level(SOUND_DO_PIN);
}


static void publish_presence_event_if_needed(int movement, int *last_pir)
{
    if (*last_pir == movement) {
        return;
    }

    if (movement == 1) {
        mqtt_publish_event("occupied", "Desk occupied");
    } else {
        mqtt_publish_event("released", "Desk released");
    }

    *last_pir = movement;
}


static void publish_noise_event_if_needed(int noise, int *high_noise_sent)
{
    if (noise > (int)SOUND_THRESHOLD && *high_noise_sent == 0) {
        mqtt_publish_event("high_noise", "High noise detected");
        *high_noise_sent = 1;
    }

    if (noise <= (int)SOUND_THRESHOLD) {
        *high_noise_sent = 0;
    }
}


static void publish_light_event_if_needed(float lux, int *poor_light_sent)
{
    if (lux > 0 && lux < LIGHT_THRESHOLD && *poor_light_sent == 0) {
        mqtt_publish_event("poor_lighting", "Poor lighting detected");
        *poor_light_sent = 1;
    }

    if (lux >= LIGHT_THRESHOLD) {
        *poor_light_sent = 0;
    }
}


static void update_lcd(int movement, float lux, int noise)
{
    if (movement == 1) {
        lcd_print_line(0, "Desk: OCCUPIED");
    } else {
        lcd_print_line(0, "Desk: FREE");
    }

    if (lux < 0) {
        lcd_print_line(1, "BH1750 Error");
        return;
    }

    if (noise < 0) {
        lcd_print_line(1, "Noise Error");
        return;
    }

    if (lux < LIGHT_THRESHOLD) {
        lcd_print_line(1, "Light: LOW");
    } else if (noise >= (int)SOUND_THRESHOLD) {
        lcd_print_line(1, "Noise: HIGH");
    } else {
        lcd_print_line(1, "Desk: NORMAL");
    }
}


static void smart_desk_task(void *arg)
{
    (void)arg;

    gpio_set_direction(PIR_PIN, GPIO_MODE_INPUT);
    lcd_init();
    bh1750_init();
    sound_sensor_init();

    lcd_print_line(0, "SMART DESK");
    lcd_print_line(1, "System Ready");
    vTaskDelay(pdMS_TO_TICKS(1500));

    int last_pir = -1;
    int high_noise_sent = 0;
    int poor_light_sent = 0;

    while (1) {
        int movement = gpio_get_level(PIR_PIN);
        float lux = bh1750_read_lux();
        int noise = sound_read_analog();
        int sound_detected = sound_read_digital();

        ESP_LOGI(TAG, "PIR=%d Light=%.2f NoiseAnalog=%d NoiseDigital=%d", movement, lux, noise, sound_detected);

        publish_presence_event_if_needed(movement, &last_pir);
        publish_noise_event_if_needed(noise, &high_noise_sent);
        publish_light_event_if_needed(lux, &poor_light_sent);
        update_lcd(movement, lux, noise);
        send_telemetry_sample(movement, lux, noise);

        vTaskDelay(pdMS_TO_TICKS(SAMPLE_PERIOD_MS));
    }
}


void app_main(void)
{
    esp_log_level_set("wifi", ESP_LOG_WARN);
    esp_log_level_set("wifi_init", ESP_LOG_WARN);
    esp_log_level_set("http_client", ESP_LOG_WARN);

    wifi_init();
    mqtt_init();

    xTaskCreate(
        smart_desk_task,
        "smart_desk_task",
        8192,
        NULL,
        5,
        NULL
    );
}
