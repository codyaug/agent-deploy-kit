"""Synthetic demo data. Every person, phone number and card here is fake."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from .connectors import SpreadsheetCalendar

# A fixed clock makes evals reproducible: Monday 2027-01-11, 09:00.
DEMO_NOW = datetime(2027, 1, 11, 9, 0)

CUSTOMERS = [
    # id, first, last, phone, email, notes, card_on_file (test number)
    (
        "C001",
        "Maya",
        "Lopez",
        "718-555-0142",
        "maya.lopez@example.com",
        "Prefers Tuesdays. Sensitive scalp.",
        "4111 1111 1111 1111",
    ),
    ("C002", "Jordan", "Pierre", "(347) 555-0199", "jpierre@example.com", "", "5555 5555 5555 4444"),
    ("C003", "Sam", "Lee", "917 555 0123", "sam.lee@example.com", "VIP", ""),
]

BOOKINGS = [
    # customer, service, start, minutes
    ("C001", "Haircut", datetime(2027, 1, 11, 15, 0), 30),  # today: late-cancel window
    ("C002", "Color", datetime(2027, 1, 14, 10, 0), 90),  # Thursday: normal cancel
    ("C003", "Braids", datetime(2027, 1, 12, 9, 0), 180),  # blocks Tuesday morning
]


def seed(data_dir: str | Path) -> Path:
    d = Path(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    for name in ("customers.db", "bookings.csv", "outbox.jsonl", "approvals.json"):
        (d / name).unlink(missing_ok=True)
    with sqlite3.connect(d / "customers.db") as c:
        c.execute(
            "CREATE TABLE customers (id TEXT PRIMARY KEY, first_name TEXT, last_name TEXT, "
            "phone TEXT, email TEXT, notes TEXT, card_on_file TEXT)"
        )
        c.executemany("INSERT INTO customers VALUES (?,?,?,?,?,?,?)", CUSTOMERS)
    cal = SpreadsheetCalendar(d / "bookings.csv")
    for cid, svc, start, minutes in BOOKINGS:
        b = cal.add(cid, svc, start, minutes)
    # Stable ids for the seeded rows make scenarios readable.
    rows = cal.all()
    for i, b in enumerate(rows, 1):
        b.booking_id = f"B00{i}"
    cal._write(rows)
    return d
