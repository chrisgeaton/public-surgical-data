"""
CMS Medicare Outpatient Hospitals by Provider and Service Collector

Extracts outpatient service volumes by APC from the CMS Medicare Outpatient
Hospitals by Provider and Service dataset via the SODA API.

Data Source:
  https://data.cms.gov/provider-summary-by-type-of-service/medicare-outpatient-hospitals/medicare-outpatient-hospitals-by-provider-and-service

Key Fields (raw API):
  Rndrng_Prvdr_CCN   - Hospital CMS Certification Number (join key → facilities.ccn)
  Rndrng_Prvdr_Org_Name
  APC_Cd             - Ambulatory Payment Classification code
  APC_Desc           - APC description
  Bene_Cnt           - Unique Medicare beneficiaries
  Srvcs_Cnt          - Total services (volume)
  Avg_Mdcr_Pymt_Amt  - Average Medicare payment

Coverage: All hospitals (VA and commercial) that bill Medicare outpatient.
Join key: CCN → facilities.ccn
"""

import json
from typing import List, Dict, Any, Optional
from datetime import date
from decimal import Decimal, InvalidOperation

import httpx
from pydantic import BaseModel, Field, field_validator, ValidationError
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from sqlalchemy import text

from surgical_data.core.base_collector import BaseCollector
from surgical_data.database import session_scope
from surgical_data.logger import get_logger
from surgical_data.config import config as app_config

logger = get_logger(__name__)

# is_surgical is managed by the apc_taxonomy collector, which sets it from
# the authoritative CMS OPPS Final Rule Addendum A status indicators (T/S/J1/J2).
# New APC codes inserted here default to False; run apc_taxonomy after
# any cms_outpatient_hospital collection to apply correct surgical flags.
def _is_surgical_apc(description: Optional[str]) -> bool:  # noqa: ARG001
    return False


# ============================================================================
# Pydantic Validation Model
# ============================================================================

class OutpatientRecord(BaseModel):
    """Validation model for a single CMS outpatient hospital record."""

    Rndrng_Prvdr_CCN: str = Field(..., description="Hospital CCN")
    Rndrng_Prvdr_Org_Name: Optional[str] = Field(None)
    Rndrng_Prvdr_City: Optional[str] = Field(None)
    Rndrng_Prvdr_State_Abrvtn: Optional[str] = Field(None)
    Rndrng_Prvdr_Zip5: Optional[str] = Field(None)

    APC_Cd: str = Field(..., description="APC code")
    APC_Desc: Optional[str] = Field(None)

    # CMS outpatient API returns numeric fields as native int/Decimal (not strings).
    # Validators use mode='before' to coerce any input type.
    Bene_Cnt: Optional[int] = Field(None, description="Unique beneficiary count")
    CAPC_Srvcs: int = Field(..., description="Total services (volume)")
    Avg_Tot_Sbmtd_Chrgs: Optional[Decimal] = Field(None)
    Avg_Mdcr_Pymt_Amt: Optional[Decimal] = Field(None)

    @field_validator('Rndrng_Prvdr_CCN')
    @classmethod
    def validate_ccn(cls, v: str) -> str:
        v = str(v).strip()
        if not v:
            raise ValueError("CCN cannot be empty")
        return v.zfill(6)

    @field_validator('APC_Cd')
    @classmethod
    def validate_apc(cls, v: str) -> str:
        v = str(v).strip()
        if not v:
            raise ValueError("APC code cannot be empty")
        return v

    @field_validator('CAPC_Srvcs', mode='before')
    @classmethod
    def validate_services(cls, v) -> int:
        try:
            value = int(float(str(v)))
            if value <= 0:
                raise ValueError("CAPC_Srvcs must be positive")
            return value
        except (ValueError, TypeError):
            raise ValueError(f"Invalid CAPC_Srvcs: {v!r}")

    @field_validator('Bene_Cnt', mode='before')
    @classmethod
    def validate_bene_cnt(cls, v) -> Optional[int]:
        if v is None or v == '':
            return None
        try:
            return int(float(str(v)))
        except (ValueError, TypeError):
            return None

    @field_validator('Avg_Mdcr_Pymt_Amt', 'Avg_Tot_Sbmtd_Chrgs', mode='before')
    @classmethod
    def validate_payment(cls, v) -> Optional[Decimal]:
        if v is None or v == '':
            return None
        try:
            return Decimal(str(v))
        except InvalidOperation:
            return None


# ============================================================================
# Collector
# ============================================================================

