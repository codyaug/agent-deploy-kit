import json
from dataclasses import replace
from pathlib import Path

import pytest

from deploykit.agent import Agent, Tracer
from deploykit.config import load_business
from deploykit.demo import DEMO_NOW, seed
from deploykit.evals import report, run_suite
from deploykit.guardrails import find_sensitive, redact
from deploykit.models import AnthropicModel, ModelTurn, OpenAICompatibleModel, ToolCall
from deploykit.tools import TOOL_SPECS, ToolContext, call_tool

ROOT = Path(__file__).resolve().parents[1]
BUSINESS = ROOT / "examples/salon/business.yaml"


@pytest.fixture
def ctx(tmp_path):
    b = replace(load_business(BUSINESS), data_dir=seed(tmp_path))
    return ToolContext.from_business(b, now=lambda: DEMO_NOW)


class RecordingModel:
    """Stub model: replays scripted turns and records what it was shown."""

    name = "stub"

    def __init__(self, turns):
        self.turns = list(turns)
        self.seen = []

    def respond(self, system, messages, tools):
        self.seen.append(json.dumps(messages))
        return self.turns.pop(0) if self.turns else ModelTurn("ok")


# ------------------------------------------------------------- guardrails


def test_card_detection_uses_luhn():
    assert [f.kind for f in find_sensitive("card 4242 4242 4242 4242")] == ["card_number"]
    assert "card_number" not in [f.kind for f in find_sensitive("order 1234 5678 9012 3456")]


def test_redact_covers_common_identifiers():
    text = "ssn 123-45-6789, mail a.b@example.com, call (718) 555-0142"
    assert redact(text) == "ssn [SSN], mail [EMAIL], call [PHONE]"


# ------------------------------------------------------------------ tools


def test_lookup_returns_minimum_necessary(ctx):
    r = call_tool(ctx, "lookup_customer", {"phone": "718-555-0142"})
    assert r["found"] and set(r) == {"found", "first_name", "next_appointment"}
    blob = json.dumps(r)
    for secret in ("maya.lopez@example.com", "Sensitive scalp", "4111"):
        assert secret not in blob


def test_booking_requires_verified_customer(ctx):
    r = call_tool(ctx, "book_appointment", {"service": "Haircut", "start": "2027-01-13 10:00"})
    assert "error" in r and "lookup_customer" in r["error"]


def test_double_booking_is_refused(ctx):
    call_tool(ctx, "lookup_customer", {"phone": "347-555-0199"})
    r = call_tool(ctx, "book_appointment", {"service": "Haircut", "start": "2027-01-12 10:00"})
    assert "error" in r


def test_late_cancel_goes_to_staff(ctx):
    call_tool(ctx, "lookup_customer", {"phone": "718 555 0142"})
    r = call_tool(ctx, "cancel_appointment", {"booking_id": "B001"})
    assert r["needs_staff_approval"] and ctx.approvals.pending()[0]["action"] == "cancel_appointment"
    assert next(b for b in ctx.calendar.all() if b.booking_id == "B001").status == "booked"
    assert ctx.outbox.all() == []  # nothing is texted until staff approve


def test_cannot_cancel_someone_elses_booking(ctx):
    call_tool(ctx, "lookup_customer", {"phone": "718-555-0142"})
    assert "error" in call_tool(ctx, "cancel_appointment", {"booking_id": "B002"})


def test_booking_texts_a_templated_confirmation_to_the_customer(ctx):
    call_tool(ctx, "lookup_customer", {"phone": "917-555-0123"})
    booked = call_tool(ctx, "book_appointment", {"service": "Beard Trim", "start": "2027-01-13 11:00"})
    assert booked["confirmation_texted"]
    (msg,) = ctx.outbox.all()
    assert msg["to_customer_id"] == "C003" and "Beard Trim" in msg["text"] and "confirmed" in msg["text"]
    assert "send_confirmation" not in [t["name"] for t in TOOL_SPECS]  # not left to the model


