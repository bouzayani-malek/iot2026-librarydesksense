import os
from pathlib import Path

import requests
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
DEFAULT_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
TELEGRAM_API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}"


def telegram_request(method, data=None, timeout=30):
    if not BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured.")

    response = requests.post(
        f"{TELEGRAM_API_BASE}/{method}",
        data=data or {},
        timeout=timeout,
    )
    response.raise_for_status()

    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error: {payload}")
    return payload["result"]


def send_telegram(message, chat_id=None):
    target_chat_id = chat_id or DEFAULT_CHAT_ID
    if not target_chat_id:
        raise RuntimeError("TELEGRAM_CHAT_ID is not configured.")

    return telegram_request(
        "sendMessage",
        data={
            "chat_id": target_chat_id,
            "text": message,
        },
        timeout=10,
    )


def get_updates(offset=None, timeout=20):
    data = {
        "timeout": timeout,
        "allowed_updates": '["message"]',
    }
    if offset is not None:
        data["offset"] = offset
    return telegram_request("getUpdates", data=data, timeout=timeout + 5)
