"""All tests run against an in-memory sheet; no Google credentials needed."""

import base64
import io
import json
import logging
from unittest.mock import MagicMock
from urllib.error import HTTPError, URLError

import httpx2
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.utilities.tests import asgi_client, run_asgi_lifespan

from crm.server import create_app, create_server
from crm.sheets import ContactSheet, load_service_account_info
from crm.telegram import TIMEOUT_SECONDS, TelegramNotifier
from get_chat_id import find_chat_ids
from seed import SEED_CONTACTS

TOKEN = "test-token-" + "x" * 40
NEW_CONTACT = {"name": "Zed New", "email": "zed.new@example.com", "company": "Acme Fiction"}


class FakeSheet:
    def __init__(self, contacts=()):
        self.contacts = [dict(c) for c in contacts]
        self.messages = []
        self.history = []

    def rows(self):
        return [dict(c) for c in self.contacts]

    def append(self, contact):
        self.contacts.append(contact)

    def append_many(self, contacts):
        self.bulk_writes = getattr(self, "bulk_writes", 0) + 1
        self.contacts.extend(contacts)

    def numbered_rows(self):
        return list(enumerate(self.rows(), 2))

    def update(self, number, contact):
        self.contacts[number - 2] = dict(contact)

    def delete(self, number):
        del self.contacts[number - 2]

    def append_history(self, entry):
        self.history.append(entry)

    def append_message(self, message):
        self.messages.append(message)


class BrokenSheet(FakeSheet):
    def rows(self):
        raise ValueError("secret-detail jane@example.com")


@pytest.fixture
def sheet():
    return FakeSheet(SEED_CONTACTS)


async def call(sheet, tool, **arguments):
    async with Client(create_server(sheet, TOKEN)) as client:
        return (await client.call_tool(tool, arguments)).data


async def test_exactly_these_tools(sheet):
    async with Client(create_server(sheet, TOKEN)) as client:
        assert {t.name for t in await client.list_tools()} == {
            "search_contacts",
            "add_contact",
            "add_contacts",
            "prepare_change",
            "confirm_change",
        }


@pytest.mark.parametrize("query", ["ada FICTUM", "imaginary wid", "ADA.FICTUM@example"])
async def test_search_is_case_insensitive_over_name_company_email(sheet, query):
    result = await call(sheet, "search_contacts", query=query)
    assert "ada.fictum@example.com" in [row["email"] for row in result]


async def test_search_ignores_note_and_handles_no_match(sheet):
    assert await call(sheet, "search_contacts", query="trade fair") == []


async def test_search_returns_at_most_20():
    many = [{**NEW_CONTACT, "email": f"c{i}@example.com", "note": ""} for i in range(30)]
    assert len(await call(FakeSheet(many), "search_contacts", query="zed")) == 20


@pytest.mark.parametrize("query", ["", "   ", "x" * 101])
async def test_search_rejects_bad_query(sheet, query):
    with pytest.raises(ToolError):
        await call(sheet, "search_contacts", query=query)


async def test_add_contact_strips_and_stores(sheet):
    await call(sheet, "add_contact", name="  Zed New ", email=" zed.new@example.com ")
    assert sheet.contacts[-1] == {
        "name": "Zed New",
        "email": "zed.new@example.com",
        "company": "",
        "note": "",
    }


async def test_add_contact_rejects_duplicate_email_ignoring_case(sheet):
    with pytest.raises(ToolError, match="already exists"):
        await call(sheet, "add_contact", name="Other", email="ADA.Fictum@Example.com")
    assert len(sheet.contacts) == len(SEED_CONTACTS)


@pytest.mark.parametrize(
    "change",
    [
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 101},
        {"name": "line\nbreak"},
        {"email": "not-an-email"},
        {"email": "a b@example.com"},
        {"email": "=1+1@example.com"},
        {"email": "a" * 250 + "@example.com"},
        {"company": "x" * 101},
        {"note": "x" * 501},
    ],
)
async def test_add_contact_rejects_invalid_input(sheet, change):
    with pytest.raises(ToolError):
        await call(sheet, "add_contact", **{**NEW_CONTACT, **change})
    assert len(sheet.contacts) == len(SEED_CONTACTS)


