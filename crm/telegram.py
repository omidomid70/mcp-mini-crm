"""Optional Telegram notifications through the Bot API.

The request URL contains the bot token. urllib does not log requests, and
errors are never logged with their message or traceback, only by type.
"""

import json
import logging
import os
import urllib.request

API_URL = "https://api.telegram.org"
TIMEOUT_SECONDS = 5

logger = logging.getLogger(__name__)


def call_api(token: str, method: str, payload: dict | None = None):
    """Call one Bot API method and return its result. Raises on any failure.

    The raised exception may contain the URL: never print or log it.
    """
    request = urllib.request.Request(
        f"{API_URL}/bot{token}/{method}",
        data=json.dumps(payload or {}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        body = json.load(response)
    if not body.get("ok"):
        raise RuntimeError("Telegram API request failed.")
    return body["result"]


class TelegramNotifier:
    def __init__(self, token: str, chat_id: str) -> None:
        self._token = token
        self._chat_id = chat_id

    @classmethod
    def from_env(cls) -> "TelegramNotifier | None":
        """Return None, which disables notifications, unless both variables are set."""
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if not token or not chat_id:
            return None
        return cls(token, chat_id)

    def contact_added(self, name: str, company: str) -> None:
        """Send name and company. Never raises."""
        text = f"New contact: {name}"
        if company:
            text += f"\nCompany: {company}"
        self._send(text)

    def known_contact_resubmitted(self) -> None:
        """Send a fixed text without any contact data. Never raises."""
        self._send("A known contact submitted the web form again.")

    def _send(self, text: str) -> None:
        try:
            # No parse_mode: the fields are sent as plain text.
            call_api(
                self._token,
                "sendMessage",
                {
                    "chat_id": self._chat_id,
                    "text": text,
                    "link_preview_options": {"is_disabled": True},
                },
            )
        except Exception as error:
            logger.warning("Telegram notification failed: %s", type(error).__name__)
