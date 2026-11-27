# Free deployment: Neon + Streamlit Community Cloud

Total cost: **$0**. You need a GitHub account, and this repo must be pushed to GitHub.

## 1. Free cloud database (Neon)

1. Sign up at https://neon.tech (the free plan is enough) and create a project.
2. On the project dashboard, click **Connect**. Turn **Connection pooling off** to get the direct host (the one without `-pooler`), click **Show password**, and copy the host, database, user and password.
3. On your PC, temporarily point `.env` at Neon:
   ```
   host=ep-xxxx.region.aws.neon.tech
   port=5432
   database=neondb
   user=neondb_owner
   password=********
   sslmode=require
   ```
4. Load the data into Neon: `uv run python utils/feed_db.py`
5. **Create a read-only user for the app** (recommended). In Neon's **SQL Editor**, run:
   ```sql
   CREATE ROLE agent_reader WITH LOGIN PASSWORD 'choose-a-strong-password';
   GRANT CONNECT ON DATABASE neondb TO agent_reader;
   GRANT USAGE ON SCHEMA public TO agent_reader;
   GRANT SELECT ON ALL TABLES IN SCHEMA public TO agent_reader;
   ```
   Even if the safety check were ever bypassed, this user cannot change data.
6. Switch `.env` back to your local database if you like.

## 2. Free hosting (Streamlit Community Cloud)

1. Push this repo to GitHub. `.env` is git-ignored, so your secrets stay private.
2. Go to https://share.streamlit.io, sign in with GitHub, and click **Create app**.
3. Choose your repo, branch `main`, and main file `main.py`.
4. Open **Advanced settings**:
   - Python version: **3.14** (the version the project was tested with; 3.12+ also works).
   - Secrets: paste this (use the read-only user from step 1.5):
     ```toml
     gemini_api_key = "your-gemini-key"
     host = "ep-xxxx.region.aws.neon.tech"
     port = "5432"
     database = "neondb"
     user = "agent_reader"
     password = "choose-a-strong-password"
     sslmode = "require"
     max_questions_per_session = "15"
     ```
5. Click **Deploy**. After a few minutes you get a public link like `https://your-app.streamlit.app`.

## Notes

- Free Streamlit apps go to sleep when nobody uses them. The first visitor after a while waits about 30 s while it wakes up.
- Free Neon databases also pause when idle and wake up automatically on the first query.
- Everyone shares **your** free Gemini quota. The per-visitor question limit protects it; lower `max_questions_per_session` if you hit limits.
- Add the live link to the top of the README and to your CV or LinkedIn.
