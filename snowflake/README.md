# Excel Aggregator — Streamlit in Snowflake

Same idea as the local app one level up, but fully inside Snowflake:

- **No Anthropic API key.** Claude is served by Snowflake Cortex
  (`SNOWFLAKE.CORTEX.COMPLETE`), billed as Cortex credits on your account.
- **The logic layer is SQL, not pandas.** Uploaded sheets are loaded into
  temporary Snowflake tables; Claude writes a single read-only SELECT that
  runs in your warehouse.
- **Data never leaves Snowflake** — not even the schema/sample rows sent to
  the model.
- Results can be **saved as Snowflake tables** (persistent, re-queryable)
  and/or **downloaded as Excel** with the result appended as a new sheet.

## Deploy (easiest: Snowsight paste-in)

1. In Snowsight: **Projects → Streamlit → + Streamlit App**. Pick a
   database/schema/warehouse (or run `setup.sql` first to create
   `EXCEL_AGG.APP` + `EXCEL_AGG_WH`).
2. Replace the starter code with the contents of `streamlit_app.py`.
3. In the app editor's **Packages** menu, add `openpyxl` and `xlsxwriter`
   (pandas is preinstalled).
4. Run.

Alternative: stage-based deploy with `CREATE STREAMLIT` — see the commented
block at the bottom of `setup.sql`, or use `snow streamlit deploy` from the
Snowflake CLI with this folder.

## Requirements

- Cortex enabled, and your role granted `SNOWFLAKE.CORTEX_USER`
  (default via PUBLIC in most accounts).
- A Claude model available in your region. Default in the sidebar is
  `claude-4-sonnet`; adjust to whatever `CORTEX.COMPLETE` serves in your
  region (check Snowflake's "Cortex LLM availability" docs). If nothing is
  served locally, an ACCOUNTADMIN can enable cross-region inference:
  `ALTER ACCOUNT SET CORTEX_ENABLED_CROSS_REGION = 'ANY_REGION';`

## Guardrails

Model-generated SQL is validated before execution: exactly one statement,
must start with `SELECT`/`WITH`, and DDL/DML keywords (INSERT/UPDATE/DROP/
CREATE/…) are rejected outside string literals. Saving a result as a table
goes through Snowpark `save_as_table` with a sanitized identifier — never
through generated SQL. Sheet tables are `TEMPORARY`, so they vanish when the
app session ends.

## Costs

- Warehouse credits while the app runs (XSMALL + 60s auto-suspend in
  `setup.sql` keeps this minimal).
- Cortex credits per request — schema + 5 sample rows per sheet in, a short
  JSON plan + SQL out.
