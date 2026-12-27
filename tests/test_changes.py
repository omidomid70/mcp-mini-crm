"""Two-step update and delete. Sheet and Telegram are fakes."""

import json
import threading
from datetime import datetime
from unittest.mock import MagicMock

import gspread
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from crm.changes import CONFIRMATION_SECONDS, ChangeBook, ChangeRefused
from crm.server import create_server
from crm.sheets import HISTORY_COLUMNS, ContactSheet
from crm.telegram import TelegramNotifier
from seed import SEED_CONTACTS
from test_crm import TOKEN, FakeSheet

ADA = SEED_CONTACTS[0]
EMAIL = ADA["email"]


@pytest.fixture
def sheet():
    return FakeSheet(SEED_CONTACTS)


@pytest.fixture
def notifier():
    return MagicMock(spec=TelegramNotifier)


@pytest.fixture
async def client(sheet, notifier):
    async with Client(create_server(sheet, TOKEN, notifier)) as client:
        yield client


async def prepare(client, action="update", email=EMAIL, **values):
    result = await client.call_tool("prepare_change", {"email": email, "action": action, **values})
    return result.structured_content


async def confirm(client, preview):
    arguments = {"confirmation_id": preview["confirmation_id"]}
    return (await client.call_tool("confirm_change", arguments)).data


def assert_untouched(sheet, notifier):
    assert sheet.contacts == SEED_CONTACTS
    assert sheet.history == []
    assert notifier.method_calls == []


async def test_tools_are_marked_destructive_and_demand_a_yes(client):
    tools = {tool.name: tool for tool in await client.list_tools()}
    for name in ("prepare_change", "confirm_change"):
        assert tools[name].annotations.destructive_hint is True
        assert "explicit" in tools[name].description and "preview" in tools[name].description


async def test_update_previews_then_applies(sheet, notifier, client):
    preview = await prepare(client, new_company="New Co", new_note="")
    assert preview["changes"] == {
        "company": {"old": ADA["company"], "new": "New Co"},
        "note": {"old": ADA["note"], "new": ""},
    }
    assert preview["expires_in_seconds"] == 600
    assert_untouched(sheet, notifier)

    assert await confirm(client, preview) == "Contact updated."
    assert sheet.contacts[0] == {**ADA, "company": "New Co", "note": ""}
    assert sheet.contacts[1:] == SEED_CONTACTS[1:]
    [entry] = sheet.history
    assert datetime.strptime(entry["timestamp_utc"], "%Y-%m-%dT%H:%M:%SZ")
    assert entry["action"] == "update"
    assert [entry[f"old_{f}"] for f in ADA] == list(ADA.values())
    assert entry["new_company"] == "New Co" and entry["new_email"] == EMAIL
    notifier.contact_changed.assert_called_once_with("update", ADA["name"], "New Co")


async def test_delete_removes_exactly_one_row_and_keeps_history(sheet, notifier, client):
    preview = await prepare(client, "delete", email=EMAIL.upper())
    assert preview["changes"]["name"] == {"old": ADA["name"], "new": None}
    assert await confirm(client, preview) == "Contact deleted."
    assert sheet.contacts == SEED_CONTACTS[1:]
    [entry] = sheet.history
    assert entry["old_email"] == EMAIL and entry["new_email"] == ""
    notifier.contact_changed.assert_called_once_with("delete", ADA["name"], ADA["company"])


async def test_row_is_found_again_if_others_moved_it(sheet, client):
    preview = await prepare(client, "delete", email=SEED_CONTACTS[2]["email"])
    del sheet.contacts[0]
    await confirm(client, preview)
    assert sheet.contacts == [SEED_CONTACTS[1], *SEED_CONTACTS[3:]]


async def test_confirmation_id_works_once(sheet, client):
    preview = await prepare(client, new_name="Other Name")
    await confirm(client, preview)
    with pytest.raises(ToolError, match="used or expired"):
        await confirm(client, preview)
    assert len(sheet.history) == 1


def test_confirmation_id_expires(sheet):
    now = [0.0]
    changes = ChangeBook(sheet, threading.Lock(), clock=lambda: now[0])
    preview = changes.prepare(EMAIL, "delete", {})
    now[0] = CONFIRMATION_SECONDS
    with pytest.raises(ChangeRefused, match="expired"):
        changes.confirm(preview["confirmation_id"])
    assert sheet.contacts == SEED_CONTACTS


@pytest.mark.parametrize("change", ["edited", "removed", "duplicated"])
async def test_refused_if_the_row_changed_since_the_preview(sheet, notifier, client, change):
    preview = await prepare(client, "delete")
    if change == "edited":
        sheet.contacts[0]["note"] = "edited by hand"
    elif change == "removed":
        del sheet.contacts[0]
    else:
        sheet.contacts.append(dict(ADA))
    before = sheet.rows()
    with pytest.raises(ToolError, match="changed since the preview"):
        await confirm(client, preview)
    assert sheet.rows() == before and sheet.history == []
    assert notifier.method_calls == []


