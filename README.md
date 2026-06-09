# LibraryDeskSense Project Overview

## 1. Project Goal

LibraryDeskSense is an IoT proof of concept for monitoring a study desk in real time.

The platform focuses on three signals:
- occupancy
- ambient light
- ambient noise

The current implementation is designed to work with:
- physical ESP32-based hardware
- a local Docker-based backend
- real-time monitoring and control services

## End-to-End Workflow

```mermaid
flowchart LR
    SENSORS[Sensors]
    ESP[ESP32 Firmware]
    MQTT[MQTT Broker]
    PROXY[Python Proxy]
    INFLUX[(InfluxDB)]
    DASH[Streamlit Dashboard]
    GRAFANA[Grafana]
    TG[Telegram Bot]

    SENSORS --> ESP
    ESP -->|HTTP / CoAP telemetry| PROXY
    ESP -->|MQTT events| MQTT
    MQTT --> PROXY
    PROXY --> INFLUX
    INFLUX --> DASH
    INFLUX --> GRAFANA
    INFLUX --> TG
```

The complete system workflow is: Sensors -> ESP32 -> HTTP/CoAP + MQTT -> Proxy -> InfluxDB -> Streamlit / Grafana / Telegram. This is the shortest way to understand how the physical desk node is connected to the local monitoring and alerting stack.


## 2. Functional Overview

The solution combines telemetry ingestion, event processing, storage, monitoring, and alerting.

Main capabilities:
- receive telemetry over HTTP or CoAP
- receive asynchronous events and configuration updates over MQTT
- store time-series data in InfluxDB
- detect desk occupancy sessions automatically
- generate simple forecast metrics for `noise` and `light`
- expose live monitoring through Streamlit
- send alerts and quick summaries through Telegram
- orchestrate local services with Docker Compose


## 3. Current Architecture

### ESP32 physical node

The device is expected to:
- read `pir`, `light`, and `noise`
- send telemetry by HTTP or CoAP to the Python proxy
- publish important runtime events by MQTT
- receive configuration changes by MQTT

The current firmware implementation is stored in [firmware/hello_world_main.c](d:/project-iot-master/firmware/hello_world_main.c:1).

### Python proxy

The proxy is implemented in [apps/mqtt_proxy.py](d:/project-iot-master/apps/mqtt_proxy.py:1).

It is responsible for:
- receiving HTTP telemetry on `/telemetry`
- receiving CoAP telemetry on `/telemetry`
- subscribing to MQTT event topics
- subscribing to MQTT configuration topics
- writing telemetry, sessions, events, config changes, and forecasts to InfluxDB
- maintaining per-device runtime state
- detecting threshold alerts and occupancy session boundaries

### Streamlit dashboard

The dashboard is implemented in [apps/streamlit_dashboard.py](d:/project-iot-master/apps/streamlit_dashboard.py:1).

It provides:
- proxy start and stop controls when enabled
- live proxy status
- telemetry and structured event monitoring
- runtime configuration visibility
- session and forecast summaries
- access to terminal logs and last event details

### InfluxDB

InfluxDB stores the project time-series data and is used by:
- the proxy for writes
- the Telegram bot for queries
- Grafana for visualization

### Telegram bot

The bot is implemented in [bot-telegrame/desk_bot.py](d:/project-iot-master/bot-telegrame/desk_bot.py:1).

It supports:
- status requests
- recent statistics queries
- latest light and noise values
- automatic alert forwarding from InfluxDB event data

### Physical deployment

The current setup targets a real hardware deployment:
- the ESP32 device sends telemetry directly to the local proxy by HTTP or CoAP
- MQTT is used for device events and runtime configuration
- monitoring and alerts are handled locally through Docker services

### Docker usage

Docker Compose is used to run and connect the local backend services:
- `dashboard` serves the Streamlit UI
- `proxy` runs the MQTT/HTTP/CoAP ingestion service
- `influxdb` stores time-series data
- `grafana` provides visualization
- `telegram-bot` sends alerts and quick summaries


## 4. Repository Structure

Important files:

- [apps/mqtt_proxy.py](d:/project-iot-master/apps/mqtt_proxy.py:1)
  HTTP and MQTT proxy, runtime state manager, InfluxDB writer, session detector, and forecasting entry point.

