-- ============================================================================
-- 01_metadata_tables.sql
-- Metadata Layer: Track data sources, collection runs, and data quality
-- ============================================================================

-- Data sources registry
CREATE TABLE data_sources (
    source_id SERIAL PRIMARY KEY,
    source_code VARCHAR(50) UNIQUE NOT NULL,  -- e.g., 'CMS_MPOP', 'HCRIS'
    source_name VARCHAR(255) NOT NULL,
    source_type VARCHAR(50) NOT NULL,         -- 'API', 'DOWNLOAD', 'FTP'
    base_url TEXT,
    description TEXT,
    update_frequency VARCHAR(50),             -- 'MONTHLY', 'QUARTERLY', 'ANNUAL'
    is_active BOOLEAN DEFAULT TRUE,
    metadata JSONB,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Many-to-many mapping of sources to scope areas
CREATE TABLE data_source_scopes (
    source_id INTEGER REFERENCES data_sources(source_id),
    scope_area VARCHAR(100) NOT NULL,  -- 'OR_UTILIZATION', 'CASE_VOLUME', etc.
    is_primary BOOLEAN DEFAULT FALSE,
    PRIMARY KEY (source_id, scope_area)
);

-- Track every ETL execution
CREATE TABLE collection_runs (
    run_id SERIAL PRIMARY KEY,
    source_id INTEGER REFERENCES data_sources(source_id),
    run_type VARCHAR(50) NOT NULL,         -- 'FULL_REFRESH', 'INCREMENTAL'
    status VARCHAR(50) NOT NULL,           -- 'STARTED', 'RUNNING', 'COMPLETED', 'FAILED'
    started_at TIMESTAMP NOT NULL,
    completed_at TIMESTAMP,
    records_extracted INTEGER,
    records_staged INTEGER,
    records_loaded INTEGER,
    records_rejected INTEGER,
    error_message TEXT,
    metadata JSONB,
    created_by VARCHAR(100)
);

-- Catalog of data quality rules
CREATE TABLE data_quality_checks (
    check_id SERIAL PRIMARY KEY,
    check_code VARCHAR(100) UNIQUE NOT NULL,
    check_name VARCHAR(255) NOT NULL,
    check_type VARCHAR(50) NOT NULL,       -- 'COMPLETENESS', 'VALIDITY', 'CONSISTENCY'
    severity VARCHAR(20) NOT NULL,         -- 'CRITICAL', 'WARNING', 'INFO'
    description TEXT,
    sql_query TEXT,
    threshold_value NUMERIC,
    is_active BOOLEAN DEFAULT TRUE,
    applies_to_sources INTEGER[]           -- Array of source_ids
);

-- Data quality check results per run
CREATE TABLE data_quality_results (
    result_id SERIAL PRIMARY KEY,
    run_id INTEGER REFERENCES collection_runs(run_id) ON DELETE CASCADE,
    check_id INTEGER REFERENCES data_quality_checks(check_id),
    passed BOOLEAN NOT NULL,
    records_checked INTEGER,
    records_failed INTEGER,
    failure_rate NUMERIC(5,2),
    result_details JSONB,
    checked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
