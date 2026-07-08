"""Excel Aggregator — describe what you want pulled from a workbook, and Claude
generates + runs the pandas logic, writing the result to a new sheet.

Run:  .venv/bin/streamlit run app.py
"""

import io
import json
import os
import traceback

import anthropic
import numpy as np
import pandas as pd
import streamlit as st

MODEL = "claude-opus-4-8"
MAX_RETRIES = 3
SAMPLE_ROWS = 5

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "plan": {
            "type": "string",
            "description": "One short paragraph, in plain English, describing what data will be pulled and how it will be aggregated.",
        },
        "code": {
            "type": "string",
            "description": (
                "Python code that reads from the dict `sheets` (sheet name -> pandas DataFrame) "
                "and assigns the final pandas DataFrame to a variable named `result`. "
                "pandas is available as `pd`, numpy as `np`. No imports, no file/network access."
            ),
        },
        "result_sheet_name": {
            "type": "string",
            "description": "Short Excel-safe name (max 31 chars) for the new sheet holding the result.",
        },
    },
    "required": ["plan", "code", "result_sheet_name"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You are a data-extraction engine inside an Excel aggregation tool.
You receive a description of every sheet in an uploaded workbook (columns, dtypes, sample rows)
and a user's plain-English request for what they want aggregated or extracted.

Write pandas code that fulfills the request. Rules:
- The code runs with a pre-defined dict `sheets` mapping sheet name -> DataFrame, plus `pd` and `np`.
- Assign the final output DataFrame to a variable named `result`. It must be a DataFrame (reset the index so grouped keys become columns).
- Do not import anything. Do not read or write files. Do not use exec/eval/open.
- Be defensive about real-world Excel data: coerce numeric columns with pd.to_numeric(..., errors="coerce"),
  strip whitespace from string keys before grouping/joining, and handle missing values sensibly.
- Column names in your code must exactly match the schema you were shown.
- If the request is ambiguous, make the most reasonable interpretation and state your assumption in the plan."""


def build_workbook_context(sheets: dict[str, pd.DataFrame]) -> str:
    """Compact schema + sample description of every sheet, sent to the model."""
    parts = []
    for name, df in sheets.items():
        cols = ", ".join(f"{c} ({df[c].dtype})" for c in df.columns)
        sample = df.head(SAMPLE_ROWS).to_csv(index=False)
        parts.append(
            f"### Sheet: {name}\nRows: {len(df)}, Columns: {len(df.columns)}\n"
            f"Columns: {cols}\nFirst {min(SAMPLE_ROWS, len(df))} rows (CSV):\n{sample}"
        )
    return "\n\n".join(parts)


def ask_claude(client: anthropic.Anthropic, messages: list[dict]) -> dict:
    response = client.messages.create(
        model=MODEL,
        max_tokens=16000,
        thinking={"type": "adaptive"},
        system=SYSTEM_PROMPT,
        messages=messages,
        output_config={"format": {"type": "json_schema", "schema": RESPONSE_SCHEMA}},
    )
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)


def run_generated_code(code: str, sheets: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Execute model-generated pandas code and return the `result` DataFrame."""
    namespace = {"sheets": sheets, "pd": pd, "np": np}
    exec(code, namespace)  # noqa: S102 — local tool, code is shown to the user before download
    result = namespace.get("result")
    if result is None:
        raise ValueError("The generated code did not assign a `result` variable.")
    if isinstance(result, pd.Series):
        result = result.to_frame().reset_index()
    if not isinstance(result, pd.DataFrame):
        raise TypeError(f"`result` is {type(result).__name__}, expected a DataFrame.")
    return result


def build_output_workbook(sheets: dict[str, pd.DataFrame], result: pd.DataFrame, sheet_name: str) -> bytes:
    """Original sheets plus the new result sheet, as xlsx bytes."""
    sheet_name = sheet_name[:31] or "Result"
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="xlsxwriter") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name[:31], index=False)
        # Avoid clobbering an existing sheet with the same name
        final_name = sheet_name
        n = 2
        while final_name in sheets:
            final_name = f"{sheet_name[:28]}_{n}"
            n += 1
        result.to_excel(writer, sheet_name=final_name, index=False)
    return buf.getvalue()


