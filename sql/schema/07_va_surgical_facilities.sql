-- ============================================================================
-- 07_va_surgical_facilities.sql
-- Reference table for VA surgical hospitals with official VHA complexity
-- designations and HIFLD station numbers.
--
-- Sources:
--   va.gov/health/surgery/  → surgical complexity designation
--   HIFLD ArcGIS API        → VA station numbers, full names, addresses
-- ============================================================================

-- Add VA station number to main facilities table for cross-reference
ALTER TABLE facilities
    ADD COLUMN IF NOT EXISTS va_station_number VARCHAR(10);

CREATE UNIQUE INDEX IF NOT EXISTS idx_facilities_va_station
    ON facilities(va_station_number)
    WHERE va_station_number IS NOT NULL;

-- VA surgical reference table
CREATE TABLE IF NOT EXISTS va_surgical_facilities (
    va_facility_id          SERIAL PRIMARY KEY,

    -- Station number is the authoritative VA identifier
    station_number          VARCHAR(10) UNIQUE NOT NULL,
    facility_name           VARCHAR(255) NOT NULL,

    -- Location
    city                    VARCHAR(100),
    state                   VARCHAR(2),
    address                 VARCHAR(255),
    zip_code                VARCHAR(10),
    lat                     NUMERIC(10, 6),
    lon                     NUMERIC(10, 6),

    -- VHA organization
    visn                    INTEGER,        -- VA Integrated Service Network (1-23)

    -- Surgical designation from va.gov/health/surgery/
    -- Full value from the page: "Inpatient Complex", "APC Advanced", etc.
    surgical_complexity     VARCHAR(100),

    -- INPATIENT or APC (Ambulatory Procedure Center)
    complexity_category     VARCHAR(20),

    -- True if hospital performs inpatient surgery
    is_inpatient_surgical   BOOLEAN DEFAULT FALSE,

    -- Complexity tier for peer benchmarking (1=Complex ... 5=APC Basic)
    complexity_tier         INTEGER,

    -- Link back to main facilities table (best-effort match)
    facility_id             INTEGER REFERENCES facilities(facility_id),

    -- Source tracking
    source_run_id           INTEGER REFERENCES collection_runs(run_id),

    metadata                JSONB,
    created_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Indexes for common query patterns
CREATE INDEX IF NOT EXISTS idx_va_surgical_visn
    ON va_surgical_facilities(visn);

CREATE INDEX IF NOT EXISTS idx_va_surgical_complexity
    ON va_surgical_facilities(surgical_complexity);

CREATE INDEX IF NOT EXISTS idx_va_surgical_tier
    ON va_surgical_facilities(complexity_tier);

CREATE INDEX IF NOT EXISTS idx_va_surgical_state
    ON va_surgical_facilities(state);

CREATE INDEX IF NOT EXISTS idx_va_surgical_facility_id
    ON va_surgical_facilities(facility_id);
