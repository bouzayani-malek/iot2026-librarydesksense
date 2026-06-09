import os
import time
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread

from dotenv import load_dotenv
from influxdb_client import InfluxDBClient

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
from telegram_alerts import DEFAULT_CHAT_ID, get_updates, send_telegram

load_dotenv(BASE_DIR / ".env")

INFLUX_URL = os.getenv("INFLUX_URL", "http://127.0.0.1:8086")
INFLUX_TOKEN = os.getenv(
    "INFLUX_TOKEN",
    "YW2h2eB0px9cf7XUqG0mO6h9KG1BD9ZmNgi-AYHkElonglOL3V-4mFZku-NKcsli0zWjqrmV3lYzgg-PbzP_lA==",
)
INFLUX_ORG = os.getenv("INFLUX_ORG", "myorg")
INFLUX_BUCKET = os.getenv("INFLUX_BUCKET", "mqtt")
TELEMETRY_MEASUREMENT = os.getenv("TELEMETRY_MEASUREMENT", "desk_telemetry")
SESSION_MEASUREMENT = os.getenv("SESSION_MEASUREMENT", "desk_sessions")
FORECAST_MEASUREMENT = os.getenv("FORECAST_MEASUREMENT", "desk_forecasts")
EVENT_MEASUREMENT = os.getenv("EVENT_MEASUREMENT", "desk_events")

NOISE_TOPIC = os.getenv("NOISE_TOPIC", "test/topic")
LIGHT_TOPIC = os.getenv("LIGHT_TOPIC", "test/topic")
DESK_STATUS_TOPIC = os.getenv("DESK_STATUS_TOPIC", "test/topic")
DEVICE_ID = os.getenv("DEFAULT_DEVICE_ID", "desk-1")
STATS_HOURS = int(os.getenv("STATS_HOURS", "24"))
NOISE_THRESHOLD = float(os.getenv("DEFAULT_NOISE_THR", "720"))
LIGHT_THRESHOLD = float(os.getenv("DEFAULT_LIGHT_THR", "100"))
ALERT_LEVELS = {
    level.strip().upper()
    for level in os.getenv("ALERT_LEVELS", "WARNING,ERROR").split(",")
    if level.strip()
}
ALERT_POLL_INTERVAL = float(os.getenv("ALERT_POLL_INTERVAL", "2"))
ALERT_DEDUP_SECONDS = int(os.getenv("ALERT_DEDUP_SECONDS", "60"))

COMMANDS = {
    "/status": "current desk status",
    "/stats": "recent telemetry and session stats",
    "/noise": "latest noise reading",
    "/light": "latest light reading",
    "/help": "available commands",
}


