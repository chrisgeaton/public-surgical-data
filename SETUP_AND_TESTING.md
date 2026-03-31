# Setup and Testing Guide - Surgical Data Pipeline

## 🚀 Quick Start (5 Steps)

This guide will walk you through setting up and testing the Phase 1 surgical data pipeline in about 15-20 minutes.

---

## Step 1: Install Dependencies

### 1.1 Navigate to project directory
```bash
cd C:\Users\ceato\public-surgical-data
```

### 1.2 Create and activate virtual environment (recommended)
```bash
# Create virtual environment
python -m venv venv

# Activate it
venv\Scripts\activate  # Windows

# Your prompt should now show (venv)
```

### 1.3 Install the package and dependencies
```bash
pip install -e .
```

**Expected output:**
```
Successfully installed surgical-data-pipeline-0.1.0 click-8.1.x psycopg-3.2.x ...
```

### 1.4 Verify installation
```bash
python -c "import surgical_data; print('✓ Package installed successfully')"
```

---

## Step 2: Configure Environment

### 2.1 Create `.env` file
```bash
copy .env.example .env
```

### 2.2 Edit `.env` with your PostgreSQL credentials
Open `.env` in a text editor and update:

```bash
DATABASE_URL=postgresql://postgres:YOUR_PASSWORD@localhost:5432/surgical_data
DATABASE_URL_TEST=postgresql://postgres:YOUR_PASSWORD@localhost:5432/surgical_data_test
ENVIRONMENT=development
```

**Replace `YOUR_PASSWORD` with your actual PostgreSQL password.**

### 2.3 Test database connection
```bash
psql -U postgres -c "SELECT version();"
```

**Expected output:**
```
PostgreSQL 17.7 on x86_64-pc-windows-msvc, compiled by Visual C++ ...
```

---

## Step 3: Create Database and Schema

### 3.1 Create the database
```bash
# Method 1: Using createdb
createdb -U postgres surgical_data

# Method 2: Using psql
psql -U postgres -c "CREATE DATABASE surgical_data;"
```

### 3.2 Verify database created
```bash
psql -U postgres -l | findstr surgical_data
```

### 3.3 Run SQL schema scripts **IN ORDER**
```bash
# Set working directory
cd C:\Users\ceato\public-surgical-data

# Run each schema file
psql -U postgres -d surgical_data -f sql\schema\01_metadata_tables.sql
psql -U postgres -d surgical_data -f sql\schema\02_staging_tables.sql
psql -U postgres -d surgical_data -f sql\schema\03_core_domain_tables.sql
psql -U postgres -d surgical_data -f sql\schema\04_reference_tables.sql
psql -U postgres -d surgical_data -f sql\schema\05_indexes.sql
```

**Expected output for each:**
```
CREATE TABLE
CREATE INDEX
...
```

### 3.4 Verify tables created
```bash
psql -U postgres -d surgical_data -c "\dt"
```

**Expected output:**
You should see 15 tables:
- `collection_runs`
- `complications`
- `data_lineage`
- `data_quality_checks`
- `data_quality_results`
- `data_source_scopes`
- `data_sources`
- `facilities`
- `facility_costs`
- `or_utilization`
- `payer_types`
- `practitioners`
- `procedure_volumes`
- `procedures`
- `scope_areas`
- `workforce_staffing`

```bash
psql -U postgres -d surgical_data -c "\dt staging.*"
```

**Expected output:**
You should see 2 staging tables:
- `staging.raw_extracts`
- `staging.transform_queue`

### 3.5 Verify reference data populated
```bash
psql -U postgres -d surgical_data -c "SELECT * FROM scope_areas;"
```

**Expected output:**
```
    scope_code    |          scope_name          |               description                | sort_order
------------------+------------------------------+------------------------------------------+------------
 OR_UTILIZATION   | OR Utilization & Efficiency  | OR usage, turnover times                 |          1
 CASE_VOLUME      | Case Volume & Mix            | Procedure volumes, case mix              |          2
 COMPLICATIONS    | Complications & Outcomes     | Surgical outcomes, readmissions          |          3
 COST             | Cost & Reimbursement         | Costs, charges, payments                 |          4
 WORKFORCE        | Workforce & Staffing         | Staffing levels, FTEs, turnover          |          5
```

---

## Step 4: Test the CLI

### 4.1 List available sources
```bash
python main.py list-sources
```

