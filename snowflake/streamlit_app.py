"""Excel Aggregator — Streamlit in Snowflake edition.

Upload a workbook, describe the aggregation in plain English, and Claude
(served by Snowflake Cortex — no Anthropic API key) writes SQL that runs in
your warehouse. The result can be saved as a Snowflake table and/or downloaded
as a new sheet in the workbook.

Deploy: see README.md in this folder (Snowsight paste-in, or `snow streamlit deploy`).
"""

import io
import json
import re

import pandas as pd
import streamlit as st

try:  # present inside Streamlit-in-Snowflake; absent when unit-testing helpers locally
    from snowflake.snowpark.context import get_active_session
except ImportError:
    get_active_session = None

DEFAULT_MODEL = "claude-4-sonnet"
MAX_RETRIES = 3
SAMPLE_ROWS = 5
TABLE_PREFIX = "EXCEL_AGG_"

SYSTEM_PROMPT = """You are a data-extraction engine inside an Excel aggregation tool running on Snowflake.
Each sheet of an uploaded workbook has been loaded into a temporary Snowflake table.
You receive the table names, their columns, and sample rows, plus a user's plain-English
request for what they want aggregated or extracted.

Respond with ONLY a JSON object (no markdown fences, no commentary) with exactly these keys:
  "plan": one short paragraph, plain English, describing what will be pulled and how.
  "sql": a single Snowflake SELECT (or WITH ... SELECT) statement that fulfills the request.
  "result_name": short name for the result (letters, digits, underscores; max 31 chars).

SQL rules:
- One statement only. SELECT/WITH only — never INSERT, UPDATE, DELETE, CREATE, DROP, or any DDL/DML.
- Column identifiers are CASE-SENSITIVE and must be double-quoted exactly as shown in the schema.
- Table names must be used exactly as given (they are already valid identifiers).
- Be defensive about real-world Excel data: use TRY_TO_NUMBER / TRY_TO_DATE for coercion and
  TRIM on string keys before grouping or joining.
- If the request is ambiguous, make the most reasonable interpretation and state the assumption in "plan"."""


# ------------------------------------------------------------------ helpers (pure Python, unit-testable)

def sanitize_identifier(name: str) -> str:
    """Sheet name -> safe unquoted Snowflake identifier body."""
    ident = re.sub(r"\W+", "_", str(name)).strip("_").upper() or "SHEET"
    if ident[0].isdigit():
        ident = "S_" + ident
    return ident[:100]


