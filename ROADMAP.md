# Roadmap

**V1 (live):** ask questions about a fixed ride-hailing dataset in plain English. It scores 10/10 on hand-checked questions, answers in about 4 seconds and costs $0 to host. [Try it](https://aidataagent-hwc5pbw6fb9r6bzz8hohcj.streamlit.app).

**V2 (in progress):** point the agent at *your own* data, still at $0 to run by default.

## Phase 1: Launch V2
- [ ] **Bring your own key + more AI providers:** Gemini (free default), Groq (`openai/gpt-oss-120b`) as a free fallback, and Claude for users who bring a key. Keys stay in the browser session only.
- [ ] **Upload CSV / Excel / Parquet:** queried with DuckDB inside the app, locked so SQL can't read server files or URLs. A **data quality card** (missing values, duplicates, odd values) appears before any question.
- [ ] **Charts that fit the question:** line for trends, bar for comparisons, a number card for single values. The chart is checked before it's drawn, and falls back to a table.

## Phase 2: Better conversations
- [ ] **Follow-up questions** ("and only for 2025?") + **CSV download** of results

## Phase 3: Use it from anywhere
- [ ] **REST API** (FastAPI): `POST /ask` returns the answer, SQL, rows and chart; API keys + rate limits
- [ ] **More data sources:** Postgres, MySQL (read-only), public Google Sheets, S3; private network addresses blocked; smart table selection for large databases
- [ ] **MCP server:** use the agent as a tool from Claude Desktop / Claude Code

## Phase 4: Private mode
- [ ] **Run fully on your own computer** with a local model through Ollama, so no data leaves the machine. The README will publish its real accuracy and speed.

## Principles that stay from V1
- Wrong SQL may give a wrong answer, but it can never change your data: keyword check, read-only sessions and users, query timeouts.
- Every feature is measured with [`tests/eval_agent.py`](tests/eval_agent.py) before it ships.
- Free by default; paid models only when the user brings a key.