- [apps/streamlit_dashboard.py](d:/project-iot-master/apps/streamlit_dashboard.py:1)
  Streamlit monitoring UI with proxy controls and live refresh.

- [firmware/hello_world_main.c](d:/project-iot-master/firmware/hello_world_main.c:1)
  ESP32 firmware for sensing, LCD updates, MQTT events, and HTTP/CoAP telemetry transmission.

- [firmware/README.md](d:/project-iot-master/firmware/README.md:1)
  Firmware documentation and embedded workflow summary.

- [PROJECT_OVERVIEW.md](d:/project-iot-master/PROJECT_OVERVIEW.md:1)
  High-level documentation for the project.

- [docker/docker-compose.yml](d:/project-iot-master/docker/docker-compose.yml:1)
  Local stack definition for Mosquitto, InfluxDB, Streamlit, Grafana, proxy, and Telegram bot.

- [docker/mosquitto.conf](d:/project-iot-master/docker/mosquitto.conf:1)
  MQTT broker configuration.

- [bot-telegrame/desk_bot.py](d:/project-iot-master/bot-telegrame/desk_bot.py:1)
  Telegram bot command loop and alert watcher.

- [bot-telegrame/telegram_alerts.py](d:/project-iot-master/bot-telegrame/telegram_alerts.py:1)
  Telegram API helper functions.

- [logs/mqtt_proxy.log](d:/project-iot-master/logs/mqtt_proxy.log:1)
  Text log generated by the proxy.

- [logs/mqtt_events.jsonl](d:/project-iot-master/logs/mqtt_events.jsonl:1)
  Structured event log used by the dashboard.


## 5. Docker Services

The stack defined in [docker/docker-compose.yml](d:/project-iot-master/docker/docker-compose.yml:1) currently includes:

- `mosquitto`
- `influxdb`
- `dashboard`
- `proxy`
- `grafana`
- `telegram-bot`

Notes:
- the `dashboard` container runs Streamlit and mounts the full project
- the `proxy` container runs `apps/mqtt_proxy.py` and mounts the full project
- the dashboard can start and stop the `proxy` container when Docker control is enabled
- the proxy HTTP port `8088` is exposed by the `proxy` container
- the proxy CoAP port `5683/udp` is exposed by the `proxy` container


## 6. Communication Model

### HTTP telemetry ingestion

Telemetry is sent to the proxy through HTTP.

- method: `POST`
- endpoint: `/telemetry`
- local URL: `http://localhost:8088/telemetry`

Expected payload example:

```json
{
  "device_id": "desk-1",
  "pir": 1,
  "light": 2144,
  "noise": 4003,
  "communication_mode": "http",
  "timestamp": "2026-05-25T20:00:00Z"
}
```

### CoAP telemetry ingestion

Telemetry can also be sent to the proxy through CoAP.

- method: `POST`
- endpoint: `/telemetry`
- local URL: `coap://localhost:5683/telemetry`

Expected payload example:

```json
{
  "device_id": "desk-1",
  "pir": 1,
  "light": 2144,
  "noise": 4003,
  "communication_mode": "coap",
  "timestamp": "2026-05-25T20:00:00Z"
}
```

### MQTT usage

MQTT is used for:
- asynchronous desk events
- runtime configuration updates

Default event topic pattern:

```text
smartdesk/events/#
```

Default config topic pattern:

```text
smartdesk/config/#
```

Examples of event topics:

```text
smartdesk/events/desk-1/occupied
smartdesk/events/desk-1/released
smartdesk/events/desk-1/high_noise
smartdesk/events/desk-1/poor_lighting
```

Examples of config topics:

```text
smartdesk/config/desk-1/sampling_rate
smartdesk/config/desk-1/noise_thr
smartdesk/config/desk-1/light_thr
smartdesk/config/desk-1/occupancy_timeout
smartdesk/config/desk-1/communication_mode
```


## 7. Proxy API

The proxy currently exposes four runtime interfaces:

- `POST /telemetry`
  Accept telemetry and store it in InfluxDB.

- `coap://.../telemetry`
  Accept telemetry over CoAP and store it in InfluxDB.

- `GET /health`
  Return service health information and active topic configuration.

