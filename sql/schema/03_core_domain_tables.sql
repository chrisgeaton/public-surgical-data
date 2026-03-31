-- ============================================================================
-- 03_core_domain_tables.sql
-- Core Domain Layer: Clean, normalized tables for surgical data
-- ============================================================================

-- Master facility registry
CREATE TABLE facilities (
    facility_id SERIAL PRIMARY KEY,
    ccn VARCHAR(20) UNIQUE,               -- CMS Certification Number
    npi VARCHAR(20),
    facility_name VARCHAR(255) NOT NULL,
    facility_type VARCHAR(100) NOT NULL,  -- 'VA_MEDICAL_CENTER', 'SHORT_TERM_ACUTE', etc.
    ownership VARCHAR(100),               -- From POS file (for VA tagging)
    address_line1 VARCHAR(255),
    city VARCHAR(100),
    state VARCHAR(2),
    zip_code VARCHAR(10),
    bed_count INTEGER,
    teaching_status VARCHAR(50),
    is_va BOOLEAN DEFAULT FALSE,          -- Derived from POS ownership field
    is_active BOOLEAN DEFAULT TRUE,
    metadata JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Provider registry
CREATE TABLE practitioners (
    practitioner_id SERIAL PRIMARY KEY,
    npi VARCHAR(20) UNIQUE NOT NULL,
    first_name VARCHAR(100),
    last_name VARCHAR(100),
    credential VARCHAR(50),
    specialty VARCHAR(255),
    gender VARCHAR(10),
    is_active BOOLEAN DEFAULT TRUE,
    metadata JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Procedure code master
CREATE TABLE procedures (
    procedure_id SERIAL PRIMARY KEY,
    code_type VARCHAR(20) NOT NULL,       -- 'CPT', 'ICD10PCS', 'HCPCS'
    code VARCHAR(20) NOT NULL,
    description TEXT,
    procedure_category VARCHAR(100),
    surgical_specialty VARCHAR(100),
    is_surgical BOOLEAN DEFAULT TRUE,
    metadata JSONB,
    effective_date DATE,
    termination_date DATE,
    UNIQUE (code_type, code)
);

-- Case volume & mix (Scope: CASE_VOLUME)
CREATE TABLE procedure_volumes (
    volume_id BIGSERIAL PRIMARY KEY,
    source_id INTEGER REFERENCES data_sources(source_id),
    run_id INTEGER REFERENCES collection_runs(run_id),
    facility_id INTEGER REFERENCES facilities(facility_id),
    practitioner_id INTEGER REFERENCES practitioners(practitioner_id),
    procedure_id INTEGER REFERENCES procedures(procedure_id),
    reporting_period DATE NOT NULL,
    period_type VARCHAR(20) NOT NULL,     -- 'MONTHLY', 'QUARTERLY', 'ANNUAL'
    payer_type VARCHAR(50) NOT NULL,      -- 'MEDICARE', 'MEDICAID', 'VA', 'COMMERCIAL'
    case_count INTEGER NOT NULL,
    unique_patients INTEGER,
    aggregate_charges NUMERIC(15,2),
    aggregate_payments NUMERIC(15,2),
    scope_area VARCHAR(50) DEFAULT 'CASE_VOLUME',
    metadata JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- OR efficiency metrics (Scope: OR_UTILIZATION)
CREATE TABLE or_utilization (
    utilization_id BIGSERIAL PRIMARY KEY,
    source_id INTEGER REFERENCES data_sources(source_id),
    run_id INTEGER REFERENCES collection_runs(run_id),
    facility_id INTEGER REFERENCES facilities(facility_id),
    reporting_period DATE NOT NULL,
    period_type VARCHAR(20) NOT NULL,
    total_or_rooms INTEGER,
    staffed_or_rooms INTEGER,
    available_or_hours NUMERIC(10,2),
    utilized_or_hours NUMERIC(10,2),
    utilization_rate NUMERIC(5,2),
    turnover_time_minutes NUMERIC(6,2),
    first_case_on_time_rate NUMERIC(5,2),
    scope_area VARCHAR(50) DEFAULT 'OR_UTILIZATION',
    metadata JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (facility_id, reporting_period, period_type, source_id)
);

-- Outcomes tracking (Scope: COMPLICATIONS)
CREATE TABLE complications (
    complication_id BIGSERIAL PRIMARY KEY,
    source_id INTEGER REFERENCES data_sources(source_id),
    run_id INTEGER REFERENCES collection_runs(run_id),
    facility_id INTEGER REFERENCES facilities(facility_id),
    procedure_id INTEGER REFERENCES procedures(procedure_id),
    reporting_period DATE NOT NULL,
    period_type VARCHAR(20) NOT NULL,
    complication_type VARCHAR(100) NOT NULL,  -- 'SSI', 'MORTALITY', 'READMISSION'
    complication_code VARCHAR(50),
    observed_count INTEGER NOT NULL,
    expected_count NUMERIC(10,2),
    risk_adjusted_rate NUMERIC(5,2),
    national_comparison VARCHAR(50),          -- 'BETTER', 'SAME', 'WORSE'
    scope_area VARCHAR(50) DEFAULT 'COMPLICATIONS',
    metadata JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Cost tracking (Scope: COST)
CREATE TABLE facility_costs (
    cost_id BIGSERIAL PRIMARY KEY,
    source_id INTEGER REFERENCES data_sources(source_id),
    run_id INTEGER REFERENCES collection_runs(run_id),
    facility_id INTEGER REFERENCES facilities(facility_id),
    fiscal_year INTEGER NOT NULL,
    cost_report_period_begin DATE,
    cost_report_period_end DATE,
    cost_center VARCHAR(100),                 -- 'OPERATING_ROOM', 'ANESTHESIA'
    total_costs NUMERIC(15,2),
    total_charges NUMERIC(15,2),
    cost_to_charge_ratio NUMERIC(6,4),
    labor_costs NUMERIC(15,2),
    supply_costs NUMERIC(15,2),
    payer_type VARCHAR(50),
    scope_area VARCHAR(50) DEFAULT 'COST',
    metadata JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (facility_id, fiscal_year, cost_center, payer_type, source_id)
);

-- Staffing metrics (Scope: WORKFORCE)
CREATE TABLE workforce_staffing (
    staffing_id BIGSERIAL PRIMARY KEY,
    source_id INTEGER REFERENCES data_sources(source_id),
    run_id INTEGER REFERENCES collection_runs(run_id),
    facility_id INTEGER REFERENCES facilities(facility_id),
    reporting_period DATE NOT NULL,
    period_type VARCHAR(20) NOT NULL,
    staff_type VARCHAR(100) NOT NULL,         -- 'SURGEON', 'ANESTHESIOLOGIST', 'OR_NURSE'
    fte_count NUMERIC(8,2),
    headcount INTEGER,
    vacancy_rate NUMERIC(5,2),
    turnover_rate NUMERIC(5,2),
    scope_area VARCHAR(50) DEFAULT 'WORKFORCE',
    metadata JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (facility_id, reporting_period, period_type, staff_type, source_id)
);

-- Track transformation from raw to clean
CREATE TABLE data_lineage (
    lineage_id BIGSERIAL PRIMARY KEY,
    source_record_id BIGINT REFERENCES staging.raw_extracts(extract_id),
    target_table VARCHAR(100) NOT NULL,
    target_record_id BIGINT NOT NULL,
    run_id INTEGER REFERENCES collection_runs(run_id),
    transformation_timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
