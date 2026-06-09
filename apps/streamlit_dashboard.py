import json
import os
import signal
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

try:
    import docker
except ImportError:
    docker = None


APP_DIR = Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent
LOG_DIR = ROOT_DIR / "logs"
PROJECT_OVERVIEW_PATH = ROOT_DIR / "PROJECT_OVERVIEW.md"
TEXT_LOG_PATH = LOG_DIR / "mqtt_proxy.log"
EVENT_LOG_PATH = LOG_DIR / "mqtt_events.jsonl"
PID_FILE_PATH = LOG_DIR / "mqtt_proxy.pid"
PROXY_SCRIPT_PATH = APP_DIR / "mqtt_proxy.py"

PROXY_HTTP_PORT = int(os.getenv("PROXY_HTTP_PORT", "8088"))
PROXY_HTTP_TELEMETRY_PATH = os.getenv("PROXY_HTTP_TELEMETRY_PATH", "/telemetry")
PROXY_COAP_ENABLED = os.getenv("PROXY_COAP_ENABLED", "true").lower() in {"1", "true", "yes", "on"}
PROXY_COAP_PORT = int(os.getenv("PROXY_COAP_PORT", "5683"))
PROXY_COAP_TELEMETRY_PATH = os.getenv("PROXY_COAP_TELEMETRY_PATH", "/telemetry")
MQTT_EVENT_TOPIC = os.getenv("MQTT_EVENT_TOPIC", "smartdesk/events/#")
MQTT_CONFIG_TOPIC = os.getenv("MQTT_CONFIG_TOPIC", "smartdesk/config/#")
PROXY_CONTAINER_NAME = os.getenv("PROXY_CONTAINER_NAME", "mqtt-proxy")
PROXY_CONTROL_MODE = os.getenv("DASHBOARD_PROXY_CONTROL_MODE", "auto").lower()

DEFAULT_CONFIG = {
    "sampling_rate": float(os.getenv("DEFAULT_SAMPLING_RATE", "1.0")),
    "noise_thr": float(os.getenv("DEFAULT_NOISE_THR", "720")),
    "light_thr": float(os.getenv("DEFAULT_LIGHT_THR", "100")),
    "occupancy_timeout": float(os.getenv("DEFAULT_OCCUPANCY_TIMEOUT", "3.0")),
    "communication_mode": os.getenv("DEFAULT_COMMUNICATION_MODE", "http"),
}

INTERESTING_EVENTS = {
    "desk_occupied",
    "desk_released",
    "high_noise",
    "high_noise_cleared",
    "poor_lighting",
    "poor_lighting_cleared",
    "config_updated",
    "forecast_updated",
}

MAIN_VIEWS = [
    "Overview",
    "Project overview",
    "Interfaces",
    "HTTP vs CoAP",
    "Live terminal",
    "Recent events",
    "Sessions / Events",
    "Forecasting",
    "Runtime config",
    "Last event",
]

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
PROXY_CONTROL_ENABLED = os.getenv("DASHBOARD_PROXY_CONTROL", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
}


@dataclass
class DashboardSettings:
    refresh_seconds: int
    event_limit: int
    terminal_lines: int
    current_view: str


@dataclass
class ProxySummary:
    message_count: int
    write_count: int
    error_count: int
    warning_count: int
    last_event: dict
    last_seen: datetime | None
    is_online: bool
    last_status: str


@dataclass
class SessionSummary:
    session_count: int
    avg_duration: float


@dataclass
class TransportSummary:
    total_count: int
    payload_samples: int
    avg_payload_bytes: float
    avg_latency_seconds: float | None
    last_seen: datetime | None


@dataclass
class ProxyControlState:
    mode: str
    is_running: bool
    identifier: str
    status_text: str
    available: bool
    note: str


def ensure_log_files() -> None:
    LOG_DIR.mkdir(exist_ok=True)
    if not TEXT_LOG_PATH.exists():
        TEXT_LOG_PATH.touch()
    if not EVENT_LOG_PATH.exists():
        EVENT_LOG_PATH.touch()


