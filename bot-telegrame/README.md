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
