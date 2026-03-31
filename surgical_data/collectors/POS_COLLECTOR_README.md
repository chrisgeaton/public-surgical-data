# POS (Provider of Services) Collector

## Overview

The POS collector downloads and processes the CMS Provider of Services file to populate the `facilities` table in the surgical data pipeline. This collector is essential for facility master data and VA hospital identification.

## Data Source

- **Source**: CMS Provider of Services File - Hospital & Non-Hospital Facilities
- **URL**: https://data.cms.gov/provider-characteristics/hospitals-and-other-facilities/provider-of-services-file-hospital-non-hospital-facilities
- **Update Frequency**: Quarterly
- **Format**: CSV/JSON via data.cms.gov API

## Key Features

### 1. VA Tagging Logic
The collector identifies VA (Veterans Affairs) hospitals using the ownership control code:
- **Code '07'** = Governmental, Federal = **VA Hospital**
- All other codes = Non-VA facilities

This enables filtering for VA vs. commercial hospital comparisons.

### 2. Field Mapping
Maps CMS POS fields to the `facilities` table schema:

| CMS Field | Facilities Table Field | Required |
|-----------|----------------------|----------|
| PRVDR_NUM / CCN | ccn | Yes |
| PRVDR_NAME | facility_name | Yes |
| GNRL_CNTL_TYPE_CODE | ownership | Yes |
| NPI | npi | No |
| PROVIDER_TYPE_TEXT | facility_type | No |
| ST_ADR | address_line1 | No |
| CITY_NAME | city | No |
| STATE_CD | state | No |
| ZIP_CD | zip_code | No |
| BED_CNT | bed_count | No |

### 3. Facility Type Taxonomy
Standardizes CMS provider types into consistent categories:
- SHORT_TERM_ACUTE
- CRITICAL_ACCESS
- LONG_TERM_CARE
- PSYCHIATRIC
- REHABILITATION
- PEDIATRIC
- GENERAL_HOSPITAL

### 4. Data Validation
Uses Pydantic models to validate:
- CCN format and presence
- Provider name (non-empty)
- Ownership code (required for VA tagging)
- Bed count (must be >= 0 if provided)
- State code (2-character format)

### 5. Upsert Logic
Uses PostgreSQL `ON CONFLICT DO UPDATE` to:
- Insert new facilities
- Update existing facilities by CCN
- Merge metadata fields
- Track update timestamps

## ETL Pipeline Stages

### Extract
```python
def extract(self) -> pd.DataFrame
```
- Downloads from CMS data.cms.gov API with pagination
- Falls back to CSV export if API fails
- Handles large datasets (10,000+ records)
- Logs progress at each pagination step

### Validate
```python
def validate(self, data: pd.DataFrame) -> List[POSRecord]
```
- Normalizes field names from CMS to internal schema
- Validates each record with Pydantic POSRecord model
- Rejects records missing required fields (CCN, provider_name, ownership_control)
- Logs validation statistics (accepted/rejected counts)

### Transform
```python
def transform(self, data: List[POSRecord]) -> List[Dict[str, Any]]
```
- Maps POS fields to facilities table columns
- Applies VA tagging logic (ownership == '07')
- Standardizes facility types
- Adds metadata (source, run_id, extraction timestamp)
- Logs VA facility count and percentage

### Load
```python
def load(self, data: List[Dict[str, Any]]) -> int
```
- Batch inserts (1,000 records per batch)
- Uses UPSERT on CCN conflict
- Updates existing records with latest data
- Returns total records loaded

## Usage

### Command Line
```bash
# Run full collection
python main.py collect pos

# Test connection without collecting
python main.py test-connection pos

# Check collection status
python main.py status
```

### Programmatic
```python
from surgical_data.collectors.pos import Collector

# Initialize collector
collector = Collector(source_code="pos", run_type="FULL_REFRESH")

# Run full ETL pipeline
rows_loaded = collector.collect()

print(f"Loaded {rows_loaded} facilities")
print(f"Run ID: {collector.run_id}")
```

### Test Validation Logic
```bash
# Run test suite
python test_pos_collector.py
```

## Expected Output

### Successful Run
```
🔄 Starting collection for: Provider of Services (POS) File
   Description: CMS Provider of Services file - facility characteristics including ownership for VA tagging
   Type: DOWNLOAD

Collecting data... (this may take a while)

✓ Successfully collected 7,500 rows from pos
  Run ID: 123
  Completed at: 2026-03-11 14:30:00
```

### Statistics
A typical POS collection yields:
- **~7,000-8,000 facilities** (all Medicare-certified providers)
- **~150-200 VA hospitals** (ownership code '07')
- **~2-3% rejection rate** (missing required fields)
- **Collection time**: 2-5 minutes depending on network

