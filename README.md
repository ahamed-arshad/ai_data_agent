# AI Data Agent

[![Live demo](https://img.shields.io/badge/Live%20demo-Streamlit-FF4B4B?logo=streamlit&logoColor=white)](https://aidataagent-hwc5pbw6fb9r6bzz8hohcj.streamlit.app)
![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-agent-1C3C3C)
![Gemini](https://img.shields.io/badge/Google-Gemini-4285F4?logo=google&logoColor=white)
![Claude](https://img.shields.io/badge/Anthropic-Claude-D97757?logo=anthropic&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-uploads-FFF000?logo=duckdb&logoColor=black)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Neon-4169E1?logo=postgresql&logoColor=white)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**Ask questions about data in plain English, on the demo ride-hailing database or your own files, and get analyst-style answers with charts. Or upload a file and get ready-to-run database schemas for 7 databases.**

👉 **Try it live:** https://aidataagent-hwc5pbw6fb9r6bzz8hohcj.streamlit.app
(The free hosting sleeps when idle, so the first load may take about 30 seconds.)

![AI Data Agent answering "What is the total revenue by payment method?"](docs/app_screenshot.png)

A LangGraph agent reads the schema, writes SQL, checks that it is read-only, runs it, and explains the result like an analyst. Click **"How I got this"** under any answer to see the exact SQL it ran.

## What it can do (V2)

| Feature | Details |
|---|---|
| **Ask questions** | Demo ride-hailing data (PostgreSQL) or **your own CSV, Excel or Parquet files** (DuckDB, in memory, locked down) |
| **Analyst-style answers** | Bold direct answer, breakdown table, key insights, what it means, caveats and follow-up questions |
| **Charts + CSV** | The chart that fits the result (headline number, ranked bars, line), checked by code; CSV download up to 10,000 rows |
| **Conversations** | Follow-up questions with memory, summaries and reports on request (Markdown download) |
| **Sign-in** | Google sign-in saves your chats; guests can use everything |
| **Your choice of AI** | Gemini free demo, or your own key for **Claude** (Fable 5.2, Opus 5.5, Sonnet 5.5, Haiku 5.5) or **OpenAI**. Keys stay in your browser tab |
| **Data quality card** | Missing values, duplicates, numbers/dates stored as text, case/space variants, outliers, likely keys |
| **Schema Designer** | Two designs (as uploaded + normalized) with reasons, ER diagrams, checks against your data, DDL for PostgreSQL, MySQL, SQL Server, Snowflake, BigQuery, Redshift and MongoDB, and load scripts. It only writes SQL, never runs it |

**Free demo limits:** 10 questions per chat (then an automatic summary, optional in Settings, and "Continue in a new chat"), and a shared daily cap. Your own key removes both.

## The problem it solves

In a ride-hailing company, operations, city and finance teams constantly need numbers: revenue by payment method, cancellation reasons, top-rated drivers, monthly trends. Usually they wait for a data analyst to write SQL. This agent lets them **self-serve** those answers, while showing the SQL it ran so anyone can verify it.

## How it works

```mermaid
graph TD;
    START --> prompt_query_context
    prompt_query_context --> generate_sql
    generate_sql -- data question --> check_safety
    generate_sql -- report request --> write_report
    generate_sql -- small talk --> chat_reply
    check_safety -- safe --> execute_sql
    check_safety -- unsafe --> refuse
    execute_sql -- SQL error, retry once --> generate_sql
    execute_sql --> final_answer
    final_answer --> END
    write_report --> END
    chat_reply --> END
    refuse --> END
```

| Step | What it does | LLM call? |
|---|---|---|
| `prompt_query_context` | Loads the schema with sample rows (demo database or your uploaded files) | No |
| `generate_sql` | Sorts the message (data / report / small talk), restates the question using the chat so far, writes one `SELECT` and suggests a chart (structured output) | Yes (falls back to a second model) |
| `check_safety` | Rule-based guard: a single `SELECT`/`WITH` statement, no write or DDL keywords | No |
| `execute_sql` | Runs in a **read-only** Postgres session with a 15 s timeout, returning at most 50 rows. On a SQL error, it sends the error back to `generate_sql` **once** to self-correct | No |
| `final_answer` | Analyst-style answer (streamed in the UI) | Yes |
| `write_report` / `chat_reply` | A detailed report of the chat, or a short friendly reply | Yes |
| `refuse` | Explains that only read-only questions are supported | No |

**Safety:** three layers stop data changes: the keyword check, a read-only DB session, and (recommended in production) a read-only DB user. See [DEPLOY.md](DEPLOY.md).

**Uploads are locked down:** each visitor's files live in their own in-memory DuckDB with file, website and extension access switched off, and that setting itself locked. Column names and up to 20 sample rows per table go to the AI; files are never stored.

**Accuracy:** [tests/eval_agent.py](tests/eval_agent.py) asks 10 questions and compares the agent's results with hand-written SQL: **10/10** on Gemini, Claude Fable 5.2, Opus 5.5, Sonnet 5.5 and Haiku 5.5. About 90 offline tests (`uv run pytest`) cover safety, providers, chats, uploads, the Schema Designer and charts without any AI calls.

## Project structure

```
agents/                 graph nodes (sql_analyst.py) and LangGraph wiring (graph.py)
designer/               Schema Designer: neutral model, AI step, checks in DuckDB, DDL renderer
ui/                     Streamlit pieces: data picker + quality card, designer screen, charts
utils/providers/        Claude (Anthropic SDK), Gemini and OpenAI behind one interface
utils/llm_pick.py       which model does which job, per provider
utils/database.py       demo PostgreSQL database (read-only)
utils/uploads.py        uploaded files in a locked in-memory DuckDB + data quality profile
utils/conversations.py  saved chats for signed-in users (schema app)
utils/usage.py          shared daily limit and token/cost log
db/migrations/          the app's own tables
tests/                  offline tests + eval_agent.py (accuracy)
main.py                 Streamlit app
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

- The free Gemini tier has daily and per-minute request limits. The app makes **2 AI calls per question** and fails fast instead of hanging.
- The free demo allows 10 questions per chat (`free_questions_per_chat`) and a shared daily cap (`free_daily_limit`).

## Deploy for free

See [DEPLOY.md](DEPLOY.md) for setup with Neon (free Postgres) and Streamlit Community Cloud (free hosting).

## Tech stack

Python · LangGraph · Anthropic SDK (Claude) · LangChain (Gemini, OpenAI) · PostgreSQL (Neon) · DuckDB · SQLGlot · Altair · Streamlit (Community Cloud) · uv

## What's next

Next: a REST API, more data sources (PostgreSQL/MySQL, Google Sheets, S3), an MCP server for AI assistants, and a fully private mode with a local model. See [ROADMAP.md](ROADMAP.md).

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
