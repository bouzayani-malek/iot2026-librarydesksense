import argparse
import asyncio
import json
import logging
import os
import socket
import sys
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS
from paho.mqtt import client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

try:
    import aiocoap
    from aiocoap import Context, Message, resource
except ImportError:
    aiocoap = None
    Context = None
    Message = None
    resource = None

APP_DIR = Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent
LOG_DIR = ROOT_DIR / "logs"
TEXT_LOG_PATH = LOG_DIR / "mqtt_proxy.log"
EVENT_LOG_PATH = LOG_DIR / "mqtt_events.jsonl"

INFLUX_URL = os.getenv("INFLUX_URL", "http://127.0.0.1:8086")
INFLUX_TOKEN = os.getenv(
    "INFLUX_TOKEN",
    "YW2h2eB0px9cf7XUqG0mO6h9KG1BD9ZmNgi-AYHkElonglOL3V-4mFZku-NKcsli0zWjqrmV3lYzgg-PbzP_lA==",
)
INFLUX_ORG = os.getenv("INFLUX_ORG", "myorg")
INFLUX_BUCKET = os.getenv("INFLUX_BUCKET", "mqtt")

MQTT_BROKER = os.getenv("MQTT_BROKER", "127.0.0.1")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_KEEPALIVE = int(os.getenv("MQTT_KEEPALIVE", "60"))
MQTT_CLIENT_ID = os.getenv("MQTT_CLIENT_ID", "python_proxy")
MQTT_CONNECT_RETRIES = int(os.getenv("MQTT_CONNECT_RETRIES", "5"))
MQTT_RETRY_DELAY = float(os.getenv("MQTT_RETRY_DELAY", "3"))
MQTT_EVENT_TOPIC = os.getenv("MQTT_EVENT_TOPIC", "smartdesk/events/#")
MQTT_CONFIG_TOPIC = os.getenv("MQTT_CONFIG_TOPIC", "smartdesk/config/#")

HTTP_HOST = os.getenv("PROXY_HTTP_HOST", "0.0.0.0")
HTTP_PORT = int(os.getenv("PROXY_HTTP_PORT", "8088"))
TELEMETRY_PATH = os.getenv("PROXY_HTTP_TELEMETRY_PATH", "/telemetry")
COAP_ENABLED = os.getenv("PROXY_COAP_ENABLED", "true").lower() in {"1", "true", "yes", "on"}
COAP_HOST = os.getenv("PROXY_COAP_HOST", "0.0.0.0")
COAP_PORT = int(os.getenv("PROXY_COAP_PORT", "5683"))
COAP_TELEMETRY_PATH = os.getenv("PROXY_COAP_TELEMETRY_PATH", "/telemetry")

DEVICE_ID = os.getenv("DEFAULT_DEVICE_ID", "desk-1")
DEFAULT_CONFIG = {
    "sampling_rate": float(os.getenv("DEFAULT_SAMPLING_RATE", "1.0")),
    "noise_thr": float(os.getenv("DEFAULT_NOISE_THR", "720")),
    "light_thr": float(os.getenv("DEFAULT_LIGHT_THR", "100")),
    "occupancy_timeout": float(os.getenv("DEFAULT_OCCUPANCY_TIMEOUT", "3.0")),
    "communication_mode": os.getenv("DEFAULT_COMMUNICATION_MODE", "http"),
}

FORECAST_TARGETS = ("noise", "light")
FORECAST_MIN_POINTS = int(os.getenv("FORECAST_MIN_POINTS", "6"))
FORECAST_HISTORY_LIMIT = int(os.getenv("FORECAST_HISTORY_LIMIT", "120"))
FORECAST_MEASUREMENT = "desk_forecasts"
EVENT_MEASUREMENT = "desk_events"
TELEMETRY_MEASUREMENT = "desk_telemetry"
SESSION_MEASUREMENT = "desk_sessions"
CONFIG_MEASUREMENT = "desk_config_changes"

STATUS_MAP = {
    "booting": "BOOTING",
    "connecting": "CONNECTING",
    "connected": "CONNECTED",
    "running": "RUNNING",
    "degraded": "DEGRADED",
    "stopped": "STOPPED",
}