## Data Quality

### Validation Rules
1. **CCN Required**: Every facility must have a valid CCN
2. **Name Required**: Facility name cannot be empty
3. **Ownership Required**: Needed for VA tagging
4. **Bed Count**: Must be non-negative integer if provided
5. **State Code**: Must be 2-character code if provided

### Rejection Reasons
Records are rejected if they fail validation:
- Missing CCN
- Missing provider name
- Missing ownership code
- Invalid bed count (negative)
- Malformed state code

### Quality Checks
The collector logs:
- Total records extracted
- Validation pass/fail counts
- Rejection rate percentage
- VA facility count and percentage
- Field normalization mappings

## Database Schema

### Facilities Table
```sql
CREATE TABLE facilities (
    facility_id SERIAL PRIMARY KEY,
    ccn VARCHAR(20) UNIQUE,               -- CMS Certification Number
    npi VARCHAR(20),
    facility_name VARCHAR(255) NOT NULL,
    facility_type VARCHAR(100) NOT NULL,
    ownership VARCHAR(100),               -- From POS file
    address_line1 VARCHAR(255),
    city VARCHAR(100),
    state VARCHAR(2),
    zip_code VARCHAR(10),
    bed_count INTEGER,
    teaching_status VARCHAR(50),
    is_va BOOLEAN DEFAULT FALSE,          -- Derived from ownership field
    is_active BOOLEAN DEFAULT TRUE,
    metadata JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

## Dependencies

- **httpx**: HTTP client for API requests
- **pandas**: Data manipulation and CSV parsing
- **pydantic**: Data validation
- **sqlalchemy**: Database ORM and SQL execution

## Configuration

### sources.yaml
```yaml
pos:
  name: "Provider of Services (POS) File"
  enabled: true
  source_type: "DOWNLOAD"
  base_url: "https://data.cms.gov/provider-characteristics/hospitals-and-other-facilities/provider-of-services-file-hospital-non-hospital-facilities"
  description: "CMS Provider of Services file - facility characteristics including ownership for VA tagging"
  scopes: ["CASE_VOLUME"]
  update_frequency: "QUARTERLY"
  notes: "Used for VA vs commercial tagging via ownership field (code 07 = VA)"
```

## Troubleshooting

### API Endpoint Not Found
If the API endpoint returns 404:
- The collector automatically falls back to CSV export
- Check CMS data.cms.gov for dataset ID changes
- Update `BASE_URL` in pos.py if needed

### Validation Errors
If many records are rejected:
- Check field name mappings in `FIELD_MAPPING`
- Review CMS field name changes
- Examine first few error logs for patterns

### Network Timeouts
For large datasets:
- Timeout is set to 120 seconds (API) and 300 seconds (CSV)
- Pagination handles large datasets automatically
- Check network connectivity to data.cms.gov

### Database Errors
If load fails:
- Verify DATABASE_URL in .env
- Check facilities table exists (run migrations)
- Ensure CCN unique constraint is not violated
- Check metadata JSONB serialization

## Future Enhancements

1. **Incremental Updates**: Track last update timestamp for delta loads
2. **Geographic Enrichment**: Add county, MSA, CBSA from ZIP codes
3. **System Membership**: Link facilities to health systems
4. **Quality Ratings**: Join with Hospital Compare quality data
5. **Historical Tracking**: Archive facility changes over time

## References

- [CMS Provider Data Catalog](https://data.cms.gov/provider-data/)
- [Data.CMS.gov API Documentation](https://data.cms.gov/api-docs)
- [Provider of Services File on Data.Gov](https://catalog.data.gov/dataset/provider-of-services-file-hospital-non-hospital-facilities-f216f)
- [CMS Provider Characteristics Data](https://data.cms.gov/provider-characteristics/hospitals-and-other-facilities)

## Ownership Codes Reference

| Code | Description | VA Status |
|------|-------------|-----------|
| 01 | Voluntary Nonprofit, Church | Non-VA |
| 02 | Voluntary Nonprofit, Other | Non-VA |
| 03 | Proprietary, Individual | Non-VA |
| 04 | Proprietary, Corporation | Non-VA |
| 05 | Proprietary, Partnership | Non-VA |
| 06 | Proprietary, Other | Non-VA |
| **07** | **Governmental, Federal** | **VA** |
| 08 | Governmental, City-County | Non-VA |
| 09 | Governmental, County | Non-VA |
| 10 | Governmental, State | Non-VA |
| 11 | Governmental, Hospital District | Non-VA |
| 12 | Governmental, City | Non-VA |
| 13 | Governmental, Other | Non-VA |

---

**Last Updated**: 2026-03-11
**Collector Version**: 1.0
**Maintainer**: Surgical Data Pipeline Team
