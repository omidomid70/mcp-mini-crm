"""All tests run against an in-memory sheet; no Google credentials needed."""

import base64
import logging
from unittest.mock import MagicMock

import httpx2
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.utilities.tests import asgi_client, run_asgi_lifespan

from crm.server import create_app, create_server
from crm.sheets import ContactSheet, load_service_account_info
from seed import SEED_CONTACTS

TOKEN = "test-token-" + "x" * 40
NEW_CONTACT = {"name": "Zed New", "email": "zed.new@example.com", "company": "Acme Fiction"}


class FakeSheet:
    def __init__(self, contacts=()):
        self.contacts = [dict(c) for c in contacts]

    def rows(self):
        return [dict(c) for c in self.contacts]

    def append(self, contact):
        self.contacts.append(contact)


class BrokenSheet(FakeSheet):
    def rows(self):
        raise ValueError("secret-detail jane@example.com")


@pytest.fixture
def sheet():
    return FakeSheet(SEED_CONTACTS)


async def call(sheet, tool, **arguments):
    async with Client(create_server(sheet, TOKEN)) as client:
        return (await client.call_tool(tool, arguments)).data


async def test_exactly_two_tools(sheet):
    async with Client(create_server(sheet, TOKEN)) as client:
        assert {t.name for t in await client.list_tools()} == {"search_contacts", "add_contact"}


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


def test_append_writes_raw_values():
    contact_sheet = ContactSheet({}, "sheet-id")
    contact_sheet._worksheet = worksheet = MagicMock()
    contact_sheet.append({"name": "=1+1", "email": "a@example.com", "company": "", "note": ""})
    worksheet.append_row.assert_called_once_with(
        ["=1+1", "a@example.com", "", ""], value_input_option="RAW", table_range="A1"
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


async def test_health_needs_no_token_and_returns_no_data(sheet):
    app = create_app(sheet, TOKEN)
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://127.0.0.1") as http:
        response = await http.get("/health")
    assert response.status_code == 200
    assert response.content == b""
