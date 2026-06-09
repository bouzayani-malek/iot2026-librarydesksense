# Docker Deployment

This folder contains the Docker-based local deployment for the `IoT2026-LibraryDeskSense` project.

## Purpose

The Docker stack is uesd to run the complete backend environment locally for development, testing, demonstration, and project evaluation.

It includes:

- MQTT message broker
- InfluxDB time-series database
- Python proxy
- Streamlit dashboard
- Grafana
- Telegram bot

## Main files

- `docker-compose.yml`: starts the full local stack
- `mosquitto.conf`: Mosquitto MQTT broker configuration
- `.env`: local Docker-related environment values
- `db-config/`: database setup documentation assets
- `grafana-config/`: Grafana setup documentation assets

## Docker services

### `mosquitto`

- image: `eclipse-mosquitto:2`
- port: `1883`
- role: MQTT broker for events and runtime configuration

The broker uses the local file `mosquitto.conf`.

### `influxdb`

- image: `influxdb:2.7`
- port: `8086`
- role: time-series data storage

Used to store:

- `desk_telemetry`
- `desk_events`
- `desk_sessions`
- `desk_forecasts`
- `desk_config_changes`

### `proxy`

- image: `python:3.11-slim`
- ports:
  - `8088` for HTTP telemetry
  - `5683/udp` for CoAP telemetry
- role: receives telemetry, processes MQTT events, writes data to InfluxDB

### `dashboard`

- image: `python:3.11-slim`
- port: `8501`
- role: Streamlit monitoring dashboard

### `grafana`

- image: `grafana/grafana:latest`
- port: `3000`
- role: historical visualization and dashboarding

### `telegram-bot`

- image: `python:3.11-slim`
- role: alerting and remote status queries through Telegram

## Data flow

The complete data flow in the Docker deployment is:

Sensors -> ESP32 -> HTTP/CoAP + MQTT -> Proxy -> InfluxDB -> Grafana / Streamlit / Telegram Bot

## Docker workflow

The Docker workflow can be understood as a small sequence of coordinated steps:

```mermaid
flowchart LR
    ESP[ESP32 Smart Desk Node]
    MQTT[Mosquitto MQTT Broker]
    PROXY[Python Proxy]
    INFLUX[(InfluxDB)]
    STREAMLIT[Streamlit Dashboard]
    GRAFANA[Grafana]
    TG[Telegram Bot]

    ESP -->|HTTP telemetry :8088| PROXY
    ESP -->|CoAP telemetry :5683/udp| PROXY
    ESP -->|MQTT events/config :1883| MQTT
    MQTT -->|events + config topics| PROXY
    PROXY -->|write measurements| INFLUX
    INFLUX -->|read data| STREAMLIT
    INFLUX -->|read data| GRAFANA
    INFLUX -->|read alerts/stats| TG
```

1. `docker compose up -d` starts the local services defined in `docker-compose.yml`.
2. `mosquitto` becomes available to receive MQTT events and configuration messages.
3. `influxdb` starts and exposes the database used by the project.
4. `proxy` starts after Mosquitto and InfluxDB, then listens for:
   - HTTP telemetry on port `8088`
   - CoAP telemetry on port `5683/udp`
   - MQTT events and configuration topics from the broker
5. The ESP32 sends telemetry through HTTP or CoAP and publishes asynchronous events through MQTT.
6. The proxy validates the incoming data, classifies the messages, and writes the results into InfluxDB measurements such as:
   - `desk_telemetry`
   - `desk_events`
   - `desk_sessions`
   - `desk_forecasts`
   - `desk_config_changes`
7. `dashboard` reads the processed data and exposes a Streamlit interface for monitoring and control.
8. `grafana` reads the same stored data from InfluxDB for time-series visualization.
9. `telegram-bot` queries InfluxDB and sends remote alerts or status information to the user.

In summary, Docker is used to orchestrate the whole backend pipeline locally so that all services start in a reproducible order and can communicate through one shared environment.

The Mermaid source of this workflow is also stored in [docker_workflow.mmd](/d:/project-iot-master/docker/docker_workflow.mmd:1).

## How to start the stack

From the `docker` folder:

```bash
docker compose up -d
```

To stop the stack:

```bash
docker compose down
```

To view logs:

```bash
docker compose logs -f
```

## Access ports

- MQTT broker: `localhost:1883`
- InfluxDB: `http://localhost:8086`
- Streamlit dashboard: `http://localhost:8501`
- Grafana: `http://localhost:3000`
- Proxy HTTP telemetry: `http://localhost:8088/telemetry`
- Proxy CoAP telemetry: `coap://localhost:5683/telemetry`

## Mosquitto notes

The broker is currently configured to:

- listen on port `1883`
- allow anonymous access
- log to standard output
- disable persistence

This is acceptable for a local academic prototype, but not for a production deployment.

## Repository note

This folder also contains screenshots such as:

- `docker.jpg`
- `docker - run.jpg`
- `grafana.jpg`
- `influxdb.jpg`
- `mqtt proxy.jpg`

These files are useful as report assets or setup evidence.

## Visual evidence

### Docker stack overview

![Docker overview](docker.jpg)

### Docker execution

![Docker run evidence](docker%20-%20run.jpg)

### InfluxDB access

![InfluxDB evidence](influxdb.jpg)

### Grafana access

![Grafana evidence](grafana.jpg)

### Proxy execution

![MQTT proxy evidence](mqtt%20proxy.jpg)

## Security note

The current Compose file contains real-looking local credentials and tokens for InfluxDB and uses anonymous MQTT access.

Before publishing the repository publicly, it is strongly recommended to:

- replace secrets with safe example values
- move sensitive values to environment templates
- disable anonymous broker access if stronger protection is needed
