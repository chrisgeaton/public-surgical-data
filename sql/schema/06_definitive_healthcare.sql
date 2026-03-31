-- ============================================================================
-- 06_definitive_healthcare.sql
-- Adds Definitive Healthcare enrichment columns to the facilities table
-- Run this after 03_core_domain_tables.sql is already applied
-- ============================================================================

-- Core perioperative field: number of operating rooms
ALTER TABLE facilities
    ADD COLUMN IF NOT EXISTS or_count INTEGER,

-- EHR/EMR system (Epic, MEDITECH, Cerner, etc.) - critical for integration targeting
    ADD COLUMN IF NOT EXISTS ehr_system VARCHAR(100),

-- IDN/health system affiliation
    ADD COLUMN IF NOT EXISTS idn VARCHAR(255),
    ADD COLUMN IF NOT EXISTS idn_parent VARCHAR(255),

-- Surgical volume estimate from DH
    ADD COLUMN IF NOT EXISTS estimated_annual_surgeries INTEGER,

-- Licensed beds (separate from staffed beds already in bed_count)
    ADD COLUMN IF NOT EXISTS licensed_bed_count INTEGER,

-- Definitive Healthcare's own facility identifier for future lookups
    ADD COLUMN IF NOT EXISTS dh_facility_id VARCHAR(50);

-- Index OR count for benchmark cohort queries
CREATE INDEX IF NOT EXISTS idx_facilities_or_count ON facilities(or_count);

-- Index DH ID for upsert lookups
CREATE UNIQUE INDEX IF NOT EXISTS idx_facilities_dh_id ON facilities(dh_facility_id)
    WHERE dh_facility_id IS NOT NULL;

-- Index EHR system for sales/integration filtering
CREATE INDEX IF NOT EXISTS idx_facilities_ehr_system ON facilities(ehr_system);

-- Index IDN parent for health system grouping
CREATE INDEX IF NOT EXISTS idx_facilities_idn_parent ON facilities(idn_parent);
