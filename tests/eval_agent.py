"""
Accuracy + speed check for the SQL agent.

Each question has hand-written correct SQL. The agent passes a question when every
number (and text value) in the correct result also appears in the agent's query result.

Run:  uv run python -m tests.eval_agent
"""
import os
import re
import sys
import time
from decimal import Decimal

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import psycopg2

from agents.graph import run_agent
from utils.config import DB_CONFIG

CASES = [
    ("How many rides are there in total?",
     "SELECT COUNT(*) FROM public.rides"),
    ("How many rides have status completed?",
     "SELECT COUNT(*) FROM public.rides WHERE status = 'completed'"),
    ("What is the total payment amount for each payment method, counting only payments whose status is completed?",
     "SELECT payment_method, SUM(amount) FROM public.payments WHERE payment_status = 'completed' GROUP BY payment_method"),
    ("What is the average rating across all ratings?",
     "SELECT AVG(rating) FROM public.ratings"),
    ("How many cancelled rides are there for each cancellation reason?",
     "SELECT cancellation_reason, COUNT(*) FROM public.rides WHERE status = 'cancelled' GROUP BY cancellation_reason"),
    ("Which 5 rider cities (city of the rider) have the most completed rides, and how many each?",
     "SELECT u.city, COUNT(*) AS n FROM public.rides r JOIN public.users u ON u.user_id = r.rider_id "
     "WHERE r.status = 'completed' GROUP BY u.city ORDER BY n DESC LIMIT 5"),
    ("How many vehicles are active?",
     "SELECT COUNT(*) FROM public.vehicles WHERE is_active"),
    ("What is the average fare of completed rides?",
     "SELECT AVG(fare) FROM public.rides WHERE status = 'completed'"),
    ("How many users are there of each user type?",
     "SELECT user_type, COUNT(*) FROM public.users GROUP BY user_type"),
    ("Which vehicle make is the most common, and how many vehicles have it?",
     "SELECT make, COUNT(*) AS n FROM public.vehicles GROUP BY make ORDER BY n DESC LIMIT 1"),
]

NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def expected_values(query: str):
    with psycopg2.connect(**DB_CONFIG) as conn, conn.cursor() as cur:
        cur.execute(query)
        rows = cur.fetchall()
    conn.close()
    numbers, texts = [], []
    for row in rows:
        for value in row:
            if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
                numbers.append(float(value))
            elif value is not None:
                texts.append(str(value).lower())
    return numbers, texts


def matches(result: str, numbers, texts) -> bool:
    found = [float(n) for n in NUMBER.findall(result.replace(",", ""))]
    lowered = result.lower()
    numbers_ok = all(any(abs(f - n) <= max(0.01, abs(n) * 1e-4) for f in found) for n in numbers)
    texts_ok = all(t in lowered for t in texts)
    return numbers_ok and texts_ok


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Accuracy + speed check for the SQL agent.")
    parser.add_argument("--provider", default="gemini", help="gemini | claude_fable | claude_opus | claude (Sonnet) | claude_haiku | openai")
    provider = parser.parse_args().provider
    print(f"Provider: {provider}\n")

    passed, total_time = 0, 0.0
    for question, correct_sql in CASES:
        numbers, texts = expected_values(correct_sql)
        start = time.perf_counter()
        try:
            state = run_agent(question, provider=provider)
            result = state.get("sql_query_execution_result", "")
        except Exception as e:
            state, result = {}, f"EXCEPTION: {e}"
        elapsed = time.perf_counter() - start
        total_time += elapsed

        ok = matches(result, numbers, texts)
        passed += ok
        print(f"[{'PASS' if ok else 'FAIL'}] {elapsed:5.1f}s  {question}")
        if not ok:
            print(f"    agent SQL: {' '.join(state.get('generated_sql_query', '').split())}")
            print(f"    agent result: {result[:300]!r}")
            print(f"    expected numbers: {numbers}  texts: {texts}")

    print(f"\nScore: {passed}/{len(CASES)}   avg time per question: {total_time / len(CASES):.1f}s")


if __name__ == "__main__":
    main()
