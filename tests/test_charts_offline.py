"""Offline tests for step 5: picking a chart that fits the result, and the CSV/full-result fetch."""
from decimal import Decimal

import pandas as pd
import pytest

from tests.test_uploads_offline import SALES_CSV
from ui.charts import choose_chart, tidy
from utils.uploads import UploadedData


def df(**cols):
    return pd.DataFrame(cols)


def test_one_number_is_a_headline_not_a_chart():
    assert choose_chart(df(active_vehicles=[2697]), "stat").kind == "stat"
    assert choose_chart(df(total=[Decimal("956544.06")], avg=[Decimal("64.8")]), "none").kind == "stat"


def test_categories_with_a_value_get_ranked_bars():
    spec = choose_chart(df(payment_method=["upi", "card", "cash"], revenue=[Decimal("10.5"), Decimal("20"), Decimal("3")]), "bar")
    assert (spec.kind, spec.x, spec.y) == ("bar", "payment_method", "revenue")


def test_months_get_a_line():
    spec = choose_chart(df(month=["2024-01", "2024-02", "2024-03"], rides=[10, 12, 9]), "line")
    assert (spec.kind, spec.x, spec.series) == ("line", "month", "")
    assert choose_chart(df(month=[1, 2, 3, 4], rides=[3, 4, 5, 6]), "line").kind == "line"


def test_a_small_category_column_splits_the_line_into_series():
    spec = choose_chart(df(month=["2024-01", "2024-01", "2024-02", "2024-02", "2024-03", "2024-03"],
                           status=["completed", "cancelled"] * 3, rides=[5, 1, 6, 2, 7, 1]), "line")
    assert (spec.kind, spec.series) == ("line", "status")


def test_too_many_series_or_bars_means_no_chart():
    many = df(city=[f"c{i}" for i in range(40)], rides=list(range(40)))
    assert choose_chart(many, "bar") is None
    lines = df(month=["2024-01"] * 8 + ["2024-02"] * 8 + ["2024-03"] * 8, city=[f"c{i}" for i in range(8)] * 3, n=list(range(24)))
    assert choose_chart(lines, "line") is None


def test_lists_and_detail_tables_get_no_chart():
    drivers = df(driver_id=[1, 2], name=["A", "B"], city=["X", "Y"], rating=[4.9, 4.8], rides=[100, 90])
    assert choose_chart(drivers, "none") is None
    assert choose_chart(df(name=["A", "B"], city=["X", "Y"]), "bar") is None      # no numbers
    assert choose_chart(df(name=["A", "A"], n=[1, 2]), "bar") is None             # repeated labels
    assert choose_chart(df(n=[]), "bar") is None                                  # empty


def test_a_line_hint_without_time_falls_back_to_bars_or_nothing_never_a_wrong_line():
    spec = choose_chart(df(city=["a", "b", "c"], rides=[1, 2, 3]), "line")
    assert spec is None or spec.kind == "bar"


def test_decimals_from_postgres_become_numbers():
    assert pd.api.types.is_float_dtype(tidy(df(x=[Decimal("1.5"), Decimal("2")]))["x"])


def test_full_result_fetch_from_uploads_is_capped_and_marked():
    data = UploadedData([("n.csv", ("n\n" + "\n".join(map(str, range(120)))).encode())])
    frame = data.fetch_frame("SELECT * FROM n", limit=100)
    assert len(frame) == 100 and frame.attrs["truncated"]
    small = UploadedData([("s.csv", SALES_CSV)]).fetch_frame('SELECT "City", COUNT(*) AS n FROM s GROUP BY 1')
    assert not small.attrs["truncated"] and list(small.columns) == ["City", "n"]


@pytest.mark.parametrize("frame, hint", [
    (df(active=[2697]), "stat"),
    (df(method=["a", "b"], revenue=[1.0, 2.0]), "bar"),
    (df(month=["2024-01", "2024-02", "2024-03"], rides=[1, 2, 3]), "line"),
    (df(month=["2024-01", "2024-01", "2024-02", "2024-02", "2024-03", "2024-03"], s=["x", "y"] * 3, n=[1, 2, 3, 4, 5, 6]), "line"),
])
def test_every_chart_kind_draws_without_errors(frame, hint):
    from streamlit.testing.v1 import AppTest

    def page(frame, hint):
        from ui.charts import result_view
        result_view(frame, hint, key="t")

    at = AppTest.from_function(page, args=(frame, hint), default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.get("download_button")) == 1