@pytest.mark.parametrize(
    "tool, arguments",
    [("search_contacts", {"query": "jane"}), ("add_contact", NEW_CONTACT)],
)
async def test_sheet_errors_leak_nothing(tool, arguments, caplog):
    logging.getLogger("fastmcp").addHandler(caplog.handler)
    try:
        with pytest.raises(ToolError) as error:
            await call(BrokenSheet(), tool, **arguments)
    finally:
        logging.getLogger("fastmcp").removeHandler(caplog.handler)
    assert "unavailable" in str(error.value)
    for text in (str(error.value), caplog.text):
        assert "secret-detail" not in text and "jane@example.com" not in text


def test_append_writes_raw_values_and_inserts_rows():
    contact_sheet = ContactSheet({}, "sheet-id")
    contact_sheet._worksheet = worksheet = MagicMock()
    contact_sheet.append({"name": "=1+1", "email": "a@example.com", "company": "", "note": ""})
    worksheet.append_row.assert_called_once_with(
        ["=1+1", "a@example.com", "", ""],
        value_input_option="RAW",
        insert_data_option="INSERT_ROWS",
        table_range="A1",
    )


def test_rows_skips_header_and_pads_short_rows():
    contact_sheet = ContactSheet({}, "sheet-id")
    contact_sheet._worksheet = MagicMock()
    contact_sheet._worksheet.get_all_values.return_value = [
        ["name", "email", "company", "note"],
        ["Ada", "ada@example.com"],
        ["", "", "", ""],
    ]
    assert contact_sheet.rows() == [
        {"name": "Ada", "email": "ada@example.com", "company": "", "note": ""}
    ]


def test_bad_service_account_value_is_not_echoed():
    secret = base64.b64encode(b"private-key-material").decode()
    with pytest.raises(RuntimeError) as error:
        load_service_account_info(secret)
    assert secret not in str(error.value)


def test_seed_data_is_fictional():
    assert len(SEED_CONTACTS) == 15
    assert all(c["email"].endswith("@example.com") for c in SEED_CONTACTS)


@pytest.mark.parametrize("token", [None, "", "short", "x" * 31])
def test_refuses_to_start_without_strong_token(sheet, token):
    with pytest.raises(RuntimeError):
        create_app(sheet, token)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-" + "x" * 40},
        {"Authorization": f"Basic {TOKEN}"},
    ],
)
async def test_mcp_rejects_missing_or_wrong_token(sheet, headers):
    app = create_app(sheet, TOKEN)
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    async with run_asgi_lifespan(app):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1") as http:
            response = await http.post("/mcp", json=request, headers=headers)
    assert response.status_code == 401


async def test_mcp_accepts_correct_token(sheet):
    async with asgi_client(create_server(sheet, TOKEN), auth=TOKEN) as client:
        result = await client.call_tool("search_contacts", {"query": "atlantis"})
    assert len(result.data) == 2


@pytest.mark.parametrize(
    "value, expected",
    [("0123456789abcdef" * 2, "0123456"), ("", "unknown"), (None, "unknown")],
)
async def test_health_needs_no_token_and_returns_only_the_commit(
    sheet, monkeypatch, value, expected
):
    if value is None:
        monkeypatch.delenv("RENDER_GIT_COMMIT", raising=False)
    else:
        monkeypatch.setenv("RENDER_GIT_COMMIT", value)
    app = create_app(sheet, TOKEN)
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1") as http:
        response = await http.get("/health")
    assert response.status_code == 200
    assert response.json() == {"commit": expected}


BOT_TOKEN = "123456:fake-bot-token"


@pytest.fixture
def urlopen(monkeypatch):
    """No test talks to the real Telegram."""
    mock = MagicMock(return_value=io.BytesIO(b'{"ok": true, "result": {}}'))
    monkeypatch.setattr("urllib.request.urlopen", mock)
    return mock


async def add_with_notifier(sheet, **arguments):
    server = create_server(sheet, TOKEN, TelegramNotifier(BOT_TOKEN, "42"))
    async with Client(server) as client:
        return (await client.call_tool("add_contact", arguments)).data


