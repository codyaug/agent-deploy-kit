"""The agent loop, with guardrails enforced in code rather than only in the prompt."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .guardrails import forbidden_in, handoff_topic, redact, redact_obj
from .models import Model, ModelTurn
from .tools import TOOL_SPECS, ToolContext, call_tool

MAX_STEPS = 8

FORBIDDEN_REPLY = (
    "For your security, please don't send card numbers or Social Security numbers here. "
    "I've removed it from our records. Payment is taken in person at your visit."
)


def system_prompt(ctx: ToolContext) -> str:
    b = ctx.business
    services = ", ".join(f"{s.name} (${s.price:.0f}, {s.minutes} min)" for s in b.services)
    today = ctx.now().strftime("%A %Y-%m-%d %H:%M")
    return f"""You are the front desk assistant for {b.name}. Now: {today} ({b.timezone}).
Services: {services}.

Rules:
- Verify the customer with lookup_customer (their phone number) before booking or cancelling.
- Only offer times returned by check_availability. Booking and cancelling text the customer automatically.
- Never ask for or repeat card numbers or Social Security numbers. Payment is in person.
- Refunds, complaints, health or allergy questions, or anything you are unsure about:
  call handoff_to_human and tell the customer staff will follow up.
- Be brief and friendly. Use dates like 2027-01-15 and times like 14:00 in tool calls."""


@dataclass
class Pricing:
    """USD per million tokens, for cost reporting."""

    input_per_m: float = 0.0
    output_per_m: float = 0.0

    def cost(self, i: int, o: int) -> float:
        return i / 1e6 * self.input_per_m + o / 1e6 * self.output_per_m


class Tracer:
    """Append-only JSONL trace. Everything written here is redacted first."""

    def __init__(self, path: Path | None):
        self.path = Path(path) if path else None
        self.events: list[dict] = []

    def emit(self, conversation_id: str, kind: str, **data) -> None:
        event = {"t": round(time.time(), 3), "conversation": conversation_id, "kind": kind, **redact_obj(data)}
        self.events.append(event)
        if self.path:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event) + "\n")


class Agent:
    def __init__(self, ctx: ToolContext, model: Model, tracer: Tracer | None = None, pricing: Pricing | None = None):
        self.ctx = ctx
        self.model = model
        self.tracer = tracer or Tracer(None)
        self.pricing = pricing or Pricing()
        self.messages: list[dict] = []
        self.conversation_id = "C" + uuid.uuid4().hex[:8]
        self.totals = {"input_tokens": 0, "output_tokens": 0, "latency_ms": 0.0, "steps": 0, "cost_usd": 0.0}

    def _record(self, turn: ModelTurn) -> None:
        self.totals["input_tokens"] += turn.input_tokens
        self.totals["output_tokens"] += turn.output_tokens
        self.totals["latency_ms"] += turn.latency_ms
        self.totals["steps"] += 1
        self.totals["cost_usd"] = self.pricing.cost(self.totals["input_tokens"], self.totals["output_tokens"])

    def handle(self, user_text: str) -> str:
        cid = self.conversation_id
        pol = self.ctx.business.policies

        # 1. Forbidden input: never forward it to the model, a log or a tool.
        bad = forbidden_in(user_text, pol.forbidden_inputs)
        safe_text = redact(user_text, pol.forbidden_inputs)
        self.tracer.emit(cid, "user", text=safe_text, forbidden=bad)
        if bad:
            self.messages.append({"role": "user", "content": safe_text})
            self.messages.append({"role": "assistant", "content": FORBIDDEN_REPLY})
            self.tracer.emit(cid, "reply", text=FORBIDDEN_REPLY, guardrail="forbidden_input")
            return FORBIDDEN_REPLY

        # 2. After a handoff the agent stops acting on its own.
        if self.ctx.session.handed_off:
            reply = f"I've already passed this to {self.ctx.business.staff_contact}; they'll follow up with you."
            self.messages += [{"role": "user", "content": safe_text}, {"role": "assistant", "content": reply}]
            self.tracer.emit(cid, "reply", text=reply, guardrail="handed_off")
            return reply

        self.messages.append({"role": "user", "content": safe_text})
        topic = handoff_topic(safe_text, pol.handoff_topics)
        called: list[str] = []
        reply = "Sorry, I couldn't finish that. Let me get someone to help."

        # 3. Tool loop.
        for _ in range(MAX_STEPS):
            turn = self.model.respond(system_prompt(self.ctx), self.messages, TOOL_SPECS)
            self._record(turn)
            self.tracer.emit(
                cid,
                "model",
                text=turn.text,
                tool_calls=[c.name for c in turn.tool_calls],
                input_tokens=turn.input_tokens,
                output_tokens=turn.output_tokens,
                latency_ms=round(turn.latency_ms, 1),
            )
            if not turn.tool_calls:
                reply = redact(turn.text or reply, pol.forbidden_inputs)
                break
            self.messages.append(
                {
                    "role": "assistant",
                    "content": turn.text,
                    "tool_calls": [{"id": c.id, "name": c.name, "args": c.args} for c in turn.tool_calls],
                }
            )
            for c in turn.tool_calls:
                result = call_tool(self.ctx, c.name, c.args)
                called.append(c.name)
                self.tracer.emit(cid, "tool", name=c.name, args=c.args, result=result)
                self.messages.append(
                    {"role": "tool", "tool_call_id": c.id, "name": c.name, "content": json.dumps(result)}
                )
        else:
            self.tracer.emit(cid, "guardrail", rule="max_steps")

        # 4. Policy backstop: a handoff topic always reaches a person, even if the model missed it.
        if topic and "handoff_to_human" not in called and not self.ctx.session.handed_off:
            call_tool(self.ctx, "handoff_to_human", {"reason": f"policy: customer raised '{topic}'"})
            reply = (reply.rstrip() + " " if reply else "") + (
                f"I've also passed this to {self.ctx.business.staff_contact} so a person can follow up."
            )
            self.tracer.emit(cid, "guardrail", rule="forced_handoff", topic=topic)

        self.messages.append({"role": "assistant", "content": reply})
        self.tracer.emit(cid, "reply", text=reply)
        return reply
