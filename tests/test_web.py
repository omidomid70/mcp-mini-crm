"""Public contact form. Sheet and Telegram are fakes."""

from contextlib import asynccontextmanager
from datetime import datetime
from itertools import count
from unittest.mock import MagicMock
from urllib.parse import urlencode

import gspread
import httpx2
import pytest

from crm.limits import RateLimiter, client_key
from crm.server import create_app
from crm.sheets import MESSAGE_COLUMNS, ContactSheet
from crm.telegram import TelegramNotifier
from crm.web import MAX_MESSAGE_LENGTH, NOTE_PREFIX, WebSettings
from seed import SEED_CONTACTS
from test_crm import TOKEN, BrokenSheet, FakeSheet

VALID = {
    "name": "Vera Visitor",
    "email": "vera.visitor@example.com",
    "company": "Acme Fiction",
    "message": "Hello there",
}
URLENCODED = {"Content-Type": "application/x-www-form-urlencoded"}


@pytest.fixture
def sheet():
    return FakeSheet(SEED_CONTACTS)


@pytest.fixture
def notifier():
    return MagicMock(spec=TelegramNotifier)


@asynccontextmanager
async def browser(sheet, notifier=None, **settings):
    app = create_app(sheet, TOKEN, notifier, WebSettings(**{"min_seconds": 0, **settings}))
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1") as http:
        yield http


async def post(http, data, **headers):
    return await http.post("/contact", content=urlencode(data), headers={**URLENCODED, **headers})


async def test_form_page_needs_no_token_and_shows_notice(sheet):
    async with browser(sheet) as http:
        response = await http.get("/contact")
    assert response.status_code == 200
    assert "Demo project - please do not enter real personal data." in response.text
    assert 'name="viewport"' in response.text
    assert "default-src 'none'" in response.headers["content-security-policy"]


async def test_submission_is_stored_with_prefix_and_notifies(sheet, notifier):
    async with browser(sheet, notifier) as http:
        response = await post(http, {**VALID, "message": "line one\r\nline two"})
    assert response.status_code == 200 and "Thank you" in response.text
    assert sheet.contacts[-1] == {
        "name": "Vera Visitor",
        "email": "vera.visitor@example.com",
        "company": "Acme Fiction",
        "note": NOTE_PREFIX + "line one\nline two",
    }
    notifier.form_submitted.assert_called_once_with("Vera Visitor", "Acme Fiction")
    [saved] = sheet.messages
    assert datetime.strptime(saved.pop("timestamp_utc"), "%Y-%m-%dT%H:%M:%SZ")
    assert saved == {**VALID, "message": "line one\nline two"}


async def test_duplicate_looks_the_same_and_changes_nothing(sheet, notifier):
    async with browser(sheet, notifier) as http:
        new = await post(http, VALID)
        before = sheet.rows()
        duplicate = await post(http, {**VALID, "email": "ADA.Fictum@example.com"})
    assert (duplicate.status_code, duplicate.text) == (new.status_code, new.text)
    assert sheet.rows() == before
    assert [m["email"] for m in sheet.messages] == [VALID["email"], "ADA.Fictum@example.com"]
    notifier.known_contact_resubmitted.assert_called_once_with()
    notifier.form_submitted.assert_called_once()


SHEET_LINK = "https://docs.google.com/spreadsheets/d/sheet-id/edit"


@pytest.fixture
def call_api(monkeypatch):
    """No test talks to the real Telegram."""
    mock = MagicMock()
    monkeypatch.setattr("crm.telegram.call_api", mock)
    return mock


async def test_form_telegram_texts_have_link_but_no_message(sheet, call_api, monkeypatch):
    for name, value in (
        ("TELEGRAM_BOT_TOKEN", "t"),
        ("TELEGRAM_CHAT_ID", "1"),
        ("GOOGLE_SHEET_ID", "sheet-id"),
    ):
        monkeypatch.setenv(name, value)
    secret = {**VALID, "message": "do not forward this"}
    async with browser(sheet, TelegramNotifier.from_env()) as http:
        await post(http, secret)
        await post(http, {**secret, "email": "ada.fictum@example.com"})
    assert [c.args[2]["text"] for c in call_api.call_args_list] == [
        f"New contact: Vera Visitor\nCompany: Acme Fiction\n{SHEET_LINK}",
        f"A known contact submitted the web form again.\n{SHEET_LINK}",
    ]


