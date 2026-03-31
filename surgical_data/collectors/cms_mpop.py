"""
CMS MPOP (Medicare Physician & Other Practitioners) Collector

Extracts procedure volume and payment data from the CMS Medicare Physician &
Other Practitioners by Provider and Service dataset via the SODA API.

Data Source: https://data.cms.gov/provider-summary-by-type-of-service/medicare-physician-other-practitioners/medicare-physician-other-practitioners-by-provider-and-service

Key Features:
- Filters for surgical CPT codes (10000-69999)
- Paginated extraction from SODA API
- Maps to practitioners, procedures, and procedure_volumes tables
- Includes retry logic for rate limiting
"""

from typing import List, Dict, Any, Optional
from datetime import datetime, date
from decimal import Decimal
import httpx
from pydantic import BaseModel, Field, field_validator, ValidationError
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from surgical_data.core.base_collector import BaseCollector
from surgical_data.database import session_scope
from surgical_data.logger import get_logger

logger = get_logger(__name__)


# ============================================================================
# Pydantic Validation Models
# ============================================================================

class MPOPRecord(BaseModel):
    """Validation model for CMS MPOP raw data records."""

    # Provider identifiers
    Rndrng_NPI: str = Field(..., description="Rendering provider NPI", alias="Rndrng_NPI")
    Rndrng_Prvdr_Last_Org_Name: Optional[str] = Field(None, description="Provider last name or organization")
    Rndrng_Prvdr_First_Name: Optional[str] = Field(None, description="Provider first name")
    Rndrng_Prvdr_Crdntls: Optional[str] = Field(None, description="Provider credentials")
    Rndrng_Prvdr_Type: Optional[str] = Field(None, description="Provider type/specialty")

    # Procedure code
    HCPCS_Cd: str = Field(..., description="HCPCS/CPT procedure code")
    HCPCS_Desc: Optional[str] = Field(None, description="Procedure description")

    # Volume metrics
    Tot_Srvcs: str = Field(..., description="Total services performed")
    Tot_Benes: str = Field(..., description="Total unique beneficiaries")

    # Payment metrics
    Avg_Mdcr_Pymt_Amt: str = Field(..., description="Average Medicare payment amount")

    class Config:
        populate_by_name = True

    @field_validator('Rndrng_NPI')
    @classmethod
    def validate_npi(cls, v: str) -> str:
        """Validate NPI is 10 digits."""
        v = str(v).strip()
        if not v.isdigit() or len(v) != 10:
            raise ValueError(f"NPI must be 10 digits, got: {v}")
        return v

    @field_validator('HCPCS_Cd')
    @classmethod
    def validate_hcpcs(cls, v: str) -> str:
        """Validate HCPCS code is not empty."""
        v = str(v).strip()
        if not v:
            raise ValueError("HCPCS code cannot be empty")
        return v

    @field_validator('Tot_Srvcs', 'Tot_Benes')
    @classmethod
    def validate_positive_integer(cls, v: str, info) -> int:
        """Validate and convert to positive integer."""
        try:
            value = int(float(v))
            if value <= 0:
                raise ValueError(f"{info.field_name} must be positive")
            return value
        except (ValueError, TypeError):
            raise ValueError(f"{info.field_name} must be a valid positive integer")

    @field_validator('Avg_Mdcr_Pymt_Amt')
    @classmethod
    def validate_payment(cls, v: str) -> Decimal:
        """Validate and convert payment to non-negative decimal."""
        try:
            value = Decimal(str(v))
            if value < 0:
                raise ValueError("Payment amount cannot be negative")
            return value
        except (ValueError, TypeError):
            raise ValueError("Payment amount must be a valid decimal")


# ============================================================================
# Main Collector Class
# ============================================================================

