"""Offline tests for step 3: uploaded files in a locked, in-memory DuckDB. No AI calls."""
import io

import pandas as pd
import pytest

import agents.sql_analyst as sa
from agents.graph import run_agent
from tests.test_providers_offline import fake  # noqa: F401  (pytest fixture)
from utils.uploads import UploadedData, UploadError, table_name_for

SALES_CSV = (
    "Order ID,City,Amount,Order Date,Qty\n"
    "1,Delhi,100.5,2024-01-03,2\n"
    "2,delhi ,200,2024-01-04,1\n"
    "3,Mumbai,150,2024-01-05,3\n"
    "4,Mumbai,,2024-01-06,1\n"
    "4,Mumbai,,2024-01-06,1\n"
    "5, Pune,99999,2024-01-07,-1\n"
    "6,Pune,120,2024-01-08,2\n"
    "7,Pune,130,2024-01-09,2\n"
    "8,Delhi,110,2024-01-10,1\n"
    "9,Delhi,140,2024-01-11,2\n"
    "10,Mumbai,125,2024-01-12,1\n"
).encode()


def excel_bytes() -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf) as writer:
        pd.DataFrame({"product": ["a", "b"], "price": ["1,200", "2,500"]}).to_excel(writer, sheet_name="Products", index=False)
        pd.DataFrame({"store": ["x"], "region": ["north"]}).to_excel(writer, sheet_name="Stores", index=False)
    return buf.getvalue()


def parquet_bytes() -> bytes:
    buf = io.BytesIO()
    pd.DataFrame({"id": [1, 2, 3], "score": [0.5, 0.7, 0.9]}).to_parquet(buf)
    return buf.getvalue()


@pytest.fixture(scope="module")
def data():
    return UploadedData([("Sales 2024.csv", SALES_CSV), ("shop.xlsx", excel_bytes()), ("scores.parquet", parquet_bytes())])


def test_every_file_and_sheet_becomes_a_table(data):
    assert [(t.name, t.rows) for t in data.tables] == [
        ("sales_2024", 11), ("shop_products", 2), ("shop_stores", 1), ("scores", 3)]
    assert "shop.xlsx, sheet Stores" in data.description


def test_queries_work_and_results_are_capped(data):
    assert data.execute_sql('SELECT SUM("Qty") AS q FROM sales_2024') == "q\n15"
    big = UploadedData([("n.csv", ("n\n" + "\n".join(map(str, range(80)))).encode())])
    assert big.execute_sql("SELECT * FROM n").endswith("(truncated to first 50 rows)")


@pytest.mark.parametrize("query", [
    "SELECT * FROM read_csv('pyproject.toml')",
    "SELECT * FROM read_text('.env')",
    "SELECT * FROM read_csv('https://example.com/x.csv')",
    "COPY sales_2024 TO 'leak.csv'",
    "ATTACH 'other.db'",
    "SET enable_external_access = true",
    "INSTALL httpfs",
])
def test_locked_down_against_files_websites_and_settings(data, query):
    assert data.execute_sql(query).startswith("ERROR")


def test_safety_check_also_blocks_duckdb_specific_commands():
    for q in ("ATTACH 'x.db'", "INSTALL httpfs", "PRAGMA database_list", "SELECT 1; LOAD httpfs"):
        assert sa.check_safety(sa.AgentSchema(user_question="q", generated_sql_query=q))["is_safe"] == "No"


def test_ai_sees_columns_and_at_most_20_sample_rows(data):
    many = UploadedData([("m.csv", ("v\n" + "\n".join(map(str, range(100)))).encode())])
    context = many.prompt_context()
    assert "Column: v" in context and "    19" in context and "    20" not in context


def test_quality_report_finds_the_planted_problems(data):
    sales = next(t for t in data.quality_report() if t["table"] == "sales_2024")
    findings = {c["column"]: " ".join(c["findings"]) for c in sales["column_details"]}
    assert sales["duplicate_rows"] == 1
    assert "2 missing" in findings["Amount"]
    assert "unusually large" in findings["Amount"]
    assert "negative" in findings["Qty"]
    assert "extra spaces" in findings["City"] and "differ only by" in findings["City"]
    products = next(t for t in data.quality_report() if t["table"] == "shop_products")
    assert "numbers stored as text" in products["column_details"][1]["findings"][0]
    scores = next(t for t in data.quality_report() if t["table"] == "scores")
    assert scores["column_details"][0]["unique"]


@pytest.mark.parametrize("files, message", [
    ([], "at least one"),
    ([("a.pdf", b"x")], "unsupported"),
    ([("a.csv", b"   ")], "empty"),
    ([(f"{i}.csv", b"a\n1") for i in range(6)], "at most 5"),
])
def test_bad_uploads_get_a_clear_message(files, message):
    with pytest.raises(UploadError, match=message):
        UploadedData(files)


def test_table_names_are_safe_and_unique():
    assert table_name_for("2024 Sales (Q1).csv", set()) == "t_2024_sales_q1"
    assert table_name_for("data.csv", {"data"}) == "data_2"


def test_agent_answers_from_the_uploaded_files(fake, data):
    state = run_agent("how many orders?", datasource=data)
    sql_prompt = next(p for p in fake["prompts"] if "DATABASE SCHEMA" in p)
    assert "DuckDB" in sql_prompt and "Table: sales_2024" in sql_prompt and "ride-hailing" not in sql_prompt
    # the fake model's SQL targets public.vehicles, which doesn't exist in the upload -> a real DuckDB error, retried once
    assert state["sql_query_execution_result"].startswith("ERROR") and state["sql_attempts"] == 2
