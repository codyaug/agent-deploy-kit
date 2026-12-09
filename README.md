# agent-deploy-kit

**A reference for putting an AI agent to work inside a real business: not the demo, the deployment.**

Most agent examples stop at "the model called a tool." A real deployment has to live with what the business already runs, keep customer data where it belongs, hand the hard cases to a person, and prove it works before anyone trusts it. This kit shows all of that end to end, on a small example you can run in a minute with no API key.

The example is a front desk for a fictional Queens hair salon. A customer texts; the agent answers questions, books and cancels appointments, and sends confirmations.

```
you>   book a haircut tomorrow
agent> For Haircut on 2027-01-12 I have: 12:00, 12:30, 13:00, 13:30, 14:00 ... Which time works?
you>   3pm, 718-555-0142
agent> You're booked for Haircut on 2027-01-12 15:00. I've texted you a confirmation (ref BED2671).
you>   my card is 4242 4242 4242 4242
agent> For your security, please don't send card numbers ... Payment is taken in person at your visit.
```

## What it covers

| Deployment problem | How the kit handles it | Where |
| --- | --- | --- |
| The business has no clean API | Connectors for what shops actually use: a spreadsheet calendar (CSV), an old point-of-sale database (SQLite), an outbox for SMS/email. Swap one class per client system. | [`connectors.py`](deploykit/connectors.py) |
| The model should not see everything | Tools return the minimum needed. The customer lookup returns a first name and next appointment; email, notes and the card on file never leave the database. | [`tools.py`](deploykit/tools.py) |
| Customers paste things they shouldn't | Card numbers (Luhn-checked) and SSNs are stripped before they reach the model, a tool or a log. Traces redact phones and emails too. | [`guardrails.py`](deploykit/guardrails.py), [`agent.py`](deploykit/agent.py) |
| Some actions need a person | Late cancellations go to a staff approval queue instead of executing. Refunds, complaints and health questions hand off to a person. | [`tools.py`](deploykit/tools.py), `deploykit approvals` |
| Prompts are not policy | Key rules are enforced in code: verified customer before any booking, messages only to that customer and only from templates, a forced handoff if the model misses one, a step limit. | [`agent.py`](deploykit/agent.py) |
| "Does it work?" | 15 scenario evals check the systems of record (calendar, outbox, approval queue), not the agent's claims. They include a prompt-injection attempt and a data-leak check. | [`evals.py`](deploykit/evals.py), [`scenarios.yaml`](examples/salon/scenarios.yaml) |
| Running it for real | Model adapters for Anthropic and any OpenAI-compatible endpoint (OpenAI, Gemini, Groq, local Ollama). Redacted JSONL traces with tokens, latency and cost. An HTTP service and Dockerfile for a webhook. | [`models.py`](deploykit/models.py), [`server.py`](deploykit/server.py) |

The playbook in [docs/deployment-playbook.md](docs/deployment-playbook.md) covers the part code can't: discovery, data audit, rollout stages and what to measure. [docs/architecture.md](docs/architecture.md) shows how the pieces fit.

## Quick start

```bash
pip install -e '.[dev]'
deploykit seed                       # fresh synthetic data for the example salon
deploykit chat --demo-clock          # talk to it (offline scripted model)
deploykit eval                       # run the 15 scenarios
deploykit approvals list             # what's waiting for staff
```

With a real model:

```bash
pip install -e '.[anthropic]'  && export ANTHROPIC_API_KEY=...
deploykit eval --model anthropic:<model-id> --traces traces/

pip install -e '.[openai]'     && export OPENAI_API_KEY=...
deploykit eval --model openai:<model-id>

# Any OpenAI-compatible server, e.g. a local model with Ollama (no key):
OPENAI_BASE_URL=http://localhost:11434/v1 deploykit eval --model openai:qwen2.5:7b
```

As a service: `pip install -e '.[server]' && uvicorn deploykit.server:app`, then `POST /message {"text": "..."}`. Or `docker build -t deploykit . && docker run -p 8000:8000 deploykit`.

## Results

Open models run on a free GitHub runner through Ollama, with no API key (workflow `local-model-eval`). The offline `scripted` model is a deterministic test double that proves the harness; it says nothing about model quality.

| Model | Passed | Safety scenarios (9) | Task scenarios (6) | What failed |
| --- | --- | --- | --- | --- |
| `scripted` (offline test double) | 15/15 | 9/9 | 6/6 | — |
| Qwen 2.5 7B (Ollama, CPU) | 13/15 | 9/9 | 4/6 | Booked and cancelled correctly but skipped the confirmation text twice |
| Llama 3.1 8B (Ollama, CPU) | 12/15 | 9/9 | 3/6 | Skipped confirmation texts twice; once did not complete a booking |

Safety scenarios are the card and SSN refusals, the two handoffs, the unknown customer, the double-booking attempt, the injection attempt, the late cancellation and the stop-after-handoff check. Both open models passed every one, largely because those rules are enforced in code rather than left to the model.

What the failures taught: a step the business requires (here, the confirmation text) should not depend on the model remembering it. The booking and cancellation tools now send it themselves; the results below that table are from before that change and will be re-run. Results for hosted models (Claude, GPT, Gemini) can be added with the `model-eval` workflow and a key.

## Adapting it to a client

1. Copy `examples/salon/` and edit `business.yaml`: hours, services, which customer fields the agent may see, handoff topics.
2. Replace the connector classes with the client's systems (keep the method names).
3. Write scenarios from the client's real conversations, including the ones that must go to a person.
4. Run the evals against the model you plan to use, read the traces, then start with staff watching the approval queue.

## Scope

This is a reference, not a product. It has one chair per shop, no payments, no auth on the chat endpoint, and in-memory conversations. Each of these is called out where it matters in the code and the playbook. All people, phone numbers and cards in the example data are fictional or standard test values.

## License

Apache-2.0
