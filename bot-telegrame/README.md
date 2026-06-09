# Telegram Bot Configuration

This folder contains the Telegram bot used by the `LibraryDeskSense` project for remote status queries and alert notifications.

## Main files

- `desk_bot.py`: main bot application
- `telegram_alerts.py`: helper module for sending Telegram alerts
- `requirements.txt`: Python dependencies
- `.env`: local environment configuration for the bot

## Purpose

The bot provides lightweight remote interaction with the smart desk platform. It can:

- report desk status
- show usage statistics
- show noise and light information
- forward alert events detected by the system

## Bot workflow

```mermaid
flowchart LR
    USER[Telegram User]
    TGAPI[Telegram Bot API]
    BOT[desk_bot.py]
    INFLUX[(InfluxDB)]
    EVENTS[desk_events]
    TELEMETRY[desk_telemetry]
    SESSIONS[desk_sessions]
    FORECASTS[desk_forecasts]

    USER -->|/status /stats /noise /light /help| TGAPI
    TGAPI -->|incoming updates| BOT
    BOT -->|query| INFLUX
    INFLUX --> TELEMETRY
    INFLUX --> SESSIONS
    INFLUX --> FORECASTS
    INFLUX --> EVENTS
    BOT -->|formatted reply| TGAPI
    TGAPI -->|message| USER

    EVENTS -. polled alerts .-> BOT
    BOT -. warning/alert notification .-> TGAPI
```

The Telegram bot has two main workflows:

1. command workflow
   The user sends a command such as `/status`, `/stats`, `/noise`, `/light`, or `/help`. The bot reads the required measurements from InfluxDB, formats the result, and sends the response back through the Telegram Bot API.

2. alert workflow
   The bot periodically polls `desk_events` in InfluxDB, filters warning or error events, applies basic deduplication, and sends alert notifications to the configured Telegram chat.

The Mermaid source of this workflow is also stored in [bot_workflow.mmd](/d:/project-iot-master/bot-telegrame/bot_workflow.mmd:1).

## Environment variables

The bot uses environment variables for both Telegram access and InfluxDB access.

### Telegram settings

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

### InfluxDB settings

- `INFLUX_URL`
- `INFLUX_TOKEN`
- `INFLUX_ORG`
- `INFLUX_BUCKET`

### Measurement names

- `TELEMETRY_MEASUREMENT`
- `SESSION_MEASUREMENT`
- `FORECAST_MEASUREMENT`
- `EVENT_MEASUREMENT`

### Project defaults

- `DEFAULT_DEVICE_ID`
- `DEFAULT_NOISE_THR`
- `DEFAULT_LIGHT_THR`
- `STATS_HOURS`

### Alert behavior

- `ALERT_LEVELS`
- `ALERT_POLL_INTERVAL`
- `ALERT_DEDUP_SECONDS`

## Local run

Install dependencies:

```bash
pip install -r requirements.txt
```

Start the bot:

```bash
python desk_bot.py
```

## Docker usage

In Docker Compose, the bot runs as:

- service name: `telegram-bot`
- image: `python:3.11-slim`
- env source: `bot-telegrame/.env`

## Important note

Do not publish real bot tokens or private chat identifiers in a public repository. If this repository is shared, replace secrets with safe example values first.
