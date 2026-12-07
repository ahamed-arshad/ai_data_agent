"""Offline tests for step 4: the Schema Designer. A hand-written design stands in for the AI."""
import io
import json
import zipfile

import pytest

import designer.ai as dai
from designer.model import DColumn, Design, DesignPair, DTable, check_design, ordered_tables, safe_name
from designer.render import DIALECTS, SQL_DIALECTS, bundle, ddl, er_dot, er_mermaid, load_script, mongo_script, validate_sql
from designer.verify import verify
from utils.providers import LLM, Usage
from utils.uploads import UploadedData

CSV = (
    "Order ID,Customer,City,Amount\n"
    "1,Asha,Delhi,10.50\n"
    "2,Ravi,Pune,20.00\n"
    "3,Asha,Delhi,5.25\n"
    "4,Meena,Delhi,7.75\n"
).encode()


def col(name, type_, pk=False, **kw):
    return DColumn(name=name, type=type_, nullable=kw.pop("nullable", False), primary_key=pk, reason="test", **kw)


def good_pair() -> DesignPair:
    a = Design(summary="A", tables=[DTable(name="orders", description="one order", source_query="orders", reason="r", columns=[
        col("order_id", "bigint", pk=True, source="Order ID"),
        col("customer", "varchar", length=50, source="Customer"),
        col("city", "varchar", length=50, source="City"),
        col("amount", "decimal", precision=10, scale=2, source="Amount"),
    ])])
    b = Design(summary="B", tables=[
        DTable(name="customers", description="one customer", reason="r", columns=[
            col("customer_id", "bigint", pk=True), col("customer_name", "varchar", length=50),
            col("city", "varchar", length=50)],
            source_query="SELECT ROW_NUMBER() OVER (ORDER BY customer, city) AS customer_id, customer AS customer_name, city "
                         "FROM (SELECT DISTINCT customer, city FROM staging.orders) s"),
        DTable(name="orders", description="one order", reason="r", columns=[
            col("order_id", "bigint", pk=True),
            col("customer_id", "bigint", references_table="customers", references_column="customer_id"),
            col("amount", "decimal", precision=10, scale=2)],
            source_query="WITH c AS (SELECT ROW_NUMBER() OVER (ORDER BY customer, city) AS customer_id, customer, city "
                         "FROM (SELECT DISTINCT customer, city FROM staging.orders) s) "
                         "SELECT o.order_id, c.customer_id, o.amount FROM staging.orders o "
                         "JOIN c ON c.customer = o.customer AND c.city = o.city"),
    ])
    return DesignPair(as_uploaded=a, normalized=b, tradeoffs="A is simple; B removes repetition.")


@pytest.fixture()
def data():
    return UploadedData([("orders.csv", CSV)])


# --- the neutral design ---------------------------------------------------------------------

def test_names_become_safe_snake_case():
    assert safe_name("Order Date") == "order_date"
    assert safe_name("order") == "order_value"      # reserved word
    assert safe_name("2nd Value") == "c_2nd_value"


def test_check_design_fixes_names_and_flags_bad_foreign_keys():
    pair = good_pair()
    pair.normalized.tables[1].columns[1].references_column = "customer_name"  # not a key
    pair.normalized.tables[0].name = "Customers"                              # gets normalised
    pair.normalized.tables[1].columns[1].references_table = "Customers"
    problems = check_design(pair.normalized, "B")
    assert pair.normalized.tables[0].name == "customers"
    assert any("isn't its primary key" in p for p in problems)
    assert pair.normalized.tables[1].columns[1].references_table == ""  # dropped, not left broken


def test_tables_are_ordered_parents_first():
    b = good_pair().normalized
    b.tables.reverse()
    assert [t.name for t in ordered_tables(b)] == ["customers", "orders"]


# --- rendering --------------------------------------------------------------------------------

@pytest.mark.parametrize("dialect", SQL_DIALECTS)
def test_every_dialect_renders_valid_ddl_and_load_scripts(dialect):
    pair = good_pair()
    script, problems = ddl(pair.normalized, dialect)
    assert problems == [] and "FOREIGN KEY" in script and script.count("CREATE TABLE") == 2
    load, problems = load_script(pair.as_uploaded, pair.normalized, dialect, {"orders": "orders.csv"})
    assert problems == [] and "INSERT INTO" in load


def test_dialect_specific_types_and_keys():
    b = good_pair().normalized
    assert "INT64" in ddl(b, "bigquery")[0] and "NOT ENFORCED" in ddl(b, "bigquery")[0]
    assert "NVARCHAR(50)" in ddl(b, "tsql")[0] and "[customer_id]" in ddl(b, "tsql")[0]
    assert "`customer_id`" in ddl(b, "mysql")[0]
    assert "NUMBER(10, 2)" in ddl(b, "snowflake")[0]


