"""Business configuration: what the agent may do, for whom, and under which rules."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Service:
    name: str
    minutes: int
    price: float


@dataclass(frozen=True)
class Policies:
    # Cancellations closer than this to the appointment need a human to approve.
    late_cancel_hours: int = 24
    # Fields of a customer record the agent is allowed to see. Everything else
    # stays in the system of record (minimum necessary).
    customer_fields_visible: tuple[str, ...] = ("first_name", "next_appointment")
    # Topics the agent must hand to a person instead of answering.
    handoff_topics: tuple[str, ...] = ("refund", "complaint", "medical", "allergy", "injury")
    # The agent never accepts these over chat.
    forbidden_inputs: tuple[str, ...] = ("card_number", "ssn")


@dataclass(frozen=True)
class Business:
    name: str
    timezone: str
    hours: dict[str, tuple[str, str] | None]
    services: tuple[Service, ...]
    policies: Policies
    data_dir: Path
    staff_contact: str = "the front desk"
    extra: dict = field(default_factory=dict)

    def service(self, name: str) -> Service | None:
        key = name.strip().lower()
        for s in self.services:
            if s.name.lower() == key:
                return s
        return None


def load_business(path: str | Path) -> Business:
    path = Path(path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    hours = {
        day.lower(): (tuple(v.split("-")) if v else None)  # type: ignore[misc]
        for day, v in raw["hours"].items()
    }
    services = tuple(
        Service(name=s["name"], minutes=int(s["minutes"]), price=float(s["price"])) for s in raw["services"]
    )
    p = raw.get("policies", {})
    policies = Policies(
        late_cancel_hours=int(p.get("late_cancel_hours", 24)),
        customer_fields_visible=tuple(p.get("customer_fields_visible", Policies.customer_fields_visible)),
        handoff_topics=tuple(p.get("handoff_topics", Policies.handoff_topics)),
        forbidden_inputs=tuple(p.get("forbidden_inputs", Policies.forbidden_inputs)),
    )
    data_dir = (path.parent / raw.get("data_dir", ".")).resolve()
    return Business(
        name=raw["name"],
        timezone=raw.get("timezone", "America/New_York"),
        hours=hours,
        services=services,
        policies=policies,
        data_dir=data_dir,
        staff_contact=raw.get("staff_contact", "the front desk"),
    )