WRITE_LOCK = threading.Lock()
DEVICE_STATE_LOCK = threading.Lock()
FORECAST_HISTORY = defaultdict(lambda: defaultdict(lambda: deque(maxlen=FORECAST_HISTORY_LIMIT)))
DEVICE_RUNTIME = defaultdict(
    lambda: {
        "config": DEFAULT_CONFIG.copy(),
        "occupied": False,
        "session_start": None,
        "last_occupied_seen": None,
        "last_values": {},
        "active_alerts": {"high_noise": False, "poor_lighting": False},
    }
)
MQTT_CLIENT = None
CLI_ARGS = None


def split_resource_path(path):
    return tuple(segment for segment in path.strip("/").split("/") if segment)


def utc_now():
    return datetime.now(timezone.utc)


def utc_now_iso():
    return utc_now().isoformat()


def ensure_log_dir():
    LOG_DIR.mkdir(exist_ok=True)
    if not EVENT_LOG_PATH.exists():
        EVENT_LOG_PATH.touch()


def setup_logger():
    ensure_log_dir()

    logger = logging.getLogger("mqtt_proxy")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)

    file_handler = logging.FileHandler(TEXT_LOG_PATH, encoding="utf-8")
    file_handler.setFormatter(formatter)

    logger.addHandler(console_handler)
    logger.addHandler(file_handler)
    logger.propagate = False
    return logger


LOGGER = setup_logger()


def parse_cli_args():
    parser = argparse.ArgumentParser(description="Smart desk MQTT/HTTP proxy")
    parser.add_argument("--host", default=HTTP_HOST, help="HTTP bind host")
    parser.add_argument("--port", type=int, default=HTTP_PORT, help="HTTP bind port")
    return parser.parse_args()


def write_event(level, event_type, message, **extra):
    payload = {
        "timestamp": utc_now_iso(),
        "level": level.upper(),
        "event": event_type,
        "message": message,
        **extra,
    }
    with EVENT_LOG_PATH.open("a", encoding="utf-8") as event_file:
        event_file.write(json.dumps(payload, ensure_ascii=True) + "\n")


def log_event(level, event_type, message, **extra):
    log_method = getattr(LOGGER, level.lower(), LOGGER.info)
    log_method(message)
    write_event(level, event_type, message, **extra)


def init_influx():
    log_event(
        "info",
        "startup",
        "Initializing smart desk proxy",
        status=STATUS_MAP["booting"],
        mqtt_broker=MQTT_BROKER,
        mqtt_port=MQTT_PORT,
        mqtt_event_topic=MQTT_EVENT_TOPIC,
        mqtt_config_topic=MQTT_CONFIG_TOPIC,
        influx_url=INFLUX_URL,
        influx_bucket=INFLUX_BUCKET,
        http_port=HTTP_PORT,
        telemetry_path=TELEMETRY_PATH,
        coap_enabled=COAP_ENABLED,
        coap_port=COAP_PORT,
        coap_telemetry_path=COAP_TELEMETRY_PATH,
    )
    influx_client = InfluxDBClient(
        url=INFLUX_URL,
        token=INFLUX_TOKEN,
        org=INFLUX_ORG,
    )
    write_api = influx_client.write_api(write_options=SYNCHRONOUS)
    return influx_client, write_api


INFLUX_CLIENT, WRITE_API = init_influx()


def write_points(*points):
    records = [point for point in points if point is not None]
    if not records:
        return
    with WRITE_LOCK:
        WRITE_API.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG, record=records)


