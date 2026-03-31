"""
Definitive Healthcare Hospital Export Collector

Reads a locally downloaded CSV export from Definitive Healthcare and enriches
the facilities table with OR count, EHR system, IDN affiliation, and surgical
volume estimates.

Key field: "Number of Operating Rooms" - critical for OR utilization benchmarking.

Join strategy:
  1. Records with CCN (Provider Number) → upsert on CCN
  2. Records without CCN but with NPI → update existing facilities by NPI
  3. Records without either identifier → skip (typically closed/DoD facilities)

File: Place the DH export CSV at the path configured in config/sources.yaml
      (file_path key, relative to project root).
"""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from pydantic import BaseModel, Field, field_validator, ValidationError
from sqlalchemy import text

from surgical_data.config import config
from surgical_data.core.base_collector import BaseCollector
from surgical_data.database import session_scope


class DHRecord(BaseModel):
    """Validated record from a Definitive Healthcare hospital export."""

    # Identifiers
    hospital_name: str = Field(..., min_length=1, max_length=255)
    dh_facility_id: Optional[str] = Field(None, max_length=50)
    ccn: Optional[str] = Field(None, max_length=20)       # Provider Number
    npi: Optional[str] = Field(None, max_length=20)       # NPI Number

    # Facility classification
    firm_type: Optional[str] = Field(None, max_length=100)
    hospital_type: Optional[str] = Field(None, max_length=100)
    company_status: Optional[str] = Field(None, max_length=50)

    # Geography
    address: Optional[str] = Field(None, max_length=255)
    city: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=2)

    # THE KEY FIELD - perioperative benchmarking
    or_count: Optional[int] = Field(None, ge=0)

    # Facility capacity
    num_staffed_beds: Optional[int] = Field(None, ge=0)
    num_licensed_beds: Optional[int] = Field(None, ge=0)

    # EHR system
    ehr_system: Optional[str] = Field(None, max_length=100)

    # IDN / health system affiliation
    idn: Optional[str] = Field(None, max_length=255)
    idn_parent: Optional[str] = Field(None, max_length=255)

    # Surgical volume
    est_total_surgeries: Optional[int] = Field(None, ge=0)

    # Financial / quality (stored in metadata)
    net_patient_revenue: Optional[float] = None
    num_discharges: Optional[int] = Field(None, ge=0)
    or_total_charges: Optional[float] = None
    or_total_costs: Optional[float] = None
    net_operating_profit_margin: Optional[float] = None
    hospital_compare_rating: Optional[str] = Field(None, max_length=10)
    medicare_spending_per_patient: Optional[float] = None
    idn_integration_level: Optional[str] = Field(None, max_length=50)
    medicare_dsh_pct: Optional[float] = None
    medicare_dsh_payment: Optional[float] = None

    @field_validator('ccn', mode='before')
    @classmethod
    def validate_ccn(cls, v) -> Optional[str]:
        if v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() == '':
            return None
        return str(v).strip()

    @field_validator('npi', mode='before')
    @classmethod
    def validate_npi(cls, v) -> Optional[str]:
        if v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() == '':
            return None
        return str(v).strip()

    @field_validator('dh_facility_id', mode='before')
    @classmethod
    def validate_dh_id(cls, v) -> Optional[str]:
        if v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() == '':
            return None
        return str(v).strip()

    @field_validator('state', mode='before')
    @classmethod
    def validate_state(cls, v) -> Optional[str]:
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return None
        v = str(v).strip().upper()
        return v[:2] if v else None

    @field_validator('or_count', 'num_staffed_beds', 'num_licensed_beds',
                     'est_total_surgeries', 'num_discharges', mode='before')
    @classmethod
    def validate_int_field(cls, v) -> Optional[int]:
        if v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() == '':
            return None
        try:
            return int(float(str(v).replace(',', '')))
        except (ValueError, TypeError):
            return None

    @field_validator('net_patient_revenue', 'or_total_charges', 'or_total_costs',
                     'medicare_spending_per_patient', 'medicare_dsh_payment',
                     'net_operating_profit_margin', 'medicare_dsh_pct', mode='before')
    @classmethod
    def validate_money_field(cls, v) -> Optional[float]:
        if v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() == '':
            return None
        # Strip $, commas, % signs
        cleaned = re.sub(r'[$,%]', '', str(v).strip())
        try:
            return float(cleaned)
        except (ValueError, TypeError):
            return None

    @field_validator('ehr_system', 'idn', 'idn_parent', 'hospital_type',
                     'firm_type', 'company_status', 'idn_integration_level',
                     'hospital_compare_rating', 'address', 'city', mode='before')
    @classmethod
    def validate_str_field(cls, v) -> Optional[str]:
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return None
        v = str(v).strip()
        return v if v else None


