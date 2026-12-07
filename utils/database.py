import psycopg2
from psycopg2 import sql


DEMO_DESCRIPTION = (
    "a ride-hailing company's PostgreSQL database: users (riders and drivers, with cities), vehicles, "
    "rides (status, fares, distances, cancellations), payments (methods, amounts, status) and ratings"
)


class DatabaseUtil:
    """The demo ride-hailing database in PostgreSQL. Same interface as utils.uploads.UploadedData."""

    dialect = "PostgreSQL"
    description = DEMO_DESCRIPTION
    sql_rules = (
        "- Use schema-qualified tables (public.<table>) and only columns that exist in the schema.\n"
        "- Use the exact category values shown in the sample data (e.g. status, payment_status, user_type).\n"
    )

    def prompt_context(self) -> str:
        return self.schema_details("public")

    def __init__(self, db_config, max_rows: int = 50):
        self.db_config = db_config
        self.max_rows = max_rows
        self._schema_cache = {}

    def _connect(self):
        return psycopg2.connect(**self.db_config)

    def schema_details(self, schema_name: str = "public") -> str:
        """Return a text description of every table in the schema: columns, data types and sample rows."""

        if schema_name in self._schema_cache:
            return self._schema_cache[schema_name]

        schema_info_context = f"Database Schema: {schema_name}\n"

        try:
            with self._connect() as connection, connection.cursor() as cursor:

                cursor.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = %s AND table_type = 'BASE TABLE' ORDER BY table_name;",
                    (schema_name,),
                )
                tables_list = cursor.fetchall()

                for (table_name,) in tables_list:
                    schema_info_context += f"\nTable: {table_name}\n"

                    # Adding Columns & Data Types
                    cursor.execute(
                        "SELECT column_name, data_type FROM information_schema.columns "
                        "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position;",
                        (schema_name, table_name),
                    )
                    for column_name, data_type in cursor.fetchall():
                        schema_info_context += f"  Column: {column_name}, Data Type: {data_type}\n"

                    # Adding Sample Data
                    cursor.execute(
                        sql.SQL("SELECT * FROM {}.{} LIMIT 5;").format(
                            sql.Identifier(schema_name), sql.Identifier(table_name)
                        )
                    )
                    schema_info_context += "  Sample Data:\n"
                    for row in cursor.fetchall():
                        schema_info_context += f"    {row}\n"
            connection.close()

        except Exception as e:
            print(f"Error fetching schema details: {e}")
            return f"Error fetching schema details: {e}"

        self._schema_cache[schema_name] = schema_info_context
        return schema_info_context

    def fetch_frame(self, query: str, limit: int = 10_000):
        """The full result (up to `limit` rows) as a DataFrame, for charts and CSV downloads.
        Same read-only session and 15 s timeout as execute_sql. Raises on errors."""
        import pandas as pd

        connection = self._connect()
        try:
            connection.set_session(readonly=True)
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = 15000;")
                cursor.execute(query)
                headers = [col[0] for col in cursor.description]
                rows = cursor.fetchmany(limit + 1)
        finally:
            connection.close()
        frame = pd.DataFrame(rows[:limit], columns=headers)
        frame.attrs["truncated"] = len(rows) > limit
        return frame

    def execute_sql(self, query: str) -> str:
        """Run a query in a READ-ONLY session and return the result as text (or an ERROR message)."""
        connection = None
        try:
            connection = self._connect()
            connection.set_session(readonly=True)
            with connection.cursor() as cursor:
                # Stop runaway queries (e.g. accidental huge joins) after 15 seconds
                cursor.execute("SET statement_timeout = 15000;")
                cursor.execute(query)
                if cursor.description is None:
                    return "Query executed. No rows returned."

                headers = [col[0] for col in cursor.description]
                rows = cursor.fetchmany(self.max_rows + 1)

            truncated = len(rows) > self.max_rows
            rows = rows[: self.max_rows]

            lines = [" | ".join(headers)]
            lines += [" | ".join(str(value) for value in row) for row in rows]
            if not rows:
                lines.append("(no rows)")
            if truncated:
                lines.append(f"... (truncated to first {self.max_rows} rows)")
            return "\n".join(lines)

        except Exception as e:
            print(f"Error executing query: {e}")
            return f"ERROR: {e}"
        finally:
            if connection:
                connection.close()


if __name__ == "__main__":
    from utils.config import DB_CONFIG

    db = DatabaseUtil(DB_CONFIG)
    result = db.schema_details("public")
    print(result)

    with open("test_schema_details.txt", "w") as f:
        f.write(result)

    # Two calls in a row prove the connection is no longer closed after the first use
    print(db.execute_sql("SELECT COUNT(*) AS rides FROM public.rides;"))
    print(db.execute_sql("SELECT COUNT(*) AS rides FROM public.rides;"))