async def test_new_email_must_be_free_at_both_steps(sheet, notifier, client):
    with pytest.raises(ToolError, match="already has"):
        await prepare(client, new_email=SEED_CONTACTS[1]["email"].upper())
    preview = await prepare(client, new_email="free@example.com")
    sheet.contacts.append({**ADA, "email": "free@example.com"})
    with pytest.raises(ToolError, match="already has"):
        await confirm(client, preview)
    assert sheet.contacts[0] == ADA and sheet.history == []
    assert notifier.method_calls == []


async def test_changing_only_the_case_of_the_email_is_allowed(sheet, client):
    await confirm(client, await prepare(client, new_email=EMAIL.upper()))
    assert sheet.contacts[0]["email"] == EMAIL.upper()


@pytest.mark.parametrize(
    "arguments",
    [
        {"email": "nobody@example.com", "action": "delete"},
        {"action": "update"},
        {"action": "update", "new_name": ADA["name"]},
        {"action": "delete", "new_name": "x"},
        {"action": "purge"},
        {"action": "update", "new_name": ""},
        {"action": "update", "new_email": "nope"},
        {"action": "update", "new_company": "x" * 101},
        {"action": "update", "new_note": "x" * 501},
        {"email": [EMAIL, SEED_CONTACTS[1]["email"]], "action": "delete"},
    ],
)
async def test_prepare_rejects(sheet, notifier, client, arguments):
    with pytest.raises(ToolError):
        await client.call_tool("prepare_change", {"email": EMAIL, **arguments})
    assert_untouched(sheet, notifier)


async def test_prepare_refuses_an_email_shared_by_two_rows(sheet, client):
    sheet.contacts.append(dict(ADA))
    with pytest.raises(ToolError, match="Several"):
        await prepare(client, "delete")


async def test_nothing_changes_if_history_cannot_be_written(sheet, notifier, client):
    sheet.append_history = MagicMock(side_effect=ValueError("secret-detail"))
    preview = await prepare(client, "delete")
    with pytest.raises(ToolError, match="unavailable") as error:
        await confirm(client, preview)
    assert "secret-detail" not in str(error.value)
    assert_untouched(sheet, notifier)


@pytest.mark.parametrize("action, label", [("update", "updated"), ("delete", "deleted")])
def test_telegram_text_has_code_entities_and_link(monkeypatch, action, label):
    call_api = MagicMock()
    monkeypatch.setattr("crm.telegram.call_api", call_api)
    TelegramNotifier("t", "1", "sheet-id").contact_changed(action, "Dr.Müller", "St.Pölten")
    payload = call_api.call_args.args[2]
    assert payload["text"] == (
        f"Contact {label}: Dr.Müller\nCompany: St.Pölten\n"
        "https://docs.google.com/spreadsheets/d/sheet-id/edit"
    )
    units = payload["text"].encode("utf-16-le")
    assert [
        (e["type"], units[2 * e["offset"] : 2 * (e["offset"] + e["length"])].decode("utf-16-le"))
        for e in payload["entities"]
    ] == [("code", "Dr.Müller"), ("code", "St.Pölten")]
    assert "parse_mode" not in json.dumps(payload)


def adapter():
    contact_sheet = ContactSheet({}, "sheet-id")
    contact_sheet._spreadsheet = MagicMock()
    contact_sheet._worksheet = MagicMock()
    return contact_sheet


def test_row_numbers_count_blank_rows():
    contact_sheet = adapter()
    contact_sheet._worksheet.get_all_values.return_value = [
        ["name", "email", "company", "note"],
        ["", "", "", ""],
        ["Ada", "ada@example.com"],
    ]
    [(number, _)] = contact_sheet.numbered_rows()
    assert number == 3


def test_update_and_delete_touch_one_row():
    contact_sheet = adapter()
    contact_sheet.update(3, {"name": "=1+1", "email": "a@example.com", "company": "", "note": ""})
    contact_sheet.delete(3)
    contact_sheet._worksheet.update.assert_called_once_with(
        [["=1+1", "a@example.com", "", ""]], "A3:D3", value_input_option="RAW"
    )
    contact_sheet._worksheet.delete_rows.assert_called_once_with(3)


def test_history_tab_is_created_last_and_written_raw():
    contact_sheet, tab = adapter(), MagicMock()
    tab.index = 2
    tab.row_values.return_value = []
    contact_sheet._spreadsheet.worksheet.side_effect = gspread.WorksheetNotFound("History")
    contact_sheet._spreadsheet.add_worksheet.return_value = tab
    contact_sheet.append_history(dict.fromkeys(HISTORY_COLUMNS, "=1+1"))
    contact_sheet._spreadsheet.add_worksheet.assert_called_once_with("History", rows=100, cols=10)
    tab.update.assert_called_once_with([HISTORY_COLUMNS], "A1", value_input_option="RAW")
    assert tab.append_row.call_args.kwargs["value_input_option"] == "RAW"
    assert contact_sheet._worksheet.method_calls == []