- `GET /config`
  Return the current runtime config snapshot for each device.

- `PUT /config`
  Update one runtime configuration value for a device.

Example `PUT /config` payload:

```json
{
  "device_id": "desk-1",
  "config_name": "noise_thr",
  "value": 1800
}
```


## 8. Runtime Configuration

The proxy maintains a per-device runtime configuration.

Default keys:
- `sampling_rate`
- `noise_thr`
- `light_thr`
- `occupancy_timeout`
- `communication_mode`

These values can be updated:
- by MQTT config messages
- by the HTTP `PUT /config` endpoint


## 9. InfluxDB Data Model

The proxy writes the following measurements:

- `desk_telemetry`
  Fields: `pir`, `light`, `noise`
  Tags: `device_id`, `communication_mode`, `source`

- `desk_sessions`
  Fields: `duration_seconds`, `occupied`
  Tags: `device_id`

- `desk_events`
  Used for occupancy, warning, and cleared events
  Tags include `device_id`, `event_name`, `severity`

- `desk_config_changes`
  Fields: `old_value`, `new_value`
  Tags: `device_id`, `config_name`, `source`

- `desk_forecasts`
  Fields: `predicted_value`, `mae`, `mse`
  Tags: `device_id`, `metric`


## 10. Session Detection Logic

Desk occupancy sessions are derived from the `pir` signal.

Current behavior:
- when `pir >= 1`, the desk is considered occupied
- the first occupied timestamp starts the session
- the proxy keeps the session open while occupancy is seen again within `occupancy_timeout`
- if occupancy stays absent longer than `occupancy_timeout`, the session is closed
- the final duration is written to `desk_sessions`


## 11. Forecasting Logic

The proxy includes a lightweight baseline forecasting module for:
- `noise`
- `light`

Current behavior:
- keep a rolling history per metric and per device
- compute a simple linear forecast
- compute `MAE` and `MSE` once enough points are available
- write the result to `desk_forecasts`
- emit a `forecast_updated` structured event

This is a simple baseline, suitable for a proof of concept and later comparison with more advanced models.


## 12. Threshold Events

The proxy also emits domain-level warning events based on runtime thresholds.

Current rules:
- `noise > noise_thr` triggers `high_noise`
- a return below threshold triggers `high_noise_cleared`
- `light < light_thr` triggers `poor_lighting`
- a return above threshold triggers `poor_lighting_cleared`

These events are:
- logged in the structured event file
- written to InfluxDB
- visible from the dashboard
- eligible for Telegram alert forwarding from InfluxDB depending on configured alert levels


## 13. Dashboard Features

Open the dashboard at:

```text
http://localhost:8501
```

The current dashboard offers:
- proxy activation
- proxy shutdown
- log clearing
- live proxy status and container or PID display
- telemetry, warning, and error counters
- session summary
- forecast summary
- recent structured event table
- domain event table
- runtime config snapshot
- live terminal log output
- last event JSON inspection

Dashboard sidebar navigation:
- `Overview`
  Main summary page with proxy status, recent activity, recent events preview, and runtime config preview.

- `Project overview`
  High-level project summary describing the goal, core services, Docker usage, and overall data flow.

- `Interfaces`
  Reference page showing the HTTP telemetry endpoint and MQTT topics used by the device and proxy.

- `Live terminal`
  Live text view of the proxy log output for debugging and operational monitoring.

- `Recent events`
  Structured event table showing the latest proxy events, messages, topics, and levels.

- `Sessions / Events`
  View focused on completed desk sessions and important domain events such as occupancy and threshold alerts.

- `Forecasting`
  Displays forecast-related results, including predicted values and summary information for generated forecasts.

- `Runtime config`
  Shows the current runtime configuration currently applied by the proxy for the device.

- `Last event`
  JSON view of the most recent event for quick inspection and troubleshooting.

Dashboard sidebar configuration:
- refresh interval
- number of structured events displayed
- number of terminal log lines displayed


## 14. Grafana Configuration

Open Grafana at:

```text
http://localhost:3000
```

Recommended first login:
- username: `admin`
- password: `admin`

### Add the InfluxDB data source

In Grafana:

1. go to `Connections`
2. open `Data sources`
3. click `Add data source`
4. choose `InfluxDB`

