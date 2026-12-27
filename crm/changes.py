"""Two-step update and delete of one contact: prepare a preview, then confirm it."""

import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from crm.contacts import Contacts, sheet_errors

CONFIRMATION_SECONDS = 10 * 60
MAX_PENDING = 100
FIELDS = ("name", "email", "company", "note")


class ChangeRefused(Exception):
    """The change is not allowed. The message contains no contact data."""


@dataclass(frozen=True)
class Change:
    action: str
    old: dict[str, str]
    new: dict[str, str] | None  # None: delete
    expires: float


def _matching(rows: list[tuple[int, dict[str, str]]], email: str) -> list[tuple[int, dict]]:
    email = email.casefold()
    return [(number, row) for number, row in rows if row["email"].strip().casefold() == email]


class ChangeBook:
    """Pending changes live in memory: a restart discards them.

    Shares the lock of the ContactBook, so no other request writes between the
    checks and the change.
    """

    def __init__(
        self,
        sheet: Contacts,
        lock: threading.Lock,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sheet = sheet
        self._lock = lock
        self._clock = clock
        self._pending: dict[str, Change] = {}

    def prepare(self, email: str, action: str, values: dict[str, str]) -> dict[str, Any]:
        """Return a preview and a confirmation id. Writes nothing."""
        if action == "delete" and values:
            raise ChangeRefused("A delete takes no new values.")
        with self._lock:
            with sheet_errors():
                rows = self._sheet.numbered_rows()
            matches = _matching(rows, email)
            if not matches:
                raise ChangeRefused("No contact with this email address.")
            if len(matches) > 1:
                raise ChangeRefused(
                    "Several contacts have this email address. Fix this in the sheet by hand."
                )
            old = matches[0][1]

            new = None
            if action == "update":
                new = {**old, **values}
                if new == old:
                    raise ChangeRefused("Nothing to change.")
                self._check_email_is_free(rows, old, new)

            now = self._clock()
            self._pending = {k: v for k, v in self._pending.items() if v.expires > now}
            while len(self._pending) >= MAX_PENDING:
                del self._pending[next(iter(self._pending))]
            confirmation_id = secrets.token_urlsafe(16)
            self._pending[confirmation_id] = Change(action, old, new, now + CONFIRMATION_SECONDS)

        return {
            "confirmation_id": confirmation_id,
            "expires_in_seconds": CONFIRMATION_SECONDS,
            "action": action,
            "contact": old,
            "changes": {
                field: {"old": old[field], "new": new[field] if new else None}
                for field in FIELDS
                if new is None or new[field] != old[field]
            },
        }

    def confirm(self, confirmation_id: str) -> Change:
        """Apply a prepared change once. The old values go to the History tab first."""
        with self._lock:
            # Removed before anything else: an id never works twice.
            change = self._pending.pop(confirmation_id, None)
            if change is None or change.expires <= self._clock():
                raise ChangeRefused("Unknown, used or expired confirmation id. Prepare again.")

            with sheet_errors():
                rows = self._sheet.numbered_rows()
            matches = _matching(rows, change.old["email"].strip())
            if len(matches) != 1 or matches[0][1] != change.old:
                raise ChangeRefused("The contact changed since the preview. Prepare again.")
            number = matches[0][0]
            if change.new:
                self._check_email_is_free(rows, change.old, change.new)

            with sheet_errors():
                # If this fails, nothing is changed or deleted.
                self._sheet.append_history(
                    {
                        "timestamp_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "action": change.action,
                        **{f"old_{field}": change.old[field] for field in FIELDS},
                        **{f"new_{field}": (change.new or {}).get(field, "") for field in FIELDS},
                    }
                )
                if change.new:
                    self._sheet.update(number, change.new)
                else:
                    self._sheet.delete(number)
        return change

    @staticmethod
    def _check_email_is_free(
        rows: list[tuple[int, dict[str, str]]], old: dict[str, str], new: dict[str, str]
    ) -> None:
        email = new["email"].strip()
        if email.casefold() != old["email"].strip().casefold() and _matching(rows, email):
            raise ChangeRefused("Another contact already has the new email address.")
