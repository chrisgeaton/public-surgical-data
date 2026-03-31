-- ============================================================================
-- 05_indexes.sql
-- Index Definitions: Performance optimization for all tables
-- ============================================================================

-- ============================================================================
-- Metadata Layer Indexes
-- ============================================================================

-- data_sources
CREATE INDEX idx_data_sources_code ON data_sources(source_code);

-- collection_runs
CREATE INDEX idx_collection_runs_source ON collection_runs(source_id);
CREATE INDEX idx_collection_runs_started ON collection_runs(started_at DESC);

-- data_quality_results
CREATE INDEX idx_dq_results_run ON data_quality_results(run_id);

-- ============================================================================
-- Staging Layer Indexes
-- ============================================================================

-- staging.raw_extracts
CREATE INDEX idx_raw_extracts_run ON staging.raw_extracts(run_id);
CREATE INDEX idx_raw_extracts_source ON staging.raw_extracts(source_id);
CREATE INDEX idx_raw_extracts_processed ON staging.raw_extracts(processed) WHERE NOT processed;
CREATE INDEX idx_raw_extracts_data ON staging.raw_extracts USING gin(raw_data);

-- staging.transform_queue
CREATE INDEX idx_transform_queue_status ON staging.transform_queue(status);

-- ============================================================================
-- Core Domain Layer Indexes
-- ============================================================================

-- facilities
CREATE INDEX idx_facilities_ccn ON facilities(ccn);
CREATE INDEX idx_facilities_state ON facilities(state);
CREATE INDEX idx_facilities_type ON facilities(facility_type);
CREATE INDEX idx_facilities_is_va ON facilities(is_va);

-- practitioners
CREATE INDEX idx_practitioners_npi ON practitioners(npi);
CREATE INDEX idx_practitioners_specialty ON practitioners(specialty);

-- procedures
CREATE INDEX idx_procedures_code ON procedures(code);
CREATE INDEX idx_procedures_specialty ON procedures(surgical_specialty);

-- procedure_volumes
CREATE INDEX idx_proc_volumes_facility ON procedure_volumes(facility_id);
CREATE INDEX idx_proc_volumes_procedure ON procedure_volumes(procedure_id);
CREATE INDEX idx_proc_volumes_period ON procedure_volumes(reporting_period);
CREATE INDEX idx_proc_volumes_payer ON procedure_volumes(payer_type);
CREATE UNIQUE INDEX idx_proc_volumes_unique ON procedure_volumes(
    facility_id, practitioner_id, procedure_id, reporting_period, period_type, payer_type, source_id
);

-- or_utilization
CREATE INDEX idx_or_util_facility ON or_utilization(facility_id);
CREATE INDEX idx_or_util_period ON or_utilization(reporting_period);

-- complications
CREATE INDEX idx_complications_facility ON complications(facility_id);
CREATE INDEX idx_complications_type ON complications(complication_type);
CREATE INDEX idx_complications_period ON complications(reporting_period);

-- facility_costs
CREATE INDEX idx_facility_costs_facility ON facility_costs(facility_id);
CREATE INDEX idx_facility_costs_year ON facility_costs(fiscal_year);
CREATE INDEX idx_facility_costs_center ON facility_costs(cost_center);

-- workforce_staffing
CREATE INDEX idx_workforce_facility ON workforce_staffing(facility_id);
CREATE INDEX idx_workforce_type ON workforce_staffing(staff_type);

-- data_lineage
CREATE INDEX idx_lineage_source ON data_lineage(source_record_id);
CREATE INDEX idx_lineage_target ON data_lineage(target_table, target_record_id);