class Collector(BaseCollector):
    """CMS MPOP data collector."""

    # CMS Data API configuration
    # Dataset: Medicare Physician & Other Practitioners by Provider and Service (2023 data)
    BASE_URL = "https://data.cms.gov/data-api/v1/dataset/92396110-2aed-4d63-a6a2-5d6207d46a29/data"
    BATCH_SIZE = 1000

    # Surgical CPT code range (10000-69999)
    SURGICAL_CPT_MIN = "10000"
    SURGICAL_CPT_MAX = "70000"

    # Timeout configuration
    REQUEST_TIMEOUT = 60.0

    def __init__(self, source_code: Optional[str] = None, run_type: str = "FULL_REFRESH"):
        """Initialize CMS MPOP collector.

        Args:
            source_code: Source identifier (defaults to 'cms_mpop')
            run_type: Type of collection run
        """
        super().__init__(source_code=source_code or "cms_mpop", run_type=run_type)
        self.http_client = httpx.Client(timeout=self.REQUEST_TIMEOUT)

    def __del__(self):
        """Clean up HTTP client."""
        if hasattr(self, 'http_client'):
            self.http_client.close()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=4, max=10),
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.HTTPError))
    )
    def _fetch_page(self, offset: int, limit: int) -> List[Dict[str, Any]]:
        """Fetch a single page of data from the CMS Data API.

        Args:
            offset: Record offset for pagination
            limit: Number of records to fetch

        Returns:
            List of raw record dictionaries

        Raises:
            httpx.HTTPError: On API request failure
        """
        params = {
            "size": limit,
            "offset": offset
        }

        self.logger.info(
            "fetching_page",
            offset=offset,
            limit=limit,
            url=self.BASE_URL
        )

        response = self.http_client.get(self.BASE_URL, params=params)
        response.raise_for_status()

        data = response.json()

        # Filter for surgical procedures (CPT codes 10000-69999)
        # The API doesn't support server-side filtering, so we filter client-side
        filtered_data = [
            record for record in data
            if self.SURGICAL_CPT_MIN <= record.get("HCPCS_Cd", "") < self.SURGICAL_CPT_MAX
        ]

        self.logger.info(
            "page_fetched",
            total_records=len(data),
            surgical_records=len(filtered_data),
            offset=offset
        )

        return filtered_data

    def extract(self) -> List[Dict[str, Any]]:
        """Extract data from CMS MPOP SODA API with pagination.

        Fetches all surgical procedure records using pagination.

        Returns:
            List of raw record dictionaries
        """
        self.logger.info("extract_started", source="CMS MPOP")

        all_records = []
        offset = 0

        while True:
            try:
                page_data = self._fetch_page(offset=offset, limit=self.BATCH_SIZE)

                if not page_data:
                    self.logger.info("pagination_complete", total_records=len(all_records))
                    break

                all_records.extend(page_data)
                offset += self.BATCH_SIZE

                self.logger.info(
                    "pagination_progress",
                    current_offset=offset,
                    total_so_far=len(all_records)
                )

            except httpx.HTTPError as e:
                self.logger.error(
                    "http_error",
                    error=str(e),
                    offset=offset
                )
                raise

        self.logger.info("extract_completed", total_records=len(all_records))
        return all_records

    def validate(self, data: List[Dict[str, Any]]) -> List[MPOPRecord]:
        """Validate extracted data using Pydantic models.

        Args:
            data: List of raw record dictionaries

        Returns:
            List of validated MPOPRecord objects
        """
        self.logger.info("validate_started", records=len(data))

        validated = []
        rejected = 0

        for idx, record in enumerate(data):
            try:
                validated_record = MPOPRecord(**record)
                validated.append(validated_record)
            except ValidationError as e:
                rejected += 1
                self.logger.warning(
                    "validation_failed",
                    record_index=idx,
                    errors=e.errors(),
                    record_sample=str(record)[:200]
                )

        self.logger.info(
            "validate_completed",
            validated=len(validated),
            rejected=rejected
        )

        return validated

    def transform(self, data: List[MPOPRecord]) -> Dict[str, List[Dict[str, Any]]]:
        """Transform validated data to target schema.

        Maps MPOP records to three target tables:
        - practitioners: Provider information
        - procedures: Procedure codes and descriptions
        - procedure_volumes: Volume and payment metrics

        Args:
            data: List of validated MPOPRecord objects

        Returns:
            Dictionary with keys 'practitioners', 'procedures', 'procedure_volumes'
        """
        self.logger.info("transform_started", records=len(data))

        practitioners = {}
        procedures = {}
        procedure_volumes = []

        for record in data:
            # Transform practitioner data (deduplicated by NPI)
            if record.Rndrng_NPI not in practitioners:
                practitioners[record.Rndrng_NPI] = {
                    'npi': record.Rndrng_NPI,
                    'first_name': record.Rndrng_Prvdr_First_Name,
                    'last_name': record.Rndrng_Prvdr_Last_Org_Name,
                    'credential': record.Rndrng_Prvdr_Crdntls,
                    'specialty': record.Rndrng_Prvdr_Type,
                    'gender': None,  # Not available in this dataset
                    'is_active': True
                }

            # Transform procedure data (deduplicated by HCPCS code)
            if record.HCPCS_Cd not in procedures:
                procedures[record.HCPCS_Cd] = {
                    'code_type': 'HCPCS',
                    'code': record.HCPCS_Cd,
                    'description': record.HCPCS_Desc,
                    'is_surgical': True
                }

            # Transform procedure volume data
            # CMS MPOP data is typically for the year 2023 (most recent available)
            # This should be updated based on the dataset year
            reporting_period = date(2023, 12, 31)  # Use end of year as reporting period

            procedure_volumes.append({
                'npi': record.Rndrng_NPI,
                'hcpcs_code': record.HCPCS_Cd,
                'reporting_period': reporting_period,
                'period_type': 'ANNUAL',
                'payer_type': 'MEDICARE',
                'case_count': record.Tot_Srvcs,
                'unique_patients': record.Tot_Benes,
                'aggregate_payments': float(record.Avg_Mdcr_Pymt_Amt) * record.Tot_Srvcs,
                'scope_area': 'CASE_VOLUME'
            })

        transformed = {
            'practitioners': list(practitioners.values()),
            'procedures': list(procedures.values()),
            'procedure_volumes': procedure_volumes
        }

        self.logger.info(
            "transform_completed",
            practitioners=len(transformed['practitioners']),
            procedures=len(transformed['procedures']),
            procedure_volumes=len(transformed['procedure_volumes'])
        )

        return transformed

    def load(self, data: Dict[str, List[Dict[str, Any]]]) -> int:
        """Load transformed data into database tables.

        Performs three-step upsert:
        1. Upsert practitioners (by NPI)
        2. Upsert procedures (by code_type + code)
        3. Insert procedure_volumes with conflict handling

        Args:
            data: Transformed data dictionary

        Returns:
            Total number of records loaded
        """
        self.logger.info("load_started")

        total_loaded = 0

        with session_scope() as session:
            # Step 1: Upsert practitioners
            self.logger.info("loading_practitioners", count=len(data['practitioners']))

            from surgical_data.database import Base
            from sqlalchemy import Table

            # Get table metadata
            practitioners_table = Table(
                'practitioners',
                Base.metadata,
                autoload_with=session.get_bind()
            )

            for practitioner in data['practitioners']:
                stmt = insert(practitioners_table).values(**practitioner)
                stmt = stmt.on_conflict_do_update(
                    index_elements=['npi'],
                    set_={
                        'first_name': stmt.excluded.first_name,
                        'last_name': stmt.excluded.last_name,
                        'credential': stmt.excluded.credential,
                        'specialty': stmt.excluded.specialty,
                        'gender': stmt.excluded.gender,
                        'updated_at': datetime.utcnow()
                    }
                )
                session.execute(stmt)

            practitioners_loaded = len(data['practitioners'])
            total_loaded += practitioners_loaded
            self.logger.info("practitioners_loaded", count=practitioners_loaded)

            # Step 2: Upsert procedures
            self.logger.info("loading_procedures", count=len(data['procedures']))

            procedures_table = Table(
                'procedures',
                Base.metadata,
                autoload_with=session.get_bind()
            )

            for procedure in data['procedures']:
                stmt = insert(procedures_table).values(**procedure)
                stmt = stmt.on_conflict_do_update(
                    index_elements=['code_type', 'code'],
                    set_={
                        'description': stmt.excluded.description,
                        'is_surgical': stmt.excluded.is_surgical
                    }
                )
                session.execute(stmt)

            procedures_loaded = len(data['procedures'])
            total_loaded += procedures_loaded
            self.logger.info("procedures_loaded", count=procedures_loaded)

            # Step 3: Load procedure_volumes
            # First, we need to look up practitioner_id and procedure_id for each volume record
            self.logger.info("loading_procedure_volumes", count=len(data['procedure_volumes']))

            procedure_volumes_table = Table(
                'procedure_volumes',
                Base.metadata,
                autoload_with=session.get_bind()
            )

            # Create lookups for IDs
            npi_to_id = {}
            for pract in data['practitioners']:
                result = session.execute(
                    select(practitioners_table.c.practitioner_id, practitioners_table.c.npi)
                    .where(practitioners_table.c.npi == pract['npi'])
                ).first()
                if result:
                    npi_to_id[result.npi] = result.practitioner_id

            code_to_id = {}
            for proc in data['procedures']:
                result = session.execute(
                    select(procedures_table.c.procedure_id, procedures_table.c.code)
                    .where(
                        (procedures_table.c.code_type == 'HCPCS') &
                        (procedures_table.c.code == proc['code'])
                    )
                ).first()
                if result:
                    code_to_id[result.code] = result.procedure_id

            # Insert procedure volumes
            volumes_loaded = 0
            for volume in data['procedure_volumes']:
                practitioner_id = npi_to_id.get(volume['npi'])
                procedure_id = code_to_id.get(volume['hcpcs_code'])

                if not practitioner_id or not procedure_id:
                    self.logger.warning(
                        "volume_record_skipped",
                        npi=volume['npi'],
                        hcpcs=volume['hcpcs_code'],
                        reason="missing practitioner_id or procedure_id"
                    )
                    continue

                volume_record = {
                    'source_id': self.source_id,
                    'run_id': self.run_id,
                    'facility_id': None,  # MPOP data doesn't include facility
                    'practitioner_id': practitioner_id,
                    'procedure_id': procedure_id,
                    'reporting_period': volume['reporting_period'],
                    'period_type': volume['period_type'],
                    'payer_type': volume['payer_type'],
                    'case_count': volume['case_count'],
                    'unique_patients': volume['unique_patients'],
                    'aggregate_payments': volume['aggregate_payments'],
                    'scope_area': volume['scope_area']
                }

                # Insert with conflict handling
                # The unique index is: facility_id, practitioner_id, procedure_id,
                # reporting_period, period_type, payer_type, source_id
                stmt = insert(procedure_volumes_table).values(**volume_record)
                stmt = stmt.on_conflict_do_update(
                    index_elements=[
                        'facility_id',
                        'practitioner_id',
                        'procedure_id',
                        'reporting_period',
                        'period_type',
                        'payer_type',
                        'source_id'
                    ],
                    set_={
                        'case_count': stmt.excluded.case_count,
                        'unique_patients': stmt.excluded.unique_patients,
                        'aggregate_payments': stmt.excluded.aggregate_payments,
                        'run_id': stmt.excluded.run_id
                    }
                )

                session.execute(stmt)
                volumes_loaded += 1

            total_loaded += volumes_loaded
            self.logger.info("procedure_volumes_loaded", count=volumes_loaded)

        self.logger.info("load_completed", total_records=total_loaded)
        return total_loaded

    def test_connection(self) -> bool:
        """Test connection to CMS Data API.

        Returns:
            True if connection successful

        Raises:
            Exception: If connection fails
        """
        self.logger.info("test_connection_started")

        try:
            # Fetch more records to find surgical procedures (many non-surgical codes exist)
            test_data = self._fetch_page(offset=0, limit=100)

            if test_data:
                self.logger.info(
                    "test_connection_success",
                    surgical_records_found=len(test_data),
                    sample_hcpcs=test_data[0]["HCPCS_Cd"] if test_data else None
                )
                return True
            else:
                self.logger.warning("test_connection_no_surgical_data", message="API works but no surgical procedures in first 100 records")
                # Still return True since API is working, just no surgical data yet
                return True

        except Exception as e:
            self.logger.error("test_connection_failed", error=str(e))
            raise
