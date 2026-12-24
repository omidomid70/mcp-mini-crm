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
TIMEOUT_SECONDS = 15


def load_service_account_info(encoded: str) -> dict:
    """Decode the base64 encoded service account key."""
    try:
        return json.loads(base64.b64decode(encoded, validate=True))
    except ValueError:
        # Drop the original error: it may quote parts of the key.
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_B64 is not valid base64 JSON.") from None


class ContactSheet:
    """Contacts stored in the first worksheet, with a header row."""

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
    def _worksheet(self) -> gspread.Worksheet:
        credentials = Credentials.from_service_account_info(self._info, scopes=SCOPES)
        client = gspread.authorize(credentials)
        client.set_timeout(TIMEOUT_SECONDS)
        return client.open_by_key(self._sheet_id).sheet1

    def rows(self) -> list[dict[str, str]]:
        """Return all contacts, without the header row."""
        values = self._worksheet.get_all_values()
        return [
            dict(zip(COLUMNS, row + [""] * len(COLUMNS)))
            for row in values[1:]
            if any(row)
        ]

    def append(self, contact: dict[str, str]) -> None:
        # RAW: values are stored as typed, never evaluated as formulas.
        self._worksheet.append_row(
            [contact[column] for column in COLUMNS],
            value_input_option="RAW",
            table_range="A1",
        )

    def replace_all(self, contacts: list[dict[str, str]]) -> None:
        """Overwrite the whole worksheet. Used by the seed script only."""
        self._worksheet.clear()
        self._worksheet.update(
            [COLUMNS] + [[c[column] for column in COLUMNS] for c in contacts],
            "A1",
            value_input_option="RAW",
        )
