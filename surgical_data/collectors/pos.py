"""
POS (Provider of Services) Collector

Collects CMS Provider of Services file data to populate the facilities table.
Used for facility characteristics and VA tagging via ownership field.

Data Source: https://data.cms.gov/provider-characteristics/hospitals-and-other-facilities/provider-of-services-file-hospital-non-hospital-facilities
"""

from typing import Any, List, Dict, Optional
from datetime import datetime
import httpx
import pandas as pd
from pydantic import BaseModel, Field, field_validator, ValidationError

from surgical_data.core.base_collector import BaseCollector
from surgical_data.database import session_scope
from sqlalchemy import text


class POSRecord(BaseModel):
    """Pydantic model for validating POS file records.

    Validates required fields from the CMS Provider of Services CSV.
    """

    # Required fields
    ccn: str = Field(..., min_length=1, max_length=20, description="CMS Certification Number")
    provider_name: str = Field(..., min_length=1, max_length=255, description="Facility name")
    ownership_control: str = Field(..., description="Ownership code (07 = VA)")

    # Optional fields
    npi: Optional[str] = Field(None, max_length=20)
    provider_type: Optional[str] = Field(None, max_length=100)
    address: Optional[str] = Field(None, max_length=255)
    city: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=2)
    zip_code: Optional[str] = Field(None, max_length=10)
    bed_count: Optional[int] = Field(None, ge=0, description="Number of beds")
    teaching_status: Optional[str] = Field(None, max_length=50)

    @field_validator('ccn')
    @classmethod
    def validate_ccn(cls, v: str) -> str:
        """Validate CCN format."""
        if v:
            v = str(v).strip()
            if not v:
                raise ValueError("CCN cannot be empty")
        return v

    @field_validator('provider_name')
    @classmethod
    def validate_provider_name(cls, v: str) -> str:
        """Validate provider name."""
        if v:
            v = str(v).strip()
            if not v:
                raise ValueError("Provider name cannot be empty")
        return v

    @field_validator('ownership_control')
    @classmethod
    def validate_ownership(cls, v: str) -> str:
        """Validate ownership control code."""
        if v:
            v = str(v).strip()
        return v

    @field_validator('state')
    @classmethod
    def validate_state(cls, v: Optional[str]) -> Optional[str]:
        """Validate state code."""
        if v:
            v = str(v).strip().upper()
            if len(v) > 2:
                v = v[:2]
        return v

    @field_validator('bed_count', mode='before')
    @classmethod
    def validate_bed_count(cls, v) -> Optional[int]:
        """Convert bed count to integer."""
        if v is None or v == '' or pd.isna(v):
            return None
        try:
            return int(float(v))
        except (ValueError, TypeError):
            return None


