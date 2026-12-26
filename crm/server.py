"""The MCP server: three tools, a health check and the public contact form."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field, StringConstraints
from starlette.requests import Request
from starlette.responses import Response

from crm.auth import SharedTokenVerifier
from crm.contacts import (
    MAX_BULK,
    Company,
    ContactBook,
    ContactInput,
    Contacts,
    Email,
    ImportResult,
    Name,
    Note,
    SheetUnavailable,
)
from crm.telegram import TelegramNotifier
from crm.web import WebSettings, add_contact_form

Query = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    Field(description="Text to look for in name, company or email"),
]
# Rows are typed Any so that one bad row does not reject the whole call. Each is
# validated separately; the schema only tells clients what a row looks like.
Rows = Annotated[
    list[Any],
    Field(
        min_length=1,
        max_length=MAX_BULK,
        description="Contacts to add",
        json_schema_extra={"items": ContactInput.model_json_schema()},
    ),
]
# Room for 100 contacts at maximum length, even with every character escaped.
MAX_MCP_BODY_BYTES = 1024 * 1024


@contextmanager
def _tool_errors() -> Iterator[None]:
    try:
        yield
    except SheetUnavailable:
        raise ToolError("The contact sheet is currently unavailable.") from None


def create_server(
    sheet: Contacts,
    token: str | None,
    notifier: TelegramNotifier | None = None,
    web: WebSettings = WebSettings(),
) -> FastMCP:
    mcp = FastMCP("mini-crm", auth=SharedTokenVerifier(token), mask_error_details=True)
    book = ContactBook(sheet)

    @mcp.tool(annotations={"readOnlyHint": True})
    def search_contacts(query: Query) -> list[dict[str, str]]:
        """Search contacts by name, company or email (case-insensitive, max 20 results)."""
        with _tool_errors():
            return book.search(query)

    @mcp.tool(annotations={"destructiveHint": False})
    def add_contact(name: Name, email: Email, company: Company = "", note: Note = "") -> str:
        """Add a new contact. Fails if the email address already exists."""
        with _tool_errors():
            added = book.add(name, email, company, note)
        if not added:
            raise ToolError("A contact with this email address already exists.")
        # Outside the lock, so a slow Telegram does not block other requests.
        if notifier:
            notifier.contact_added(name, company)
        return "Contact added."

    @mcp.tool(annotations={"destructiveHint": False})
    def add_contacts(contacts: Rows) -> ImportResult:
        """Add up to 100 contacts. Invalid rows and duplicate emails are skipped and reported."""
        with _tool_errors():
            result = book.add_many(contacts)
        if notifier:
            notifier.bulk_imported(result["added"], result["duplicates"], result["invalid"])
        return result

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> Response:
        return Response(status_code=200)

    add_contact_form(mcp, book, notifier, web)
    return mcp


def create_app(
    sheet: Contacts,
    token: str | None,
    notifier: TelegramNotifier | None = None,
    web: WebSettings = WebSettings(),
):
    """Build the ASGI app: MCP at /mcp, plus the public /health and /contact routes."""
    return create_server(sheet, token, notifier, web).http_app(
        path="/mcp", stateless_http=True, max_request_body_size=MAX_MCP_BODY_BYTES
    )