def as_utc(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return utc_now()


def parse_payload_json(payload):
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        return None


def parse_iso_timestamp(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def normalize_measurement_value(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def write_config_change(device_id, config_name, old_value, new_value, source):
    point = (
        Point(CONFIG_MEASUREMENT)
        .tag("device_id", device_id)
        .tag("source", source)
        .tag("config_name", config_name)
        .field("old_value", str(old_value))
        .field("new_value", str(new_value))
        .time(utc_now())
    )
    write_points(point)
    log_event(
        "info",
        "config_updated",
        f"Updated {config_name} to {new_value} for {device_id}",
        status=STATUS_MAP["running"],
        device_id=device_id,
        config_name=config_name,
        old_value=old_value,
        new_value=new_value,
        source=source,
    )


def write_event_record(device_id, event_name, severity, message, occurred_at=None, **extra):
    event_time = as_utc(occurred_at)
    point = (
        Point(EVENT_MEASUREMENT)
        .tag("device_id", device_id)
        .tag("event_name", event_name)
        .tag("severity", severity.upper())
        .field("message", message)
        .time(event_time)
    )
    for key, value in extra.items():
        if isinstance(value, bool):
            point.field(key, value)
        elif isinstance(value, (int, float)):
            point.field(key, float(value))
        else:
            point.field(key, str(value))
    write_points(point)
    log_event(
        severity.lower(),
        event_name,
        message,
        status=STATUS_MAP["running"] if severity.upper() != "ERROR" else STATUS_MAP["degraded"],
        device_id=device_id,
        **extra,
    )


def evaluate_forecast(values):
    if len(values) < 3:
        return None, None
    errors = []
    for index in range(2, len(values)):
        history = values[:index]
        prediction = linear_forecast(history)
        errors.append(values[index] - prediction)
    if not errors:
        return None, None
    mae = sum(abs(error) for error in errors) / len(errors)
    mse = sum(error * error for error in errors) / len(errors)
    return mae, mse


def linear_forecast(values):
    if len(values) < 2:
        return values[-1]
    x_values = list(range(len(values)))
    x_mean = sum(x_values) / len(x_values)
    y_mean = sum(values) / len(values)
    denominator = sum((x - x_mean) ** 2 for x in x_values)
    if denominator == 0:
        return values[-1]
    slope = sum((x - x_mean) * (y - y_mean) for x, y in zip(x_values, values)) / denominator
    intercept = y_mean - (slope * x_mean)
    return intercept + slope * len(values)


def write_forecast(device_id, metric_name, metric_value, occurred_at):
    history = FORECAST_HISTORY[device_id][metric_name]
    history.append(float(metric_value))
    if len(history) < FORECAST_MIN_POINTS:
        return

    predicted_value = linear_forecast(list(history))
    mae, mse = evaluate_forecast(list(history))
    point = (
        Point(FORECAST_MEASUREMENT)
        .tag("device_id", device_id)
        .tag("metric", metric_name)
        .field("predicted_value", float(predicted_value))
        .field("mae", float(mae if mae is not None else 0.0))
        .field("mse", float(mse if mse is not None else 0.0))
        .time(as_utc(occurred_at))
    )
    write_points(point)
    log_event(
        "info",
        "forecast_updated",
        f"Forecast updated for {metric_name}: next value {predicted_value:.2f}",
        status=STATUS_MAP["running"],
        device_id=device_id,
        metric=metric_name,
        predicted_value=round(predicted_value, 4),
        mae=round(mae, 4) if mae is not None else None,
        mse=round(mse, 4) if mse is not None else None,
    )


def update_sessions(device_id, occupancy_value, occurred_at):
    runtime = DEVICE_RUNTIME[device_id]
    config = runtime["config"]
    occupied = occupancy_value >= 1
    now_ts = as_utc(occurred_at)

    if occupied:
        runtime["last_occupied_seen"] = now_ts
        if not runtime["occupied"]:
            runtime["occupied"] = True
            runtime["session_start"] = now_ts
            write_event_record(
                device_id,
                "desk_occupied",
                "info",
                f"Desk {device_id} became occupied",
                occurred_at=now_ts,
            )
        return

    if not runtime["occupied"]:
        return

    last_seen = runtime["last_occupied_seen"] or runtime["session_start"] or now_ts
    elapsed = (now_ts - last_seen).total_seconds()
    if elapsed < float(config["occupancy_timeout"]):
        return

    session_start = runtime["session_start"] or last_seen
    duration_seconds = max((last_seen - session_start).total_seconds(), 0.0)
    point = (
        Point(SESSION_MEASUREMENT)
        .tag("device_id", device_id)
        .field("duration_seconds", float(duration_seconds))
        .field("occupied", False)
        .time(now_ts)
    )
    write_points(point)
    write_event_record(
        device_id,
        "desk_released",
        "info",
        f"Desk {device_id} released after {duration_seconds:.1f}s",
        occurred_at=now_ts,
        duration_seconds=duration_seconds,
    )
    runtime["occupied"] = False
    runtime["session_start"] = None
    runtime["last_occupied_seen"] = None


def maybe_emit_threshold_event(device_id, metric_name, metric_value, occurred_at):
    runtime = DEVICE_RUNTIME[device_id]
    config = runtime["config"]
    alerts = runtime["active_alerts"]

    if metric_name == "noise":
        threshold = float(config["noise_thr"])
        active = metric_value > threshold
        alert_key = "high_noise"
        label = "High noise"
    elif metric_name == "light":
        threshold = float(config["light_thr"])
        active = metric_value < threshold
        alert_key = "poor_lighting"
        label = "Poor lighting"
    else:
        return

    if active and not alerts[alert_key]:
        alerts[alert_key] = True
        write_event_record(
            device_id,
            alert_key,
            "warning",
            f"{label} detected on {device_id}",
            occurred_at=occurred_at,
            metric=metric_name,
            value=metric_value,
            threshold=threshold,
        )
    elif (not active) and alerts[alert_key]:
        alerts[alert_key] = False
        write_event_record(
            device_id,
            f"{alert_key}_cleared",
            "info",
            f"{label} cleared on {device_id}",
            occurred_at=occurred_at,
            metric=metric_name,
            value=metric_value,
            threshold=threshold,
        )


def write_telemetry(data, communication_mode, source, payload_size=None):
    received_at = utc_now()
    payload_timestamp = parse_iso_timestamp(data.get("timestamp"))
    occurred_at = payload_timestamp or received_at
    device_id = str(data.get("device_id", DEVICE_ID))
    metrics = {
        "pir": normalize_measurement_value(data.get("pir")),
        "light": normalize_measurement_value(data.get("light")),
        "noise": normalize_measurement_value(data.get("noise")),
    }

    if all(value is None for value in metrics.values()):
        raise ValueError("Telemetry payload must include at least one numeric value.")

    point = (
        Point(TELEMETRY_MEASUREMENT)
        .tag("device_id", device_id)
        .tag("communication_mode", communication_mode)
        .tag("source", source)
        .time(occurred_at)
    )
    if payload_size is not None:
        point.field("payload_bytes", float(payload_size))

    latency_seconds = None
    if payload_timestamp is not None:
        latency_seconds = max((received_at - payload_timestamp).total_seconds(), 0.0)
        point.field("ingest_latency_seconds", float(latency_seconds))

    with DEVICE_STATE_LOCK:
        runtime = DEVICE_RUNTIME[device_id]
        runtime["last_values"].update({key: value for key, value in metrics.items() if value is not None})
        for metric_name, metric_value in metrics.items():
            if metric_value is None:
                continue
            point.field(metric_name, float(metric_value))
            if metric_name in FORECAST_TARGETS:
                write_forecast(device_id, metric_name, metric_value, occurred_at)
                maybe_emit_threshold_event(device_id, metric_name, metric_value, occurred_at)
        if metrics["pir"] is not None:
            update_sessions(device_id, metrics["pir"], occurred_at)

    write_points(point)
    log_event(
        "info",
        "telemetry_ingested",
        f"Stored telemetry for {device_id} via {communication_mode}",
        status=STATUS_MAP["running"],
        device_id=device_id,
        communication_mode=communication_mode,
        source=source,
        pir=metrics["pir"],
        light=metrics["light"],
        noise=metrics["noise"],
        payload_bytes=payload_size,
        device_timestamp_provided=payload_timestamp is not None,
        ingest_latency_seconds=round(latency_seconds, 4) if latency_seconds is not None else None,
    )
    return {
        "device_id": device_id,
        "timestamp": occurred_at.isoformat(),
        "communication_mode": communication_mode,
        "stored_metrics": [name for name, value in metrics.items() if value is not None],
    }


def apply_config_update(device_id, config_name, new_value, source):
    runtime = DEVICE_RUNTIME[device_id]
    if config_name not in runtime["config"]:
        raise ValueError(f"Unsupported config name: {config_name}")

    old_value = runtime["config"][config_name]
    if config_name in {"sampling_rate", "noise_thr", "light_thr", "occupancy_timeout"}:
        new_value = float(new_value)
    else:
        new_value = str(new_value)

    runtime["config"][config_name] = new_value
    write_config_change(device_id, config_name, old_value, new_value, source)
    return new_value


def handle_mqtt_event_message(topic, payload):
    data = parse_payload_json(payload)
    if not data:
        data = {"message": payload}
    device_id = str(data.get("device_id", DEVICE_ID))
    event_name = data.get("event") or topic.split("/")[-1]
    severity = str(data.get("severity", "info")).lower()
    message = data.get("message") or f"MQTT event received on {topic}"

    extra = {key: value for key, value in data.items() if key not in {"device_id", "event", "severity", "message", "timestamp"}}
    occurred_at = parse_iso_timestamp(data.get("timestamp"))
    write_event_record(
        device_id,
        event_name,
        severity,
        message,
        occurred_at=occurred_at,
        topic=topic,
        **extra,
    )


def handle_mqtt_config_message(topic, payload):
    data = parse_payload_json(payload)
    if data is None:
        config_name = topic.split("/")[-1]
        data = {"config_name": config_name, "value": payload}

    device_id = str(data.get("device_id", DEVICE_ID))
    config_name = data.get("config_name") or topic.split("/")[-1]
    if "value" not in data:
        raise ValueError("MQTT config payload must provide a value.")
    value = apply_config_update(device_id, config_name, data["value"], source="mqtt")
    return {"device_id": device_id, "config_name": config_name, "value": value}


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code == 0:
        log_event(
            "info",
            "mqtt_connected",
            f"Connected to MQTT broker {MQTT_BROKER}:{MQTT_PORT}",
            status=STATUS_MAP["connected"],
            mqtt_broker=MQTT_BROKER,
            mqtt_port=MQTT_PORT,
            mqtt_event_topic=MQTT_EVENT_TOPIC,
            mqtt_config_topic=MQTT_CONFIG_TOPIC,
        )
        client.subscribe(MQTT_EVENT_TOPIC)
        client.subscribe(MQTT_CONFIG_TOPIC)
        log_event(
            "info",
            "mqtt_subscribed",
            "Subscribed to MQTT event and config topics",
            status=STATUS_MAP["running"],
            mqtt_event_topic=MQTT_EVENT_TOPIC,
            mqtt_config_topic=MQTT_CONFIG_TOPIC,
        )
        return

    log_event(
        "error",
        "mqtt_connect_rejected",
        f"MQTT broker rejected connection with code {reason_code}",
        status=STATUS_MAP["degraded"],
        reason_code=str(reason_code),
    )


def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
    if reason_code == 0:
        log_event(
            "info",
            "mqtt_disconnected",
            "Disconnected from MQTT broker",
            status=STATUS_MAP["stopped"],
        )
        return

    log_event(
        "warning",
        "mqtt_disconnect_unexpected",
        f"Unexpected disconnection from MQTT broker: {reason_code}",
        status=STATUS_MAP["degraded"],
        reason_code=str(reason_code),
    )


def on_message(client, userdata, msg):
    payload = msg.payload.decode(errors="replace").strip()
    log_event(
        "info",
        "mqtt_message_received",
        f"Received message on {msg.topic}: {payload}",
        status=STATUS_MAP["running"],
        topic=msg.topic,
        payload=payload,
    )

    try:
        if msg.topic.startswith(MQTT_CONFIG_TOPIC.replace("#", "").rstrip("/")):
            result = handle_mqtt_config_message(msg.topic, payload)
            log_event(
                "info",
                "mqtt_config_applied",
                f"Applied config {result['config_name']}={result['value']} for {result['device_id']}",
                status=STATUS_MAP["running"],
                **result,
            )
        else:
            handle_mqtt_event_message(msg.topic, payload)
    except Exception as exc:
        log_event(
            "error",
            "mqtt_processing_error",
            f"Failed to process MQTT message: {exc}",
            status=STATUS_MAP["degraded"],
            topic=msg.topic,
            payload=payload,
            error=str(exc),
        )


def create_client():
    client = mqtt.Client(
        callback_api_version=CallbackAPIVersion.VERSION2,
        client_id=MQTT_CLIENT_ID,
    )
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    return client


def connect_with_retries(client):
    last_error = None

    for attempt in range(1, MQTT_CONNECT_RETRIES + 1):
        try:
            log_event(
                "info",
                "mqtt_connecting",
                f"Connecting to MQTT broker {MQTT_BROKER}:{MQTT_PORT} "
                f"(attempt {attempt}/{MQTT_CONNECT_RETRIES})",
                status=STATUS_MAP["connecting"],
                mqtt_broker=MQTT_BROKER,
                mqtt_port=MQTT_PORT,
                attempt=attempt,
                max_attempts=MQTT_CONNECT_RETRIES,
            )
            client.connect(MQTT_BROKER, MQTT_PORT, MQTT_KEEPALIVE)
            return True
        except (ConnectionRefusedError, TimeoutError, socket.gaierror, OSError) as exc:
            last_error = exc
            log_event(
                "warning",
                "mqtt_connect_failed",
                f"Connection attempt {attempt} failed: {exc}",
                status=STATUS_MAP["degraded"],
                mqtt_broker=MQTT_BROKER,
                mqtt_port=MQTT_PORT,
                attempt=attempt,
                max_attempts=MQTT_CONNECT_RETRIES,
                error=str(exc),
            )
            if attempt < MQTT_CONNECT_RETRIES:
                time.sleep(MQTT_RETRY_DELAY)

    log_event(
        "error",
        "mqtt_connect_exhausted",
        (
            f"Unable to connect to MQTT broker at {MQTT_BROKER}:{MQTT_PORT}. "
            "Make sure the broker is running and reachable."
        ),
        status=STATUS_MAP["stopped"],
        mqtt_broker=MQTT_BROKER,
        mqtt_port=MQTT_PORT,
        error=str(last_error) if last_error else None,
    )
    return False


class TelemetryHandler(BaseHTTPRequestHandler):
    def _send_json(self, status_code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != TELEMETRY_PATH:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown path"})
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(content_length)
            data = json.loads(raw_body.decode("utf-8"))
            result = write_telemetry(
                data,
                communication_mode="http",
                source="http",
                payload_size=len(raw_body),
            )
            self._send_json(HTTPStatus.ACCEPTED, {"status": "accepted", **result})
        except json.JSONDecodeError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Body must be valid JSON."})
        except Exception as exc:
            log_event(
                "error",
                "http_ingest_error",
                f"HTTP telemetry ingest failed: {exc}",
                status=STATUS_MAP["degraded"],
                error=str(exc),
            )
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def do_GET(self):
        if self.path == "/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "telemetry_path": TELEMETRY_PATH,
                    "mqtt_event_topic": MQTT_EVENT_TOPIC,
                    "mqtt_config_topic": MQTT_CONFIG_TOPIC,
                },
            )
            return

        if self.path == "/config":
            snapshot = {}
            with DEVICE_STATE_LOCK:
                for device_id, runtime in DEVICE_RUNTIME.items():
                    snapshot[device_id] = runtime["config"]
            self._send_json(HTTPStatus.OK, snapshot)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown path"})

    def do_PUT(self):
        if self.path != "/config":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown path"})
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(content_length)
            data = json.loads(raw_body.decode("utf-8"))
            device_id = str(data.get("device_id", DEVICE_ID))
            config_name = data["config_name"]
            new_value = apply_config_update(device_id, config_name, data["value"], source="http")
            self._send_json(
                HTTPStatus.OK,
                {
                    "device_id": device_id,
                    "config_name": config_name,
                    "value": new_value,
                },
            )
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def log_message(self, format, *args):
        return


if resource is not None:
    class CoAPTelemetryResource(resource.Resource):
        async def render_post(self, request):
            try:
                payload_text = request.payload.decode("utf-8")
                data = json.loads(payload_text)
                result = write_telemetry(
                    data,
                    communication_mode="coap",
                    source="coap",
                    payload_size=len(request.payload),
                )
                body = json.dumps({"status": "accepted", **result}).encode("utf-8")
                return Message(code=aiocoap.CHANGED, payload=body, content_format=50)
            except json.JSONDecodeError:
                body = json.dumps({"error": "Payload must be valid JSON."}).encode("utf-8")
                return Message(code=aiocoap.BAD_REQUEST, payload=body, content_format=50)
            except Exception as exc:
                log_event(
                    "error",
                    "coap_ingest_error",
                    f"CoAP telemetry ingest failed: {exc}",
                    status=STATUS_MAP["degraded"],
                    error=str(exc),
                )
                body = json.dumps({"error": str(exc)}).encode("utf-8")
                return Message(code=aiocoap.BAD_REQUEST, payload=body, content_format=50)


class CoAPServerHandle:
    def __init__(self, loop, thread):
        self.loop = loop
        self.thread = thread

    def shutdown(self):
        if not self.thread.is_alive():
            return
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=5)


def start_http_server():
    bind_host = CLI_ARGS.host if CLI_ARGS else HTTP_HOST
    bind_port = CLI_ARGS.port if CLI_ARGS else HTTP_PORT
    server = ThreadingHTTPServer((bind_host, bind_port), TelemetryHandler)
    log_event(
        "info",
        "http_server_started",
        f"HTTP telemetry server listening on {bind_host}:{bind_port}{TELEMETRY_PATH}",
        status=STATUS_MAP["running"],
        http_host=bind_host,
        http_port=bind_port,
        telemetry_path=TELEMETRY_PATH,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def start_coap_server():
    if not COAP_ENABLED:
        log_event(
            "info",
            "coap_server_disabled",
            "CoAP telemetry server is disabled by configuration",
            status=STATUS_MAP["running"],
            coap_enabled=False,
        )
        return None

    if aiocoap is None or resource is None or Context is None or Message is None:
        log_event(
            "warning",
            "coap_dependency_missing",
            "CoAP support unavailable because aiocoap is not installed",
            status=STATUS_MAP["degraded"],
            coap_enabled=True,
        )
        return None

    loop = asyncio.new_event_loop()
    ready = threading.Event()
    state = {}
    resource_path = split_resource_path(COAP_TELEMETRY_PATH)

    def run_server():
        asyncio.set_event_loop(loop)

        async def setup():
            site = resource.Site()
            site.add_resource(resource_path, CoAPTelemetryResource())
            return await Context.create_server_context(site, bind=(COAP_HOST, COAP_PORT))

        try:
            state["context"] = loop.run_until_complete(setup())
        except Exception as exc:
            state["error"] = exc
        finally:
            ready.set()

        if "context" not in state:
            return

        try:
            loop.run_forever()
        finally:
            try:
                loop.run_until_complete(state["context"].shutdown())
            finally:
                loop.close()

    thread = threading.Thread(target=run_server, daemon=True, name="coap-server")
    thread.start()
    ready.wait(timeout=5)

    if "error" in state:
        log_event(
            "error",
            "coap_server_error",
            f"Unable to start CoAP server: {state['error']}",
            status=STATUS_MAP["degraded"],
            coap_host=COAP_HOST,
            coap_port=COAP_PORT,
            coap_telemetry_path=COAP_TELEMETRY_PATH,
            error=str(state["error"]),
        )
        return None

    if "context" not in state:
        log_event(
            "error",
            "coap_server_timeout",
            "CoAP server did not finish initialization in time",
            status=STATUS_MAP["degraded"],
            coap_host=COAP_HOST,
            coap_port=COAP_PORT,
            coap_telemetry_path=COAP_TELEMETRY_PATH,
        )
        return None

    log_event(
        "info",
        "coap_server_started",
        f"CoAP telemetry server listening on {COAP_HOST}:{COAP_PORT}{COAP_TELEMETRY_PATH}",
        status=STATUS_MAP["running"],
        coap_host=COAP_HOST,
        coap_port=COAP_PORT,
        coap_telemetry_path=COAP_TELEMETRY_PATH,
    )
    return CoAPServerHandle(loop, thread)


def main():
    global MQTT_CLIENT, CLI_ARGS
    CLI_ARGS = parse_cli_args()
    MQTT_CLIENT = create_client()

    if not connect_with_retries(MQTT_CLIENT):
        raise SystemExit(1)

    http_server = start_http_server()
    coap_server = start_coap_server()

    log_event(
        "info",
        "proxy_running",
        "Smart desk proxy is running",
        status=STATUS_MAP["running"],
    )

    MQTT_CLIENT.loop_start()
    try:
        while True:
            time.sleep(1)
    finally:
        MQTT_CLIENT.loop_stop()
        if coap_server is not None:
            coap_server.shutdown()
        http_server.shutdown()
        http_server.server_close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log_event(
            "info",
            "shutdown_requested",
            "Shutdown requested by user",
            status=STATUS_MAP["stopped"],
        )
    finally:
        try:
            INFLUX_CLIENT.close()
        except Exception:
            pass
