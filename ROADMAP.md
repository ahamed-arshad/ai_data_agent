# Roadmap

**V1 (live):** ask questions about a fixed ride-hailing dataset in plain English. It scores 10/10 on hand-checked questions, answers in about 4 seconds and costs $0 to host. [Try it](https://aidataagent-hwc5pbw6fb9r6bzz8hohcj.streamlit.app).

**V2 (in progress, on the `v2` branch):** an AI data analyst for *your own* data. It's free by default, shows its work, and can't change your data.

## V2: steps 0–5 (launch together)
- [x] **0. Setup and rename:** the project is now *AI Data Agent*
- [ ] **1. AI providers + your own key:** Gemini flash-lite free by default; Claude (Sonnet 5.5 / Haiku 5.5) and OpenAI with your own key, kept only in your browser session; a daily cap protects the free quota
- [ ] **2. Sign-in and conversations:** Google sign-in, saved conversations with memory, and analyst-style answers (direct answer, breakdown, insights, caveats, follow-ups). Free users get 10 questions per chat, then an automatic detailed summary (optional in Settings). Summaries and reports on request, anytime.
- [ ] **3. Upload files + data quality check:** CSV, Excel and Parquet, queried with DuckDB, locked so SQL can't read server files or websites. A quality card shows empty values, duplicates and odd values first.
- [ ] **4. Schema Designer:** upload data and get ready-to-run DDL for PostgreSQL, MySQL, SQL Server, Snowflake, BigQuery, Redshift and MongoDB. You get an as-uploaded or normalized design, the reason for each choice, an ER diagram, verification against your data, and load scripts.
- [ ] **5. Charts + CSV download:** the chart that fits the question, checked before it's drawn
- [ ] **🚦 V2 launch:** all tests pass, merge into `main`, the live app updates

## After launch (each ships on its own)
- [ ] **6. REST API:** `POST /ask` returns the answer, SQL, rows and chart; API keys + rate limits
- [ ] **7. More data sources:** PostgreSQL and MySQL (read-only), public Google Sheets, S3; private network addresses blocked
- [ ] **8. MCP server:** use the agent as a tool from Claude Desktop / Claude Code
- [ ] **9. Private mode:** runs fully on your own computer with a local model through Ollama

## Principles that stay from V1
- Wrong SQL may give a wrong answer, but it can never change your data: keyword check, read-only sessions and users, query timeouts.
- Every feature is measured with [`tests/eval_agent.py`](tests/eval_agent.py) before it ships.
- Free by default; paid models only when the user brings a key.
