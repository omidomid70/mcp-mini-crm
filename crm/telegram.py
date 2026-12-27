"""Optional Telegram notifications through the Bot API.

The request URL contains the bot token. urllib does not log requests, and
errors are never logged with their message or traceback, only by type.
"""

import json
import logging
import os
import urllib.request
from urllib.parse import quote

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


def _utf16_length(text: str) -> int:
    """Length in UTF-16 code units, the unit of Telegram entity offsets."""
    return sum(2 if ord(char) > 0xFFFF else 1 for char in text)


def _contact_message(label: str, name: str, company: str) -> tuple[str, list[dict]]:
    """Build the text and mark name and company as "code".

    Telegram does not turn text inside a code entity into links, mentions or
    phone numbers.
    """
    text = ""
    entities = []
    for prefix, value in ((f"{label}: ", name), ("\nCompany: ", company)):
        if value:
            text += prefix
            entities.append(
                {"type": "code", "offset": _utf16_length(text), "length": _utf16_length(value)}
            )
            text += value
    return text, entities


class TelegramNotifier:
    def __init__(self, token: str, chat_id: str, sheet_id: str = "") -> None:
        self._token = token
        self._chat_id = chat_id
        self._sheet_link = (
            f"https://docs.google.com/spreadsheets/d/{quote(sheet_id, safe='')}/edit"
            if sheet_id
            else ""
        )

    @classmethod
    def from_env(cls) -> "TelegramNotifier | None":
        """Return None, which disables notifications, unless both variables are set."""
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if not token or not chat_id:
            return None
        return cls(token, chat_id, os.environ.get("GOOGLE_SHEET_ID", "").strip())

    def contact_added(self, name: str, company: str) -> None:
        """Send name and company. Never raises."""
        self._send(*_contact_message("New contact", name, company))

    def form_submitted(self, name: str, company: str) -> None:
        """Like contact_added, plus a link to the sheet. Never raises."""
        text, entities = _contact_message("New contact", name, company)
        # The link goes after the entities, so their offsets stay valid.
        self._send(self._with_link(text), entities)

    def contact_changed(self, action: str, name: str, company: str) -> None:
        """Report a confirmed "update" or "delete" with the sheet link. Never raises."""
        label = {"update": "Contact updated", "delete": "Contact deleted"}[action]
        text, entities = _contact_message(label, name, company)
        self._send(self._with_link(text), entities)

    def known_contact_resubmitted(self) -> None:
        """Send a fixed text and the sheet link, without contact data. Never raises."""
        self._send(self._with_link("A known contact submitted the web form again."))

    def bulk_imported(self, added: int, duplicates: int, invalid: int) -> None:
        """Send the counts of a bulk import and the sheet link. Never raises."""
        text = f"Bulk import: added {added}, duplicates {duplicates}, invalid {invalid}"
        self._send(self._with_link(text))

    def _with_link(self, text: str) -> str:
        return f"{text}\n{self._sheet_link}" if self._sheet_link else text

    def _send(self, text: str, entities: list[dict] | None = None) -> None:
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        if entities:
            payload["entities"] = entities
        try:
            # No parse_mode: nothing in the text is interpreted as markup.
            call_api(self._token, "sendMessage", payload)
        except Exception as error:
            logger.warning("Telegram notification failed: %s", type(error).__name__)
