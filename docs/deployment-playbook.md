# Deployment playbook

How to take an agent like this from a repo to a business that relies on it. The code is maybe a third of the work.

## 1. Discovery (week 1)

Sit with the people who do the job today.

- **What actually happens.** Read 50–100 real conversations (texts, call notes, DMs). Count the request types. In most small service businesses, 3–4 types cover 80% of traffic.
- **What must never happen.** Ask the owner directly: which mistakes would cost a customer, money or the license? These become hard rules and eval scenarios.
- **Who owns the exceptions.** Name the person who gets handoffs and approvals, and when they're available.
- **Success, in numbers.** Pick 2–3 measures before building: missed messages answered, bookings made after hours, staff minutes saved, wrong bookings (target zero).

## 2. Data audit

List every system the agent will touch, and for each one:

| Question | Example answer |
| --- | --- |
| Where does it live? | Bookings in a Google Sheet; customers in the point-of-sale system |
| How does the agent reach it? | Sheet API; nightly export from the point-of-sale system |
| What's in it the agent must not see? | Card on file, staff notes, full contact details |
| How is it messy? | Phones in four formats, duplicate customers, free-text service names |

The last two columns drive the connector and the `customer_fields_visible` list.

## 3. Build the boundary first

Before any prompt work:

1. Connectors that read and write the client's systems, with the messy cases handled.
2. Tools that return the minimum and enforce identity checks in code.
3. The approval queue and handoff path, with the named person able to work them.
4. Redacted tracing on from day one.

## 4. Evals before launch

- Write scenarios from the real conversations in discovery, including the ones that must go to a person and the "never" list.
- Check the systems of record, not the agent's words.
- Add at least one prompt-injection and one data-leak scenario.
- Run against the actual model you'll deploy. Read 20 traces by hand. The numbers tell you something is wrong; the traces tell you what.

## 5. Rollout stages

| Stage | The agent... | Move on when |
| --- | --- | --- |
| Shadow | drafts replies; staff send them | drafts need no edits on most messages for a week |
| Assisted | handles info questions alone; bookings need a staff click | zero wrong bookings for a week |
| Live, hours-limited | runs after hours and at peaks | measures from discovery improve, approvals stay manageable |
| Live | runs all the time, with the approval queue | — |

## 6. Run it

- **Weekly**: review handed-off and failed conversations; turn each new failure into a scenario.
- **Monthly**: report the success measures to the owner; re-run evals on any model or prompt change.
- **Always**: one switch that puts the agent back into shadow mode.
