
idf_component_register(
    SRCS "hello_world_main.c"
    INCLUDE_DIRS "."
    REQUIRES
        esp_driver_gpio
        esp_driver_i2c
        esp_adc
        esp_wifi
        esp_http_client
        nvs_flash
        mqtt
)