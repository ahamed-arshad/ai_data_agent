"""
Settings come from (in order): environment variables / local .env file,
then Streamlit secrets (used on Streamlit Community Cloud).
"""
import os

from dotenv import load_dotenv

load_dotenv()  # Load environment variables from .env file (local development)


def _streamlit_secret(key: str):
    try:
        import streamlit as st

        return st.secrets.get(key)
    except Exception:  # streamlit not running / no secrets file
        return None


def get_setting(key: str, default=None):
    value = os.environ.get(key)
    if value is None:
        value = _streamlit_secret(key)
    if value is None:
        if default is not None:
            return default
        raise KeyError(f"Missing setting '{key}'. Add it to .env (local) or Streamlit secrets (cloud).")
    return str(value)


DB_CONFIG = {
    "host": get_setting("host"),
    "port": int(get_setting("port", "5432")),
    "database": get_setting("database"),
    "user": get_setting("user"),
    "password": get_setting("password"),
    # Cloud Postgres (Neon, Supabase) needs sslmode=require; local Postgres uses "prefer"
    "sslmode": get_setting("sslmode", "prefer"),
}

def optional_setting(key: str) -> str | None:
    """Like get_setting, but returns None instead of failing when the setting is absent or empty."""
    value = os.environ.get(key)
    if value is None:
        value = _streamlit_secret(key)
    return str(value) if value else None


# The app owner's keys. Gemini powers the free demo; Claude/OpenAI keys are only for the
# owner's own testing - visitors who pick Claude or OpenAI must bring their own key.
GEMINI_API_KEY = get_setting("gemini_api_key")
ANTHROPIC_API_KEY = optional_setting("anthropic_api_key")
OPENAI_API_KEY = optional_setting("openai_api_key")

# Login that may write only the app's own tables (schema `app`); created by utils/setup_app_db.py.
# Without it, usage limits fall back to counting in memory.
_writer_user, _writer_password = optional_setting("writer_user"), optional_setting("writer_password")
WRITER_CONFIG = {**DB_CONFIG, "user": _writer_user, "password": _writer_password} if _writer_user and _writer_password else None

# Questions per day on the free demo key, across ALL visitors (protects the free Gemini quota).
FREE_DAILY_LIMIT = int(get_setting("free_daily_limit", "200"))

# Free demo: questions per chat. At the last one the chat closes (with an automatic summary if the
# user keeps that setting on) and they can continue in a new chat. Own-key users have no limit.
FREE_QUESTIONS_PER_CHAT = int(get_setting("free_questions_per_chat", "10"))
