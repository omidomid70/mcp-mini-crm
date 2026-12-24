"""The MCP server: two tools and a health check."""

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Protocol

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field, StringConstraints
from starlette.requests import Request
from starlette.responses import Response

from crm.auth import SharedTokenVerifier
from crm.telegram import TelegramNotifier

MAX_RESULTS = 20
SEARCH_FIELDS = ("name", "company", "email")

# No control characters in single-line fields.
_LINE = r"^[^\x00-\x1f\x7f]*$"
_EMAIL = r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$"

Query = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    Field(description="Text to look for in name, company or email"),
]
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=_LINE)
]
Email = Annotated[str, StringConstraints(strip_whitespace=True, max_length=254, pattern=_EMAIL)]
Company = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100, pattern=_LINE)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]

logger = logging.getLogger(__name__)


class Contacts(Protocol):
    def rows(self) -> list[dict[str, str]]: ...

    def append(self, contact: dict[str, str]) -> None: ...


@contextmanager
def _sheet_errors() -> Iterator[None]:
    """Turn Sheets failures into a generic error.

    Exception messages can contain contact data or request details, so only the
    exception type is logged and the original error is dropped.
    """
    try:
        yield
    except Exception as error:
        logger.warning("Sheet access failed: %s", type(error).__name__)
        raise ToolError("The contact sheet is currently unavailable.") from None


def create_server(
    sheet: Contacts, token: str | None, notifier: TelegramNotifier | None = None
) -> FastMCP:
    mcp = FastMCP("mini-crm", auth=SharedTokenVerifier(token), mask_error_details=True)
    # One request at a time talks to the sheet. This also makes the duplicate
    # check and the append in add_contact atomic within this single instance.
    lock = threading.Lock()

    @mcp.tool(annotations={"readOnlyHint": True})
    def search_contacts(query: Query) -> list[dict[str, str]]:
        """Search contacts by name, company or email (case-insensitive, max 20 results)."""
        needle = query.casefold()
        with lock, _sheet_errors():
            rows = sheet.rows()
        matches = [
            row for row in rows if any(needle in row[field].casefold() for field in SEARCH_FIELDS)
        ]
        return matches[:MAX_RESULTS]

    @mcp.tool(annotations={"destructiveHint": False})
    def add_contact(name: Name, email: Email, company: Company = "", note: Note = "") -> str:
        """Add a new contact. Fails if the email address already exists."""
        with lock:
            with _sheet_errors():
                rows = sheet.rows()
            if any(row["email"].strip().casefold() == email.casefold() for row in rows):
                raise ToolError("A contact with this email address already exists.")
            with _sheet_errors():
                sheet.append({"name": name, "email": email, "company": company, "note": note})
        # Outside the lock, so a slow Telegram does not block other requests.
        if notifier:
            notifier.contact_added(name, company)
        return "Contact added."

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        return Response(status_code=200)

    return mcp


def create_app(sheet: Contacts, token: str | None, notifier: TelegramNotifier | None = None):
    """Build the ASGI app: Streamable HTTP at /mcp, health check at /health."""
    return create_server(sheet, token, notifier).http_app(
        path="/mcp", stateless_http=True, max_request_body_size=64 * 1024
    )
