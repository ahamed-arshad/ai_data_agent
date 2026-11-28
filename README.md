# AI Data Agent

[![Live demo](https://img.shields.io/badge/Live%20demo-Streamlit-FF4B4B?logo=streamlit&logoColor=white)](https://aidataagent-hwc5pbw6fb9r6bzz8hohcj.streamlit.app)
![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-agent-1C3C3C)
![Gemini](https://img.shields.io/badge/Google-Gemini-4285F4?logo=google&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Neon-4169E1?logo=postgresql&logoColor=white)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**Ask questions about ride-hailing data in plain English and get answers in seconds, with no SQL needed.**

👉 **Try it live:** https://aidataagent-hwc5pbw6fb9r6bzz8hohcj.streamlit.app
(The free hosting sleeps when idle, so the first load may take about 30 seconds.)

![Ola AI Data Agent answering "What is the total revenue by payment method?"](docs/app_screenshot.png)

A LangGraph agent powered by Google Gemini reads the PostgreSQL schema, writes SQL, checks that it is read-only, runs it, and explains the result. The interface is a Streamlit chat app. Click **"How I got this"** under any answer to see the exact SQL it ran.

## The problem it solves

In a ride-hailing company, operations, city and finance teams constantly need numbers: revenue by payment method, cancellation reasons, top-rated drivers, monthly trends. Usually they wait for a data analyst to write SQL. This agent lets them **self-serve** those answers, while showing the SQL it ran so anyone can verify it.

## How it works

```mermaid
graph TD;
    START --> prompt_query_context
    prompt_query_context --> generate_sql
    generate_sql --> check_safety
    check_safety -- safe --> execute_sql
    check_safety -- unsafe --> refuse
    execute_sql -- SQL error, retry once --> generate_sql
    execute_sql --> final_answer
    final_answer --> END
    refuse --> END
```

| Step | What it does | LLM call? |
|---|---|---|
| `prompt_query_context` | Loads the live DB schema with sample rows (cached) | No |
| `generate_sql` | Restates the question clearly **and** writes one PostgreSQL `SELECT` (structured output) | Yes (flash-lite, falls back to flash) |
| `check_safety` | Rule-based guard: a single `SELECT`/`WITH` statement, no write or DDL keywords | No |
| `execute_sql` | Runs in a **read-only** Postgres session with a 15 s timeout, returning at most 50 rows. On a SQL error, it sends the error back to `generate_sql` **once** to self-correct | No |
| `final_answer` | Explains the result in plain English (streamed in the UI) | Yes (flash-lite) |
| `refuse` | Explains that only read-only questions are supported | No |

**Safety:** three layers stop data changes: the keyword check, a read-only DB session, and (recommended in production) a read-only DB user. See [DEPLOY.md](DEPLOY.md).

**Accuracy:** [tests/eval_agent.py](tests/eval_agent.py) asks 10 questions and compares the agent's results with hand-written SQL. Current score: **10/10**, at about 4 s per question.

## Project structure

```
agents/sql_analyst.py   graph nodes
agents/graph.py         LangGraph wiring + run_agent()
models/schema.py        AgentSchema (graph state)
utils/config.py         settings from .env or Streamlit secrets
utils/database.py       DatabaseUtil: schema_details(), execute_sql()
utils/llm_pick.py       pick_llm("lower" | "medium" | "high")
utils/feed_db.py        one-off: create tables and load data/*.csv
tests/eval_agent.py     accuracy + speed check
main.py                 Streamlit chat UI
```

## Run locally

1. Install [uv](https://docs.astral.sh/uv/) and PostgreSQL.
2. Get a free Gemini API key at [Google AI Studio](https://aistudio.google.com/apikey).
3. `cp .env.example .env`, then fill in your key and Postgres credentials.
4. `uv sync`
5. Load the data (this truncates and reloads all tables): `uv run python utils/feed_db.py`
6. Start the app: `uv run streamlit run main.py`

Other commands:

```bash
uv run python -m agents.graph "Top 5 cities by completed rides"   # CLI
uv run python -m tests.eval_agent                                  # accuracy test
```

## Example questions

- What is the total revenue by payment method?
- Who are the top 5 drivers by average rating with at least 20 ratings?
- Break down cancelled rides by cancellation reason.
- How many completed rides were there each month?

## Free-tier notes

- The free Gemini tier has daily and per-minute request limits. The app makes **2 LLM calls per question** and fails fast (2 retries, 60 s timeout) instead of hanging.
- The public demo limits each visitor to 15 questions (`max_questions_per_session`).

## Deploy for free

See [DEPLOY.md](DEPLOY.md) for setup with Neon (free Postgres) and Streamlit Community Cloud (free hosting).

## Tech stack

Python · LangGraph · LangChain · Google Gemini · PostgreSQL (Neon) · psycopg2 · Streamlit (Community Cloud) · uv

## What's next

V2 lets you ask questions about **your own data**: upload a file or connect a database, get charts that fit the question, bring your own AI key, and use it via an API or from AI assistants. See [ROADMAP.md](ROADMAP.md).

## Credits

This project started from Ansh Lamba's YouTube tutorial **[Build Ola AI Data Agent | End-To-End Agentic AI Project For Beginners](https://www.youtube.com/watch?v=7yOmi4IX-Rs)**. On top of the tutorial, I added:

- **Safety:** a rule-based SQL guard, read-only DB sessions, a read-only DB user and a query timeout
- **Reliability:** self-correcting retry on SQL errors and fail-fast LLM calls with model fallback
- **Quality:** an accuracy test suite against hand-written SQL (10/10)
- **Speed:** the pipeline cut from 4 to 2 LLM calls per question, with a streamed answer
- **Product:** a Streamlit chat UI with a step-by-step "How I got this" view and per-visitor limits
- **Deployment:** live on Streamlit Community Cloud + Neon at zero cost

## License

[MIT](LICENSE)