class Collector(BaseCollector):
    """Definitive Healthcare hospital export collector.

    Reads a locally downloaded CSV and enriches the facilities table with
    OR count, EHR system, IDN affiliation, and estimated surgical volume.
    Joins to existing facilities on CCN (primary) or NPI (fallback).
    """

    # CSV column → internal field name
    FIELD_MAPPING = {
        'Hospital Name': 'hospital_name',
        'Definitive ID': 'dh_facility_id',
        'Provider Number': 'ccn',
        'NPI Number': 'npi',
        'Firm Type': 'firm_type',
        'Hospital Type': 'hospital_type',
        'Company Status': 'company_status',
        'Address': 'address',
        'City': 'city',
        'State': 'state',
        'Number of Operating Rooms': 'or_count',
        '# of Staffed Beds': 'num_staffed_beds',
        '# of Licensed Beds': 'num_licensed_beds',
        'Electronic Health/Medical Record - Ambulatory': 'ehr_system',
        'IDN': 'idn',
        'IDN Parent': 'idn_parent',
        'Est # of Total Surgeries': 'est_total_surgeries',
        'Net Patient Revenue': 'net_patient_revenue',
        '# of Discharges': 'num_discharges',
        'Operating Room Total Charges': 'or_total_charges',
        'Operating Room Total Costs': 'or_total_costs',
        'Net Operating Profit Margin': 'net_operating_profit_margin',
        'Hospital Compare Overall Rating': 'hospital_compare_rating',
        'Medicare Spending per Patient': 'medicare_spending_per_patient',
        'IDN Integration Level': 'idn_integration_level',
        'Medicare Allowable DSH Percentage': 'medicare_dsh_pct',
        'Medicare DSH Payment': 'medicare_dsh_payment',
    }

    def __init__(self, source_code: str = "definitive_healthcare", run_type: str = "FULL_REFRESH"):
        super().__init__(source_code=source_code, run_type=run_type)
        self.validated_records: List[DHRecord] = []

        src_cfg = config.get_source_config(source_code)
        file_path = src_cfg.get('file_path', '')
        self.csv_path = config.base_dir / file_path

    def extract(self) -> pd.DataFrame:
        """Read the local DH CSV export."""
        if not self.csv_path.exists():
            raise FileNotFoundError(
                f"Definitive Healthcare CSV not found at: {self.csv_path}\n"
                f"Download the hospital export from DH and place it at that path."
            )

        self.logger.info("Reading DH CSV", path=str(self.csv_path))
        df = pd.read_csv(self.csv_path, dtype=str, na_values=['', 'N/A', 'NA', 'n/a'])
        self.logger.info(f"Extracted {len(df)} rows", columns=list(df.columns))
        return df

    def validate(self, data: pd.DataFrame) -> List[DHRecord]:
        """Normalize column names and validate each row with Pydantic."""
        if data.empty:
            self.logger.warning("No data to validate")
            return []

        # Rename columns to internal names
        rename_map = {col: self.FIELD_MAPPING[col] for col in data.columns if col in self.FIELD_MAPPING}
        data = data.rename(columns=rename_map)

        validated, rejected = [], 0

        for idx, row in data.iterrows():
            row_dict = row.where(pd.notna(row), other=None).to_dict()
            try:
                record = DHRecord(**{k: v for k, v in row_dict.items() if k in DHRecord.model_fields})
                validated.append(record)
            except ValidationError as e:
                rejected += 1
                if rejected <= 5:
                    self.logger.warning("Validation error", row=idx, error=str(e))

        self.logger.info(
            "Validation complete",
            validated=len(validated),
            rejected=rejected,
            rejection_rate=f"{rejected / len(data) * 100:.1f}%"
        )
        self.validated_records = validated
        return validated

    def transform(self, data: List[DHRecord]) -> Tuple[List[Dict], List[Dict]]:
        """Transform records into two buckets: CCN-keyed and NPI-keyed."""
        if not data:
            return [], []

        ccn_records, npi_records = [], []
        skipped = 0

        for record in data:
            row = self._build_row(record)

            if record.ccn:
                ccn_records.append(row)
            elif record.npi:
                npi_records.append(row)
            else:
                skipped += 1

        self.logger.info(
            "Transform complete",
            ccn_records=len(ccn_records),
            npi_records=len(npi_records),
            skipped=skipped
        )
        return ccn_records, npi_records

    def _build_row(self, record: DHRecord) -> Dict[str, Any]:
        """Build a dict ready for DB insertion/update from a validated record."""
        metadata = {
            'source': 'DEFINITIVE_HEALTHCARE',
            'extracted_at': datetime.utcnow().isoformat(),
            'run_id': self.run_id,
        }
        if record.net_patient_revenue is not None:
            metadata['net_patient_revenue'] = record.net_patient_revenue
        if record.or_total_charges is not None:
            metadata['or_total_charges'] = record.or_total_charges
        if record.or_total_costs is not None:
            metadata['or_total_costs'] = record.or_total_costs
        if record.net_operating_profit_margin is not None:
            metadata['net_operating_profit_margin'] = record.net_operating_profit_margin
        if record.hospital_compare_rating is not None:
            metadata['hospital_compare_rating'] = record.hospital_compare_rating
        if record.medicare_spending_per_patient is not None:
            metadata['medicare_spending_per_patient'] = record.medicare_spending_per_patient
        if record.idn_integration_level is not None:
            metadata['idn_integration_level'] = record.idn_integration_level
        if record.medicare_dsh_pct is not None:
            metadata['medicare_dsh_pct'] = record.medicare_dsh_pct
        if record.medicare_dsh_payment is not None:
            metadata['medicare_dsh_payment'] = record.medicare_dsh_payment
        if record.num_discharges is not None:
            metadata['num_discharges'] = record.num_discharges

        is_active = record.company_status != 'Closed' if record.company_status else True

        return {
            'ccn': record.ccn,
            'npi': record.npi,
            'dh_facility_id': record.dh_facility_id,
            'facility_name': record.hospital_name,
            'facility_type': self._map_facility_type(record.hospital_type or record.firm_type),
            'address_line1': record.address,
            'city': record.city,
            'state': record.state,
            'bed_count': record.num_staffed_beds,
            'licensed_bed_count': record.num_licensed_beds,
            'or_count': record.or_count,
            'ehr_system': record.ehr_system,
            'idn': record.idn,
            'idn_parent': record.idn_parent,
            'estimated_annual_surgeries': record.est_total_surgeries,
            'is_active': is_active,
            'metadata': json.dumps(metadata),
            'updated_at': datetime.utcnow(),
        }

    def _map_facility_type(self, hospital_type: Optional[str]) -> str:
        if not hospital_type:
            return 'UNKNOWN'
        t = hospital_type.upper()
        if 'CRITICAL ACCESS' in t:
            return 'CRITICAL_ACCESS'
        if 'PSYCHIATRIC' in t or 'BEHAVIORAL' in t:
            return 'PSYCHIATRIC'
        if 'REHABILITATION' in t:
            return 'REHABILITATION'
        if 'CHILDREN' in t or 'PEDIATRIC' in t:
            return 'PEDIATRIC'
        if 'LONG TERM' in t or 'LTACH' in t:
            return 'LONG_TERM_CARE'
        if 'DEFENSE' in t or 'MILITARY' in t or 'AIR FORCE' in t or 'ARMY' in t:
            return 'MILITARY'
        if 'SURGICAL' in t:
            return 'SURGICAL_SPECIALTY'
        if 'ACUTE' in t or 'GENERAL' in t or 'HOSPITAL' in t:
            return 'SHORT_TERM_ACUTE'
        return hospital_type[:100]

    def load(self, data: Any) -> int:
        """Upsert CCN-keyed records; update NPI-keyed records on existing facilities."""
        ccn_records, npi_records = data

        if not ccn_records and not npi_records:
            self.logger.warning("No data to load")
            return 0

        loaded = 0
        loaded += self._load_ccn_records(ccn_records)
        loaded += self._load_npi_records(npi_records)

        self.logger.info(f"Total records loaded/updated: {loaded}")
        return loaded

    def _load_ccn_records(self, records: List[Dict]) -> int:
        """Upsert on CCN — the authoritative join key."""
        if not records:
            return 0

        upsert_sql = text("""
            INSERT INTO facilities (
                ccn, npi, dh_facility_id, facility_name, facility_type,
                address_line1, city, state, bed_count, licensed_bed_count,
                or_count, ehr_system, idn, idn_parent, estimated_annual_surgeries,
                is_active, metadata, updated_at
            ) VALUES (
                :ccn, :npi, :dh_facility_id, :facility_name, :facility_type,
                :address_line1, :city, :state, :bed_count, :licensed_bed_count,
                :or_count, :ehr_system, :idn, :idn_parent, :estimated_annual_surgeries,
                :is_active, CAST(:metadata AS jsonb), :updated_at
            )
            ON CONFLICT (ccn) DO UPDATE SET
                npi                       = COALESCE(EXCLUDED.npi, facilities.npi),
                dh_facility_id            = EXCLUDED.dh_facility_id,
                or_count                  = EXCLUDED.or_count,
                ehr_system                = EXCLUDED.ehr_system,
                idn                       = EXCLUDED.idn,
                idn_parent                = EXCLUDED.idn_parent,
                estimated_annual_surgeries = EXCLUDED.estimated_annual_surgeries,
                bed_count                 = COALESCE(facilities.bed_count, EXCLUDED.bed_count),
                licensed_bed_count        = EXCLUDED.licensed_bed_count,
                is_active                 = EXCLUDED.is_active,
                metadata                  = facilities.metadata || CAST(EXCLUDED.metadata AS jsonb),
                updated_at                = EXCLUDED.updated_at
        """)

        loaded = 0
        batch_size = 500

        with session_scope() as session:
            for i in range(0, len(records), batch_size):
                batch = records[i:i + batch_size]
                session.execute(upsert_sql, batch)
                session.flush()
                loaded += len(batch)
                self.logger.info(f"Upserted CCN batch", batch=i // batch_size + 1, count=len(batch))

        self.logger.info(f"CCN upserts complete", total=loaded)
        return loaded

    def _load_npi_records(self, records: List[Dict]) -> int:
        """Update existing facilities matched by NPI (no CCN available)."""
        if not records:
            return 0

        update_sql = text("""
            UPDATE facilities SET
                dh_facility_id            = :dh_facility_id,
                or_count                  = :or_count,
                ehr_system                = :ehr_system,
                idn                       = :idn,
                idn_parent                = :idn_parent,
                estimated_annual_surgeries = :estimated_annual_surgeries,
                licensed_bed_count        = :licensed_bed_count,
                is_active                 = :is_active,
                metadata                  = facilities.metadata || CAST(:metadata AS jsonb),
                updated_at                = :updated_at
            WHERE npi = :npi
        """)

        updated = 0
        with session_scope() as session:
            for record in records:
                result = session.execute(update_sql, record)
                updated += result.rowcount

        self.logger.info(f"NPI updates complete", matched=updated, attempted=len(records))
        return updated
