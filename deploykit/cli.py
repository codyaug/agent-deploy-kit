"""Command line: seed demo data, chat, run evals, work the approval queue."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .agent import Agent, Pricing, Tracer
from .config import load_business
from .demo import DEMO_NOW, seed
from .evals import make_model, report, run_suite
from .tools import ToolContext


def _pricing(args) -> Pricing:
    return Pricing(args.price_in or 0.0, args.price_out or 0.0)


def cmd_seed(args) -> None:
    b = load_business(args.business)
    seed(b.data_dir)
    print(f"Seeded demo data in {b.data_dir}")


def cmd_chat(args) -> None:
    b = load_business(args.business)
    if not (b.data_dir / "customers.db").exists():
        seed(b.data_dir)
    ctx = ToolContext.from_business(b, now=(lambda: DEMO_NOW) if args.demo_clock else None)
    model = make_model(args.model, b, now=ctx.now)
    agent = Agent(ctx, model, Tracer(b.data_dir / "trace.jsonl"), _pricing(args))
    print(f"{b.name} front desk ({model.name}). Ctrl-D to quit.")
    for line in sys.stdin if not sys.stdin.isatty() else iter(lambda: input("you> "), None):
        line = line.strip()
        if line:
            print("agent>", agent.handle(line))


def cmd_eval(args) -> None:
    b = load_business(args.business)
    scen = args.scenarios or str(Path(args.business).parent / "scenarios.yaml")
    results = run_suite(scen, b, args.model, _pricing(args), Path(args.traces) if args.traces else None)
    text = report(results, args.model)
    print(text)
    if args.out:
        Path(args.out).write_text(json.dumps([r.__dict__ for r in results], indent=2), encoding="utf-8")
    if args.fail_under is not None and sum(r.passed for r in results) / len(results) < args.fail_under:
        sys.exit(1)


def cmd_approvals(args) -> None:
    b = load_business(args.business)
    q = ToolContext.from_business(b).approvals
    if args.action == "list":
        for item in q.pending():
            print(json.dumps(item))
    else:
        item = q.resolve(args.id, "approved" if args.action == "approve" else "rejected")
        if item and item["status"] == "approved" and item["action"] == "cancel_appointment":
            ToolContext.from_business(b).calendar.set_status(item["args"]["booking_id"], "cancelled")
        print(json.dumps(item))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="deploykit")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, model=True):
        sp.add_argument("--business", default="examples/salon/business.yaml")
        if model:
            sp.add_argument(
                "--model",
                default="scripted",
                help="scripted | anthropic:<model> | openai:<model> (OPENAI_BASE_URL for others)",
            )
            sp.add_argument("--price-in", type=float, help="USD per 1M input tokens, for cost reporting")
            sp.add_argument("--price-out", type=float, help="USD per 1M output tokens")

    common(sub.add_parser("seed", help="reset the example data"), model=False)
    c = sub.add_parser("chat", help="talk to the agent")
    common(c)
    c.add_argument("--demo-clock", action="store_true", help="pretend it is 2027-01-11 09:00")
    e = sub.add_parser("eval", help="run the scenario suite")
    common(e)
    e.add_argument("--scenarios")
    e.add_argument("--traces", help="directory for per-scenario traces")
    e.add_argument("--out", help="write JSON results here")
    e.add_argument("--fail-under", type=float, help="exit 1 if pass rate is below this (0-1)")
    a = sub.add_parser("approvals", help="staff approval queue")
    common(a, model=False)
    a.add_argument("action", choices=["list", "approve", "reject"])
    a.add_argument("id", nargs="?")

    args = p.parse_args(argv)
    {"seed": cmd_seed, "chat": cmd_chat, "eval": cmd_eval, "approvals": cmd_approvals}[args.cmd](args)


if __name__ == "__main__":
    main()
