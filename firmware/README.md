# Firmware

This folder contains the embedded ESP32 firmware used by the `IoT2026-LibraryDeskSense` project.

## Main files

- `hello_world_main.c`: current firmware source
- `CMakeLists.txt`: ESP-IDF build configuration entry for the firmware folder

## Purpose

The firmware is responsible for the physical desk node. It performs:

- Wi-Fi connection
- MQTT client startup
- PIR occupancy sensing
- BH1750 light sensing
- sound sensor acquisition
- local LCD updates
- MQTT event publication
- telemetry transmission through HTTP or CoAP
- adaptive protocol comparison logic

## Sensor and output roles

- `PIR_PIN` detects occupancy
- `BH1750` provides ambient light in lux
- sound sensor analog output provides ambient noise intensity
- sound sensor digital output provides threshold-based digital indication
- LCD shows local desk state and warning information

## Firmware workflow

```mermaid
flowchart LR
    BOOT[ESP32 Boot]
    WIFI[Wi-Fi initialization]
    MQTT[MQTT client startup]
    TASK[smart_desk_task]
    PIR[PIR sensor]
    BH[BH1750 light sensor]
    SOUND[Sound sensor]
    EVENTS[MQTT events]
    LCD[LCD 16x2]
    TRANSPORT[HTTP / CoAP telemetry sender]
    PROXY[Python Proxy]

    BOOT --> WIFI
    WIFI --> MQTT
    MQTT --> TASK
    TASK --> PIR
    TASK --> BH
    TASK --> SOUND
    TASK --> EVENTS
    TASK --> LCD
    TASK --> TRANSPORT
    TRANSPORT --> PROXY
```

The firmware boots the ESP32, connects to Wi-Fi, starts the MQTT client, and then launches the main runtime task. Inside the main loop, the device reads the sensors, updates the LCD, publishes state-change events through MQTT, and sends telemetry to the backend through HTTP or CoAP.

The Mermaid source is stored in [firmware_workflow.mmd](/d:/project-iot-master/firmware/firmware_workflow.mmd:1).

## Current implementation note

The current firmware file uses one main FreeRTOS task:

- `smart_desk_task`

This task centralizes sensing, event generation, LCD updates, and telemetry transmission. If you want a more advanced FreeRTOS design for the exam discussion, a future improvement would be to split this logic into dedicated tasks such as:

- sensor task
- event task
- telemetry task
- LCD task

## Transport logic

The firmware supports four telemetry modes:

- HTTP only
- CoAP only
- both protocols for comparison
- adaptive selection between HTTP and CoAP

The adaptive mode estimates communication behavior from:

- latency
- overhead
- transmission success or failure

## External integration

The firmware sends data to:

- HTTP proxy endpoint
- CoAP proxy endpoint
- MQTT broker for asynchronous events

This makes the firmware the physical entry point of the full IoT data pipeline.