def read_proxy_pid() -> int | None:
    if not PID_FILE_PATH.exists():
        return None

    try:
        return int(PID_FILE_PATH.read_text(encoding="utf-8").strip())
    except (TypeError, ValueError):
        PID_FILE_PATH.unlink(missing_ok=True)
        return None


def write_proxy_pid(pid: int) -> None:
    PID_FILE_PATH.write_text(str(pid), encoding="utf-8")


def clear_proxy_pid() -> None:
    PID_FILE_PATH.unlink(missing_ok=True)


def process_exists(pid: int | None) -> bool:
    if not pid:
        return False

    if os.name == "nt":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
        return str(pid) in result.stdout

    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def get_proxy_pid() -> int | None:
    pid = read_proxy_pid()
    if pid and process_exists(pid):
        return pid

    if pid:
        clear_proxy_pid()
    return None


def should_use_docker_control() -> bool:
    if PROXY_CONTROL_MODE == "docker":
        return True
    if PROXY_CONTROL_MODE == "local":
        return False
    return Path("/var/run/docker.sock").exists()


@st.cache_resource(show_spinner=False)
def get_docker_client():
    if docker is None:
        raise RuntimeError("Docker SDK not installed.")
    return docker.from_env()


def get_proxy_control_state() -> ProxyControlState:
    if not PROXY_CONTROL_ENABLED:
        return ProxyControlState(
            mode="disabled",
            is_running=False,
            identifier=PROXY_CONTAINER_NAME,
            status_text="READ_ONLY",
            available=False,
            note="Controle proxy desactive.",
        )

    if should_use_docker_control():
        try:
            container = get_docker_client().containers.get(PROXY_CONTAINER_NAME)
            container.reload()
            return ProxyControlState(
                mode="docker",
                is_running=container.status == "running",
                identifier=container.short_id,
                status_text=container.status.upper(),
                available=True,
                note=f"Conteneur proxy: {PROXY_CONTAINER_NAME}",
            )
        except Exception as exc:
            return ProxyControlState(
                mode="docker",
                is_running=False,
                identifier=PROXY_CONTAINER_NAME,
                status_text="UNAVAILABLE",
                available=False,
                note=f"Controle Docker indisponible: {exc}",
            )

    pid = get_proxy_pid()
    return ProxyControlState(
        mode="local",
        is_running=bool(pid),
        identifier=str(pid) if pid else "-",
        status_text="RUNNING" if pid else "STOPPED",
        available=True,
        note=f"Proxy local PID {pid}" if pid else "Proxy local inactif",
    )