@pytest.mark.parametrize("field", ["name", "company"])
@pytest.mark.parametrize(
    "value",
    [
        "http://evil",
        "Visit www.evil",
        "evil.com",
        "Buy at Shop.Example now",
        "t.me/somebot",
        "me@evil.org",
        "192.168.0.1",
        "evil\uff0ecom",
        "evil\u3002com",
        "evil\u200b.com",
        "пример.рф",
        "example.xn--p1ai",
    ],
)
async def test_links_in_name_and_company_are_rejected(sheet, notifier, field, value):
    async with browser(sheet, notifier) as http:
        response = await post(http, {**VALID, field: value})
    assert response.status_code == 422 and "no web addresses" in response.text
    assert sheet.messages == [] and len(sheet.contacts) == len(SEED_CONTACTS)
    assert notifier.method_calls == []


@pytest.mark.parametrize(
    "value",
    ["J.R.R. Tolkien", "St. John", "Acme Inc.", "Smith & Co. Ltd", "Version 2.0 Labs"],
)
async def test_ordinary_dots_are_accepted(sheet, value):
    async with browser(sheet) as http:
        response = await post(http, {**VALID, "name": value, "company": value})
    assert response.status_code == 200
    assert sheet.contacts[-1]["name"] == value


async def test_links_are_allowed_in_the_message(sheet):
    async with browser(sheet) as http:
        response = await post(http, {**VALID, "message": "see https://example.com"})
    assert response.status_code == 200
    assert sheet.messages[0]["message"] == "see https://example.com"


MESSAGE = dict.fromkeys(MESSAGE_COLUMNS, "=1+1")


def messages_tab(index=1, header=()):
    worksheet = MagicMock()
    worksheet.index = index
    worksheet.row_values.return_value = list(header)
    return worksheet


def contact_sheet_with(spreadsheet):
    contact_sheet = ContactSheet({}, "sheet-id")
    contact_sheet._spreadsheet = spreadsheet
    return contact_sheet


def test_missing_messages_tab_is_created_last_with_header():
    spreadsheet, tab = MagicMock(), messages_tab()
    spreadsheet.worksheet.side_effect = gspread.WorksheetNotFound("Messages")
    spreadsheet.add_worksheet.return_value = tab
    contact_sheet_with(spreadsheet).append_message(MESSAGE)
    spreadsheet.add_worksheet.assert_called_once_with("Messages", rows=100, cols=5)
    tab.update.assert_called_once_with([MESSAGE_COLUMNS], "A1", value_input_option="RAW")
    tab.append_row.assert_called_once_with(
        ["=1+1"] * 5,
        value_input_option="RAW",
        insert_data_option="INSERT_ROWS",
        table_range="A1",
    )
    assert spreadsheet.sheet1.method_calls == []


def test_existing_messages_tab_is_reused():
    spreadsheet, tab = MagicMock(), messages_tab(header=MESSAGE_COLUMNS)
    spreadsheet.worksheet.return_value = tab
    contact_sheet_with(spreadsheet).append_message(MESSAGE)
    spreadsheet.add_worksheet.assert_not_called()
    tab.update.assert_not_called()
    tab.append_row.assert_called_once()


def test_messages_are_never_written_to_the_first_tab():
    spreadsheet, tab = MagicMock(), messages_tab(index=0)
    spreadsheet.worksheet.return_value = tab
    with pytest.raises(RuntimeError):
        contact_sheet_with(spreadsheet).append_message(MESSAGE)
    tab.update.assert_not_called()
    tab.append_row.assert_not_called()


async def test_honeypot_stores_and_sends_nothing(sheet, notifier):
    async with browser(sheet, notifier) as http:
        response = await post(http, {**VALID, "website": "http://spam.example"})
    assert response.status_code == 200 and "Thank you" in response.text
    assert len(sheet.contacts) == len(SEED_CONTACTS)
    assert sheet.messages == []
    assert notifier.method_calls == []