Use these values:
- Query language: `Flux`
- URL: `http://influxdb:8086`
- Organization: `myorg`
- Default Bucket: `mqtt`
- Token: same token as in [docker/docker-compose.yml](d:/project-iot-master/docker/docker-compose.yml:1)

Important:
- inside Grafana Docker, use `http://influxdb:8086`
- do not use `http://localhost:8086` from the Grafana UI

### Recommended dashboards

For this project, two dashboards are enough:

1. `LibraryDeskSense - Real-Time Monitoring`
2. `LibraryDeskSense - Analytics and Forecasting`

Dashboard roles:

- `LibraryDeskSense - Real-Time Monitoring`
  Used to observe live desk state, current telemetry, and recent activity.

- `LibraryDeskSense - Analytics and Forecasting`
  Used to review historical behavior, session durations, alerts, and forecast outputs.

### Recommended panels for `Real-Time Monitoring`

- `PIR Occupancy`
- `Ambient Light`
- `Ambient Noise`
- `Recent Desk Events`
- `Desk Status`

Recommended visualizations:
- `Time series` for `PIR Occupancy`
- `Time series` for `Ambient Light`
- `Time series` for `Ambient Noise`
- `Table` for `Recent Desk Events`
- `Stat` for `Desk Status`

### Recommended panels for `Analytics and Forecasting`

- `Session Duration`
- `Noise Forecast`
- `Light Forecast`
- `Warnings and Alerts`
- `Telemetry History`

Recommended visualizations:
- `Bar chart` or `Time series` for `Session Duration`
- `Time series` for `Noise Forecast`
- `Time series` for `Light Forecast`
- `Table` for `Warnings and Alerts`
- `Time series` for `Telemetry History`

### Dashboard summary for documentation

`LibraryDeskSense - Real-Time Monitoring`

- `PIR Occupancy`
  Shows whether the desk is occupied based on the `pir` signal.

- `Ambient Light`
  Shows light sensor values over time.

- `Ambient Noise`
  Shows noise sensor values over time.

- `Recent Desk Events`
  Shows the latest desk-related events stored in `desk_events`.

- `Desk Status`
  Shows the latest occupancy state in a simple stat view.

`LibraryDeskSense - Analytics and Forecasting`

- `Session Duration`
  Shows the duration of completed desk sessions from `desk_sessions`.

- `Forecasted Noise`
  Shows predicted noise values and can also display `mae` and `mse`.

- `Forecasted Light`
  Shows predicted light values and can also display `mae` and `mse`.

- `Warnings and Alerts`
  Shows warning and error events such as `high_noise` and `poor_lighting`.

- `Telemetry History`
  Shows combined telemetry history for `pir`, `light`, and `noise`.

### Example Flux queries for Grafana panels

`PIR Occupancy`

```flux
from(bucket: "mqtt")
  |> range(start: -6h)
  |> filter(fn: (r) => r._measurement == "desk_telemetry")
  |> filter(fn: (r) => r.device_id == "desk-1")
  |> filter(fn: (r) => r._field == "pir")
```

`Ambient Light`

```flux
from(bucket: "mqtt")
  |> range(start: -6h)
  |> filter(fn: (r) => r._measurement == "desk_telemetry")
  |> filter(fn: (r) => r.device_id == "desk-1")
  |> filter(fn: (r) => r._field == "light")
```

`Ambient Noise`

```flux
from(bucket: "mqtt")
  |> range(start: -6h)
  |> filter(fn: (r) => r._measurement == "desk_telemetry")
  |> filter(fn: (r) => r.device_id == "desk-1")
  |> filter(fn: (r) => r._field == "noise")
```

`Recent Desk Events`

```flux
from(bucket: "mqtt")
  |> range(start: -24h)
  |> filter(fn: (r) => r._measurement == "desk_events")
  |> filter(fn: (r) => r.device_id == "desk-1")
```

`Desk Status`

```flux
from(bucket: "mqtt")
  |> range(start: -30m)
  |> filter(fn: (r) => r._measurement == "desk_telemetry")
  |> filter(fn: (r) => r.device_id == "desk-1")
  |> filter(fn: (r) => r._field == "pir")
  |> last()
```

`Session Duration`

