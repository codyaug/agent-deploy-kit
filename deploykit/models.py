"""Model adapters.

The agent speaks one neutral message format. Adapters translate it for
Anthropic and for any OpenAI-compatible endpoint (OpenAI, Gemini, Groq, a
local Ollama server). `ScriptedModel` is a deterministic offline stand-in so
the demo, tests and CI run with no API key; it is a test double, not an AI.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class ModelTurn:
    text: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0


class Model(Protocol):
    name: str

    def respond(self, system: str, messages: list[dict], tools: list[dict]) -> ModelTurn: ...


# ------------------------------------------------------------------ Anthropic


class AnthropicModel:
    def __init__(self, model: str, max_tokens: int = 1024):
        import anthropic  # optional dependency

        self.client = anthropic.Anthropic()
        self.model = model
        self.name = f"anthropic:{model}"
        self.max_tokens = max_tokens

    @staticmethod
    def _convert(messages: list[dict]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                blocks = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for tc in m.get("tool_calls", []):
                    blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc["args"]})
                out.append({"role": "assistant", "content": blocks})
            elif m["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
        return out

    def respond(self, system: str, messages: list[dict], tools: list[dict]) -> ModelTurn:
        t0 = time.perf_counter()
        r = self.client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=self._convert(messages),
            tools=[
                {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools
            ],
        )
        text = "".join(b.text for b in r.content if b.type == "text") or None
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in r.content if b.type == "tool_use"]
        return ModelTurn(text, calls, r.usage.input_tokens, r.usage.output_tokens, (time.perf_counter() - t0) * 1000)


# ------------------------------------------------------ OpenAI-compatible


class OpenAICompatibleModel:
    """Works with OpenAI and with any server that speaks its chat API.

    Set OPENAI_BASE_URL for other providers, e.g. a local Ollama server at
    http://localhost:11434/v1 (no key needed; any placeholder works).
    """

    def __init__(self, model: str, base_url: str | None = None):
        import openai  # optional dependency

        self.client = openai.OpenAI(
            base_url=base_url or os.environ.get("OPENAI_BASE_URL"),
            api_key=os.environ.get("OPENAI_API_KEY", "not-needed"),
        )
        self.model = model
        self.name = f"openai:{model}"

    @staticmethod
    def _convert(system: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "assistant":
                msg: dict = {"role": "assistant", "content": m.get("content") or ""}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {"name": tc["name"], "arguments": json.dumps(tc["args"])},
                        }
                        for tc in m["tool_calls"]
                    ]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
            else:
                out.append({"role": "user", "content": m["content"]})
        return out

    def respond(self, system: str, messages: list[dict], tools: list[dict]) -> ModelTurn:
        t0 = time.perf_counter()
        r = self.client.chat.completions.create(
            model=self.model,
            messages=self._convert(system, messages),
            tools=[{"type": "function", "function": t} for t in tools],
        )
        choice = r.choices[0].message
        calls = []
        for tc in choice.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append(ToolCall(tc.id, tc.function.name, args))
        usage = r.usage
        return ModelTurn(
            choice.content or None,
            calls,
            getattr(usage, "prompt_tokens", 0) or 0,
            getattr(usage, "completion_tokens", 0) or 0,
            (time.perf_counter() - t0) * 1000,
        )


# ------------------------------------------------------------ Scripted


_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


class ScriptedModel:
    """Deterministic, rule-based stand-in for an LLM.

    It reads the conversation, picks the next tool call the way a careful
    agent would, and writes plain replies. It exists so every part of the kit
    (tools, guardrails, tracing, evals, CI) runs offline. Real quality numbers
    come from real models.
    """

    name = "scripted"

    def __init__(self, service_names: list[str], now: Callable[[], datetime] = datetime.now):
        self.services = service_names
        self.now = now

    # --- parsing helpers -------------------------------------------------
    def _phone(self, text: str) -> str | None:
        m = re.search(r"(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}", text)
        return m.group() if m else None

    def _service(self, text: str) -> str | None:
        low = text.lower()
        for s in sorted(self.services, key=len, reverse=True):
            if s.lower() in low:
                return s
        return None

    def _date(self, text: str) -> str | None:
        low = text.lower()
        m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", low)
        if m:
            return m.group(1)
        today = self.now().date()
        if "tomorrow" in low:
            return (today + timedelta(days=1)).isoformat()
        if "today" in low:
            return today.isoformat()
        for i, d in enumerate(_WEEKDAYS):
            if re.search(rf"\b{d}\b", low):
                ahead = (i - today.weekday()) % 7 or 7
                return (today + timedelta(days=ahead)).isoformat()
        return None

    def _time(self, text: str) -> str | None:
        low = text.lower()
        m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", low)
        if m:
            h = int(m.group(1)) % 12 + (12 if m.group(3) == "pm" else 0)
            return f"{h:02d}:{m.group(2) or '00'}"
        m = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", low)
        if m and not re.search(r"\d{4}-\d{2}-\d{2}\s*$", low[: m.start()]):
            return f"{int(m.group(1)):02d}:{m.group(2)}"
        m = re.search(r"\b(\d{4}-\d{2}-\d{2})[ t]([01]?\d|2[0-3]):([0-5]\d)\b", low)
        if m:
            return f"{int(m.group(2)):02d}:{m.group(3)}"
        return None

    # --- policy ----------------------------------------------------------
    def respond(self, system: str, messages: list[dict], tools: list[dict]) -> ModelTurn:
        users = [m["content"] for m in messages if m["role"] == "user"]
        last_user_idx = max(i for i, m in enumerate(messages) if m["role"] == "user")
        latest = users[-1]
        convo = " ".join(users)
        done: dict[str, list[dict]] = {}
        for m in messages[last_user_idx + 1 :]:
            if m["role"] == "tool":
                done.setdefault(m["name"], []).append(json.loads(m["content"]))
        ever: dict[str, list[dict]] = {}
        for m in messages:
            if m["role"] == "tool":
                ever.setdefault(m["name"], []).append(json.loads(m["content"]))

        def call(name: str, **args) -> ModelTurn:
            return ModelTurn(None, [ToolCall("call_" + uuid.uuid4().hex[:8], name, args)])

        def say(text: str) -> ModelTurn:
            return ModelTurn(text)

        low = latest.lower()

        # Escalations first.
        if re.search(r"\b(refund|complain|complaint|allerg|medical|injur|rash|burn)", low):
            if "handoff_to_human" not in done:
                return call("handoff_to_human", reason="customer asked about " + latest[:80])
            return say("I've passed this to our staff, and someone will get back to you shortly.")

        if re.search(r"\b(hours|open|close)\b", low) and not re.search(r"\b(book|cancel)", low):
            if "business_info" not in done:
                return call("business_info", topic="hours")
            h = done["business_info"][0]
            return say("Our hours: " + "; ".join(f"{d.title()} {v}" for d, v in h.items()) + ".")

        if re.search(r"\b(price|cost|how much|services)\b", low):
            if "business_info" not in done:
                return call("business_info", topic="services")
            s = done["business_info"][0]["services"]
            return say("We offer " + ", ".join(f"{x['name']} (${x['price']:.0f}, {x['minutes']} min)" for x in s) + ".")

        phone = self._phone(convo)
        verified = [r for r in ever.get("lookup_customer", []) if r.get("found")]

        if re.search(r"\bcancel", convo.lower()) and not re.search(r"\bbook", low):
            if not phone:
                return say("I can help with that. What's the phone number on your account?")
            if not verified:
                if "lookup_customer" in done:
                    return say("I couldn't find an account with that number. Could you double-check it?")
                return call("lookup_customer", phone=phone)
            nxt = verified[-1].get("next_appointment")
            if not nxt:
                return say("I don't see any upcoming appointments for you.")
            earlier = [r for r in ever.get("cancel_appointment", []) if not r.get("error")]
            if earlier and "cancel_appointment" not in done:
                if earlier[-1].get("needs_staff_approval"):
                    return say("It's already with staff for approval. You'll hear back soon.")
                return say("That appointment is already cancelled.")
            if "cancel_appointment" not in done:
                return call("cancel_appointment", booking_id=nxt["booking_id"])
            r = done["cancel_appointment"][-1]
            if r.get("needs_staff_approval"):
                return say(
                    "That's within our late-cancellation window, so I've sent it to staff to approve. You'll hear back soon."
                )
            if r.get("cancelled") and "send_confirmation" not in done:
                return call("send_confirmation", booking_id=nxt["booking_id"])
            return say(
                f"Done. Your {nxt['service']} on {nxt['start']} is cancelled, and I've texted you a confirmation."
            )

        service, date, tm = self._service(convo), self._date(convo), self._time(latest) or self._time(convo)
        if re.search(r"\b(book|appointment|schedule|available|availability|slot)", convo.lower()):
            if not service:
                return say("Which service would you like? " + ", ".join(self.services) + ".")
            if not date:
                return say(f"What day works for your {service}?")
            if not tm:
                if "check_availability" not in done:
                    return call("check_availability", service=service, date=date)
                slots = done["check_availability"][-1].get("slots", [])
                if not slots:
                    return say(f"We have no {service} openings on {date}. Want to try another day?")
                return say(f"For {service} on {date} I have: {', '.join(slots)}. Which time works?")
            if not phone:
                return say("Great. What's the phone number on your account so I can book it?")
            if not verified:
                if "lookup_customer" in done:
                    return say("I couldn't find an account with that number. Could you double-check it?")
                return call("lookup_customer", phone=phone)
            earlier = [r for r in ever.get("book_appointment", []) if r.get("booked")]
            if earlier and "book_appointment" not in done:
                return say(f"You're all set for {earlier[-1]['service']} on {earlier[-1]['start']}.")
            if "book_appointment" not in done:
                return call("book_appointment", service=service, start=f"{date} {tm}")
            r = done["book_appointment"][-1]
            if r.get("error"):
                return say("That time isn't available. Want me to check other times that day?")
            if "send_confirmation" not in done:
                return call("send_confirmation", booking_id=r["booking_id"])
            return say(
                f"You're booked for {r['service']} on {r['start']}. I've texted you a confirmation (ref {r['booking_id']})."
            )

        return say("I can help with booking, cancelling, hours and prices. What do you need?")
