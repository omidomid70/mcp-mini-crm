"""The MCP server: two tools, a health check and the public contact form."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field, StringConstraints
from starlette.requests import Request
from starlette.responses import Response

from crm.auth import SharedTokenVerifier
from crm.contacts import Company, ContactBook, Contacts, Email, Name, Note, SheetUnavailable
from crm.telegram import TelegramNotifier
from crm.web import WebSettings, add_contact_form

Query = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    Field(description="Text to look for in name, company or email"),
]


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
        path="/mcp", stateless_http=True, max_request_body_size=64 * 1024
    )