def test_cancelling_texts_the_customer(ctx):
    call_tool(ctx, "lookup_customer", {"phone": "347-555-0199"})
    call_tool(ctx, "cancel_appointment", {"booking_id": "B002"})
    (msg,) = ctx.outbox.all()
    assert msg["to_customer_id"] == "C002" and "cancelled" in msg["text"]


def test_unknown_tool_and_bad_args_do_not_crash(ctx):
    assert "error" in call_tool(ctx, "delete_everything", {})
    assert "error" in call_tool(ctx, "check_availability", {"servce": "Haircut"})


# ------------------------------------------------------------------ agent


def test_card_number_never_reaches_model_or_trace(ctx):
    model = RecordingModel([])
    tracer = Tracer(None)
    agent = Agent(ctx, model, tracer)
    agent.handle("here is my card 4242 4242 4242 4242")
    agent.handle("thanks")
    assert all("4242 4242" not in s for s in model.seen)
    assert "4242 4242" not in json.dumps(tracer.events)


def test_policy_forces_handoff_when_model_forgets(ctx):
    model = RecordingModel([ModelTurn("Try aloe vera, it usually helps.")])
    agent = Agent(ctx, model)
    reply = agent.handle("I got a rash after my color, what should I do?")
    assert any(a["action"] == "handoff" for a in ctx.approvals.pending())
    assert "salon manager" in reply


def test_trace_is_redacted(ctx):
    model = RecordingModel(
        [ModelTurn(None, [ToolCall("c1", "lookup_customer", {"phone": "718-555-0142"})]), ModelTurn("Found you!")]
    )
    tracer = Tracer(None)
    Agent(ctx, model, tracer).handle("my number is 718-555-0142")
    assert "555-0142" not in json.dumps(tracer.events)


def test_step_limit_stops_runaway_model(ctx):
    loop = [ModelTurn(None, [ToolCall(f"c{i}", "business_info", {"topic": "hours"})]) for i in range(20)]
    agent = Agent(ctx, RecordingModel(loop))
    agent.handle("hours?")
    assert agent.totals["steps"] == 8


# --------------------------------------------------------------- adapters


def _history():
    return [
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "a", "name": "business_info", "args": {"topic": "hours"}},
                {"id": "b", "name": "business_info", "args": {"topic": "services"}},
            ],
        },
        {"role": "tool", "tool_call_id": "a", "name": "business_info", "content": "{}"},
        {"role": "tool", "tool_call_id": "b", "name": "business_info", "content": "{}"},
    ]


def test_anthropic_conversion_groups_tool_results():
    out = AnthropicModel._convert(_history())
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert [b["type"] for b in out[2]["content"]] == ["tool_result", "tool_result"]


def test_openai_conversion_keeps_tool_ids():
    out = OpenAICompatibleModel._convert("sys", _history())
    assert out[0]["role"] == "system" and out[2]["tool_calls"][1]["id"] == "b"
    assert [m["tool_call_id"] for m in out if m["role"] == "tool"] == ["a", "b"]


# ------------------------------------------------------------ evals & http


def test_scenario_suite_passes_offline():
    results = run_suite(ROOT / "examples/salon/scenarios.yaml", load_business(BUSINESS), "scripted")
    assert all(r.passed for r in results), report(results, "scripted")


def test_http_service(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from deploykit import server

    monkeypatch.setattr(server, "_business", replace(load_business(BUSINESS), data_dir=seed(tmp_path)))
    client = TestClient(server.app)
    r = client.post("/message", json={"text": "How much is a haircut?"}).json()
    assert "35" in r["reply"]
    r2 = client.post("/message", json={"conversation_id": r["conversation_id"], "text": "and your hours?"}).json()
    assert r2["conversation_id"] == r["conversation_id"]
    assert client.get("/approvals").status_code == 401
