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

GEMINI_API_KEY = get_setting("gemini_api_key")

# Max questions one browser session may ask (protects the free Gemini quota on a public app)
MAX_QUESTIONS_PER_SESSION = int(get_setting("max_questions_per_session", "15"))
