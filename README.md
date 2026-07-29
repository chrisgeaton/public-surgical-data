# Federal Surgical Data Pipeline

**Role:** Personal project
**Stack:** Python, PostgreSQL, SQLAlchemy 2.0, Pydantic, Click, structlog
**Status:** Phase 1 complete — 1.3M+ records loaded across 10 federal data sources

> No proprietary source code or customer data is included. All data comes from public federal sources.

---

## The Problem

Healthcare analytics companies need benchmark data to put any individual facility in context. How does a VA hospital's case volume compare to similar-complexity facilities? What are average OR costs for a 12-OR community hospital? What quality metrics separate high-performing facilities from the rest?

That data exists — CMS, AHRQ, the VA, and other federal agencies publish surgical volumes, quality measures, cost reports, and workforce data. The problem is that it's fragmented across a dozen sources with different formats, different granularities, and different update cadences. Aggregating it into something queryable requires building infrastructure to collect, validate, transform, and store it — in a way that's repeatable when sources update annually.

---

## My Role

I specced and built the entire pipeline. All data comes from public federal sources — CMS, AHRQ, va.gov, HIFLD.

---

## What I Built

### ETL Framework

A Python ETL framework built on an abstract `BaseCollector` class that enforces a consistent pipeline across all data sources:

```
Extract → Validate → Stage → Transform → Load
```

Each collector inherits from `BaseCollector`. The framework handles structured logging, error handling, collection run tracking, and database operations automatically. Adding a new source means writing one collector class — no infrastructure changes.

### Data Sources (10 Collectors)

| Source | Type | Records | What it covers |
|--------|------|---------|----------------|
| CMS Provider of Services (POS) | Download | 78,785 | Facility master — CCN, bed count, ownership, VA flag |
| CMS MPOP | API | 318,808 | Provider-level procedure volumes by NPI |
| Definitive Healthcare | CSV Export | 78,785 | OR count, EHR system, estimated case volume, IDN affiliation |
| VA Surgical Facilities | va.gov + HIFLD | 102 | VA hospital complexity tiers (1–5), VISN, surgical capability |
| CMS Inpatient (DRG) | API | 209,761 | Hospital-level Medicare discharges by MS-DRG, FY2023 |
| CMS Outpatient (APC) | API | Facility-level | Hospital-level Medicare outpatient by APC, CY2023 |
| Hospital Compare | API | 360,750 | 16 surgical quality measures (PSI-90, HAI, mortality) |
| HCRIS | Download | 4,550 | OR cost center all-payer costs, FY2022 |
| AHRQ HCUPnet | Derived + Excel | 51 states | All-payer surgical discharge estimates by state |
| DRG / APC Taxonomy | CMS Tables | ~634 | Surgical partition, relative weights, geometric mean LOS |

**1.3M+ total records** across procedure volumes, quality metrics, cost data, and facility master.

### VA Hospital Tagging

Automatic identification of VA facilities using POS ownership code `07`, cross-referenced with va.gov and HIFLD geospatial data. 102 known VA surgical facilities tagged with VHA complexity designations (1–5), enabling VA-specific benchmarking as a distinct population from commercial hospitals.

### Data Quality & Lineage

Every collection creates a `collection_runs` record tracking records extracted, validated, loaded, and rejected. Ambiguous records are flagged with structured error logs rather than silently passed through. The schema defines JSONB staging tables intended for an audit-and-replay layer; today each record carries its raw source context in a JSONB metadata column, and populating the dedicated staging tables is a planned next step.

### CLI Interface

```bash
python main.py collect pos                    # Collect CMS facility data
python main.py collect cms_inpatient_hospital # Collect inpatient DRG volumes
python main.py status --detailed              # Show all collector status
python main.py list-sources                   # List available collectors
python main.py test-connection                # Verify database connectivity
```

---

## Architecture

```mermaid
flowchart TD
    A["CLI (Click)\ncollect · status · list-sources · test-connection"] --> B["BaseCollector\nExtract → Validate → Stage → Transform → Load"]
    B --> C["Federal Sources\nCMS APIs · CMS Downloads\nAHRQ · va.gov · HIFLD"]
    B --> D["PostgreSQL\n18-table schema\nFacilities · Volumes · Quality · Costs · Workforce"]
    C --> E["Pydantic Validation\nRecord-level type enforcement\nField constraints + coercion"]
    E --> F["Raw context\nRetained per record\n(JSONB metadata column)"]
    F --> D
    B --> G["Collection Runs\nLineage tracking\nExtracted · Loaded · Rejected counts"]
    G --> D
```

---

## Key Design Decisions

**1. Template method pattern for consistent ETL**
Every collector follows the same pipeline enforced by the abstract base class. All 10 sources have identical error handling, logging, and run tracking behavior. Adding a new source is writing one class — not building new infrastructure.

**2. Raw context preserved for lineage**
Each record keeps its raw source context in a JSONB metadata column, so a transformed row can always be traced back to what the source actually returned. The schema also defines dedicated JSONB staging tables for a fuller replay-without-re-downloading layer; wiring the collectors to populate them is a planned next step rather than something the pipeline does today.

**3. Idempotent upserts throughout**
All loads use `INSERT ... ON CONFLICT DO UPDATE` with natural keys (CCN, NPI, etc.). Safe to re-run any collection without duplication. This matters for annual data refreshes where only a subset of records change.

**4. VA hospitals as a distinct population**
VA facilities require different benchmarking logic than commercial hospitals. The pipeline tags VA facilities at ingestion using ownership codes and geospatial cross-reference — not as a query-time filter. This distinction is structural: VA hospitals don't appear in Medicare inpatient/outpatient datasets because they don't bill Medicare. Treating them as a uniform category with commercial hospitals would produce incorrect benchmarks.

**5. Scope-based data tagging**
Every record is tagged with one of five scope areas: `OR_UTILIZATION`, `CASE_VOLUME`, `COMPLICATIONS`, `COST`, `WORKFORCE`. Enables selective queries by use case without complex joins across the full schema.

**6. Structured logging with context binding**
structlog binds `run_id`, `source`, `collector`, and `record_count` to every log line automatically. Production logs output JSON for machine parsing; development logs are human-readable. 30-day rotation with daily files.

---

## Outcomes

- 1.3M+ records loaded across 10 federal data sources in a unified schema
- VA hospital benchmarking data for 102 surgical facilities with VHA complexity tier tagging
- Facility-level and provider-level surgical volumes (Medicare FFS) queryable for benchmarking
- 360K+ quality and complication records across 16 surgical quality measures
- OR cost center data for 4,550 hospitals from HCRIS cost reports
- All-payer state surgical volume estimates for all 50 states + DC
- Framework extensible to new sources: one collector class, no infrastructure changes

---

## Setup

**Prerequisites:** Python 3.13+, PostgreSQL 17+

```bash
# Install dependencies
pip install -e .

# Configure database
cp .env.example .env  # update DATABASE_URL

# Run schema migrations
psql -U postgres -d surgical_data -f sql/schema/01_metadata_tables.sql
psql -U postgres -d surgical_data -f sql/schema/02_staging_tables.sql
psql -U postgres -d surgical_data -f sql/schema/03_core_domain_tables.sql
psql -U postgres -d surgical_data -f sql/schema/04_reference_tables.sql
psql -U postgres -d surgical_data -f sql/schema/05_indexes.sql

# Run a collector
python main.py collect pos
```

See `SETUP_AND_TESTING.md` for full setup walkthrough and verification steps.
