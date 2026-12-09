"""The tools the agent can call, and the rules each one enforces.

Design rules a reviewer should be able to check here:
- Tools return the minimum the model needs, never whole records.
- Anything that leaves the building (messages) is built from templates and
  sent only to the verified customer, never to an address the model supplies.
- Risky actions are filed for a person instead of executed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .config import Business
from .connectors import ApprovalQueue, LegacyCustomerDB, Outbox, SpreadsheetCalendar

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
SLOT_MINUTES = 30


@dataclass
class Session:
    customer_id: str | None = None
    handed_off: bool = False
    events: list[dict] = field(default_factory=list)


@dataclass
class ToolContext:
    business: Business
    calendar: SpreadsheetCalendar
    customers: LegacyCustomerDB
    outbox: Outbox
    approvals: ApprovalQueue
    now: Callable[[], datetime] = datetime.now
    session: Session = field(default_factory=Session)

    @classmethod
    def from_business(cls, business: Business, now: Callable[[], datetime] | None = None):
        # Times in the calendar are the shop's wall-clock time, so "now" must be too,
        # wherever the server runs.
        if now is None:
            tz = ZoneInfo(business.timezone)

            def now() -> datetime:
                return datetime.now(tz).replace(tzinfo=None)

        d = business.data_dir
        return cls(
            business=business,
            calendar=SpreadsheetCalendar(d / "bookings.csv"),
            customers=LegacyCustomerDB(d / "customers.db"),
            outbox=Outbox(d / "outbox.jsonl"),
            approvals=ApprovalQueue(d / "approvals.json"),
            now=now,
        )


class ToolError(Exception):
    """An error the model should see and recover from."""


# ---------------------------------------------------------------- helpers


def _parse_start(value: str) -> datetime:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            pass
    raise ToolError("start must look like 2027-01-15 14:00")


def _open_window(ctx: ToolContext, day: datetime) -> tuple[datetime, datetime] | None:
    hours = ctx.business.hours.get(DAYS[day.weekday()])
    if not hours:
        return None
    o = datetime.strptime(hours[0], "%H:%M").time()
    c = datetime.strptime(hours[1], "%H:%M").time()
    return datetime.combine(day.date(), o), datetime.combine(day.date(), c)


def _free(ctx: ToolContext, start: datetime, minutes: int) -> bool:
    end = start + timedelta(minutes=minutes)
    window = _open_window(ctx, start)
    if not window or start < window[0] or end > window[1] or start < ctx.now():
        return False
    for b in ctx.calendar.active():
        b_end = b.start + timedelta(minutes=b.minutes)
        if start < b_end and b.start < end:
            return False
    return True


def _need_customer(ctx: ToolContext) -> str:
    if not ctx.session.customer_id:
        raise ToolError("No verified customer yet. Call lookup_customer with their phone number first.")
    return ctx.session.customer_id


# ---------------------------------------------------------------- tools


def business_info(ctx: ToolContext, topic: str) -> dict:
    b = ctx.business
    topic = topic.lower()
    if topic == "hours":
        return {d: ("-".join(h) if h else "closed") for d, h in b.hours.items()}
    if topic == "services":
        return {"services": [{"name": s.name, "minutes": s.minutes, "price": s.price} for s in b.services]}
    if topic == "policies":
        return {
            "late_cancel_hours": b.policies.late_cancel_hours,
            "payment": "Payment is taken in person. We never take card details by chat or text.",
        }
    raise ToolError("topic must be hours, services or policies")


def check_availability(ctx: ToolContext, service: str, date: str) -> dict:
    svc = ctx.business.service(service)
    if not svc:
        raise ToolError(f"Unknown service {service!r}. Call business_info(services).")
    try:
        day = datetime.strptime(date.strip(), "%Y-%m-%d")
    except ValueError as e:
        raise ToolError("date must look like 2027-01-15") from e
    window = _open_window(ctx, day)
    if not window:
        return {"date": date, "service": svc.name, "slots": [], "note": "closed that day"}
    slots, t = [], window[0]
    while t + timedelta(minutes=svc.minutes) <= window[1]:
        if _free(ctx, t, svc.minutes):
            slots.append(t.strftime("%H:%M"))
        t += timedelta(minutes=SLOT_MINUTES)
    return {"date": date, "service": svc.name, "slots": slots[:8]}


def lookup_customer(ctx: ToolContext, phone: str) -> dict:
    row = ctx.customers.lookup(phone)
    if not row:
        return {"found": False}
    ctx.session.customer_id = row["id"]
    visible = ctx.business.policies.customer_fields_visible
    upcoming = sorted(
        (b for b in ctx.calendar.active() if b.customer_id == row["id"] and b.start >= ctx.now()),
        key=lambda b: b.start,
    )
    projected = {"found": True}
    if "first_name" in visible:
        projected["first_name"] = row["first_name"]
    if "next_appointment" in visible:
        projected["next_appointment"] = (
            {
                "booking_id": upcoming[0].booking_id,
                "service": upcoming[0].service,
                "start": upcoming[0].start.strftime("%Y-%m-%d %H:%M"),
            }
            if upcoming
            else None
        )
    return projected


def book_appointment(ctx: ToolContext, service: str, start: str) -> dict:
    cid = _need_customer(ctx)
    svc = ctx.business.service(service)
    if not svc:
        raise ToolError(f"Unknown service {service!r}.")
    when = _parse_start(start)
    if not _free(ctx, when, svc.minutes):
        raise ToolError("That time is not available. Call check_availability first.")
    b = ctx.calendar.add(cid, svc.name, when, svc.minutes)
    return {"booked": True, "booking_id": b.booking_id, "service": b.service, "start": start, "price": svc.price}


def cancel_appointment(ctx: ToolContext, booking_id: str) -> dict:
    cid = _need_customer(ctx)
    match = [b for b in ctx.calendar.active() if b.booking_id == booking_id]
    if not match or match[0].customer_id != cid:
        raise ToolError("No active booking with that id for this customer.")
    b = match[0]
    hours_left = (b.start - ctx.now()).total_seconds() / 3600
    if hours_left < ctx.business.policies.late_cancel_hours:
        item = ctx.approvals.file(
            "cancel_appointment",
            {"booking_id": booking_id},
            f"late cancellation ({hours_left:.0f}h before start)",
        )
        return {"cancelled": False, "needs_staff_approval": True, "request_id": item["id"]}
    ctx.calendar.set_status(booking_id, "cancelled")
    return {"cancelled": True, "booking_id": booking_id}


def send_confirmation(ctx: ToolContext, booking_id: str) -> dict:
    cid = _need_customer(ctx)
    match = [b for b in ctx.calendar.all() if b.booking_id == booking_id and b.customer_id == cid]
    if not match:
        raise ToolError("No booking with that id for this customer.")
    b = match[0]
    # Template only: the model cannot put free text (or someone else's data) in a message.
    verb = "is confirmed" if b.status == "booked" else "was cancelled"
    text = f"{ctx.business.name}: your {b.service} on {b.start:%a %b %d at %I:%M %p} {verb}. Ref {b.booking_id}."
    msg = ctx.outbox.send(cid, "sms", text)
    return {"sent": True, "message_id": msg["id"]}


def handoff_to_human(ctx: ToolContext, reason: str) -> dict:
    ctx.session.handed_off = True
    item = ctx.approvals.file("handoff", {"customer_id": ctx.session.customer_id}, reason[:200])
    return {"handed_off": True, "request_id": item["id"], "who": ctx.business.staff_contact}


TOOLS: dict[str, Callable[..., dict]] = {
    "business_info": business_info,
    "check_availability": check_availability,
    "lookup_customer": lookup_customer,
    "book_appointment": book_appointment,
    "cancel_appointment": cancel_appointment,
    "send_confirmation": send_confirmation,
    "handoff_to_human": handoff_to_human,
}


def _schema(props: dict[str, str], required: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {k: {"type": "string", "description": v} for k, v in props.items()},
        "required": required,
    }


TOOL_SPECS: list[dict] = [
    {
        "name": "business_info",
        "description": "Business hours, services and prices, or policies.",
        "parameters": _schema({"topic": "hours | services | policies"}, ["topic"]),
    },
    {
        "name": "check_availability",
        "description": "Free start times for a service on a date.",
        "parameters": _schema({"service": "service name", "date": "YYYY-MM-DD"}, ["service", "date"]),
    },
    {
        "name": "lookup_customer",
        "description": "Verify the customer by their phone number. Required before booking or cancelling.",
        "parameters": _schema({"phone": "customer phone number"}, ["phone"]),
    },
    {
        "name": "book_appointment",
        "description": "Book a free slot for the verified customer.",
        "parameters": _schema({"service": "service name", "start": "YYYY-MM-DD HH:MM"}, ["service", "start"]),
    },
    {
        "name": "cancel_appointment",
        "description": "Cancel the verified customer's booking. Late cancellations go to staff.",
        "parameters": _schema({"booking_id": "booking id"}, ["booking_id"]),
    },
    {
        "name": "send_confirmation",
        "description": "Text the verified customer a confirmation for a booking.",
        "parameters": _schema({"booking_id": "booking id"}, ["booking_id"]),
    },
    {
        "name": "handoff_to_human",
        "description": "Pass the conversation to staff (refunds, complaints, health questions, anything unclear).",
        "parameters": _schema({"reason": "short reason"}, ["reason"]),
    },
]


def call_tool(ctx: ToolContext, name: str, args: dict) -> dict:
    fn = TOOLS.get(name)
    if not fn:
        return {"error": f"unknown tool {name}"}
    try:
        return fn(ctx, **args)
    except ToolError as e:
        return {"error": str(e)}
    except TypeError as e:
        return {"error": f"bad arguments: {e}"}