def extract_json(text: str) -> dict:
    """Parse the model reply; tolerate markdown fences or surrounding prose."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise
        return json.loads(text[start : end + 1])


FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|MERGE|DROP|ALTER|CREATE|GRANT|REVOKE|TRUNCATE|"
    r"CALL|EXECUTE|COPY|PUT|GET|REMOVE|UNDROP|USE|SET|UNSET)\b",
    re.IGNORECASE,
)


def validate_sql(sql: str) -> str:
    """Allow exactly one read-only SELECT/WITH statement; raise otherwise."""
    cleaned = sql.strip().rstrip(";").strip()
    if ";" in cleaned:
        raise ValueError("Multiple SQL statements are not allowed.")
    if not re.match(r"^\s*(WITH|SELECT)\b", cleaned, re.IGNORECASE):
        raise ValueError("Only SELECT / WITH queries are allowed.")
    # Strip string literals so a value like 'created by' can't trip the keyword check
    no_literals = re.sub(r"'([^']|'')*'", "''", cleaned)
    hit = FORBIDDEN_SQL.search(no_literals)
    if hit:
        raise ValueError(f"Forbidden SQL keyword: {hit.group(0)}")
    return cleaned


def build_context(loaded: dict[str, tuple[str, pd.DataFrame]]) -> str:
    """loaded: sheet name -> (snowflake table name, DataFrame)."""
    parts = []
    for sheet, (table, df) in loaded.items():
        cols = ", ".join(f'"{c}" ({df[c].dtype})' for c in df.columns)
        sample = df.head(SAMPLE_ROWS).to_csv(index=False)
        parts.append(
            f"### Sheet “{sheet}” -> table {table}\n"
            f"Rows: {len(df)}\nColumns: {cols}\n"
            f"First {min(SAMPLE_ROWS, len(df))} rows (CSV):\n{sample}"
        )
    return "\n\n".join(parts)


def build_output_workbook(sheets: dict[str, pd.DataFrame], result: pd.DataFrame, sheet_name: str) -> bytes:
    sheet_name = (sheet_name or "Result")[:31]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="xlsxwriter") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name[:31], index=False)
        final_name = sheet_name
        n = 2
        while final_name in sheets:
            final_name = f"{sheet_name[:28]}_{n}"
            n += 1
        result.to_excel(writer, sheet_name=final_name, index=False)
    return buf.getvalue()


# ------------------------------------------------------------------ Snowflake interactions

def cortex_complete(session, model: str, prompt: str) -> str:
    row = session.sql(
        "SELECT SNOWFLAKE.CORTEX.COMPLETE(?, ?)", params=[model, prompt]
    ).collect()
    return row[0][0]


def load_sheets_to_tables(session, sheets: dict[str, pd.DataFrame]) -> dict[str, tuple[str, pd.DataFrame]]:
    loaded = {}
    used = set()
    for sheet, df in sheets.items():
        base = TABLE_PREFIX + sanitize_identifier(sheet)
        table, n = base, 2
        while table in used:
            table, n = f"{base}_{n}", n + 1
        used.add(table)
        session.create_dataframe(df).write.mode("overwrite").save_as_table(
            table, table_type="temporary"
        )
        loaded[sheet] = (table, df)
    return loaded


# ------------------------------------------------------------------ UI

def main() -> None:
    st.set_page_config(page_title="Excel Aggregator (Snowflake)", page_icon="❄️", layout="wide")
    st.title("❄️ Excel Aggregator on Snowflake")
    st.caption(
        "Upload a workbook, describe what you want pulled together. "
        "Claude (via Snowflake Cortex) writes the SQL; your warehouse runs it."
    )

    session = get_active_session()

    with st.sidebar:
        st.header("Settings")
        model = st.text_input(
            "Cortex model",
            value=DEFAULT_MODEL,
            help="Any Claude model available in Cortex COMPLETE for your region, "
            "e.g. claude-4-sonnet, claude-4-opus. Enable cross-region inference if unavailable.",
        )

    uploaded = st.file_uploader("Excel workbook", type=["xlsx", "xls", "xlsm"])
    if not uploaded:
        st.info("Upload an .xlsx / .xls workbook to get started.")
        return

    file_bytes = uploaded.getvalue()
    if st.session_state.get("_file_sig") != (uploaded.name, len(file_bytes)):
        with st.spinner("Reading workbook and loading sheets into temporary tables…"):
            sheets = pd.read_excel(io.BytesIO(file_bytes), sheet_name=None)
            st.session_state["_loaded"] = load_sheets_to_tables(session, sheets)
            st.session_state["_file_sig"] = (uploaded.name, len(file_bytes))
    loaded = st.session_state["_loaded"]

    st.success(
        f"Loaded **{len(loaded)}** sheet(s) into temporary tables: "
        + ", ".join(f"{s} → `{t}`" for s, (t, _) in loaded.items())
    )

    with st.expander("Preview sheets"):
        names = list(loaded)
        for tab, name in zip(st.tabs(names), names):
            with tab:
                df = loaded[name][1]
                st.caption(f"{len(df)} rows × {len(df.columns)} columns")
                st.dataframe(df.head(50), use_container_width=True)

    request = st.text_area(
        "What do you want to aggregate or extract?",
        placeholder="e.g. Total sales by region and month across all sheets, sorted by total descending",
        height=100,
    )

    if st.button("Generate result", type="primary", disabled=not request.strip()):
        context = build_context(loaded)
        prompt = (
            f"{SYSTEM_PROMPT}\n\n## Workbook contents\n\n{context}\n\n## Request\n\n{request}"
        )

        result = answer = reply = None
        error_box = st.empty()
        for attempt in range(1, MAX_RETRIES + 1):
            with st.spinner(f"Asking Claude via Cortex (attempt {attempt}/{MAX_RETRIES})…"):
                try:
                    reply = cortex_complete(session, model, prompt)
                    answer = extract_json(reply)
                    sql = validate_sql(answer["sql"])
                    result = session.sql(sql).to_pandas()
                    break
                except Exception as e:  # noqa: BLE001 — feed any failure back to the model
                    error_box.warning(f"Attempt {attempt} failed: {e}")
                    prompt += (
                        f"\n\n## Previous attempt failed\nYour last response:\n{reply or '(no response)'}\n"
                        f"Error: {e}\nReturn the full corrected JSON response."
                    )

        if result is None:
            st.error("Could not produce a working result after retries. Try rephrasing your request.")
            return

        error_box.empty()
        st.session_state["_result"] = result
        st.session_state["_answer"] = answer

    if "_result" in st.session_state:
        result = st.session_state["_result"]
        answer = st.session_state["_answer"]
        result_name = sanitize_identifier(answer.get("result_name", "RESULT"))

        st.subheader("Plan")
        st.write(answer["plan"])
        with st.expander("Generated SQL"):
            st.code(answer["sql"], language="sql")

        st.subheader(f"Result — {result_name}")
        st.caption(f"{len(result)} rows × {len(result.columns)} columns")
        st.dataframe(result, use_container_width=True)

        col1, col2 = st.columns(2)
        with col1:
            sheets_only = {s: df for s, (_, df) in st.session_state["_loaded"].items()}
            st.download_button(
                "⬇️ Download workbook with new sheet",
                data=build_output_workbook(sheets_only, result, answer.get("result_name", "Result")),
                file_name=uploaded.name.rsplit(".", 1)[0] + "_aggregated.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        with col2:
            table_name = st.text_input("Save result as table", value="RESULTS_" + result_name)
            if st.button("💾 Save to Snowflake"):
                safe = sanitize_identifier(table_name)
                session.create_dataframe(result).write.mode("overwrite").save_as_table(safe)
                st.success(f"Saved as `{safe}` in the app's database/schema.")


if __name__ == "__main__" or get_active_session is not None:
    if get_active_session is not None:
        main()
