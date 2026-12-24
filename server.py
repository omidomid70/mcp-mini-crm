"""Entry point: python server.py"""

import os
import sys
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

from crm.server import create_app
from crm.sheets import ContactSheet
from crm.telegram import TelegramNotifier


def main() -> None:
    load_dotenv(Path(__file__).with_name(".env"))
    try:
        app = create_app(
            ContactSheet.from_env(),
            os.environ.get("MCP_AUTH_TOKEN"),
            TelegramNotifier.from_env(),
        )
    except RuntimeError as error:
        sys.exit(f"Refusing to start: {error}")
    uvicorn.run(
        app,
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
    )


if __name__ == "__main__":
    main()