@pytest.mark.parametrize(
    "change",
    [
        {"name": ""},
        {"name": "x" * 101},
        {"name": "=HYPERLINK(1)"},
        {"name": "  @SUM(A1)"},
        {"email": "nope"},
        {"email": "+1@example.com"},
        {"email": "-a@example.com"},
        {"company": "=1+1"},
        {"company": "x" * 101},
        {"company": "line\nbreak"},
        {"message": "x" * (MAX_MESSAGE_LENGTH + 1)},
    ],
)
async def test_invalid_input_is_rejected(sheet, notifier, change):
    async with browser(sheet, notifier) as http:
        response = await post(http, {**VALID, **change})
    assert response.status_code == 422
    assert len(sheet.contacts) == len(SEED_CONTACTS)
    assert notifier.method_calls == []


async def test_longest_message_fits_the_note_limit_and_formula_stays_in_note(sheet):
    async with browser(sheet) as http:
        response = await post(http, {**VALID, "message": "=" * MAX_MESSAGE_LENGTH})
    assert response.status_code == 200
    note = sheet.contacts[-1]["note"]
    assert len(note) == 500 and note.startswith(NOTE_PREFIX)


async def test_submitted_values_are_html_escaped(sheet):
    attack = '"><script>alert(1)</script>'
    async with browser(sheet) as http:
        response = await post(
            http, {"name": attack, "email": attack, "company": attack, "message": "</textarea>" * 50}
        )
    assert response.status_code == 422
    assert "<script>" not in response.text
    assert response.text.count("</textarea>") == 1
    assert "&lt;script&gt;" in response.text


@pytest.mark.parametrize("body", [b"name=" + b"x" * 20_000, b"\xff\xfe", b"a&" * 50])
async def test_oversized_or_malformed_body_is_rejected(sheet, body):
    async with browser(sheet) as http:
        response = await http.post("/contact", content=body, headers=URLENCODED)
    assert response.status_code == 400
    assert len(sheet.contacts) == len(SEED_CONTACTS)


async def test_rate_limit_is_per_visitor_ip_from_proxy_header(sheet):
    async with browser(sheet, per_ip_per_hour=2, client_ip_header="cf-connecting-ip") as http:

        forged = count(1)

        async def send(ip):
            # A changing, forged X-Forwarded-For must not matter.
            headers = {"CF-Connecting-IP": ip, "X-Forwarded-For": f"10.0.0.{next(forged)}"}
            return (await post(http, {**VALID, "website": "bot"}, **headers)).status_code

        assert [await send("203.0.113.1") for _ in range(3)] == [200, 200, 429]
        assert await send("203.0.113.2") == 200


async def test_daily_cap_is_global(sheet, notifier):
    settings = {"per_day": 1, "client_ip_header": "cf-connecting-ip"}
    async with browser(sheet, notifier, **settings) as http:
        first = await post(http, VALID, **{"CF-Connecting-IP": "203.0.113.1"})
        other = {**VALID, "email": "second@example.com"}
        second = await post(http, other, **{"CF-Connecting-IP": "203.0.113.2"})
    assert (first.status_code, second.status_code) == (200, 429)
    assert len(sheet.contacts) == len(SEED_CONTACTS) + 1


def test_rate_limiter_window_expires():
    now = [0.0]
    limiter = RateLimiter(1, 60, clock=lambda: now[0])
    assert limiter.allow("a") and not limiter.allow("a")
    now[0] = 60.0
    assert limiter.allow("a")


def test_ipv6_is_grouped_by_block():
    assert client_key("2001:db8:1:2::1") == client_key("2001:db8:1:2:ffff::9")
    assert client_key("203.0.113.1") != client_key("203.0.113.2")
    assert client_key("garbage") == "unknown"


async def test_sheet_failure_shows_neutral_error(notifier):
    async with browser(BrokenSheet(), notifier) as http:
        response = await post(http, VALID)
    assert response.status_code == 503
    assert "secret-detail" not in response.text
    assert notifier.method_calls == []


async def test_mcp_still_needs_the_token(sheet):
    async with browser(sheet) as http:
        response = await http.post("/mcp", json={})
    assert response.status_code == 401