class Collector(BaseCollector):
    """POS (Provider of Services) data collector.

    Downloads CMS Provider of Services CSV file and loads facility data
    into the facilities table. Implements VA tagging logic based on
    ownership code 07 (Governmental, Federal).
    """

    # CMS data.cms.gov API endpoint for POS file - Q4 2025 (most recent)
    # Dataset: Provider of Services File - Hospital & Non-Hospital Facilities
    # UUID rotates each quarter; update as needed from data.cms.gov
    BASE_URL = "https://data.cms.gov/data-api/v1/dataset/8ba0f9b4-9493-4aa0-9f82-44ea9468d1b5/data"

    # Fallback: all-time rollup dataset (may lag by one quarter)
    CSV_EXPORT_URL = "https://data.cms.gov/data-api/v1/dataset/0769ae17-aee8-4a3d-975e-094c3c26785f/data"

    # Field name mapping from CMS API to our model
    # These may need adjustment based on actual API response
    FIELD_MAPPING = {
        # Confirmed field names from CMS API (Q4 2025)
        'PRVDR_NUM': 'ccn',
        'FAC_NAME': 'provider_name',
        'GNRL_CNTL_TYPE_CD': 'ownership_control',
        'ST_ADR': 'address',
        'CITY_NAME': 'city',
        'STATE_CD': 'state',
        'ZIP_CD': 'zip_code',
        'BED_CNT': 'bed_count',
        # Legacy / alternate field names kept as fallback
        'Provider CCN': 'ccn',
        'Provider Number': 'ccn',
        'CCN': 'ccn',
        'Facility Name': 'provider_name',
        'Provider Name': 'provider_name',
        'PRVDR_NAME': 'provider_name',
        'Ownership Type': 'ownership_control',
        'GNRL_CNTL_TYPE_CODE': 'ownership_control',
        'NPI': 'npi',
        'Provider Type': 'provider_type',
        'PRVDR_CTGRY_CD': 'provider_type',
        'Address': 'address',
        'City': 'city',
        'State': 'state',
        'ZIP Code': 'zip_code',
        'Number of Beds': 'bed_count',
        'Teaching Status': 'teaching_status',
    }

    def __init__(self, source_code: str = "pos", run_type: str = "FULL_REFRESH"):
        """Initialize POS collector.

        Args:
            source_code: Data source identifier (default: "pos")
            run_type: Type of collection run (default: "FULL_REFRESH")
        """
        super().__init__(source_code=source_code, run_type=run_type)
        self.raw_data: Optional[pd.DataFrame] = None
        self.validated_records: List[POSRecord] = []

    def extract(self) -> pd.DataFrame:
        """Extract POS data from CMS data.cms.gov API.

        Downloads the Provider of Services CSV file using httpx.
        Handles pagination if the dataset is large.
        Falls back to CSV export if API fails.

        Returns:
            DataFrame with raw POS data

        Raises:
            httpx.HTTPError: If download fails
        """
        self.logger.info("Starting POS data extraction from data.cms.gov")

        # Try API first, then fall back to CSV
        try:
            df = self._extract_from_api()
            if not df.empty:
                self.raw_data = df
                return df
        except Exception as e:
            self.logger.warning(
                "API extraction failed, falling back to CSV export",
                error=str(e)
            )

        # Fallback to CSV export
        df = self._extract_from_csv()
        self.raw_data = df
        return df

    def _extract_from_api(self) -> pd.DataFrame:
        """Extract data from CMS API with pagination.

        Returns:
            DataFrame with API data
        """
        self.logger.info("Attempting API extraction")

        all_records = []
        offset = 0
        limit = 1000  # CMS API caps at 1000 per page; use 'size' param

        with httpx.Client(timeout=120.0) as client:
            while True:
                self.logger.info(
                    f"Fetching POS records from API",
                    offset=offset,
                    limit=limit
                )

                # Build API request with pagination (CMS uses 'size' not 'limit')
                params = {
                    'offset': offset,
                    'size': limit,
                }

                try:
                    response = client.get(self.BASE_URL, params=params)
                    response.raise_for_status()

                    # Parse JSON response
                    data = response.json()

                    # CMS API returns records in 'data' field or as direct list
                    if isinstance(data, dict) and 'data' in data:
                        records = data['data']
                    elif isinstance(data, list):
                        records = data
                    else:
                        self.logger.warning("Unexpected API response format", response_keys=list(data.keys()) if isinstance(data, dict) else None)
                        records = []

                    if not records:
                        self.logger.info("No more records to fetch, pagination complete")
                        break

                    all_records.extend(records)
                    self.logger.info(f"Fetched {len(records)} records, total so far: {len(all_records)}")

                    # Check if we got fewer records than requested (last page)
                    if len(records) < limit:
                        self.logger.info("Received fewer records than limit, assuming last page")
                        break

                    offset += limit

                except httpx.HTTPStatusError as e:
                    if e.response.status_code == 404:
                        self.logger.warning("Dataset not found via API, will try CSV fallback")
                        return pd.DataFrame()
                    self.logger.error(
                        f"HTTP error while fetching POS data",
                        status_code=e.response.status_code,
                        error=str(e)
                    )
                    raise
                except httpx.RequestError as e:
                    self.logger.error(f"Request error while fetching POS data", error=str(e))
                    raise

        if not all_records:
            self.logger.warning("No records extracted from POS API")
            return pd.DataFrame()

        # Convert to DataFrame
        df = pd.DataFrame(all_records)
        self.logger.info(f"Successfully extracted {len(df)} POS records from API", columns=list(df.columns)[:10])

        return df

    def _extract_from_csv(self) -> pd.DataFrame:
        """Extract data from fallback (all-time rollup) API endpoint.

        Returns:
            DataFrame with data from fallback endpoint
        """
        self.logger.info("Extracting from fallback API endpoint", url=self.CSV_EXPORT_URL)

        all_records = []
        offset = 0
        limit = 10000

        try:
            with httpx.Client(timeout=300.0, follow_redirects=True) as client:
                while True:
                    response = client.get(self.CSV_EXPORT_URL, params={'size': limit, 'offset': offset})
                    response.raise_for_status()

                    data = response.json()
                    records = data if isinstance(data, list) else data.get('data', [])

                    if not records:
                        break

                    all_records.extend(records)
                    self.logger.info(f"Fallback: fetched {len(records)} records, total: {len(all_records)}")

                    if len(records) < limit:
                        break
                    offset += limit

            df = pd.DataFrame(all_records)
            self.logger.info(f"Fallback extracted {len(df)} POS records", columns=list(df.columns)[:10])
            return df

        except Exception as e:
            self.logger.error(f"Fallback extraction failed", error=str(e))
            raise

    def _normalize_field_names(self, df: pd.DataFrame) -> pd.DataFrame:
        """Normalize field names from CMS API to our expected schema.

        Args:
            df: DataFrame with CMS field names

        Returns:
            DataFrame with normalized field names
        """
        # Create reverse mapping for available columns
        rename_map = {}
        for cms_name, our_name in self.FIELD_MAPPING.items():
            if cms_name in df.columns:
                rename_map[cms_name] = our_name

        if rename_map:
            self.logger.info(f"Normalizing field names", mappings=rename_map)
            df = df.rename(columns=rename_map)

        return df

    def validate(self, data: pd.DataFrame) -> List[POSRecord]:
        """Validate extracted data using Pydantic models.

        Args:
            data: Raw DataFrame from extract()

        Returns:
            List of validated POSRecord objects
        """
        if data.empty:
            self.logger.warning("No data to validate")
            return []

        self.logger.info(f"Starting validation of {len(data)} records")

        # Normalize field names
        data = self._normalize_field_names(data)

        validated_records = []
        rejected_count = 0

        for idx, row in data.iterrows():
            try:
                # Convert row to dict, handling NaN values
                record_dict = {}
                for field in ['ccn', 'provider_name', 'ownership_control', 'npi',
                             'provider_type', 'address', 'city', 'state', 'zip_code',
                             'bed_count', 'teaching_status']:
                    value = row.get(field)
                    if pd.notna(value):
                        record_dict[field] = value
                    else:
                        record_dict[field] = None

                # Ensure required fields are present
                if 'ccn' not in record_dict or record_dict['ccn'] is None:
                    rejected_count += 1
                    continue
                if 'provider_name' not in record_dict or record_dict['provider_name'] is None:
                    rejected_count += 1
                    continue
                if 'ownership_control' not in record_dict or record_dict['ownership_control'] is None:
                    rejected_count += 1
                    continue

                # Validate with Pydantic
                validated_record = POSRecord(**record_dict)
                validated_records.append(validated_record)

            except ValidationError as e:
                rejected_count += 1
                if rejected_count <= 5:  # Log first few errors for debugging
                    self.logger.warning(
                        f"Validation error for record {idx}",
                        error=str(e),
                        record_sample=str(record_dict)[:200]
                    )

        self.logger.info(
            f"Validation complete",
            validated=len(validated_records),
            rejected=rejected_count,
            rejection_rate=f"{(rejected_count / len(data) * 100):.2f}%"
        )

        self.validated_records = validated_records
        return validated_records

    def transform(self, data: List[POSRecord]) -> List[Dict[str, Any]]:
        """Transform validated POS records to facilities table schema.

        Maps POS fields to facilities table columns and implements
        VA tagging logic (ownership == '07' = VA).

        Args:
            data: List of validated POSRecord objects

        Returns:
            List of dictionaries ready for database insertion
        """
        if not data:
            self.logger.warning("No data to transform")
            return []

        self.logger.info(f"Transforming {len(data)} validated records")

        transformed_records = []

        for record in data:
            # Map provider type to facility type
            facility_type = self._map_facility_type(record.provider_type)

            # VA tagging logic: ownership code '07' = Governmental, Federal (VA)
            is_va = record.ownership_control.strip() == '07' if record.ownership_control else False

            transformed = {
                'ccn': record.ccn,
                'npi': record.npi,
                'facility_name': record.provider_name,
                'facility_type': facility_type,
                'ownership': record.ownership_control,
                'address_line1': record.address,
                'city': record.city,
                'state': record.state,
                'zip_code': record.zip_code,
                'bed_count': record.bed_count,
                'teaching_status': record.teaching_status,
                'is_va': is_va,
                'is_active': True,
                'metadata': {
                    'source': 'POS',
                    'raw_provider_type': record.provider_type,
                    'raw_ownership': record.ownership_control,
                    'extracted_at': datetime.utcnow().isoformat(),
                    'run_id': self.run_id
                },
                'updated_at': datetime.utcnow()
            }

            transformed_records.append(transformed)

        # Log VA facility count
        va_count = sum(1 for r in transformed_records if r['is_va'])
        self.logger.info(
            f"Transformation complete",
            total_records=len(transformed_records),
            va_facilities=va_count,
            va_percentage=f"{(va_count / len(transformed_records) * 100):.2f}%"
        )

        return transformed_records

    def _map_facility_type(self, provider_type: Optional[str]) -> str:
        """Map CMS provider type to our facility type taxonomy.

        Args:
            provider_type: CMS provider type code/description

        Returns:
            Standardized facility type
        """
        if not provider_type:
            return 'UNKNOWN'

        provider_type_upper = provider_type.upper()

        # Simple mapping - can be extended
        if 'SHORT' in provider_type_upper and 'ACUTE' in provider_type_upper:
            return 'SHORT_TERM_ACUTE'
        elif 'CRITICAL ACCESS' in provider_type_upper:
            return 'CRITICAL_ACCESS'
        elif 'LONG' in provider_type_upper and 'TERM' in provider_type_upper:
            return 'LONG_TERM_CARE'
        elif 'PSYCHIATRIC' in provider_type_upper:
            return 'PSYCHIATRIC'
        elif 'REHABILITATION' in provider_type_upper:
            return 'REHABILITATION'
        elif 'CHILDRENS' in provider_type_upper or 'CHILDREN' in provider_type_upper:
            return 'PEDIATRIC'
        elif 'HOSPITAL' in provider_type_upper:
            return 'GENERAL_HOSPITAL'
        else:
            return provider_type[:100]  # Truncate to fit column

    def load(self, data: List[Dict[str, Any]]) -> int:
        """Load transformed data into facilities table.

        Uses PostgreSQL UPSERT (INSERT ... ON CONFLICT DO UPDATE)
        to handle existing records.

        Args:
            data: List of transformed facility records

        Returns:
            Number of records loaded
        """
        if not data:
            self.logger.warning("No data to load")
            return 0

        self.logger.info(f"Loading {len(data)} records into facilities table")

        # Build upsert SQL
        upsert_sql = text("""
            INSERT INTO facilities (
                ccn, npi, facility_name, facility_type, ownership,
                address_line1, city, state, zip_code, bed_count,
                teaching_status, is_va, is_active, metadata, updated_at
            ) VALUES (
                :ccn, :npi, :facility_name, :facility_type, :ownership,
                :address_line1, :city, :state, :zip_code, :bed_count,
                :teaching_status, :is_va, :is_active, CAST(:metadata AS jsonb), :updated_at
            )
            ON CONFLICT (ccn)
            DO UPDATE SET
                npi = EXCLUDED.npi,
                facility_name = EXCLUDED.facility_name,
                facility_type = EXCLUDED.facility_type,
                ownership = EXCLUDED.ownership,
                address_line1 = EXCLUDED.address_line1,
                city = EXCLUDED.city,
                state = EXCLUDED.state,
                zip_code = EXCLUDED.zip_code,
                bed_count = EXCLUDED.bed_count,
                teaching_status = EXCLUDED.teaching_status,
                is_va = EXCLUDED.is_va,
                is_active = EXCLUDED.is_active,
                metadata = facilities.metadata || EXCLUDED.metadata,
                updated_at = EXCLUDED.updated_at
        """)

        loaded_count = 0
        batch_size = 1000

        with session_scope() as session:
            for i in range(0, len(data), batch_size):
                batch = data[i:i + batch_size]

                # Convert metadata dict to JSON string for PostgreSQL
                for record in batch:
                    import json
                    record['metadata'] = json.dumps(record['metadata'])

                try:
                    session.execute(upsert_sql, batch)
                    session.flush()
                    loaded_count += len(batch)

                    self.logger.info(
                        f"Loaded batch {i // batch_size + 1}",
                        records_in_batch=len(batch),
                        total_loaded=loaded_count
                    )

                except Exception as e:
                    self.logger.error(
                        f"Error loading batch {i // batch_size + 1}",
                        error=str(e),
                        batch_start=i
                    )
                    raise

        self.logger.info(f"Successfully loaded {loaded_count} records to facilities table")
        return loaded_count