def parse_timestamp(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def format_timestamp(value):
    if not value:
        return "no data"
    return value.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def escape_flux(value):
    return value.replace("\\", "\\\\").replace('"', '\\"')


def flux_time(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_command(text):
    command = text.strip().split()[0].lower()
    return command.split("@")[0]


def describe_noise(value):
    if value < NOISE_THRESHOLD * 0.7:
        return "Quiet"
    if value <= NOISE_THRESHOLD:
        return "Moderate"
    if value <= NOISE_THRESHOLD * 1.15:
        return "High"
    return "Very high"


def describe_light(value):
    if value < LIGHT_THRESHOLD * 0.8:
        return "Dim"
    if value <= LIGHT_THRESHOLD * 1.2:
        return "Balanced"
    if value <= LIGHT_THRESHOLD * 3:
        return "Bright"
    return "Very bright"


def describe_desk_state(value):
    return "Occupied" if value >= 1 else "Vacant"


def format_metric_line(label, value, qualifier, timestamp):
    return (
        f"{label}\n"
        f"- Value: {value:.2f}\n"
        f"- Level: {qualifier}\n"
        f"- Time: {format_timestamp(timestamp)}"
    )


def is_authorized_chat(chat_id):
    return str(chat_id) == str(DEFAULT_CHAT_ID) if DEFAULT_CHAT_ID else True


class InfluxRepository:
    def __init__(self):
        self.client = InfluxDBClient(
            url=INFLUX_URL,
            token=INFLUX_TOKEN,
            org=INFLUX_ORG,
        )
        self.query_api = self.client.query_api()

    def close(self):
        self.client.close()

    def _query_event_messages(self, range_window, levels=None, limit=None, sort_desc=False):
        sort_order = "true" if sort_desc else "false"
        flux = f'''
from(bucket: "{INFLUX_BUCKET}")
  |> range(start: {range_window})
  |> filter(fn: (r) => r._measurement == "{EVENT_MEASUREMENT}")
  |> filter(fn: (r) => r.device_id == "{DEVICE_ID}")
  |> filter(fn: (r) => r._field == "message")
'''
        if levels:
            level_filters = " or ".join(
                f'r.severity == "{escape_flux(level)}"' for level in sorted(levels)
            )
            flux += f"  |> filter(fn: (r) => {level_filters})\n"
        flux += f'  |> sort(columns: ["_time"], desc: {sort_order})\n'
        if limit is not None:
            flux += f"  |> limit(n: {limit})\n"

        tables = self.query_api.query(flux)
        events = []
        for table in tables:
            for record in table.records:
                events.append(
                    {
                        "timestamp": record.get_time(),
                        "level": str(record.values.get("severity", "INFO")).upper(),
                        "event": record.values.get("event_name", "unknown"),
                        "message": record.get_value(),
                        "device_id": record.values.get("device_id", DEVICE_ID),
                    }
                )
        return events

    def _query_topic(self, topic, range_window, limit=None):
        flux = f'''
from(bucket: "{INFLUX_BUCKET}")
  |> range(start: {range_window})
  |> filter(fn: (r) => r._measurement == "{TELEMETRY_MEASUREMENT}")
  |> filter(fn: (r) => r.device_id == "{DEVICE_ID}")
  |> filter(fn: (r) => r._field == "{topic}")
  |> sort(columns: ["_time"], desc: true)
'''
        if limit is not None:
            flux += f'  |> limit(n: {limit})\n'
        tables = self.query_api.query(flux)

        records = []
        for table in tables:
            for record in table.records:
                try:
                    numeric_value = float(record.get_value())
                except (TypeError, ValueError):
                    continue
                records.append(
                    {
                        "topic": topic,
                        "value": numeric_value,
                        "time": record.get_time(),
                    }
                )
        return records

    def latest_value(self, topic):
        records = self._query_topic(topic, "-30d", limit=1)
        return records[0] if records else None

    def recent_stats(self, topic, hours):
        records = self._query_topic(topic, f"-{hours}h")
        if not records:
            return None

        values = [record["value"] for record in records]
        return {
            "topic": topic,
            "count": len(values),
            "min": min(values),
            "max": max(values),
            "avg": sum(values) / len(values),
            "latest": records[0],
        }

    def recent_session_summary(self, hours):
        flux = f'''
from(bucket: "{INFLUX_BUCKET}")
  |> range(start: -{hours}h)
  |> filter(fn: (r) => r._measurement == "{SESSION_MEASUREMENT}")
  |> filter(fn: (r) => r.device_id == "{DEVICE_ID}")
  |> filter(fn: (r) => r._field == "duration_seconds")
'''
        tables = self.query_api.query(flux)
        durations = []
        for table in tables:
            for record in table.records:
                try:
                    durations.append(float(record.get_value()))
                except (TypeError, ValueError):
                    continue
        if not durations:
            return None
        return {
            "count": len(durations),
            "avg": sum(durations) / len(durations),
            "max": max(durations),
        }

    def latest_forecast(self, metric):
        flux = f'''
from(bucket: "{INFLUX_BUCKET}")
  |> range(start: -30d)
  |> filter(fn: (r) => r._measurement == "{FORECAST_MEASUREMENT}")
  |> filter(fn: (r) => r.device_id == "{DEVICE_ID}")
  |> filter(fn: (r) => r.metric == "{metric}")
  |> sort(columns: ["_time"], desc: true)
  |> limit(n: 20)
'''
        tables = self.query_api.query(flux)
        record_map = {}
        latest_time = None
        for table in tables:
            for record in table.records:
                record_time = record.get_time()
                if latest_time is None:
                    latest_time = record_time
                if record_time != latest_time:
                    continue
                record_map[record.get_field()] = record.get_value()
        if not record_map:
            return None
        return {
            "metric": metric,
            "predicted_value": record_map.get("predicted_value"),
            "mae": record_map.get("mae"),
            "mse": record_map.get("mse"),
        }

    def latest_event(self):
        events = self._query_event_messages("-30d", limit=1, sort_desc=True)
        if not events:
            return {}
        event = events[0]
        return {
            "timestamp": flux_time(event["timestamp"]),
            "level": event["level"],
            "event": event["event"],
            "message": event["message"],
            "device_id": event["device_id"],
        }

    def recent_alert_events(self, since, levels):
        range_window = flux_time(since.astimezone(timezone.utc))
        events = self._query_event_messages(range_window, levels=levels, sort_desc=False)
        return [event for event in events if event["timestamp"] > since]


class ProxyAlertWatcher:
    def __init__(self, repository, stop_event):
        self.repository = repository
        self.stop_event = stop_event
        self.last_seen_time = self._initial_cursor()
        self.last_sent_at = {}

    def _initial_cursor(self):
        latest_alert = self.repository._query_event_messages(
            "-30d",
            levels=ALERT_LEVELS,
            limit=1,
            sort_desc=True,
        )
        if latest_alert:
            return latest_alert[0]["timestamp"]
        return datetime.now(timezone.utc)

    def _iter_new_events(self):
        events = self.repository.recent_alert_events(self.last_seen_time, ALERT_LEVELS)
        if events:
            self.last_seen_time = max(event["timestamp"] for event in events)
        return events

    def _should_send_alert(self, event):
        level = str(event.get("level", "")).upper()
        if level not in ALERT_LEVELS:
            return False

        signature = (
            level,
            event.get("event", ""),
            event.get("message", ""),
        )
        now = time.time()
        last_sent = self.last_sent_at.get(signature)
        if last_sent and (now - last_sent) < ALERT_DEDUP_SECONDS:
            return False

        self.last_sent_at[signature] = now
        return True

    def _format_alert(self, event):
        timestamp = format_timestamp(event.get("timestamp"))
        return (
            "SmartDesk alert\n"
            f"- Level: {event.get('level', 'UNKNOWN')}\n"
            f"- Event: {event.get('event', 'unknown')}\n"
            f"- Time: {timestamp}\n"
            f"- Message: {event.get('message', 'No details')}"
        )

    def run(self):
        while not self.stop_event.is_set():
            for event in self._iter_new_events():
                if not self._should_send_alert(event):
                    continue
                try:
                    send_telegram(self._format_alert(event))
                except Exception as exc:
                    print(f"Failed to send alert to Telegram: {exc}")
            self.stop_event.wait(ALERT_POLL_INTERVAL)


def format_measurement_reply(title, topic, measurement):
    if not measurement:
        return f"{title}\n- Topic: {topic}\n- Status: No data available in InfluxDB."

    qualifier = describe_noise(measurement["value"]) if topic == "noise" else describe_light(measurement["value"])

    return f"{format_metric_line(title, measurement['value'], qualifier, measurement['time'])}\n- Topic: {topic}"


def build_status_message(repository):
    last_event = repository.latest_event()
    proxy_time = parse_timestamp(last_event.get("timestamp"))

    noise = repository.latest_value("noise")
    light = repository.latest_value("light")
    desk = repository.latest_value("pir")
    latest_measurement_time = max(
        [measurement["time"] for measurement in [noise, light, desk] if measurement],
        default=None,
    )
    proxy_status = (
        "RUNNING"
        if latest_measurement_time
        and (datetime.now(timezone.utc) - latest_measurement_time).total_seconds() < 180
        else "UNKNOWN"
    )

    if desk:
        desk_label = describe_desk_state(desk["value"])
        desk_line = f"- Desk state: {desk_label}"
    else:
        desk_line = "- Desk state: No data"

    lines = [
        "SmartDesk status",
        f"- Device: {DEVICE_ID}",
        f"- Proxy: {proxy_status}",
        f"- Last proxy event: {format_timestamp(proxy_time)}",
        desk_line,
        (
            f"- Noise: {noise['value']:.2f} ({describe_noise(noise['value'])})"
            if noise
            else "- Noise: No data"
        ),
        (
            f"- Light: {light['value']:.2f} ({describe_light(light['value'])})"
            if light
            else "- Light: No data"
        ),
    ]
    if last_event.get("message"):
        lines.append(f"- Latest event: {last_event['message']}")
    return "\n".join(lines)


def build_stats_message(repository):
    topics = [("Noise", "noise"), ("Light", "light")]
    lines = [f"SmartDesk stats ({STATS_HOURS}h)"]

    for label, topic in topics:
        stats = repository.recent_stats(topic, STATS_HOURS)
        if not stats:
            lines.append(f"{label}\n- Status: No data for topic {topic}")
            continue
        latest_value = stats["latest"]["value"]
        qualifier = describe_noise(latest_value) if topic == "noise" else describe_light(latest_value)
        lines.append(
            f"{label}\n"
            f"- Samples: {stats['count']}\n"
            f"- Latest: {latest_value:.2f} ({qualifier})\n"
            f"- Average: {stats['avg']:.2f}\n"
            f"- Minimum: {stats['min']:.2f}\n"
            f"- Maximum: {stats['max']:.2f}"
        )

    sessions = repository.recent_session_summary(STATS_HOURS)
    if sessions:
        lines.append(
            "Sessions\n"
            f"- Count: {sessions['count']}\n"
            f"- Average duration: {sessions['avg']:.2f}s\n"
            f"- Maximum duration: {sessions['max']:.2f}s"
        )

    noise_forecast = repository.latest_forecast("noise")
    if noise_forecast:
        lines.append(
            "Noise forecast\n"
            f"- Next expected value: {float(noise_forecast['predicted_value']):.2f}\n"
            f"- MAE: {float(noise_forecast['mae']):.2f}\n"
            f"- MSE: {float(noise_forecast['mse']):.2f}"
        )

    return "\n\n".join(lines)


def build_help_message():
    lines = ["SmartDesk bot commands:"]
    for command, description in COMMANDS.items():
        lines.append(f"- {command}: {description}")
    return "\n".join(lines)


def build_command_reply(command, repository):
    if command == "/status":
        return build_status_message(repository)
    if command == "/stats":
        return build_stats_message(repository)
    if command == "/noise":
        return format_measurement_reply(
            "Noise level",
            "noise",
            repository.latest_value("noise"),
        )
    if command == "/light":
        return format_measurement_reply(
            "Light level",
            "light",
            repository.latest_value("light"),
        )
    if command in {"/help", "/start"}:
        return build_help_message()
    return "Unknown command. Use /help."


def handle_updates(repository, offset):
    updates = get_updates(offset=offset, timeout=20)
    next_offset = offset

    for update in updates:
        next_offset = update["update_id"] + 1
        message = update.get("message") or {}
        text = message.get("text")
        chat = message.get("chat") or {}
        chat_id = chat.get("id")

        if not text or not chat_id:
            continue

        if not is_authorized_chat(chat_id):
            send_telegram("Unauthorized chat.", chat_id=chat_id)
            continue

        command = normalize_command(text)
        reply = build_command_reply(command, repository)
        send_telegram(reply, chat_id=chat_id)

    return next_offset


def main():
    repository = InfluxRepository()
    stop_event = Event()
    watcher = ProxyAlertWatcher(repository, stop_event)
    watcher_thread = Thread(target=watcher.run, daemon=True)
    watcher_thread.start()

    print("DeskSense Telegram bot is running.")
    offset = None

    try:
        while True:
            try:
                offset = handle_updates(repository, offset)
            except Exception as exc:
                print(f"Bot loop error: {exc}")
                time.sleep(5)
    except KeyboardInterrupt:
        print("DeskSense Telegram bot stopped.")
    finally:
        stop_event.set()
        watcher_thread.join(timeout=2)
        repository.close()


if __name__ == "__main__":
    main()
