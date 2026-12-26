"""Public contact form at /contact. No token: everything it receives is untrusted."""

import asyncio
import html
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import parse_qsl

from fastmcp import FastMCP
from pydantic import AfterValidator, BaseModel, StringConstraints, ValidationError
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse

from crm.contacts import MAX_NOTE_LENGTH, Company, ContactBook, Email, Name, SheetUnavailable
from crm.limits import RateLimiter, client_key
from crm.telegram import TelegramNotifier

NOTE_PREFIX = "web form (unverified): "
MAX_MESSAGE_LENGTH = MAX_NOTE_LENGTH - len(NOTE_PREFIX)
MAX_BODY_BYTES = 16 * 1024
HONEYPOT = "website"
FIELDS = ("name", "email", "company", "message")


@dataclass(frozen=True)
class WebSettings:
    # Header that the hosting proxy sets to the visitor's IP. None: use the connection.
    client_ip_header: str | None = None
    per_ip_per_hour: int = 10
    per_day: int = 50
    # Successful answers take at least this long, so that timing is less likely
    # to show whether an email address was already known.
    min_seconds: float = 2.0


def _not_a_formula(value: str) -> str:
    # The sheet is written with RAW, so nothing is evaluated on write. This also
    # covers a later manual edit or CSV export of the cell.
    if value.startswith(("=", "+", "-", "@")):
        raise ValueError("formula prefix")
    return value


# A scheme, "www.", an IPv4 address, or a dot between a letter or digit and
# something that looks like a top-level domain ("example.com", "t.me").
_LINK = re.compile(
    r"://|\bwww\.|(?:\d{1,3}\.){3}\d{1,3}|[^\W_]\.(?:[^\W\d_]{2}|xn--)", re.IGNORECASE
)


def _not_a_link(value: str) -> str:
    # Telegram turns such text into a clickable link. Undo look-alike dots
    # (full width, ideographic) and drop invisible characters before checking.
    plain = unicodedata.normalize("NFKC", value).replace("\u3002", ".")
    plain = "".join(char for char in plain if unicodedata.category(char) != "Cf")
    if _LINK.search(plain):
        raise ValueError("link")
    return value


class ContactForm(BaseModel):
    name: Annotated[Name, AfterValidator(_not_a_formula), AfterValidator(_not_a_link)]
    email: Annotated[Email, AfterValidator(_not_a_formula)]
    company: Annotated[
        Company, AfterValidator(_not_a_formula), AfterValidator(_not_a_link)
    ] = ""
    message: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=MAX_MESSAGE_LENGTH)
    ] = ""


ERRORS = {
    "name": "Enter your name (up to 100 characters, no web addresses, not starting with = + - @).",
    "email": "Enter a valid email address.",
    "company": "Company: up to 100 characters, no web addresses, not starting with = + - @.",
    "message": f"Message: up to {MAX_MESSAGE_LENGTH} characters.",
}

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Contact</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 30rem; margin: 0 auto; padding: 1rem; }}
  label {{ display: block; margin-top: 1rem; font-weight: 600; }}
  input, textarea, button {{ box-sizing: border-box; width: 100%; font: inherit; padding: .6rem; }}
  button {{ margin-top: 1.5rem; }}
  .notice {{ border: 2px solid #c77700; border-radius: .5rem; padding: .75rem; }}
  .errors {{ color: #c0392b; }}
  .hp {{ position: absolute; left: -10000px; }}
</style>
</head>
<body>
<h1>Contact</h1>
<p class="notice">Demo project - please do not enter real personal data.</p>
{content}
</body>
</html>
"""

FORM = """{errors}
<form method="post" action="/contact">
  <label for="name">Name *</label>
  <input id="name" name="name" required maxlength="100" autocomplete="off" value="{name}">
  <label for="email">Email *</label>
  <input id="email" name="email" type="email" required maxlength="254" autocomplete="off"
         value="{email}">
  <label for="company">Company</label>
  <input id="company" name="company" maxlength="100" autocomplete="off" value="{company}">
  <label for="message">Message</label>
  <textarea id="message" name="message" rows="5" maxlength="{max_message}">{message}</textarea>
  <div class="hp" aria-hidden="true">
    <label for="website">Leave this empty</label>
    <input id="website" name="website" tabindex="-1" autocomplete="off">
  </div>
  <button type="submit">Send</button>
</form>"""

HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def _page(content: str, status: int = 200, background: BackgroundTask | None = None):
    return HTMLResponse(
        PAGE.format(content=content), status, headers=HEADERS, background=background
    )


def _form(values: dict[str, str], errors: list[str] = [], status: int = 200):
    items = "".join(f"<li>{html.escape(error)}</li>" for error in errors)
    return _page(
        FORM.format(
            errors=f'<ul class="errors" role="alert">{items}</ul>' if items else "",
            max_message=MAX_MESSAGE_LENGTH,
            **{field: html.escape(values.get(field, "")) for field in FIELDS},
        ),
        status,
    )


def _message(text: str, status: int = 200, background: BackgroundTask | None = None):
    return _page(f"<p>{text}</p>", status, background)


def _thank_you(background: BackgroundTask | None = None):
    return _message("Thank you, your message has been received.", background=background)


async def _read_form(request: Request) -> dict[str, str] | None:
    """Parse a urlencoded body. Return None if it is too large or malformed."""
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            return None
    try:
        values = dict(parse_qsl(body.decode("ascii"), errors="strict", max_num_fields=10))
    except ValueError:
        return None
    # Browsers send textarea line breaks as CRLF.
    return {key: value.replace("\r\n", "\n") for key, value in values.items()}


def add_contact_form(
    mcp: FastMCP,
    book: ContactBook,
    notifier: TelegramNotifier | None,
    settings: WebSettings,
) -> None:
    per_ip = RateLimiter(settings.per_ip_per_hour, 60 * 60)
    per_day = RateLimiter(settings.per_day, 24 * 60 * 60)

    def visitor(request: Request) -> str:
        address = ""
        if settings.client_ip_header:
            address = request.headers.get(settings.client_ip_header, "")
        if not address and request.client:
            address = request.client.host
        return client_key(address)

    @mcp.custom_route("/contact", methods=["GET"])
    async def show_form(request: Request) -> HTMLResponse:
        return _form({})

    @mcp.custom_route("/contact", methods=["POST"])
    async def submit(request: Request) -> HTMLResponse:
        started = time.monotonic()
        if not per_ip.allow(visitor(request)):
            return _message("Too many messages. Please try again later.", 429)
        values = await _read_form(request)
        if values is None:
            return _message("The request is too large or not a form.", 400)
        if values.get(HONEYPOT):
            return _thank_you()
        try:
            form = ContactForm.model_validate(values)
        except ValidationError as error:
            invalid = {item["loc"][0] for item in error.errors()}
            return _form(values, [ERRORS[field] for field in FIELDS if field in invalid], 422)
        if not per_day.allow():
            return _message("The daily limit is reached. Please try again tomorrow.", 429)

        note = (NOTE_PREFIX + form.message).strip()
        try:
            added = await run_in_threadpool(
                book.submit, form.name, form.email, form.company, form.message, note
            )
        except SheetUnavailable:
            return _message("Your message could not be saved. Please try again later.", 503)

        # Notify after the response is sent, so Telegram does not affect timing.
        task = None
        if notifier and added:
            task = BackgroundTask(notifier.form_submitted, form.name, form.company)
        elif notifier:
            task = BackgroundTask(notifier.known_contact_resubmitted)
        await asyncio.sleep(max(0.0, settings.min_seconds - (time.monotonic() - started)))
        return _thank_you(task)
