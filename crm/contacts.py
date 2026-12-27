"""Contact rules shared by the MCP tools and the web form."""

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated, Protocol, TypedDict

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

MAX_RESULTS = 20
SEARCH_FIELDS = ("name", "company", "email")
MAX_NOTE_LENGTH = 500
MAX_BULK = 100

# No control characters in single-line fields.
_LINE = r"^[^\x00-\x1f\x7f]*$"
_EMAIL = r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$"

Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=_LINE)
]
Email = Annotated[str, StringConstraints(strip_whitespace=True, max_length=254, pattern=_EMAIL)]
Company = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100, pattern=_LINE)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_NOTE_LENGTH)]

logger = logging.getLogger(__name__)


class ContactInput(BaseModel):
    """One row of a bulk import, with the same rules as add_contact."""

    model_config = ConfigDict(extra="forbid")

    name: Name
    email: Email
    company: Company = ""
    note: Note = ""


class SkippedRow(TypedDict):
    row: int
    reason: str


class ImportResult(TypedDict):
    added: int
    duplicates: int
    invalid: int
    skipped: list[SkippedRow]


def _invalid_reason(error: ValidationError) -> str:
    """Name the offending fields, never their values."""
    fields = []
    for item in error.errors():
        if not item["loc"]:
            return "invalid: not a contact object"
        field = str(item["loc"][0])
        if field not in ContactInput.model_fields:
            field = "unknown field"
        elif item["type"] == "missing":
            field += " (missing)"
        fields.append(field)
    return "invalid: " + ", ".join(dict.fromkeys(fields))


class Contacts(Protocol):
    def rows(self) -> list[dict[str, str]]: ...

    def append(self, contact: dict[str, str]) -> None: ...

    def append_many(self, contacts: list[dict[str, str]]) -> None: ...

    def append_message(self, message: dict[str, str]) -> None: ...

    def numbered_rows(self) -> list[tuple[int, dict[str, str]]]: ...

    def update(self, number: int, contact: dict[str, str]) -> None: ...

    def delete(self, number: int) -> None: ...

    def append_history(self, entry: dict[str, str]) -> None: ...


class SheetUnavailable(Exception):
    """The sheet could not be read or written."""


@contextmanager
def sheet_errors() -> Iterator[None]:
    """Turn Sheets failures into a generic error.

    Exception messages can contain contact data or request details, so only the
    exception type is logged and the original error is dropped.
    """
    try:
        yield
    except Exception as error:
        logger.warning("Sheet access failed: %s", type(error).__name__)
        raise SheetUnavailable from None


class ContactBook:
    """Search and add contacts. Blocking: call it from a worker thread."""

    def __init__(self, sheet: Contacts) -> None:
        self._sheet = sheet
        # One request at a time talks to the sheet. This also makes the duplicate
        # check and the append atomic within this single instance.
        self.lock = threading.Lock()

    def search(self, query: str) -> list[dict[str, str]]:
        needle = query.casefold()
        with self.lock, sheet_errors():
            rows = self._sheet.rows()
        matches = [
            row for row in rows if any(needle in row[field].casefold() for field in SEARCH_FIELDS)
        ]
        return matches[:MAX_RESULTS]

    def add(self, name: str, email: str, company: str, note: str) -> bool:
        """Add a contact. Return False, changing nothing, if the email exists."""
        with self.lock, sheet_errors():
            return self._add(name, email, company, note)

    def add_many(self, items: list[object]) -> ImportResult:
        """Add all valid, new contacts with one write. Rows are numbered from 1."""
        valid: list[tuple[int, ContactInput]] = []
        skipped: list[SkippedRow] = []
        for number, item in enumerate(items, 1):
            try:
                valid.append((number, ContactInput.model_validate(item)))
            except ValidationError as error:
                skipped.append({"row": number, "reason": _invalid_reason(error)})
        invalid = len(skipped)

        new = []
        with self.lock, sheet_errors():
            existing = {row["email"].strip().casefold() for row in self._sheet.rows()}
            first_seen: dict[str, int] = {}
            for number, contact in valid:
                email = contact.email.casefold()
                if email in existing:
                    reason = "duplicate: email already exists"
                elif email in first_seen:
                    reason = f"duplicate: same email as row {first_seen[email]}"
                else:
                    first_seen[email] = number
                    new.append(contact.model_dump())
                    continue
                skipped.append({"row": number, "reason": reason})
            if new:
                self._sheet.append_many(new)
        return {
            "added": len(new),
            "duplicates": len(skipped) - invalid,
            "invalid": invalid,
            "skipped": sorted(skipped, key=lambda entry: entry["row"]),
        }

    def submit(self, name: str, email: str, company: str, message: str, note: str) -> bool:
        """Save a form message, then add the contact. Return False if it is already known."""
        with self.lock, sheet_errors():
            # Message first: if the second write fails, the message is not lost.
            self._sheet.append_message(
                {
                    "timestamp_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "name": name,
                    "email": email,
                    "company": company,
                    "message": message,
                }
            )
            return self._add(name, email, company, note)

    def _add(self, name: str, email: str, company: str, note: str) -> bool:
        rows = self._sheet.rows()
        if any(row["email"].strip().casefold() == email.casefold() for row in rows):
            return False
        self._sheet.append({"name": name, "email": email, "company": company, "note": note})
        return True
