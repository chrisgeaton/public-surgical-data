-- ============================================================================
-- 02_staging_tables.sql
-- Staging Layer: Generic JSONB storage for raw extracts and transform queue
-- ============================================================================

-- Create staging schema
CREATE SCHEMA IF NOT EXISTS staging;

-- Generic staging table for raw data (JSONB for flexibility)
CREATE TABLE staging.raw_extracts (
    extract_id BIGSERIAL PRIMARY KEY,
    run_id INTEGER REFERENCES collection_runs(run_id) ON DELETE CASCADE,
    source_id INTEGER REFERENCES data_sources(source_id),
    raw_data JSONB NOT NULL,              -- Flexible storage for heterogeneous schemas
    source_record_id VARCHAR(255),        -- Original record ID from source
    extracted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    validation_status VARCHAR(50) DEFAULT 'PENDING',  -- 'PENDING', 'VALID', 'INVALID'
    validation_errors JSONB,
    processed BOOLEAN DEFAULT FALSE,
    processed_at TIMESTAMP
);

-- Queue for records ready for transformation
CREATE TABLE staging.transform_queue (
    queue_id BIGSERIAL PRIMARY KEY,
    extract_id BIGINT REFERENCES staging.raw_extracts(extract_id) ON DELETE CASCADE,
    run_id INTEGER REFERENCES collection_runs(run_id),
    target_table VARCHAR(100),
    transform_rules JSONB,
    status VARCHAR(50) DEFAULT 'PENDING',
    attempts INTEGER DEFAULT 0,
    last_error TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    processed_at TIMESTAMP
);