async def test_add_contact_sends_name_and_company_only(sheet, urlopen):
    await add_with_notifier(sheet, **NEW_CONTACT, note="private note")
    request = urlopen.call_args.args[0]
    assert request.full_url.endswith("/sendMessage")
    assert json.loads(request.data) == {
        "chat_id": "42",
        "text": "New contact: Zed New\nCompany: Acme Fiction",
        "entities": [
            {"type": "code", "offset": 13, "length": 7},
            {"type": "code", "offset": 30, "length": 12},
        ],
        "link_preview_options": {"is_disabled": True},
    }
    assert urlopen.call_args.kwargs["timeout"] == TIMEOUT_SECONDS


def marked_texts(payload):
    """Cut out the entities the way Telegram counts: in UTF-16 code units."""
    units = payload["text"].encode("utf-16-le")
    return [
        units[2 * e["offset"] : 2 * (e["offset"] + e["length"])].decode("utf-16-le")
        for e in payload["entities"]
        if e["type"] == "code"
    ]


@pytest.mark.parametrize("method", ["contact_added", "form_submitted"])
@pytest.mark.parametrize(
    "name, company",
    [
        ("Dr.Müller", "St.Pölten"),
        ("😀 @somebot", "𝔸cme evil.com +43 660 1234567"),
        ("t.me/x", ""),
    ],
)
def test_name_and_company_are_code_entities(urlopen, method, name, company):
    notifier = TelegramNotifier(BOT_TOKEN, "42", "sheet-id")
    getattr(notifier, method)(name, company)
    payload = json.loads(urlopen.call_args.args[0].data)
    assert marked_texts(payload) == [value for value in (name, company) if value]
    assert "parse_mode" not in payload
    link = "https://docs.google.com/spreadsheets/d/sheet-id/edit"
    assert payload["text"].endswith(link) is (method == "form_submitted")


def test_known_contact_message_has_no_entities(urlopen):
    TelegramNotifier(BOT_TOKEN, "42", "sheet-id").known_contact_resubmitted()
    assert "entities" not in json.loads(urlopen.call_args.args[0].data)


async def test_rejected_contact_sends_nothing(sheet, urlopen):
    with pytest.raises(ToolError):
        await add_with_notifier(sheet, name="Other", email="ada.fictum@example.com")
    urlopen.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError(f"/bot{BOT_TOKEN}/"),
        URLError(f"/bot{BOT_TOKEN}/"),
        HTTPError(f"https://x/bot{BOT_TOKEN}/", 401, "Unauthorized", None, None),
        ValueError(f"/bot{BOT_TOKEN}/"),
    ],
)
async def test_telegram_failure_keeps_add_contact_working(sheet, urlopen, caplog, failure):
    urlopen.side_effect = failure
    caplog.set_level(logging.DEBUG)
    assert await add_with_notifier(sheet, **NEW_CONTACT) == "Contact added."
    assert sheet.contacts[-1]["email"] == NEW_CONTACT["email"]
    assert "Telegram notification failed" in caplog.text
    for text in (BOT_TOKEN, "Zed New", "zed.new@example.com"):
        assert text not in caplog.text