def start_proxy() -> tuple[bool, str]:
    if should_use_docker_control():
        try:
            container = get_docker_client().containers.get(PROXY_CONTAINER_NAME)
            container.reload()
            if container.status == "running":
                return False, f"Proxy deja actif ({PROXY_CONTAINER_NAME})."
            container.start()
            time.sleep(1)
            container.reload()
            if container.status == "running":
                return True, f"Proxy demarre ({PROXY_CONTAINER_NAME})."
            return False, f"Echec du demarrage du proxy ({container.status})."
        except Exception as exc:
            return False, f"Impossible de demarrer le proxy Docker: {exc}"

    current_pid = get_proxy_pid()
    if current_pid:
        return False, f"Proxy deja actif (PID {current_pid})."

    popen_kwargs = {
        "args": [
            sys.executable,
            str(PROXY_SCRIPT_PATH),
            "--host",
            "0.0.0.0",
            "--port",
            str(PROXY_HTTP_PORT),
        ],
        "cwd": str(ROOT_DIR),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    process = subprocess.Popen(**popen_kwargs)

    time.sleep(1)
    if process.poll() is not None:
        return False, "Le proxy n'a pas pu demarrer. Verifie les logs."

    write_proxy_pid(process.pid)
    return True, f"Proxy demarre (PID {process.pid})."


def stop_proxy() -> tuple[bool, str]:
    if should_use_docker_control():
        try:
            container = get_docker_client().containers.get(PROXY_CONTAINER_NAME)
            container.reload()
            if container.status != "running":
                return False, "Le proxy est deja arrete."
            container.stop(timeout=5)
            time.sleep(1)
            container.reload()
            return True, f"Proxy arrete ({PROXY_CONTAINER_NAME})."
        except Exception as exc:
            return False, f"Impossible d'arreter le proxy Docker: {exc}"

    pid = get_proxy_pid()
    if not pid:
        return False, "Le proxy est deja arrete."

    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
        success = result.returncode == 0
        message = result.stdout.strip() or result.stderr.strip() or f"Proxy arrete (PID {pid})."
    else:
        try:
            os.kill(pid, signal.SIGTERM)
            success = True
            message = f"Proxy arrete (PID {pid})."
        except OSError as exc:
            success = False
            message = f"Impossible d'arreter le proxy: {exc}"

    if success or not process_exists(pid):
        clear_proxy_pid()
    return success, message


def clear_logs() -> tuple[bool, str]:
    ensure_log_files()
    TEXT_LOG_PATH.write_text("", encoding="utf-8")
    EVENT_LOG_PATH.write_text("", encoding="utf-8")
    return True, "Tous les logs ont ete vides."


def tail_lines(path: Path, limit: int) -> str:
    with path.open("r", encoding="utf-8") as log_file:
        lines = log_file.readlines()
    return "".join(lines[-limit:])


def load_events(limit: int) -> list[dict]:
    events: list[dict] = []
    with EVENT_LOG_PATH.open("r", encoding="utf-8") as event_file:
        for line in event_file:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return events[-limit:]


def load_all_events() -> list[dict]:
    events: list[dict] = []
    with EVENT_LOG_PATH.open("r", encoding="utf-8") as event_file:
        for line in event_file:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return events


def parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def build_summary(events: list[dict]) -> ProxySummary:
    counts = Counter(event["event"] for event in events)
    error_count = sum(1 for event in events if event.get("level") == "ERROR")
    warning_count = sum(1 for event in events if event.get("level") == "WARNING")
    message_count = counts.get("telemetry_ingested", 0)
    write_count = counts.get("forecast_updated", 0)

    last_event = events[-1] if events else {}
    last_seen = parse_timestamp(last_event.get("timestamp"))
    is_online = bool(last_seen and datetime.now(timezone.utc) - last_seen < timedelta(seconds=20))

    return ProxySummary(
        message_count=message_count,
        write_count=write_count,
        error_count=error_count,
        warning_count=warning_count,
        last_event=last_event,
        last_seen=last_seen,
        is_online=is_online,
        last_status=last_event.get("status", "STOPPED"),
    )


def build_config_snapshot(events: list[dict]) -> dict:
    snapshot = DEFAULT_CONFIG.copy()
    for event in events:
        if event.get("event") != "config_updated":
            continue
        config_name = event.get("config_name")
        new_value = event.get("new_value")
        if config_name:
            snapshot[config_name] = new_value
    return snapshot


def build_forecast_rows(events: list[dict]) -> list[dict]:
    latest_by_metric: dict[str, dict] = {}
    for event in events:
        if event.get("event") != "forecast_updated":
            continue

        metric = event.get("metric", "unknown")
        latest_by_metric[metric] = {
            "metric": metric,
            "predicted_value": event.get("predicted_value", "-"),
            "mae": event.get("mae", "-"),
            "mse": event.get("mse", "-"),
            "timestamp": event.get("timestamp", ""),
        }
    return list(latest_by_metric.values())


def build_session_summary(events: list[dict]) -> SessionSummary:
    released_events = [event for event in events if event.get("event") == "desk_released"]
    durations = [
        float(event["duration_seconds"])
        for event in released_events
        if event.get("duration_seconds") is not None
    ]
    avg_duration = (sum(durations) / len(durations)) if durations else 0.0
    return SessionSummary(session_count=len(released_events), avg_duration=avg_duration)


def build_events_dataframe(events: list[dict]) -> pd.DataFrame:
    columns = ["timestamp", "level", "event", "topic", "payload", "message"]
    if not events:
        return pd.DataFrame(columns=columns)

    rows = [
        {
            "timestamp": event.get("timestamp", ""),
            "level": event.get("level", ""),
            "event": event.get("event", ""),
            "topic": event.get("topic", ""),
            "payload": event.get("payload", ""),
            "message": event.get("message", ""),
        }
        for event in reversed(events)
    ]
    return pd.DataFrame(rows, columns=columns)


def build_transport_breakdown(events: list[dict]) -> dict[str, TransportSummary]:
    buckets: dict[str, dict] = {
        "http": {"count": 0, "payload_bytes": [], "latencies": [], "last_seen": None},
        "coap": {"count": 0, "payload_bytes": [], "latencies": [], "last_seen": None},
    }

    for event in events:
        if event.get("event") != "telemetry_ingested":
            continue

        mode = str(event.get("communication_mode", "http")).lower()
        bucket = buckets.setdefault(mode, {"count": 0, "payload_bytes": [], "latencies": [], "last_seen": None})
        bucket["count"] += 1

        payload_bytes = event.get("payload_bytes")
        if payload_bytes is not None:
            try:
                bucket["payload_bytes"].append(float(payload_bytes))
            except (TypeError, ValueError):
                pass

        latency = event.get("ingest_latency_seconds")
        if latency is not None and event.get("device_timestamp_provided"):
            try:
                bucket["latencies"].append(float(latency))
            except (TypeError, ValueError):
                pass

        event_time = parse_timestamp(event.get("timestamp"))
        if event_time and (bucket["last_seen"] is None or event_time > bucket["last_seen"]):
            bucket["last_seen"] = event_time

    result: dict[str, TransportSummary] = {}
    for mode, bucket in buckets.items():
        payload_values = bucket["payload_bytes"]
        latency_values = bucket["latencies"]
        result[mode] = TransportSummary(
            total_count=bucket["count"],
            payload_samples=len(payload_values),
            avg_payload_bytes=(sum(payload_values) / len(payload_values)) if payload_values else 0.0,
            avg_latency_seconds=(sum(latency_values) / len(latency_values)) if latency_values else None,
            last_seen=bucket["last_seen"],
        )
    return result


def build_domain_events_dataframe(events: list[dict]) -> pd.DataFrame:
    rows = [
        {
            "timestamp": event.get("timestamp", ""),
            "event": event.get("event", ""),
            "device_id": event.get("device_id", ""),
            "message": event.get("message", ""),
        }
        for event in reversed(events)
        if event.get("event") in INTERESTING_EVENTS
    ]
    return pd.DataFrame(rows, columns=["timestamp", "event", "device_id", "message"])


def get_status_display(summary: ProxySummary, control_state: ProxyControlState) -> tuple[str, str]:
    if PROXY_CONTROL_ENABLED and control_state.is_running:
        return control_state.status_text, "green"
    if summary.is_online:
        return summary.last_status, "green"
    return summary.last_status, "red"


def format_last_seen(last_seen: datetime | None) -> str:
    if not last_seen:
        return "No data"
    return last_seen.astimezone().strftime("%Y-%m-%d %H:%M:%S")


@st.cache_data(show_spinner=False)
def load_project_overview_excerpt() -> str:
    if not PROJECT_OVERVIEW_PATH.exists():
        return "Project overview file not found."

    lines = PROJECT_OVERVIEW_PATH.read_text(encoding="utf-8").splitlines()
    excerpt: list[str] = []
    section_count = 0

    for line in lines:
        if line.startswith("## "):
            section_count += 1
            if section_count > 4:
                break
        excerpt.append(line)

    return "\n".join(excerpt).strip()


def show_action_result(success: bool, message: str) -> None:
    if success:
        st.success(message)
    else:
        st.error(message)


def inject_dashboard_styles() -> None:
    st.markdown(
        """
        <style>
        :root {
            --panel-bg: #f7f1e8;
            --panel-border: #e6d8c5;
            --panel-text: #2f2419;
            --panel-muted: #7b6a57;
            --card-bg: #fffaf3;
            --card-border: #eadfce;
            --accent: #bb6b2c;
        }

        [data-testid="stSidebar"] > div:first-child {
            background:
                linear-gradient(180deg, #f8f4ee 0%, #f2ece3 100%);
            border-right: 1px solid var(--panel-border);
        }

        [data-testid="stSidebar"] .block-container {
            padding-top: 1.4rem;
            padding-bottom: 1rem;
        }

        [data-testid="stSidebar"] h2,
        [data-testid="stSidebar"] h3 {
            color: var(--panel-text);
            letter-spacing: -0.02em;
        }

        .sidebar-note {
            background: rgba(255, 250, 243, 0.92);
            border: 1px solid var(--panel-border);
            border-radius: 16px;
            padding: 0.9rem 1rem;
            margin: 0.25rem 0 1rem 0;
            color: var(--panel-text);
        }

        .sidebar-note p {
            margin: 0;
            color: var(--panel-muted);
            font-size: 0.92rem;
            line-height: 1.45;
        }

        [data-testid="stSidebar"] [data-baseweb="select"] > div,
        [data-testid="stSidebar"] [role="radiogroup"] {
            background: rgba(255, 250, 243, 0.95);
            border-radius: 14px;
            border: 1px solid var(--panel-border);
        }

        [data-testid="stSidebar"] [data-baseweb="select"] > div {
            min-height: 3rem;
            padding: 0 0.35rem;
            display: flex;
            align-items: center;
        }

        [data-testid="stSidebar"] [data-baseweb="select"] span {
            color: var(--panel-text);
        }

        [data-testid="stSidebar"] [data-testid="stSlider"] {
            background: rgba(255, 250, 243, 0.9);
            border: 1px solid var(--panel-border);
            border-radius: 14px;
            padding: 0.7rem 0.8rem 0.25rem 0.8rem;
            margin-bottom: 0.8rem;
        }

        [data-testid="stMetric"] {
            background: var(--card-bg);
            border: 1px solid var(--card-border);
            border-radius: 16px;
            padding: 0.8rem 0.9rem;
        }

        [data-testid="stCodeBlock"] {
            border-radius: 16px;
            border: 1px solid var(--card-border);
        }

        .block-container {
            padding-top: 1.4rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_page_header() -> None:
    st.title("MQTT Proxy Dashboard")
    st.caption("Suivi en direct du proxy MQTT, des messages recus et des logs terminal.")


def render_control_bar(control_state: ProxyControlState) -> None:
    control_col1, control_col2, control_col3, control_col4 = st.columns([1, 1, 1, 2])

    with control_col1:
        start_disabled = (not PROXY_CONTROL_ENABLED) or (not control_state.available) or control_state.is_running
        if st.button("Activer proxy", type="primary", disabled=start_disabled, use_container_width=True):
            show_action_result(*start_proxy())
            st.rerun()

    with control_col2:
        stop_disabled = (not PROXY_CONTROL_ENABLED) or (not control_state.available) or (not control_state.is_running)
        if st.button("Arreter proxy", disabled=stop_disabled, use_container_width=True):
            show_action_result(*stop_proxy())
            st.rerun()

    with control_col3:
        if st.button("Vider logs", use_container_width=True):
            show_action_result(*clear_logs())
            st.rerun()

    with control_col4:
        if not PROXY_CONTROL_ENABLED:
            st.info("Mode lecture seule: proxy gere par Docker Compose")
        elif control_state.available and control_state.is_running and control_state.mode == "docker":
            st.info(f"Proxy actif via Docker: {PROXY_CONTAINER_NAME}")
        elif control_state.available and control_state.is_running:
            st.info(f"Proxy actif avec PID {control_state.identifier}")
        elif not control_state.available:
            st.error(control_state.note)
        else:
            st.warning("Proxy inactif")


def render_sidebar() -> DashboardSettings:
    with st.sidebar:
        st.subheader("Navigation")
        current_view = st.selectbox("Section", MAIN_VIEWS, index=0)
        st.divider()
        st.header("Configuration")
        st.markdown(
            """
            <div class="sidebar-note">
              <p>Use this panel to navigate first, then tune refresh and visibility settings for the active view.</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        refresh_seconds = st.slider("Refresh (seconds)", min_value=1, max_value=10, value=2)
        event_limit = st.slider("Structured events", min_value=20, max_value=500, value=120, step=20)
        terminal_lines = st.slider("Terminal lines", min_value=20, max_value=300, value=80, step=10)

    return DashboardSettings(
        refresh_seconds=refresh_seconds,
        event_limit=event_limit,
        terminal_lines=terminal_lines,
        current_view=current_view,
    )


def render_overview(
    summary: ProxySummary,
    session_summary: SessionSummary,
    control_state: ProxyControlState,
) -> None:
    status_text, status_color = get_status_display(summary, control_state)
    target_label = "Container" if control_state.mode == "docker" else "PID"
    target_value = control_state.identifier if control_state.identifier else "-"

    col1, col2, col3, col4, col5 = st.columns(5)
    col1.metric("Proxy", status_text)
    col2.metric(target_label, target_value)
    col3.metric("Telemetry", summary.message_count)
    col4.metric("Warnings", summary.warning_count)
    col5.metric("Errors", summary.error_count)

    st.markdown(
        f"**Status:** :{status_color}[{status_text}]  |  "
        f"**Last event:** `{format_last_seen(summary.last_seen)}`"
    )

    stats_col1, stats_col2, stats_col3 = st.columns(3)
    stats_col1.metric("Forecast updates", summary.write_count)
    stats_col2.metric("Sessions", session_summary.session_count)
    stats_col3.metric("Avg session (s)", f"{session_summary.avg_duration:.1f}")


def render_interfaces() -> None:
    st.subheader("Proxy Interfaces")
    left_col, middle_col, right_col = st.columns(3)

    with left_col:
        st.markdown("**HTTP Telemetry**")
        st.code(
            f"POST http://localhost:{PROXY_HTTP_PORT}{PROXY_HTTP_TELEMETRY_PATH}\n"
            "Payload: {\"device_id\":\"desk-1\",\"pir\":1,\"light\":1234,\"noise\":456,\"timestamp\":\"...\"}",
            language="text",
        )
        st.caption("Used by the device to send telemetry to the proxy service.")

    with middle_col:
        st.markdown("**CoAP Telemetry**")
        if PROXY_COAP_ENABLED:
            st.code(
                f"coap://localhost:{PROXY_COAP_PORT}{PROXY_COAP_TELEMETRY_PATH}\n"
                "Payload: {\"device_id\":\"desk-1\",\"pir\":1,\"light\":1234,\"noise\":456,\"timestamp\":\"...\"}",
                language="text",
            )
            st.caption("Alternative low-overhead telemetry path for constrained devices.")
        else:
            st.info("CoAP ingestion is disabled in the current runtime configuration.")

    with right_col:
        st.markdown("**MQTT Topics**")
        st.code(
            f"Events topic: {MQTT_EVENT_TOPIC}\nConfig topic: {MQTT_CONFIG_TOPIC}",
            language="text",
        )
        st.caption("Used for asynchronous events and runtime configuration changes.")


def render_http_vs_coap(transport_summary: dict[str, TransportSummary]) -> None:
    st.subheader("HTTP vs CoAP")
    st.caption("Comparison of telemetry ingestion paths observed by the proxy.")

    http_summary = transport_summary.get("http", TransportSummary(0, 0, 0.0, None, None))
    coap_summary = transport_summary.get("coap", TransportSummary(0, 0, 0.0, None, None))
    total = http_summary.total_count + coap_summary.total_count

    metric_col1, metric_col2, metric_col3, metric_col4 = st.columns(4)
    metric_col1.metric("HTTP telemetry", http_summary.total_count)
    metric_col2.metric("CoAP telemetry", coap_summary.total_count)
    metric_col3.metric("HTTP share", f"{(http_summary.total_count / total * 100):.1f}%" if total else "0.0%")
    metric_col4.metric("CoAP share", f"{(coap_summary.total_count / total * 100):.1f}%" if total else "0.0%")

    details = []
    for mode, summary in (("HTTP", http_summary), ("CoAP", coap_summary)):
        details.append(
            {
                "transport": mode,
                "telemetry_count": summary.total_count,
                "avg_payload_bytes": round(summary.avg_payload_bytes, 1) if summary.payload_samples else "-",
                "avg_ingest_latency_s": round(summary.avg_latency_seconds, 3) if summary.avg_latency_seconds is not None else "N/A",
                "last_seen": format_last_seen(summary.last_seen),
            }
        )

    st.dataframe(pd.DataFrame(details), use_container_width=True, hide_index=True)

    insight_col1, insight_col2 = st.columns(2)
    with insight_col1:
        st.markdown("**Interpretation**")
        st.markdown(
            "- HTTP is easier to inspect and integrate with traditional web tooling.\n"
            "- CoAP uses UDP and is lighter for constrained devices or lower-overhead telemetry.\n"
            "- MQTT remains dedicated to async events and runtime configuration."
        )

    with insight_col2:
        st.markdown("**Measurement notes**")
        st.markdown(
            "- Payload size is estimated from the raw request body received by the proxy.\n"
            "- Latency appears only when the device includes a `timestamp` in telemetry.\n"
            "- If CoAP stays at zero, the device is still sending only HTTP telemetry."
        )


def render_live_terminal(terminal_output: str) -> None:
    st.subheader("Live terminal")
    st.code(terminal_output or "No logs yet.", language="text")


def render_recent_events(events_table: pd.DataFrame) -> None:
    st.subheader("Recent events")
    if events_table.empty:
        st.info("No recent events yet.")
        return
    st.dataframe(events_table, use_container_width=True, hide_index=True)


def render_domain_events(domain_table: pd.DataFrame, session_summary: SessionSummary) -> None:
    st.subheader("Sessions / Events")

    stats_col1, stats_col2 = st.columns(2)
    stats_col1.metric("Completed sessions", session_summary.session_count)
    stats_col2.metric("Average session (s)", f"{session_summary.avg_duration:.1f}")

    if domain_table.empty:
        st.info("No domain events yet.")
        return
    st.dataframe(domain_table, use_container_width=True, hide_index=True)


def render_forecasting(forecast_rows: list[dict], summary: ProxySummary) -> None:
    st.subheader("Forecasting")

    info_col1, info_col2 = st.columns(2)
    info_col1.metric("Forecast updates", summary.write_count)
    info_col2.metric("Telemetry stored", summary.message_count)

    if forecast_rows:
        st.dataframe(pd.DataFrame(forecast_rows), use_container_width=True, hide_index=True)
    else:
        st.info("No forecasting results yet. Send more HTTP telemetry points.")


def render_runtime_config(config_snapshot: dict) -> None:
    st.subheader("Runtime config")

    config_items = list(config_snapshot.items())
    if config_items:
        preview_columns = st.columns(min(len(config_items), 5))
        for index, (key, value) in enumerate(config_items[:5]):
            preview_columns[index].metric(key, value)

    st.json(config_snapshot)


def render_last_event(last_event: dict) -> None:
    st.subheader("Last event")
    st.json(last_event or {"message": "No event yet"})


def render_dashboard_home(dashboard_data: dict) -> None:
    st.subheader("Overview")

    intro_col, activity_col = st.columns([1.5, 1])
    with intro_col:
        st.markdown(
            "This dashboard supervises the MQTT/HTTP proxy, telemetry ingestion, "
            "runtime events, forecasts, and device configuration."
        )
        st.caption(
            "Use the sidebar to switch between logs, interfaces, forecasting, "
            "runtime config, and event details."
        )

    with activity_col:
        last_event = dashboard_data["summary"].last_event
        st.markdown("**Latest activity**")
        st.write(last_event.get("message", "No event yet."))
        st.caption(format_last_seen(dashboard_data["summary"].last_seen))

    preview_col1, preview_col2 = st.columns(2)
    with preview_col1:
        st.markdown("**Recent events preview**")
        preview_events = dashboard_data["events_table"].head(8)
        if preview_events.empty:
            st.info("No recent events yet.")
        else:
            st.dataframe(preview_events, use_container_width=True, hide_index=True)

    with preview_col2:
        st.markdown("**Runtime config preview**")
        st.json(dashboard_data["config_snapshot"])


def render_project_overview() -> None:
    st.subheader("Project overview")
    st.caption("High-level summary of the LibraryDeskSense project.")

    col1, col2, col3, col4 = st.columns(4)
    col1.markdown(
        "**Goal**\n\n"
        "- Monitor a study desk in real time\n"
        "- Track occupancy, light, and noise\n"
        "- Run on physical ESP32-based hardware"
    )
    col2.markdown(
        "**Core services**\n\n"
        "- MQTT/HTTP/CoAP proxy\n"
        "- Streamlit dashboard\n"
        "- InfluxDB and Grafana\n"
        "- Telegram alert bot"
    )
    col3.markdown(
        "**Current flow**\n\n"
        "- Device sends telemetry by HTTP or CoAP\n"
        "- Events and config use MQTT\n"
        "- Proxy stores, detects, and forecasts\n"
        "- Dashboard, Grafana, and bot expose results"
    )
    col4.markdown(
        "**Docker usage**\n\n"
        "- `dashboard` serves Streamlit\n"
        "- `proxy` handles MQTT and HTTP\n"
        "- `proxy` also exposes CoAP telemetry\n"
        "- `influxdb` stores time-series data\n"
        "- `grafana` and `telegram-bot` consume results"
    )

    st.divider()
    st.markdown("**Events**")
    event_col1, event_col2 = st.columns(2)
    event_col1.markdown(
        "- `telemetry_ingested`: telemetry received and stored\n"
        "- `desk_occupied`: desk becomes occupied\n"
        "- `desk_released`: desk session ends\n"
        "- `mqtt_connected` / `mqtt_subscribed`: proxy MQTT connection state"
    )
    event_col2.markdown(
        "- `high_noise`: noise threshold exceeded\n"
        "- `poor_lighting`: light threshold alert\n"
        "- `config_updated`: runtime config changed\n"
        "- `forecast_updated`: new forecast result generated"
    )
    st.caption(
        "These events are shown in Recent events, used for monitoring, and can be forwarded to Telegram from InfluxDB."
    )

    st.divider()
    st.markdown(load_project_overview_excerpt())


def collect_dashboard_data(settings: DashboardSettings) -> dict:
    all_events = load_all_events()
    events = all_events[-settings.event_limit:]
    return {
        "events": events,
        "summary": build_summary(all_events),
        "session_summary": build_session_summary(all_events),
        "config_snapshot": build_config_snapshot(all_events),
        "forecast_rows": build_forecast_rows(all_events),
        "transport_summary": build_transport_breakdown(all_events),
        "events_table": build_events_dataframe(events),
        "domain_table": build_domain_events_dataframe(events),
        "terminal_output": tail_lines(TEXT_LOG_PATH, settings.terminal_lines),
        "control_state": get_proxy_control_state(),
    }


def render_live_dashboard(settings: DashboardSettings) -> None:
    dashboard_data = collect_dashboard_data(settings)

    render_overview(
        summary=dashboard_data["summary"],
        session_summary=dashboard_data["session_summary"],
        control_state=dashboard_data["control_state"],
    )
    st.divider()

    if settings.current_view == "Overview":
        render_dashboard_home(dashboard_data)
    elif settings.current_view == "Project overview":
        render_project_overview()
    elif settings.current_view == "Interfaces":
        render_interfaces()
    elif settings.current_view == "HTTP vs CoAP":
        render_http_vs_coap(dashboard_data["transport_summary"])
    elif settings.current_view == "Live terminal":
        render_live_terminal(dashboard_data["terminal_output"])
    elif settings.current_view == "Recent events":
        render_recent_events(dashboard_data["events_table"])
    elif settings.current_view == "Sessions / Events":
        render_domain_events(
            dashboard_data["domain_table"],
            dashboard_data["session_summary"],
        )
    elif settings.current_view == "Forecasting":
        render_forecasting(
            dashboard_data["forecast_rows"],
            dashboard_data["summary"],
        )
    elif settings.current_view == "Runtime config":
        render_runtime_config(dashboard_data["config_snapshot"])
    elif settings.current_view == "Last event":
        render_last_event(dashboard_data["summary"].last_event)


def main() -> None:
    ensure_log_files()

    st.set_page_config(
        page_title="MQTT Proxy Dashboard",
        page_icon=":satellite_antenna:",
        layout="wide",
    )

    inject_dashboard_styles()
    control_state = get_proxy_control_state()
    render_page_header()
    render_control_bar(control_state)
    settings = render_sidebar()

    @st.fragment(run_every=f"{settings.refresh_seconds}s")
    def live_fragment() -> None:
        render_live_dashboard(settings)

    live_fragment()


if __name__ == "__main__":
    main()
