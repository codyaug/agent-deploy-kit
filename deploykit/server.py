"""Minimal HTTP service so the agent can sit behind an SMS or web-chat webhook.

Run: uvicorn deploykit.server:app  (BUSINESS=examples/salon/business.yaml MODEL=scripted)
"""

from __future__ import annotations

import os

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from .agent import Agent, Tracer
from .config import load_business
from .evals import make_model
from .tools import ToolContext

app = FastAPI(title="deploykit front desk")
_business = load_business(os.environ.get("BUSINESS", "examples/salon/business.yaml"))
_conversations: dict[str, Agent] = {}
_STAFF_TOKEN = os.environ.get("STAFF_TOKEN")


class Inbound(BaseModel):
    conversation_id: str | None = None
    text: str


@app.get("/health")
def health() -> dict:
    return {"ok": True, "business": _business.name, "conversations": len(_conversations)}


@app.post("/message")
def message(msg: Inbound) -> dict:
    agent = _conversations.get(msg.conversation_id or "")
    if agent is None:
        ctx = ToolContext.from_business(_business)
        agent = Agent(
            ctx,
            make_model(os.environ.get("MODEL", "scripted"), _business, now=ctx.now),
            Tracer(_business.data_dir / "trace.jsonl"),
        )
        _conversations[agent.conversation_id] = agent
    return {"conversation_id": agent.conversation_id, "reply": agent.handle(msg.text)}


@app.get("/approvals")
def approvals(x_staff_token: str | None = Header(default=None)) -> list[dict]:
    if not _STAFF_TOKEN or x_staff_token != _STAFF_TOKEN:
        raise HTTPException(status_code=401, detail="staff token required")
    return ToolContext.from_business(_business).approvals.pending()