# ------------------------------------------------------------------ UI

st.set_page_config(page_title="Excel Aggregator", page_icon="📊", layout="wide")
st.title("📊 Excel Aggregator")
st.caption("Upload a workbook, describe what you want pulled together, and get it back as a new sheet.")

with st.sidebar:
    st.header("Settings")
    api_key = st.text_input(
        "Anthropic API key",
        type="password",
        value=os.environ.get("ANTHROPIC_API_KEY", ""),
        help="Or set ANTHROPIC_API_KEY in your environment before launching.",
    )
    st.caption(f"Model: `{MODEL}`")

uploaded = st.file_uploader("Excel workbook", type=["xlsx", "xls", "xlsm"])

if uploaded:
    @st.cache_data(show_spinner="Reading workbook…")
    def load_sheets(file_bytes: bytes) -> dict[str, pd.DataFrame]:
        return pd.read_excel(io.BytesIO(file_bytes), sheet_name=None)

    sheets = load_sheets(uploaded.getvalue())
    st.success(f"Loaded **{len(sheets)}** sheet(s): {', '.join(sheets)}")

    with st.expander("Preview sheets"):
        tab_names = list(sheets)
        for tab, name in zip(st.tabs(tab_names), tab_names):
            with tab:
                st.caption(f"{len(sheets[name])} rows × {len(sheets[name].columns)} columns")
                st.dataframe(sheets[name].head(50), use_container_width=True)

    request = st.text_area(
        "What do you want to aggregate or extract?",
        placeholder="e.g. Total sales by region and month across all sheets, sorted by total descending",
        height=100,
    )

    if st.button("Generate new sheet", type="primary", disabled=not request.strip()):
        if not api_key:
            st.error("Enter an Anthropic API key in the sidebar (or set ANTHROPIC_API_KEY).")
            st.stop()

        client = anthropic.Anthropic(api_key=api_key)
        context = build_workbook_context(sheets)
        messages = [
            {
                "role": "user",
                "content": f"## Workbook contents\n\n{context}\n\n## Request\n\n{request}",
            }
        ]

        result = None
        answer = None
        error_box = st.empty()
        for attempt in range(1, MAX_RETRIES + 1):
            with st.spinner(f"Asking Claude (attempt {attempt}/{MAX_RETRIES})…"):
                try:
                    answer = ask_claude(client, messages)
                except anthropic.APIError as e:
                    st.error(f"API error: {e}")
                    st.stop()
            try:
                result = run_generated_code(answer["code"], sheets)
                break
            except Exception:
                tb = traceback.format_exc(limit=3)
                error_box.warning(f"Attempt {attempt} failed, retrying…\n```\n{tb}\n```")
                messages.append({"role": "assistant", "content": json.dumps(answer)})
                messages.append(
                    {
                        "role": "user",
                        "content": f"Your code raised an error:\n{tb}\nFix the code and return the full corrected response.",
                    }
                )

        if result is None:
            st.error("Could not produce a working result after retries. Try rephrasing your request.")
            st.stop()

        error_box.empty()
        st.subheader("Plan")
        st.write(answer["plan"])
        with st.expander("Generated code"):
            st.code(answer["code"], language="python")

        st.subheader(f"Result — new sheet “{answer['result_sheet_name'][:31]}”")
        st.caption(f"{len(result)} rows × {len(result.columns)} columns")
        st.dataframe(result, use_container_width=True)

        out_name = uploaded.name.rsplit(".", 1)[0] + "_aggregated.xlsx"
        st.download_button(
            "⬇️ Download workbook with new sheet",
            data=build_output_workbook(sheets, result, answer["result_sheet_name"]),
            file_name=out_name,
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
        )
else:
    st.info("Upload an .xlsx / .xls workbook to get started.")