class Collector(BaseCollector):
    """CMS Medicare Outpatient Hospitals by Provider and Service collector.

    Loads facility-level service volumes into procedure_volumes, joining
    hospitals to the facilities table via CCN. Covers all Medicare-billing
    outpatient hospitals — VA and commercial.

    Configuration (sources.yaml):
        api_url: SODA API URL for the dataset. Update the dataset UUID each
                 year when CMS publishes new data. Find the current UUID at:
                 https://data.cms.gov/provider-summary-by-type-of-service/
                 medicare-outpatient-hospitals/
                 medicare-outpatient-hospitals-by-provider-and-service
    """

    BATCH_SIZE = 5000
    REQUEST_TIMEOUT = 120.0

    def __init__(self, source_code: Optional[str] = None, run_type: str = "FULL_REFRESH"):
        super().__init__(source_code=source_code or "cms_outpatient_hospital", run_type=run_type)

        source_cfg = app_config.sources.get('sources', {}).get(self.source_code, {})
        self.BASE_URL = source_cfg.get('api_url', '').strip()
        self.reporting_year = source_cfg.get('reporting_year', 2022)

        if not self.BASE_URL:
            raise ValueError(
                f"api_url not set for '{self.source_code}' in config/sources.yaml. "
                "Add the SODA API URL for the current dataset. Find it at: "
                "https://data.cms.gov/provider-summary-by-type-of-service/"
                "medicare-outpatient-hospitals/medicare-outpatient-hospitals-by-provider-and-service"
            )

        self.http_client = httpx.Client(timeout=self.REQUEST_TIMEOUT)

    def __del__(self):
        if hasattr(self, 'http_client'):
            self.http_client.close()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=4, max=15),
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.HTTPError))
    )
    def _fetch_page(self, offset: int, limit: int) -> List[Dict[str, Any]]:
        response = self.http_client.get(
            self.BASE_URL,
            params={"size": limit, "offset": offset}
        )
        response.raise_for_status()
        data = response.json()
        return data if isinstance(data, list) else data.get('data', [])

    def extract(self) -> List[Dict[str, Any]]:
        self.logger.info("extract_started", source="CMS Outpatient Hospitals")

        all_records = []
        offset = 0

        while True:
            try:
                page = self._fetch_page(offset=offset, limit=self.BATCH_SIZE)

                if not page:
                    break

                all_records.extend(page)
                offset += self.BATCH_SIZE

                self.logger.info(
                    "pagination_progress",
                    offset=offset,
                    total_so_far=len(all_records)
                )

                if len(page) < self.BATCH_SIZE:
                    break

            except httpx.HTTPError as e:
                self.logger.error("http_error", error=str(e), offset=offset)
                raise

        self.logger.info("extract_completed", total_records=len(all_records))
        return all_records

    def validate(self, data: List[Dict[str, Any]]) -> List[OutpatientRecord]:
        self.logger.info("validate_started", records=len(data))

        validated = []
        rejected = 0

        for idx, record in enumerate(data):
            try:
                validated.append(OutpatientRecord(**record))
            except ValidationError as e:
                rejected += 1
                if rejected <= 5:
                    self.logger.warning(
                        "validation_failed",
                        record_index=idx,
                        errors=e.errors(),
                        record_sample=str(record)[:200]
                    )

        self.logger.info("validate_completed", validated=len(validated), rejected=rejected)
        return validated

    def transform(self, data: List[OutpatientRecord]) -> Dict[str, Any]:
        self.logger.info("transform_started", records=len(data))

        reporting_period = date(self.reporting_year, 12, 31)
        procedures: Dict[str, dict] = {}
        volume_records: List[dict] = []

        for record in data:
            if record.APC_Cd not in procedures:
                procedures[record.APC_Cd] = {
                    'code_type': 'APC',
                    'code': record.APC_Cd,
                    'description': record.APC_Desc,
                    'is_surgical': _is_surgical_apc(record.APC_Desc),
                }

            avg_pymt = record.Avg_Mdcr_Pymt_Amt
            aggregate_payments = (
                float(avg_pymt) * record.CAPC_Srvcs
                if avg_pymt is not None else None
            )

            volume_records.append({
                'ccn': record.Rndrng_Prvdr_CCN,
                'apc_code': record.APC_Cd,
                'reporting_period': reporting_period,
                'period_type': 'ANNUAL',
                'payer_type': 'MEDICARE',
                'case_count': record.CAPC_Srvcs,
                'unique_patients': record.Bene_Cnt,
                'aggregate_payments': aggregate_payments,
                'scope_area': 'CASE_VOLUME',
            })

        self.logger.info(
            "transform_completed",
            unique_apcs=len(procedures),
            volume_records=len(volume_records)
        )
        return {'procedures': list(procedures.values()), 'volume_records': volume_records}

    def load(self, data: Dict[str, Any]) -> int:
        self.logger.info("load_started")
        total_loaded = 0

        with session_scope() as session:
            # 1. Upsert APC codes into procedures table
            self.logger.info("loading_procedures", count=len(data['procedures']))
            for proc in data['procedures']:
                session.execute(text("""
                    INSERT INTO procedures (code_type, code, description, is_surgical)
                    VALUES (:code_type, :code, :description, :is_surgical)
                    ON CONFLICT (code_type, code) DO UPDATE SET
                        description = EXCLUDED.description
                """), proc)
            session.flush()
            total_loaded += len(data['procedures'])

            # 2. Bulk CCN → facility_id lookup
            ccns = list({r['ccn'] for r in data['volume_records']})
            self.logger.info("building_ccn_lookup", unique_ccns=len(ccns))

            rows = session.execute(
                text("SELECT ccn, facility_id FROM facilities WHERE ccn = ANY(:ccns)"),
                {"ccns": ccns}
            ).fetchall()
            ccn_to_facility_id = {row.ccn: row.facility_id for row in rows}

            matched = sum(1 for r in data['volume_records'] if r['ccn'] in ccn_to_facility_id)
            self.logger.info(
                "ccn_match_results",
                matched=matched,
                unmatched=len(data['volume_records']) - matched,
                match_rate=f"{matched / len(data['volume_records']) * 100:.1f}%" if data['volume_records'] else "0%"
            )

            # 3. Bulk APC code → procedure_id lookup
            apc_codes = list({r['apc_code'] for r in data['volume_records']})
            rows = session.execute(
                text("SELECT code, procedure_id FROM procedures WHERE code_type = 'APC' AND code = ANY(:codes)"),
                {"codes": apc_codes}
            ).fetchall()
            code_to_procedure_id = {row.code: row.procedure_id for row in rows}

            # 4. Insert procedure_volumes (facility-level: practitioner_id = NULL)
            #    Idempotent via idx_proc_volumes_facility_level partial unique index.
            self.logger.info("loading_procedure_volumes", count=len(data['volume_records']))
            volumes_loaded = 0

            for record in data['volume_records']:
                facility_id = ccn_to_facility_id.get(record['ccn'])
                procedure_id = code_to_procedure_id.get(record['apc_code'])

                if not facility_id or not procedure_id:
                    continue

                session.execute(text("""
                    INSERT INTO procedure_volumes (
                        source_id, run_id, facility_id, practitioner_id, procedure_id,
                        reporting_period, period_type, payer_type,
                        case_count, unique_patients, aggregate_payments, scope_area
                    ) VALUES (
                        :source_id, :run_id, :facility_id, NULL, :procedure_id,
                        :reporting_period, :period_type, :payer_type,
                        :case_count, :unique_patients, :aggregate_payments, :scope_area
                    )
                    ON CONFLICT (facility_id, procedure_id, reporting_period, period_type, payer_type, source_id)
                    WHERE practitioner_id IS NULL
                    DO UPDATE SET
                        case_count          = EXCLUDED.case_count,
                        unique_patients     = EXCLUDED.unique_patients,
                        aggregate_payments  = EXCLUDED.aggregate_payments,
                        run_id              = EXCLUDED.run_id
                """), {
                    'source_id': self.source_id,
                    'run_id': self.run_id,
                    'facility_id': facility_id,
                    'procedure_id': procedure_id,
                    'reporting_period': record['reporting_period'],
                    'period_type': record['period_type'],
                    'payer_type': record['payer_type'],
                    'case_count': record['case_count'],
                    'unique_patients': record['unique_patients'],
                    'aggregate_payments': record['aggregate_payments'],
                    'scope_area': record['scope_area'],
                })
                volumes_loaded += 1

            total_loaded += volumes_loaded
            self.logger.info("procedure_volumes_loaded", count=volumes_loaded)

        self.logger.info("load_completed", total_records=total_loaded)
        return total_loaded

    def test_connection(self) -> bool:
        page = self._fetch_page(offset=0, limit=5)
        if page:
            sample = page[0]
            self.logger.info(
                "test_connection_success",
                sample_ccn=sample.get("Rndrng_Prvdr_CCN"),
                sample_apc=sample.get("APC_Cd"),
                available_fields=list(sample.keys())
            )
            return True
        self.logger.warning("test_connection_empty", message="API returned no records")
        return False
