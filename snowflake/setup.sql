-- One-time setup for the Excel Aggregator Streamlit-in-Snowflake app.
-- Run as a role with CREATE DATABASE / CREATE WAREHOUSE privileges (e.g. SYSADMIN).
-- If you deploy by pasting the app into Snowsight instead, you only need the
-- database/schema/warehouse and Cortex access — Snowsight creates the app object for you.

CREATE DATABASE IF NOT EXISTS EXCEL_AGG;
CREATE SCHEMA IF NOT EXISTS EXCEL_AGG.APP;      -- app object + temp tables live here
CREATE SCHEMA IF NOT EXISTS EXCEL_AGG.RESULTS;  -- saved result tables

CREATE WAREHOUSE IF NOT EXISTS EXCEL_AGG_WH
  WAREHOUSE_SIZE = XSMALL
  AUTO_SUSPEND = 60
  AUTO_RESUME = TRUE
  INITIALLY_SUSPENDED = TRUE;

-- Cortex access: the app's owner role needs the SNOWFLAKE.CORTEX_USER database role
-- (granted to PUBLIC by default in most accounts; uncomment if yours revoked it).
-- GRANT DATABASE ROLE SNOWFLAKE.CORTEX_USER TO ROLE SYSADMIN;

-- If Claude models aren't served in your account's region, enable cross-region inference
-- (run as ACCOUNTADMIN):
-- ALTER ACCOUNT SET CORTEX_ENABLED_CROSS_REGION = 'ANY_REGION';

-- Optional: deploy the app object from a stage instead of Snowsight paste-in.
-- CREATE STAGE IF NOT EXISTS EXCEL_AGG.APP.SRC;
-- PUT file://streamlit_app.py @EXCEL_AGG.APP.SRC OVERWRITE=TRUE AUTO_COMPRESS=FALSE;
-- PUT file://environment.yml  @EXCEL_AGG.APP.SRC OVERWRITE=TRUE AUTO_COMPRESS=FALSE;
-- CREATE OR REPLACE STREAMLIT EXCEL_AGG.APP.EXCEL_AGGREGATOR
--   ROOT_LOCATION = '@EXCEL_AGG.APP.SRC'
--   MAIN_FILE = 'streamlit_app.py'
--   QUERY_WAREHOUSE = EXCEL_AGG_WH;