**Expected output:**
```
📋 Configured data sources:

Status   Source ID            Name                                     Type         Scopes
----------------------------------------------------------------------------------------------------------
✓        pos                  Provider of Services (POS) File          DOWNLOAD     CASE_VOLUME
✓        cms_mpop             CMS Medicare Physician & Other...        API          CASE_VOLUME
✗        hospital_compare     Hospital Compare / Care Compare          API          COMPLICATIONS...
...
```

### 4.2 Test connection to POS
```bash
python main.py test-connection pos
```

**Expected output:**
```
🔌 Testing connection to: Provider of Services (POS) File
   Base URL: https://data.cms.gov/provider-characteristics/...
   Type: DOWNLOAD

✓ Collector module loaded successfully
✓ Collector instantiated successfully
✓ All checks passed!
```

### 4.3 Test connection to CMS MPOP
```bash
python main.py test-connection cms_mpop
```

**Expected output:**
```
🔌 Testing connection to: CMS Medicare Physician & Other Practitioners
   Base URL: https://data.cms.gov/provider-summary-by-type-of-service/...
   Type: API

✓ Collector module loaded successfully
✓ Collector instantiated successfully
✓ Connection test passed
✓ All checks passed!
```

---

## Step 5: Run Your First Collection

### 5.1 Collect POS data (Provider of Services)
This will download facility data and identify VA hospitals.

```bash
python main.py collect pos
```

**Expected process:**
1. Downloads data from CMS
2. Validates ~7,000-8,000 facility records
3. Identifies ~150-200 VA hospitals
4. Loads into `facilities` table
5. Takes 1-3 minutes

**Expected output:**
```
🔄 Starting collection for: Provider of Services (POS) File
   Description: CMS Provider of Services file - facility characteristics...
   Type: DOWNLOAD

Collecting data... (this may take a while)

✓ Successfully collected 7,234 rows from pos
  Run ID: 123e4567-e89b-12d3-a456-426614174000
  Completed at: 2025-03-11 15:30:45
```

### 5.2 Verify data loaded
```bash
# Check facilities count
psql -U postgres -d surgical_data -c "SELECT COUNT(*) FROM facilities;"

# Check VA hospitals
psql -U postgres -d surgical_data -c "SELECT is_va, COUNT(*) FROM facilities GROUP BY is_va;"

# Check collection run
psql -U postgres -d surgical_data -c "SELECT * FROM collection_runs ORDER BY started_at DESC LIMIT 1;"
```

**Expected results:**
- Total facilities: ~7,000-8,000
- VA hospitals (is_va=true): ~150-200
- Collection run status: COMPLETED

### 5.3 Check CLI status
```bash
python main.py status
```

**Expected output:**
```
📊 Recent collection runs:

Status   Source                         Started              Records      Duration
------------------------------------------------------------------------------------------
✓        pos                            2025-03-11 15:28     7,234        2.1m
```

---

## 🎯 Optional: Test Second Collector (CMS MPOP)

### Test CMS MPOP collection
This will collect Medicare procedure volumes and payments. **Warning: This is a larger dataset and may take 5-10 minutes.**

```bash
python main.py collect cms_mpop
```

**Expected process:**
1. Fetches data from CMS API with pagination
2. Filters for surgical procedures (CPT 10000-69999)
3. Validates ~40,000-50,000 records
4. Loads practitioners, procedures, and volumes
5. Takes 5-10 minutes

**Expected output:**
```
🔄 Starting collection for: CMS Medicare Physician & Other Practitioners
   Description: Medicare Part B procedure volumes and payments...
   Type: API

Collecting data... (this may take a while)

✓ Successfully collected 45,678 rows from cms_mpop
  Run ID: 456e7890-f12b-34d5-b678-123456789012
  Completed at: 2025-03-11 15:45:30
```

### Verify MPOP data
```bash
# Check practitioners count
psql -U postgres -d surgical_data -c "SELECT COUNT(*) FROM practitioners;"

# Check procedures count
psql -U postgres -d surgical_data -c "SELECT COUNT(*) FROM procedures;"

# Check procedure volumes
psql -U postgres -d surgical_data -c "SELECT COUNT(*) FROM procedure_volumes;"

# Check payer type distribution
psql -U postgres -d surgical_data -c "SELECT payer_type, COUNT(*) FROM procedure_volumes GROUP BY payer_type;"
```

