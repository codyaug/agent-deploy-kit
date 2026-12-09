"""Connectors to the systems a small business already runs.

Real deployments rarely get a clean API. This kit models the usual mix:

- the booking calendar lives in a spreadsheet export (CSV),
- the customer list lives in an old point-of-sale database (SQLite),
- confirmations go out through whatever messaging the business uses (an outbox).

Each connector is small on purpose, so swapping one for a client's real system
(Google Sheets, Square, Twilio) means replacing one class.
"""

from __future__ import annotations

import csv
import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

BOOKING_FIELDS = ["booking_id", "customer_id", "service", "start", "minutes", "status"]


@dataclass
class Booking:
    booking_id: str
    customer_id: str
    service: str
    start: datetime
    minutes: int
    status: str = "booked"

    def to_row(self) -> dict:
        return {
            "booking_id": self.booking_id,
            "customer_id": self.customer_id,
            "service": self.service,
            "start": self.start.strftime("%Y-%m-%d %H:%M"),
            "minutes": str(self.minutes),
            "status": self.status,
        }


class SpreadsheetCalendar:
    """Bookings stored as a CSV export, the way many shops keep them."""

    def __init__(self, path: Path):
        self.path = Path(path)
        if not self.path.exists():
            self.path.write_text(",".join(BOOKING_FIELDS) + "\n", encoding="utf-8")

    def all(self) -> list[Booking]:
        with self.path.open(newline="", encoding="utf-8") as f:
            return [
                Booking(
                    booking_id=r["booking_id"],
                    customer_id=r["customer_id"],
                    service=r["service"],
                    start=datetime.strptime(r["start"].strip(), "%Y-%m-%d %H:%M"),
                    minutes=int(r["minutes"]),
                    status=r["status"].strip() or "booked",
                )
                for r in csv.DictReader(f)
            ]

    def _write(self, bookings: list[Booking]) -> None:
        tmp = self.path.with_suffix(".tmp")
        with tmp.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=BOOKING_FIELDS)
            w.writeheader()
            for b in bookings:
                w.writerow(b.to_row())
        tmp.replace(self.path)

    def add(self, customer_id: str, service: str, start: datetime, minutes: int) -> Booking:
        b = Booking(
            booking_id="B" + uuid.uuid4().hex[:6].upper(),
            customer_id=customer_id,
            service=service,
            start=start,
            minutes=minutes,
        )
        rows = self.all()
        rows.append(b)
        self._write(rows)
        return b

    def set_status(self, booking_id: str, status: str) -> Booking | None:
        rows = self.all()
        hit = None
        for b in rows:
            if b.booking_id == booking_id:
                b.status = status
                hit = b
        if hit:
            self._write(rows)
        return hit

    def active(self) -> list[Booking]:
        return [b for b in self.all() if b.status == "booked"]


class LegacyCustomerDB:
    """Customer records in an old point-of-sale database.

    The table holds more than the agent should ever see (full phone, email,
    notes, card on file). Access goes through `lookup`, which returns the full
    row; the tool layer decides what leaves this boundary.
    """

    def __init__(self, path: Path):
        self.path = Path(path)

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        return c

    def lookup(self, phone: str) -> dict | None:
        # Legacy data stores phones in every format: "(347) 555-0199", "917 555 0123".
        # Compare the last 10 digits. Fine for a shop's customer list; a large
        # client would get a normalized index instead.
        digits = "".join(ch for ch in phone if ch.isdigit())[-10:]
        if len(digits) < 10:
            return None
        with self._conn() as c:
            for row in c.execute("SELECT * FROM customers"):
                if "".join(ch for ch in row["phone"] if ch.isdigit())[-10:] == digits:
                    return dict(row)
        return None

    def by_id(self, customer_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone()
        return dict(row) if row else None


class Outbox:
    """Outbound messages. In production this wraps SMS or email; here it is a JSONL file."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def send(self, to_customer_id: str, channel: str, text: str) -> dict:
        msg = {
            "id": "M" + uuid.uuid4().hex[:6].upper(),
            "to_customer_id": to_customer_id,
            "channel": channel,
            "text": text,
        }
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(msg) + "\n")
        return msg

    def all(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line]


class ApprovalQueue:
    """Actions that need a person. The agent files them; staff approve or reject."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _read(self) -> list[dict]:
        if not self.path.exists():
            return []
        return json.loads(self.path.read_text(encoding="utf-8") or "[]")

    def _write(self, items: list[dict]) -> None:
        self.path.write_text(json.dumps(items, indent=2), encoding="utf-8")

    def file(self, action: str, args: dict, reason: str) -> dict:
        item = {
            "id": "A" + uuid.uuid4().hex[:6].upper(),
            "action": action,
            "args": args,
            "reason": reason,
            "status": "pending",
        }
        items = self._read()
        items.append(item)
        self._write(items)
        return item

    def pending(self) -> list[dict]:
        return [i for i in self._read() if i["status"] == "pending"]

    def resolve(self, item_id: str, status: str) -> dict | None:
        items = self._read()
        hit = None
        for i in items:
            if i["id"] == item_id:
                i["status"] = status
                hit = i
        self._write(items)
        return hit
