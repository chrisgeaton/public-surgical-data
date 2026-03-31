"""
CMS Medicare Inpatient Hospitals by Provider and Service Collector

Extracts inpatient discharge volumes by DRG from the CMS Medicare Inpatient
Hospitals by Provider and Service dataset via the SODA API.

Data Source:
  https://data.cms.gov/provider-summary-by-type-of-service/medicare-inpatient-hospitals/medicare-inpatient-hospitals-by-provider-and-service

Key Fields (raw API):
  Rndrng_Prvdr_CCN   - Hospital CMS Certification Number (join key → facilities.ccn)
  Rndrng_Prvdr_Org_Name
  DRG_Cd             - MS-DRG code
  DRG_Desc           - MS-DRG description
  Tot_Dschrgs        - Total discharges (volume)
  Avg_Mdcr_Pymt_Amt  - Average Medicare payment

Coverage: All hospitals (VA and commercial) that bill Medicare inpatient.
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

# is_surgical is managed by the drg_taxonomy collector, which sets it from
# the authoritative CMS IPPS Final Rule Table 5 partition (SURG/MED).
# New DRG codes inserted here default to False; run drg_taxonomy after
# any cms_inpatient_hospital collection to apply correct surgical flags.
def _is_surgical_drg(description: Optional[str]) -> bool:  # noqa: ARG001
    return False


# ============================================================================
# Pydantic Validation Model
# ============================================================================

class InpatientRecord(BaseModel):
    """Validation model for a single CMS inpatient hospital record."""

    Rndrng_Prvdr_CCN: str = Field(..., description="Hospital CCN")
    Rndrng_Prvdr_Org_Name: Optional[str] = Field(None)
    Rndrng_Prvdr_City: Optional[str] = Field(None)
    Rndrng_Prvdr_State_Abrvtn: Optional[str] = Field(None)
    Rndrng_Prvdr_Zip5: Optional[str] = Field(None)

    DRG_Cd: str = Field(..., description="MS-DRG code")
    DRG_Desc: Optional[str] = Field(None)

    # CMS API returns numeric fields inconsistently (str or Decimal); mode='before' handles both.
    Tot_Dschrgs: int = Field(..., description="Total discharges")
    Avg_Submtd_Cvrd_Chrg: Optional[Decimal] = Field(None)
    Avg_Tot_Pymt_Amt: Optional[Decimal] = Field(None)
    Avg_Mdcr_Pymt_Amt: Optional[Decimal] = Field(None)

    @field_validator('Rndrng_Prvdr_CCN')
    @classmethod
    def validate_ccn(cls, v: str) -> str:
        v = str(v).strip()
        if not v:
            raise ValueError("CCN cannot be empty")
        return v.zfill(6)  # Normalize to 6-digit left-padded string

    @field_validator('DRG_Cd')
    @classmethod
    def validate_drg(cls, v: str) -> str:
        v = str(v).strip()
        if not v:
            raise ValueError("DRG code cannot be empty")
        return v

    @field_validator('Tot_Dschrgs', mode='before')
    @classmethod
    def validate_discharges(cls, v) -> int:
        try:
            value = int(float(str(v)))
            if value <= 0:
                raise ValueError("Tot_Dschrgs must be positive")
            return value
        except (ValueError, TypeError):
            raise ValueError(f"Invalid Tot_Dschrgs: {v!r}")

    @field_validator('Avg_Mdcr_Pymt_Amt', 'Avg_Tot_Pymt_Amt', 'Avg_Submtd_Cvrd_Chrg', mode='before')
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
    """CMS Medicare Inpatient Hospitals by Provider and Service collector.

    Loads facility-level discharge volumes into procedure_volumes, joining
    hospitals to the facilities table via CCN. Covers all Medicare-billing
    inpatient hospitals — VA and commercial.

    Configuration (sources.yaml):
        api_url: SODA API URL for the dataset. Update the dataset UUID each
                 year when CMS publishes new data. Find the current UUID at:
                 https://data.cms.gov/provider-summary-by-type-of-service/
                 medicare-inpatient-hospitals/
                 medicare-inpatient-hospitals-by-provider-and-service
    """

    BATCH_SIZE = 5000
    REQUEST_TIMEOUT = 120.0

    def __init__(self, source_code: Optional[str] = None, run_type: str = "FULL_REFRESH"):
        super().__init__(source_code=source_code or "cms_inpatient_hospital", run_type=run_type)

        source_cfg = app_config.sources.get('sources', {}).get(self.source_code, {})
        self.BASE_URL = source_cfg.get('api_url', '').strip()
        self.reporting_year = source_cfg.get('reporting_year', 2022)

        if not self.BASE_URL:
            raise ValueError(
                f"api_url not set for '{self.source_code}' in config/sources.yaml. "
                "Add the SODA API URL for the current dataset. Find it at: "
                "https://data.cms.gov/provider-summary-by-type-of-service/"
                "medicare-inpatient-hospitals/medicare-inpatient-hospitals-by-provider-and-service"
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
        self.logger.info("extract_started", source="CMS Inpatient Hospitals")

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

    def validate(self, data: List[Dict[str, Any]]) -> List[InpatientRecord]:
        self.logger.info("validate_started", records=len(data))

        validated = []
        rejected = 0

        for idx, record in enumerate(data):
            try:
                validated.append(InpatientRecord(**record))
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

    def transform(self, data: List[InpatientRecord]) -> Dict[str, Any]:
        self.logger.info("transform_started", records=len(data))

        reporting_period = date(self.reporting_year, 12, 31)
        procedures: Dict[str, dict] = {}
        volume_records: List[dict] = []

        for record in data:
            if record.DRG_Cd not in procedures:
                procedures[record.DRG_Cd] = {
                    'code_type': 'DRG',
                    'code': record.DRG_Cd,
                    'description': record.DRG_Desc,
                    'is_surgical': _is_surgical_drg(record.DRG_Desc),
                }

            avg_pymt = record.Avg_Mdcr_Pymt_Amt or record.Avg_Tot_Pymt_Amt
            aggregate_payments = (
                float(avg_pymt) * record.Tot_Dschrgs
                if avg_pymt is not None else None
            )

            volume_records.append({
                'ccn': record.Rndrng_Prvdr_CCN,
                'drg_code': record.DRG_Cd,
                'reporting_period': reporting_period,
                'period_type': 'ANNUAL',
                'payer_type': 'MEDICARE',
                'case_count': record.Tot_Dschrgs,
                'aggregate_payments': aggregate_payments,
                'scope_area': 'CASE_VOLUME',
            })

        self.logger.info(
            "transform_completed",
            unique_drgs=len(procedures),
            volume_records=len(volume_records)
        )
        return {'procedures': list(procedures.values()), 'volume_records': volume_records}

    def load(self, data: Dict[str, Any]) -> int:
        self.logger.info("load_started")
        total_loaded = 0

        with session_scope() as session:
            # 1. Upsert DRG codes into procedures table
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

            # 3. Bulk DRG code → procedure_id lookup
            drg_codes = list({r['drg_code'] for r in data['volume_records']})
            rows = session.execute(
                text("SELECT code, procedure_id FROM procedures WHERE code_type = 'DRG' AND code = ANY(:codes)"),
                {"codes": drg_codes}
            ).fetchall()
            code_to_procedure_id = {row.code: row.procedure_id for row in rows}

            # 4. Insert procedure_volumes (facility-level: practitioner_id = NULL)
            #    Idempotent via idx_proc_volumes_facility_level partial unique index.
            self.logger.info("loading_procedure_volumes", count=len(data['volume_records']))
            volumes_loaded = 0

            for record in data['volume_records']:
                facility_id = ccn_to_facility_id.get(record['ccn'])
                procedure_id = code_to_procedure_id.get(record['drg_code'])

                if not facility_id or not procedure_id:
                    continue

                session.execute(text("""
                    INSERT INTO procedure_volumes (
                        source_id, run_id, facility_id, practitioner_id, procedure_id,
                        reporting_period, period_type, payer_type,
                        case_count, aggregate_payments, scope_area
                    ) VALUES (
                        :source_id, :run_id, :facility_id, NULL, :procedure_id,
                        :reporting_period, :period_type, :payer_type,
                        :case_count, :aggregate_payments, :scope_area
                    )
                    ON CONFLICT (facility_id, procedure_id, reporting_period, period_type, payer_type, source_id)
                    WHERE practitioner_id IS NULL
                    DO UPDATE SET
                        case_count          = EXCLUDED.case_count,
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
                sample_drg=sample.get("DRG_Cd"),
                available_fields=list(sample.keys())
            )
            return True
        self.logger.warning("test_connection_empty", message="API returned no records")
        return False