**Expected results:**
- Practitioners: ~25,000-30,000
- Procedures: ~200-300 unique HCPCS codes
- Procedure volumes: ~45,000-50,000 records
- Payer type: All should be 'MEDICARE'

---

## ✅ Verification Checklist

After completing all steps, verify:

- [ ] Dependencies installed (`pip list | findstr surgical-data`)
- [ ] `.env` file configured with DATABASE_URL
- [ ] Database `surgical_data` created
- [ ] 18 tables created (15 main + 2 staging + 1 reference)
- [ ] Reference data populated (`scope_areas`, `payer_types`)
- [ ] CLI commands work (`list-sources`, `status`)
- [ ] POS collector runs successfully
- [ ] Facilities table populated with VA tagging
- [ ] Collection run tracked in database
- [ ] Logs written to `logs/surgical_data.log`

---

## 🔍 Explore the Data

### Query examples

**1. Count facilities by state:**
```sql
psql -U postgres -d surgical_data -c "
SELECT state, COUNT(*) as facility_count
FROM facilities
WHERE state IS NOT NULL
GROUP BY state
ORDER BY facility_count DESC
LIMIT 10;
"
```

**2. List VA hospitals:**
```sql
psql -U postgres -d surgical_data -c "
SELECT facility_name, city, state, bed_count
FROM facilities
WHERE is_va = TRUE
ORDER BY bed_count DESC NULLS LAST
LIMIT 10;
"
```

**3. Top procedures by volume (if MPOP collected):**
```sql
psql -U postgres -d surgical_data -c "
SELECT p.description, SUM(pv.case_count) as total_cases
FROM procedure_volumes pv
JOIN procedures p ON pv.procedure_id = p.procedure_id
GROUP BY p.description
ORDER BY total_cases DESC
LIMIT 10;
"
```

**4. Check collection run history:**
```sql
psql -U postgres -d surgical_data -c "
SELECT
    ds.source_code,
    cr.status,
    cr.started_at,
    cr.records_loaded,
    EXTRACT(EPOCH FROM (cr.completed_at - cr.started_at)) as duration_seconds
FROM collection_runs cr
JOIN data_sources ds ON cr.source_id = ds.source_id
ORDER BY cr.started_at DESC;
"
```

---

## 📊 Check Logs

View the logs to see detailed collection information:

```bash
# View last 50 lines
type logs\surgical_data.log | more

# Or on Windows PowerShell
Get-Content logs\surgical_data.log -Tail 50
```

**What to look for:**
- `collection_started` events
- `collection_completed` with row counts
- Validation statistics
- Any errors or warnings

---

## 🐛 Common Issues and Solutions

### Issue: "ModuleNotFoundError: No module named 'surgical_data'"
**Solution:** Install the package: `pip install -e .`

### Issue: "psycopg.OperationalError: connection refused"
**Solution:** Check PostgreSQL is running and DATABASE_URL in `.env` is correct

### Issue: "relation 'facilities' does not exist"
**Solution:** Run SQL schema scripts in order (Step 3.3)

### Issue: "HTTP 429 Too Many Requests"
**Solution:** Collectors have retry logic. Wait a few minutes and try again.

### Issue: "No data collected from pos"
**Solution:** Check internet connection and CMS API availability at data.cms.gov

---

## 🎉 Success Criteria

You've successfully completed Phase 1 if:

✅ All dependencies installed
✅ Database schema created (18 tables)
✅ POS collector runs and loads facility data
✅ VA hospitals identified (is_va flag set correctly)
✅ Collection runs tracked in database
✅ CLI commands work (`collect`, `status`, `list-sources`)
✅ Logs written to `logs/surgical_data.log`
✅ Optional: CMS MPOP collector runs and loads procedure volumes

---

## 📝 Next Steps

After Phase 1 is complete:

1. **Explore the data** using SQL queries above
2. **Plan Phase 2** implementation:
   - Hospital Compare collector
   - HCRIS collector
   - AHRQ HCUPnet collector
   - data.medicaid.gov collector
3. **Set up automated scheduling** (Windows Task Scheduler)
4. **Create data visualizations** (Tableau/Power BI)
5. **Implement historical backfill** (3 years of data)

---

## 🤝 Need Help?

- Check `README.md` for detailed documentation
- Review `logs/surgical_data.log` for error details
- Check plan file at `C:\Users\ceato\.claude\plans\zany-mixing-karp.md`
- Contact LiveData data engineering team

---

**Happy Data Mining! 🎯**
