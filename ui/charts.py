"""
Charts that fit the question, checked against the real result before anything is drawn.

The SQL step suggests a chart (line / bar / stat / none). Code then looks at the result's shape and
only draws what the data supports:

- one row of numbers           -> headline numbers (st.metric), not a one-bar chart
- a time column + a number     -> a line (several lines if there's one small category column, <= 6)
- a category + a number        -> ranked horizontal bars, one hue, largest first (2-30 rows)
- anything else                -> no chart; the table and CSV download are always there

Colours: the validated reference palette (dataviz skill), light and dark steps; the data table under
every chart is the accessible view. Pie charts are never drawn: ranked bars compare parts better.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

import altair as alt
import pandas as pd
import streamlit as st

SERIES = {  # categorical slots in fixed order (validated: all checks pass in both modes)
    "light": ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"],
    "dark": ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23"],
}
MAX_BARS, MAX_SERIES, MIN_LINE_POINTS = 30, 6, 3
TIME_WORDS = ("date", "day", "week", "month", "year", "quarter", "time", "period")


@dataclass
class ChartSpec:
    kind: str                 # "stat" | "bar" | "line"
    x: str = ""
    y: str = ""
    series: str = ""          # colour column for multi-line charts
    values: tuple = ()        # for "stat": the number columns


def tidy(frame: pd.DataFrame) -> pd.DataFrame:
    """Decimal columns (from PostgreSQL) become floats; text dates/months become real dates."""
    df = frame.copy()
    for col in df.columns:
        s = df[col]
        if s.dtype == object and s.map(lambda v: v is None or isinstance(v, (Decimal, int, float))).all() \
                and s.notna().any() and not s.map(lambda v: isinstance(v, bool)).any():
            df[col] = pd.to_numeric(s, errors="coerce")
    return df


def _is_number(s: pd.Series) -> bool:
    return pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s)


def _as_time(name: str, s: pd.Series) -> pd.Series | None:
    """The column as datetimes if it is (or clearly holds) dates or periods, else None."""
    if pd.api.types.is_datetime64_any_dtype(s):
        return s
    is_text = pd.api.types.is_string_dtype(s) or s.dtype == object  # pandas 3 has a separate string dtype
    if is_text and s.notna().all():
        values = s.astype(str)
        if values.str.match(r"^\d{4}-\d{2}(-\d{2})?").all():  # 2024-01 or 2024-01-15 (with optional time)
            parsed = pd.to_datetime(values.str.slice(0, 19), errors="coerce", format="mixed")
            return parsed if parsed.notna().all() else None
        if pd.api.types.is_object_dtype(s) and s.map(lambda v: hasattr(v, "year")).all():  # date objects
            return pd.to_datetime(s, errors="coerce")
    if _is_number(s) and any(w in name.lower() for w in ("year",)) and s.between(1900, 2100).all():
        return pd.to_datetime(s.astype(int).astype(str), format="%Y")
    return None


def choose_chart(frame: pd.DataFrame, hint: str = "none") -> ChartSpec | None:
    df = tidy(frame)
    if df.empty or hint == "none" and len(df.columns) > 4:
        return None
    numbers = [c for c in df.columns if _is_number(df[c])]
    others = [c for c in df.columns if c not in numbers]
    if not numbers:
        return None

    if len(df) == 1:  # a headline, not a chart
        return ChartSpec("stat", values=tuple(numbers[:4])) if len(numbers) <= 4 else None
    if hint == "stat":
        return None  # several rows but the question wanted one number: the table says it better

    # time on x? (a date-like column, or a number column named like a period, e.g. month 1-12 / year)
    time_cols = [c for c in df.columns if _as_time(c, df[c]) is not None]
    period_cols = [c for c in numbers if c.lower() in ("month", "month_number", "week", "quarter", "day")]
    x_time = (time_cols or period_cols or [None])[0]
    if x_time is not None:
        values = [c for c in numbers if c != x_time]
        dims = [c for c in others if c != x_time]
        if values and df[x_time].nunique() >= MIN_LINE_POINTS:
            if not dims:
                return ChartSpec("line", x=x_time, y=values[0])
            if len(dims) == 1 and 2 <= df[dims[0]].nunique() <= MAX_SERIES:
                return ChartSpec("line", x=x_time, y=values[0], series=dims[0])
        if hint == "line":
            return None

    # categories on x: one label column, one value, a sensible number of bars
    if len(others) == 1 and len(numbers) >= 1 and 2 <= len(df) <= MAX_BARS:
        label = others[0]
        if df[label].nunique() == len(df):  # one bar per category
            value = next((c for c in numbers if not c.lower().endswith("_id") and c.lower() != "id"), None)
            if value is not None and df[value].notna().all():
                return ChartSpec("bar", x=label, y=value)
    return None


def _mode() -> str:
    try:
        return "dark" if st.context.theme.type == "dark" else "light"
    except Exception:
        return "light"


def _fmt(series: pd.Series) -> str:
    return ",.0f" if (series.dropna() % 1 == 0).all() else ",.2f"


def draw(frame: pd.DataFrame, spec: ChartSpec) -> None:
    df = tidy(frame)
    palette = SERIES[_mode()]
    if spec.kind == "stat":
        cols = st.columns(len(spec.values))
        for col, name in zip(cols, spec.values):
            value = df[name].iloc[0]
            col.metric(name.replace("_", " ").capitalize(),
                       "—" if pd.isna(value) else format(value, _fmt(df[name])))
        return

    if spec.kind == "bar":
        height = 28 * len(df) + 40
        chart = alt.Chart(df).mark_bar(cornerRadiusEnd=4, color=palette[0]).encode(
            y=alt.Y(f"{spec.x}:N", sort="-x", title=None, axis=alt.Axis(labelLimit=220)),
            x=alt.X(f"{spec.y}:Q", title=spec.y.replace("_", " "), axis=alt.Axis(grid=True, tickCount=5)),
            tooltip=[alt.Tooltip(f"{spec.x}:N"), alt.Tooltip(f"{spec.y}:Q", format=_fmt(df[spec.y]))],
        ).properties(height=height)
        st.altair_chart(chart.configure_scale(bandPaddingInner=0.3), width="stretch")
        return

    # line (one or several series)
    as_time = _as_time(spec.x, df[spec.x])
    if as_time is not None:
        df[spec.x] = as_time
        x = alt.X(f"{spec.x}:T", title=None)
    else:
        x = alt.X(f"{spec.x}:O", title=spec.x.replace("_", " "), axis=alt.Axis(labelAngle=0))
    tooltip = [alt.Tooltip(f"{spec.x}:{'T' if as_time is not None else 'O'}"),
               alt.Tooltip(f"{spec.y}:Q", format=_fmt(df[spec.y]))]
    base = alt.Chart(df).encode(x=x, y=alt.Y(f"{spec.y}:Q", title=spec.y.replace("_", " ")))
    if spec.series:
        names = list(dict.fromkeys(df[spec.series]))
        color = alt.Color(f"{spec.series}:N", scale=alt.Scale(domain=names, range=palette[: len(names)]),
                          legend=alt.Legend(orient="top", title=None))
        base = base.encode(color=color)
        tooltip.insert(0, alt.Tooltip(f"{spec.series}:N"))
        line = base.mark_line(strokeWidth=2)
    else:
        line = base.mark_line(strokeWidth=2, color=palette[0])
    points = base.mark_point(size=64, filled=True, **({} if spec.series else {"color": palette[0]})).encode(tooltip=tooltip)
    st.altair_chart((line + points).properties(height=320), width="stretch")


def result_view(frame: pd.DataFrame, hint: str, key: str) -> None:
    """Chart (if it fits), the table, and the CSV download (up to 10,000 rows)."""
    spec = choose_chart(frame, hint)
    if spec is not None:
        try:
            draw(frame, spec)
        except Exception:  # a chart must never break the answer
            pass
    with st.expander(f"Data ({len(frame):,} rows{', first 10,000' if frame.attrs.get('truncated') else ''})",
                     icon=":material/table_view:", expanded=spec is None and len(frame) > 1):
        st.dataframe(frame, hide_index=True, width="stretch")
    st.download_button("Download CSV", data=frame.to_csv(index=False).encode("utf-8"), file_name="result.csv",
                       mime="text/csv", icon=":material/download:", key=f"csv_{key}")