def test_text_keys_get_an_indexable_type_where_needed():
    t = Design(summary="", tables=[DTable(name="t", description="", source_query="", reason="", columns=[
        col("code", "text", pk=True)])])
    assert "VARCHAR(255)" in ddl(t, "mysql")[0] and "NVARCHAR(450)" in ddl(t, "tsql")[0]


def test_validation_catches_a_missing_column():
    assert validate_sql("CREATE TABLE t (a INT, b INT)", "postgres", expected_columns=3) is not None
    assert validate_sql("CREATE TABLE t (a INT, b INT)", "postgres", expected_columns=2) is None


def test_mongodb_validator_is_valid_json_with_required_fields():
    script = mongo_script(good_pair().normalized)
    body = script.split('db.createCollection("customers", { validator: ', 1)[1].split(" });", 1)[0]
    schema = json.loads(body)["$jsonSchema"]
    assert set(schema["required"]) == {"customer_id", "customer_name", "city"}
    assert 'createIndex({"customer_id": 1}, { unique: true })' in script


def test_er_diagrams_draw_the_relationship():
    b = good_pair().normalized
    assert "customers -> orders" in er_dot(b)
    assert 'customers ||--o{ orders : "customer_id"' in er_mermaid(b)


def test_zip_has_every_database_for_both_designs():
    pair = good_pair()
    names = zipfile.ZipFile(io.BytesIO(bundle(pair.as_uploaded, pair.normalized, "t", "checks", {}))).namelist()
    for key in ("a_as_uploaded", "b_normalized"):
        for d in DIALECTS:
            assert f"{key}/{d}.{'js' if d == 'mongodb' else 'sql'}" in names
    assert "README.md" in names and "load_scripts/postgres_staging_to_normalized.sql" in names


# --- checking against the data -------------------------------------------------------------

def test_a_good_design_passes_every_check(data):
    checks = verify(data, good_pair().as_uploaded, good_pair().normalized)
    assert checks and all(c.ok for c in checks), [c for c in checks if not c.ok]
    assert any(c.check == "load query runs" and c.detail == "3 rows" for c in checks)  # 3 distinct customers
    assert data.con.execute("SELECT COUNT(*) FROM information_schema.schemata WHERE schema_name IN ('staging','core')").fetchone()[0] == 0


def test_checks_catch_real_problems(data):
    pair = good_pair()
    pair.as_uploaded.tables[0].columns[1].primary_key = True   # (order_id, customer) still unique: fine
    pair.as_uploaded.tables[0].columns[0].primary_key = False
    pair.as_uploaded.tables[0].columns[2].length = 3           # "Delhi" is 5 characters
    pair.as_uploaded.tables[0].columns[3].type = "integer"     # 10.50 doesn't fit
    pair.normalized.tables[1].source_query = "SELECT nope FROM staging.orders"
    failed = {(c.design, c.check) for c in verify(data, pair.as_uploaded, pair.normalized) if not c.ok}
    assert ("A", "customer is unique") not in failed
    assert ("A", "primary key (customer) is unique") in failed
    assert ("A", "city fits in 3 characters") in failed
    assert ("A", "amount values fit integer") in failed
    assert ("B", "load query runs") in failed


# --- the AI step, with a fake model -------------------------------------------------------

class FakeDesigner(LLM):
    provider, model = "gemini", "fake"

    def __init__(self, replies):
        super().__init__()
        self.replies, self.prompts = replies, []

    def structured(self, prompt, schema):
        self.prompts.append(prompt)
        self.last_usage = Usage(5000, 1500)
        return self.replies.pop(0), self.last_usage

    def text(self, prompt): raise NotImplementedError

    def stream(self, prompt): raise NotImplementedError


def test_a_broken_design_gets_one_repair_round(monkeypatch, data):
    broken = good_pair()
    broken.normalized.tables[0].source_query = "SELECT \"Customer\" FROM staging.orders"  # uploaded name: wrong
    fake = FakeDesigner([broken, good_pair()])
    monkeypatch.setattr(dai, "get_llm", lambda job, provider, key: fake)
    monkeypatch.setattr(dai, "record_usage", lambda **kw: None)
    pair, problems, checks = dai.design_schemas(data, "gemini", None, "s")
    assert len(fake.prompts) == 2 and "CHECKING IT AGAINST THE REAL DATA FOUND THESE PROBLEMS" in fake.prompts[1]
    assert problems == [] and all(c.ok for c in checks)


def test_the_ai_sees_statistics_and_samples(data):
    prompt = dai.design_prompt(data)
    assert "COLUMN STATISTICS" in prompt and '"Amount" DOUBLE' in prompt and "Asha" in prompt