@pytest.mark.parametrize(
    "token, chat_id, enabled",
    [("t", "1", True), ("t", "", False), ("", "1", False), (None, None, False)],
)
def test_notifier_needs_both_variables(monkeypatch, token, chat_id, enabled):
    for name, value in (("TELEGRAM_BOT_TOKEN", token), ("TELEGRAM_CHAT_ID", chat_id)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert (TelegramNotifier.from_env() is not None) is enabled


def test_find_chat_ids_takes_only_private_start_messages():
    def update(chat_id, text, kind="private"):
        return {"message": {"text": text, "chat": {"id": chat_id, "type": kind}}}

    updates = [update(1, "/start"), update(2, "hello"), update(3, "/start", "group"), {}]
    assert find_chat_ids(updates) == {1}


def row(number, **changes):
    return {"name": f"Bulk {number}", "email": f"bulk{number}@example.com", **changes}


async def add_many(sheet, contacts, notifier=None):
    async with Client(create_server(sheet, TOKEN, notifier)) as client:
        result = await client.call_tool("add_contacts", {"contacts": contacts})
    return result.structured_content


async def test_bulk_import_skips_bad_rows_and_writes_once(sheet, urlopen):
    contacts = [
        row(1, name="  Spaced  ", note="=1+1"),
        row(2, email="not-an-email"),
        row(3, email="ADA.fictum@example.com"),
        row(4, email="BULK1@example.com"),
        {"company": "secret value"},
        "not an object",
        row(7, extra="x"),
        row(8, name=5),
        row(9, company="Acme"),
    ]
    result = await add_many(sheet, contacts, TelegramNotifier(BOT_TOKEN, "42", "sheet-id"))

    assert result == {
        "added": 2,
        "duplicates": 2,
        "invalid": 5,
        "skipped": [
            {"row": 2, "reason": "invalid: email"},
            {"row": 3, "reason": "duplicate: email already exists"},
            {"row": 4, "reason": "duplicate: same email as row 1"},
            {"row": 5, "reason": "invalid: name (missing), email (missing)"},
            {"row": 6, "reason": "invalid: not a contact object"},
            {"row": 7, "reason": "invalid: unknown field"},
            {"row": 8, "reason": "invalid: name"},
        ],
    }
    assert sheet.bulk_writes == 1
    assert sheet.contacts[len(SEED_CONTACTS) :] == [
        {"name": "Spaced", "email": "bulk1@example.com", "company": "", "note": "=1+1"},
        {"name": "Bulk 9", "email": "bulk9@example.com", "company": "Acme", "note": ""},
    ]
    urlopen.assert_called_once()
    assert json.loads(urlopen.call_args.args[0].data) == {
        "chat_id": "42",
        "text": "Bulk import: added 2, duplicates 2, invalid 5\n"
        "https://docs.google.com/spreadsheets/d/sheet-id/edit",
        "link_preview_options": {"is_disabled": True},
    }


async def test_bulk_import_with_nothing_new_writes_nothing(sheet):
    notifier = MagicMock(spec=TelegramNotifier)
    result = await add_many(sheet, [row(1, email="ada.fictum@example.com")], notifier)
    assert (result["added"], result["duplicates"]) == (0, 1)
    assert not hasattr(sheet, "bulk_writes")
    notifier.bulk_imported.assert_called_once_with(0, 1, 0)


@pytest.mark.parametrize("size", [0, 101])
async def test_bulk_import_rejects_wrong_list_size(sheet, size):
    notifier = MagicMock(spec=TelegramNotifier)
    with pytest.raises(ToolError):
        await add_many(sheet, [row(i) for i in range(size)], notifier)
    assert len(sheet.contacts) == len(SEED_CONTACTS)
    assert notifier.method_calls == []


async def test_bulk_import_sheet_failure_leaks_and_sends_nothing():
    notifier = MagicMock(spec=TelegramNotifier)
    with pytest.raises(ToolError, match="unavailable") as error:
        await add_many(BrokenSheet(), [row(1)], notifier)
    assert "secret-detail" not in str(error.value)
    assert notifier.method_calls == []


async def test_largest_bulk_request_fits_the_body_limit(sheet):
    # Astral characters are escaped as two \uXXXX each: the largest JSON encoding.
    contacts = [
        {
            "name": "\U0001F600" * 100,
            "email": f"{'a' * 239}{i:03}@example.com",
            "company": "\U0001F600" * 100,
            "note": "\U0001F600" * 500,
        }
        for i in range(100)
    ]
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "add_contacts", "arguments": {"contacts": contacts}},
    }
    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    app = create_app(sheet, TOKEN)
    async with run_asgi_lifespan(app):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1") as http:
            response = await http.post("/mcp", content=json.dumps(request), headers=headers)
    assert response.status_code == 200
    assert len(sheet.contacts) == len(SEED_CONTACTS) + 100


def test_append_many_is_one_raw_call_that_inserts_rows():
    contact_sheet = ContactSheet({}, "sheet-id")
    contact_sheet._worksheet = worksheet = MagicMock()
    contact_sheet.append_many([row(1, company="", note="=1+1")] * 2)
    worksheet.append_rows.assert_called_once_with(
        [["Bulk 1", "bulk1@example.com", "", "=1+1"]] * 2,
        value_input_option="RAW",
        insert_data_option="INSERT_ROWS",
        table_range="A1",
    )
