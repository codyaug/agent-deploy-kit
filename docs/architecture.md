# Architecture

```mermaid
flowchart LR
    C[Customer<br/>SMS / web chat] -->|text| S[HTTP service<br/>server.py]
    S --> A[Agent loop<br/>agent.py]
    A -->|redacted input| M[Model adapter<br/>Anthropic / OpenAI-compatible / scripted]
    M -->|tool calls| A
    A --> T[Tools<br/>tools.py]
    T -->|minimum-necessary results| A
    T --> CAL[(Spreadsheet calendar<br/>CSV)]
    T --> DB[(Legacy customer DB<br/>SQLite)]
    T --> OUT[Outbox<br/>templated SMS]
    T --> Q[Approval queue]
    Q --> STAFF[Staff<br/>deploykit approvals]
    A --> TR[Trace<br/>redacted JSONL]
    EV[Evals<br/>evals.py] -.checks.-> CAL
    EV -.checks.-> OUT
    EV -.checks.-> Q
    EV -.checks.-> TR
```

## Where each rule is enforced

| Rule | Enforced in | Why there |
| --- | --- | --- |
| Card numbers and SSNs never reach the model, tools or logs | `Agent.handle`, before the model is called | The model cannot leak what it never saw |
| The model sees only a customer's first name and next appointment | `lookup_customer` projection, driven by `customer_fields_visible` | Minimum necessary is a data decision, not a prompt instruction |
| Booking and cancelling need a verified customer | `_need_customer` in each tool | A prompt injection can't skip a check that lives in code |
| Booking changes always text the customer, only that customer, from a template | `_confirm`, called by `book_appointment` and `cancel_appointment` | Stops the model being used to send arbitrary text or data |
| Late cancellations and sensitive topics go to a person | `cancel_appointment`, `handoff_to_human`, and the forced handoff in `Agent.handle` | The backstop catches the case where the model answers instead of escalating |
| Runaway loops stop | `MAX_STEPS` in `agent.py` | Bounds cost and latency per message |

## What's deliberately simple

- **One chair.** Availability assumes one booking at a time. A real salon needs a staff dimension.
- **Local time.** Calendar times are the shop's wall-clock time; the clock uses the business timezone.
- **Conversation memory.** The HTTP service keeps conversations in memory. Production needs a store keyed by the customer's channel ID.
- **No auth on `/message`.** A real webhook verifies the provider's signature (for example Twilio's).
