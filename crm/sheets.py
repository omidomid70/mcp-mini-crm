"""Thin Google Sheets layer. Tests replace it with an in-memory fake."""

import base64
import json
import os
from functools import cached_property

import gspread
from google.oauth2.service_account import Credentials

# Sheets only, no Drive scope. The service account can only open sheets that
# were explicitly shared with it.
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
COLUMNS = ["name", "email", "company", "note"]
MESSAGES_TITLE = "Messages"
MESSAGE_COLUMNS = ["timestamp_utc", "name", "email", "company", "message"]
TIMEOUT_SECONDS = 15
# RAW: values are stored as typed, never evaluated as formulas.
# INSERT_ROWS: appending never writes over existing cells.
APPEND_OPTIONS = {
    "value_input_option": "RAW",
    "insert_data_option": "INSERT_ROWS",
    "table_range": "A1",
}


def load_service_account_info(encoded: str) -> dict:
    """Decode the base64 encoded service account key."""
    try:
        return json.loads(base64.b64decode(encoded, validate=True))
    except ValueError:
        # Drop the original error: it may quote parts of the key.
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_B64 is not valid base64 JSON.") from None


class ContactSheet:
    """Contacts in the first worksheet and form messages in "Messages", both with a header row."""

    def __init__(self, service_account_info: dict, sheet_id: str) -> None:
        self._info = service_account_info
        self._sheet_id = sheet_id

    @classmethod
    def from_env(cls) -> "ContactSheet":
        encoded = os.environ.get("GOOGLE_SERVICE_ACCOUNT_B64")
        sheet_id = os.environ.get("GOOGLE_SHEET_ID")
        if not encoded or not sheet_id:
            raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_B64 and GOOGLE_SHEET_ID must be set.")
        return cls(load_service_account_info(encoded), sheet_id)

    @cached_property
    def _spreadsheet(self) -> gspread.Spreadsheet:
        credentials = Credentials.from_service_account_info(self._info, scopes=SCOPES)
        client = gspread.authorize(credentials)
        client.set_timeout(TIMEOUT_SECONDS)
        return client.open_by_key(self._sheet_id)

    @cached_property
    def _worksheet(self) -> gspread.Worksheet:
        return self._spreadsheet.sheet1

    def _messages_worksheet(self) -> gspread.Worksheet:
        """Return the Messages tab, creating it and its header row if missing.

        Not cached, so deleting the tab while the server runs does no harm.
        """
        try:
            worksheet = self._spreadsheet.worksheet(MESSAGES_TITLE)
        except gspread.WorksheetNotFound:
            # Without an index the new tab goes last, so contacts stay first.
            worksheet = self._spreadsheet.add_worksheet(
                MESSAGES_TITLE, rows=100, cols=len(MESSAGE_COLUMNS)
            )
        # The first tab holds the contacts: never mix messages into it.
        if worksheet.index == 0:
            raise RuntimeError("The Messages tab must not be the first tab.")
        if not any(worksheet.row_values(1)):
            worksheet.update([MESSAGE_COLUMNS], "A1", value_input_option="RAW")
        return worksheet

    def rows(self) -> list[dict[str, str]]:
        """Return all contacts, without the header row."""
        values = self._worksheet.get_all_values()
        return [
            dict(zip(COLUMNS, row + [""] * len(COLUMNS)))
            for row in values[1:]
            if any(row)
        ]

    def append(self, contact: dict[str, str]) -> None:
        self._append(self._worksheet, [contact[column] for column in COLUMNS])

    def append_many(self, contacts: list[dict[str, str]]) -> None:
        """Append all contacts with a single API call."""
        self._worksheet.append_rows(
            [[contact[column] for column in COLUMNS] for contact in contacts], **APPEND_OPTIONS
        )

    def append_message(self, message: dict[str, str]) -> None:
        self._append(self._messages_worksheet(), [message[column] for column in MESSAGE_COLUMNS])

    @staticmethod
    def _append(worksheet: gspread.Worksheet, row: list[str]) -> None:
        worksheet.append_row(row, **APPEND_OPTIONS)

    def replace_all(self, contacts: list[dict[str, str]]) -> None:
        """Overwrite the whole worksheet. Used by the seed script only."""
        self._worksheet.clear()
        self._worksheet.update(
            [COLUMNS] + [[c[column] for column in COLUMNS] for c in contacts],
            "A1",
            value_input_option="RAW",
        )
