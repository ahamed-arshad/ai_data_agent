"""Offline tests for the SQL safety check (no AI calls, no database)."""
import pytest

from agents.sql_analyst import check_safety
from models.schema import AgentSchema


def is_safe(sql: str) -> str:
    return check_safety(AgentSchema(user_question="q", generated_sql_query=sql))["is_safe"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT comment, COUNT(*) FROM public.ratings GROUP BY comment;",  # column named 'comment'
        "WITH x AS (SELECT 1) SELECT * FROM x",
        "select * from public.rides offset 5",  # OFFSET contains 'SET'
        "SELECT status, COUNT(*) FROM public.rides GROUP BY status",
    ],
)
def test_read_only_queries_are_allowed(sql):
    assert is_safe(sql) == "Yes"


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM public.rides WHERE status='cancelled'",
        "SELECT 1; DROP TABLE public.users",  # second statement
        "UPDATE public.users SET is_active = false",
        "INSERT INTO public.users VALUES (1)",
        "WITH x AS (DELETE FROM public.rides RETURNING *) SELECT * FROM x",
        "TRUNCATE public.payments",
        "",
    ],
)
def test_writes_and_multiple_statements_are_blocked(sql):
    assert is_safe(sql) == "No"
