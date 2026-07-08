# Excel Aggregator

Upload an Excel workbook, describe in plain English what you want aggregated or
extracted, and Claude generates + runs the pandas logic and hands back the
workbook with the result added as a new sheet.

## How it works

1. You upload a `.xlsx` / `.xls` / `.xlsm` file. Every sheet is loaded with pandas.
2. A compact schema (sheet names, columns, dtypes, sample rows) is sent to
   Claude Opus (`claude-opus-4-8`) along with your request.
3. Claude returns a structured response — a plain-English plan, pandas code,
   and a name for the new sheet — enforced via the API's JSON-schema
   structured-output feature.
4. The code runs locally against the loaded DataFrames. If it errors, the
   traceback is fed back to Claude and it retries (up to 3 attempts).
5. You preview the result, inspect the generated code, and download the
   original workbook with the new sheet appended.

Only the schema and the first 5 rows of each sheet are sent to the API — not
the full workbook.

## Run

```bash
cd ~/excel-aggregator
export ANTHROPIC_API_KEY=sk-ant-...   # or paste it in the sidebar
.venv/bin/streamlit run app.py
```

## Notes

- The generated code is executed locally with `exec()` against your data.
  It's always displayed in the UI so you can inspect it before trusting the
  output. This is a personal/local tool — don't expose it as a public web app
  without sandboxing that execution step.
- Cost per request is small: only schemas + samples go in, and code comes out
  (typically a few thousand tokens round trip on Opus 4.8).
