-- ============================================================================
-- 04_reference_tables.sql
-- Reference Tables: Master lists for scope areas and payer types
-- ============================================================================

-- Master list of tracking scopes
CREATE TABLE scope_areas (
    scope_code VARCHAR(50) PRIMARY KEY,
    scope_name VARCHAR(255) NOT NULL,
    description TEXT,
    sort_order INTEGER
);

INSERT INTO scope_areas VALUES
    ('OR_UTILIZATION', 'OR Utilization & Efficiency', 'OR usage, turnover times', 1),
    ('CASE_VOLUME', 'Case Volume & Mix', 'Procedure volumes, case mix', 2),
    ('COMPLICATIONS', 'Complications & Outcomes', 'Surgical outcomes, readmissions', 3),
    ('COST', 'Cost & Reimbursement', 'Costs, charges, payments', 4),
    ('WORKFORCE', 'Workforce & Staffing', 'Staffing levels, FTEs, turnover', 5);

-- Standard payer categories
CREATE TABLE payer_types (
    payer_code VARCHAR(50) PRIMARY KEY,
    payer_name VARCHAR(255) NOT NULL,
    description TEXT
);

INSERT INTO payer_types VALUES
    ('MEDICARE', 'Medicare', 'Traditional Medicare Fee-for-Service'),
    ('MEDICAID', 'Medicaid', 'State Medicaid programs'),
    ('VA', 'Veterans Affairs', 'VA health system'),
    ('COMMERCIAL', 'Commercial Insurance', 'Private insurance plans'),
    ('ALL', 'All Payers', 'Aggregate across all payer types');
