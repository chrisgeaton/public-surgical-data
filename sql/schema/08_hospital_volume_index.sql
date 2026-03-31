-- ============================================================================
-- 08_hospital_volume_index.sql
-- Partial unique index for facility-level procedure volumes.
--
-- The existing idx_proc_volumes_unique includes practitioner_id, but
-- PostgreSQL treats NULL != NULL in unique indexes. Hospital-level data
-- (from inpatient/outpatient datasets) has practitioner_id = NULL, so the
-- existing index provides no deduplication for those rows. This index covers
-- facility-level records specifically.
-- ============================================================================

CREATE UNIQUE INDEX IF NOT EXISTS idx_proc_volumes_facility_level
    ON procedure_volumes (facility_id, procedure_id, reporting_period, period_type, payer_type, source_id)
    WHERE practitioner_id IS NULL;
