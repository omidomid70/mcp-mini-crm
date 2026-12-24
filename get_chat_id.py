"""Write TELEGRAM_CHAT_ID to .env: python get_chat_id.py

Send /start to your bot first. Neither the token nor the chat ID is printed.
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv, set_key

from crm.telegram import call_api

ENV_FILE = Path(__file__).with_name(".env")


def find_chat_ids(updates: list[dict]) -> set[int]:
    """Private chats that sent /start to the bot."""
    ids = set()
    for update in updates:
        message = update.get("message", {})
        words = message.get("text", "").split()
        if words[:1] == ["/start"] and message.get("chat", {}).get("type") == "private":
            ids.add(message["chat"]["id"])
    return ids


def main() -> None:
    load_dotenv(ENV_FILE)
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        sys.exit("TELEGRAM_BOT_TOKEN is not set in .env.")
    try:
        if call_api(token, "getWebhookInfo")["url"]:
            sys.exit(
                "The bot has a webhook, which blocks getUpdates. Nothing was changed. "
                "Remove it with deleteWebhook only if nothing else uses it."
            )
        chat_ids = find_chat_ids(call_api(token, "getUpdates"))
    except Exception as error:
        # The message or traceback could contain the URL with the token.
        sys.exit(f"Telegram request failed: {type(error).__name__}")
    if not chat_ids:
        sys.exit("No /start message found. Send /start to the bot and run this again.")
    if len(chat_ids) > 1:
        sys.exit("Several chats sent /start. Set TELEGRAM_CHAT_ID in .env by hand.")
    set_key(ENV_FILE, "TELEGRAM_CHAT_ID", str(chat_ids.pop()), quote_mode="never")
    print("TELEGRAM_CHAT_ID written to .env.")


if __name__ == "__main__":
    main()