```flux
from(bucket: "mqtt")
  |> range(start: -24h)
  |> filter(fn: (r) => r._measurement == "desk_sessions")
  |> filter(fn: (r) => r.device_id == "desk-1")
  |> filter(fn: (r) => r._field == "duration_seconds")
```

`Noise Forecast`

```flux
from(bucket: "mqtt")
  |> range(start: -24h)
  |> filter(fn: (r) => r._measurement == "desk_forecasts")
  |> filter(fn: (r) => r.device_id == "desk-1")
  |> filter(fn: (r) => r.metric == "noise")
```

`Light Forecast`

```flux
from(bucket: "mqtt")
  |> range(start: -24h)
  |> filter(fn: (r) => r._measurement == "desk_forecasts")
  |> filter(fn: (r) => r.device_id == "desk-1")
  |> filter(fn: (r) => r.metric == "light")
```

### Useful Grafana panel settings

For time-based charts:
- set the dashboard time range to `Last 6 hours` or `Last 24 hours`
- enable legend display
- use `device_id = desk-1` filters first

For tables:
- prefer `Recent events` and alert views
- sort by time descending when useful

If a panel is empty:
- verify the selected time range
- verify that InfluxDB received data
- verify that the correct measurement and field are selected


## 15. Telegram Bot Features

The Telegram bot currently supports:

- `/status`
- `/stats`
- `/noise`
- `/light`
- `/help`
- `/start`

It can also query InfluxDB event data and forward alerts for configured levels such as:
- `WARNING`
- `ERROR`

Environment-based bot configuration is loaded from:

- [bot-telegrame/.env](d:/project-iot-master/bot-telegrame/.env:1)


## 16. Ports and Local URLs

- Streamlit dashboard: `http://localhost:8501`
- Proxy telemetry endpoint: `http://localhost:8088/telemetry`
- Proxy health endpoint: `http://localhost:8088/health`
- Proxy config endpoint: `http://localhost:8088/config`
- InfluxDB: `http://localhost:8086`
- Grafana: `http://localhost:3000`
- ngrok MQTT inspector: `http://localhost:4040`
- ngrok HTTP inspector: `http://localhost:4041`


## 17. How to Start the Stack

Go to the Docker directory:

```powershell
cd d:\project-iot-master\docker
```

Start everything:

```powershell
docker compose up -d
```

Recreate selected services after changes:

```powershell
docker compose up -d --force-recreate dashboard telegram-bot ngrok-mqtt ngrok-http
```

Read logs:

```powershell
docker compose logs -f dashboard
docker compose logs -f telegram-bot
docker compose logs -f ngrok-mqtt
docker compose logs -f ngrok-http
```


## 18. Wokwi Integration Strategy

Recommended Wokwi flow:

1. send telemetry by HTTP to the ngrok HTTP URL
2. publish events to the ngrok MQTT TCP URL
3. subscribe to MQTT config topics for live reconfiguration

Recommended telemetry payload:

```json
{
  "device_id": "desk-1",
  "pir": 0,
  "light": 1500,
  "noise": 350,
  "communication_mode": "http",
  "timestamp": "2026-05-25T20:00:00Z"
}
```


## 19. Current Strengths

- clear separation between telemetry ingestion and event/config messaging
- local stack available through Docker Compose
- structured event log available for dashboard inspection
- InfluxDB event data shared with the Telegram bot
- session tracking already implemented
- simple forecasting pipeline already implemented
- monitoring available through both Streamlit and Telegram
- dual telemetry transport support for protocol comparison


## 20. Possible Next Improvements

- compare HTTP vs CoAP latency and overhead
- improve the forecasting model beyond the current linear baseline
- enrich Grafana dashboards with more project-specific panels
- add authentication or access control for config updates
- continue validation on physical ESP32 hardware
- package the ESP-IDF and FreeRTOS firmware with the final submission


## 21. Suggested Next Step

The most useful next step is to validate the full end-to-end flow with one device profile:

1. send real telemetry from ESP32 over HTTP and CoAP
2. publish MQTT desk events and configuration updates
3. verify writes in InfluxDB
4. confirm visibility in the Streamlit dashboard
5. confirm alert forwarding in Telegram

This will validate the complete chain before extending the firmware or improving analytics.
