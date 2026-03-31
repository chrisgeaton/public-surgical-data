"""
VA Surgical Facilities Collector

Builds a clean reference table of VA hospitals that perform surgery by combining:

  1. va.gov/health/surgery/ — official VHA Invasive Procedure Complexity list
     Provides: city, state, VISN, surgical complexity designation (~152 facilities)

  2. HIFLD ArcGIS API — Homeland Infrastructure Foundation-Level Data
     Provides: VA station numbers, full facility names, addresses, coordinates

Join strategy: normalized city + state (primary), fuzzy name match (disambiguation).
After loading, links each VA surgical facility back to the main facilities table
by matching on va_station_number or facility name.
"""

import io
import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import httpx
import pandas as pd
from pydantic import BaseModel, Field, field_validator, ValidationError
from sqlalchemy import text

from surgical_data.core.base_collector import BaseCollector
from surgical_data.database import session_scope


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class VASurgicalRecord(BaseModel):
    """A joined VA surgical facility record ready for loading."""

    station_number: str = Field(..., min_length=1, max_length=10)
    facility_name: str = Field(..., min_length=1, max_length=255)
    city: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=2)
    address: Optional[str] = Field(None, max_length=255)
    zip_code: Optional[str] = Field(None, max_length=10)
    lat: Optional[float] = None
    lon: Optional[float] = None
    visn: Optional[int] = None
    surgical_complexity: Optional[str] = Field(None, max_length=100)
    complexity_category: Optional[str] = Field(None, max_length=20)
    is_inpatient_surgical: bool = False
    complexity_tier: Optional[int] = None

    @field_validator('state', mode='before')
    @classmethod
    def normalize_state(cls, v) -> Optional[str]:
        if not v or (isinstance(v, float) and pd.isna(v)):
            return None
        return str(v).strip().upper()[:2]

    @field_validator('station_number', mode='before')
    @classmethod
    def normalize_station(cls, v) -> str:
        return str(v).strip().zfill(3)  # Ensure 3-digit zero-padding


# ---------------------------------------------------------------------------
# Complexity designation mapping
# ---------------------------------------------------------------------------

COMPLEXITY_MAP = {
    # va.gov text → (category, is_inpatient, tier)
    'inpatient complex':       ('INPATIENT', True,  1),
    'inpatient intermediate':  ('INPATIENT', True,  2),
    'inpatient standard':      ('INPATIENT', True,  3),
    'apc advanced':            ('APC',       False, 4),
    'apc - advanced':          ('APC',       False, 4),
    'apc basic':               ('APC',       False, 5),
    'apc - basic':             ('APC',       False, 5),
}


def _parse_complexity(raw: str) -> Tuple[Optional[str], bool, Optional[int]]:
    """Return (category, is_inpatient_surgical, tier) from raw complexity string."""
    key = raw.strip().lower()
    result = COMPLEXITY_MAP.get(key)
    if result:
        return result
    # Partial match fallback
    for pattern, values in COMPLEXITY_MAP.items():
        if pattern in key:
            return values
    return (None, False, None)


# ---------------------------------------------------------------------------
# Collector
# ---------------------------------------------------------------------------

class Collector(BaseCollector):
    """VA Surgical Facilities collector.

    Scrapes va.gov/health/surgery/ for complexity designations, downloads
    HIFLD station data, joins them, and loads into va_surgical_facilities.
    """

    VA_SURGERY_URL = "https://www.va.gov/health/surgery/"

    # ArcGIS REST API — VAMC facilities only, all fields
    HIFLD_URL = (
        "https://services2.arcgis.com/VFLAJVozK0rtzQmT/arcgis/rest/services"
        "/Veterans_Health_Administration_Medical_Facilities/FeatureServer/0/query"
    )
    HIFLD_PARAMS = {
        "where": "S_ABBR='VAMC'",
        "outFields": "STA_NO,STA_NAME,S_ADD1,S_CITY,S_STATE,S_ZIP,LAT,LON,PAR_STA_NO",
        "f": "json",
        "resultRecordCount": 2000,
    }

    def __init__(self, source_code: str = "va_surgical_facilities", run_type: str = "FULL_REFRESH"):
        super().__init__(source_code=source_code, run_type=run_type)
        self._complexity_df: Optional[pd.DataFrame] = None
        self._hifld_df: Optional[pd.DataFrame] = None

    # ------------------------------------------------------------------
    # Extract
    # ------------------------------------------------------------------

    def extract(self) -> Dict[str, pd.DataFrame]:
        """Fetch both data sources in parallel (sequentially for simplicity)."""
        self.logger.info("Extracting VA surgery complexity list from va.gov")
        complexity_df = self._fetch_va_surgery_page()
        self.logger.info(f"Got {len(complexity_df)} complexity rows", columns=list(complexity_df.columns))

        self.logger.info("Extracting HIFLD VAMC station data")
        hifld_df = self._fetch_hifld()
        self.logger.info(f"Got {len(hifld_df)} HIFLD VAMC rows")

        self._complexity_df = complexity_df
        self._hifld_df = hifld_df
        return {"complexity": complexity_df, "hifld": hifld_df}

    def _fetch_va_surgery_page(self) -> pd.DataFrame:
        """Scrape the HTML table from va.gov/health/surgery/."""
        with httpx.Client(timeout=30.0, follow_redirects=True) as client:
            resp = client.get(self.VA_SURGERY_URL)
            resp.raise_for_status()
            html = resp.text

        # Use StringIO to avoid deprecation warning; lxml is available as a dep
        tables = pd.read_html(io.StringIO(html), flavor='lxml')
        if not tables:
            raise ValueError("No tables found on va.gov/health/surgery/")

        # The surgical complexity table has columns: Location, State, VISN, Complexity
        # Pick the largest table that has a 'VISN' or 'Complexity' column
        df = None
        for t in tables:
            cols_lower = [str(c).lower() for c in t.columns]
            if any('visn' in c or 'complex' in c for c in cols_lower):
                df = t
                break

        if df is None:
            df = tables[0]

        # Normalize column names to internal keys
        df.columns = [str(c).strip() for c in df.columns]
        col_map = {}
        for col in df.columns:
            cl = col.lower()
            if 'location' in cl or 'program' in cl:
                col_map[col] = 'location'
            elif 'visn' in cl or 'network' in cl:
                col_map[col] = 'visn'
            elif 'complex' in cl or 'designation' in cl or 'operative' in cl:
                col_map[col] = 'complexity'
        df = df.rename(columns=col_map)

        # Location is "City, ST" — split into city and state
        # Some entries: "Birmingham, AL" or "San Francisco, CA (Ft. Miley)"
        def split_location(loc):
            if not isinstance(loc, str):
                return '', ''
            # Remove parenthetical campus notes
            loc = re.sub(r'\s*\(.*?\)', '', loc).strip()
            parts = loc.rsplit(',', 1)
            if len(parts) == 2:
                return parts[0].strip(), parts[1].strip().upper()[:2]
            return loc.strip(), ''

        df[['city', 'state']] = pd.DataFrame(
            df['location'].apply(split_location).tolist(),
            index=df.index
        )

        df = df.dropna(subset=['city'], how='all')
        df = df[df['city'] != '']

        self.logger.info("VA surgery page parsed", rows=len(df), columns=list(df.columns))
        return df

    def _fetch_hifld(self) -> pd.DataFrame:
        """Download all VAMC records from the HIFLD ArcGIS REST API."""
        with httpx.Client(timeout=60.0) as client:
            resp = client.get(self.HIFLD_URL, params=self.HIFLD_PARAMS)
            resp.raise_for_status()
            data = resp.json()

        features = data.get('features', [])
        if not features:
            raise ValueError("No VAMC features returned from HIFLD API")

        records = [f['attributes'] for f in features]
        df = pd.DataFrame(records)

        # Keep only parent VAMCs (station number ≤ 3 chars after stripping)
        df['STA_NO'] = df['STA_NO'].astype(str).str.strip()
        df = df[df['STA_NO'].str.len() <= 3].copy()

        self.logger.info(f"HIFLD parent VAMCs after filtering: {len(df)}")
        return df

    # ------------------------------------------------------------------
    # Validate
    # ------------------------------------------------------------------

    def validate(self, data: Dict[str, pd.DataFrame]) -> Dict[str, pd.DataFrame]:
        """Light validation — both DataFrames must be non-empty."""
        complexity_df = data['complexity']
        hifld_df = data['hifld']

        if complexity_df.empty:
            raise ValueError("VA surgery complexity table is empty — check va.gov scrape")
        if hifld_df.empty:
            raise ValueError("HIFLD VAMC data is empty — check ArcGIS API")

        self.logger.info(
            "Validation passed",
            complexity_rows=len(complexity_df),
            hifld_rows=len(hifld_df)
        )
        return data

    # ------------------------------------------------------------------
    # Transform
    # ------------------------------------------------------------------

    def transform(self, data: Dict[str, pd.DataFrame]) -> List[VASurgicalRecord]:
        """Join complexity + HIFLD data, map fields, return validated records."""
        complexity_df = data['complexity'].copy()
        hifld_df = data['hifld'].copy()

        # --- Normalize complexity table ---
        # city and state were already split in extract(); city_norm = uppercase for join
        complexity_df['city_norm'] = complexity_df['city'].astype(str).str.strip().str.upper()
        complexity_df['state_norm'] = complexity_df['state'].astype(str).str.strip().str.upper()
        complexity_df['visn_int'] = pd.to_numeric(complexity_df.get('visn'), errors='coerce')
        complexity_df['complexity_raw'] = complexity_df.get('complexity', pd.Series(dtype=str)).astype(str).str.strip()

        # --- Normalize HIFLD table ---
        hifld_df['city_norm'] = hifld_df['S_CITY'].astype(str).str.strip().str.upper()
        hifld_df['state_norm'] = hifld_df['S_STATE'].astype(str).str.strip().str.upper()
        hifld_df['STA_NO_pad'] = hifld_df['STA_NO'].str.zfill(3)

        # --- Join on city + state ---
        merged = complexity_df.merge(
            hifld_df,
            left_on=['city_norm', 'state_norm'],
            right_on=['city_norm', 'state_norm'],
            how='left'
        )

        # Handle duplicate joins (multiple HIFLD records for same city/state)
        # Keep the one where STA_NO is shortest (parent VAMC)
        merged = merged.sort_values('STA_NO', na_position='last')
        merged = merged.drop_duplicates(subset=['city_norm', 'state_norm', 'complexity_raw'], keep='first')

        matched = merged['STA_NO'].notna().sum()
        unmatched = merged['STA_NO'].isna().sum()
        self.logger.info(
            "Join complete",
            matched=int(matched),
            unmatched=int(unmatched),
            total=len(merged)
        )

        if unmatched > 0:
            unmatched_df = merged[merged['STA_NO'].isna()][['city_norm', 'state_norm', 'complexity_raw']]
            self.logger.warning("Unmatched complexity rows", rows=unmatched_df.to_dict('records'))

        # --- Build validated records ---
        records = []
        for _, row in merged.iterrows():
            sta_no = str(row.get('STA_NO', '') or '').strip()
            if not sta_no:
                # Unmatched — generate a synthetic station number from VISN+city for tracking
                city_code = re.sub(r'\W+', '', str(row.get('city_norm', 'XX')))[:4].upper()
                state_code = str(row.get('state_norm', 'XX'))[:2]
                visn_str = str(int(row.get('visn_int', 0) or 0)).zfill(2)
                sta_no = f"S{visn_str}{state_code}{city_code}"[:10]

            complexity_raw = str(row.get('complexity_raw', '')).strip()
            category, is_inpatient, tier = _parse_complexity(complexity_raw)

            try:
                rec = VASurgicalRecord(
                    station_number=sta_no,
                    facility_name=str(row.get('STA_NAME') or row.get('location') or '').strip() or sta_no,
                    city=str(row.get('S_CITY') or row.get('city_norm') or '').strip() or None,
                    state=str(row.get('state_norm') or '').strip() or None,
                    address=str(row.get('S_ADD1') or '').strip() or None,
                    zip_code=str(row.get('S_ZIP') or '').strip() or None,
                    lat=float(row['LAT']) if pd.notna(row.get('LAT')) else None,
                    lon=float(row['LON']) if pd.notna(row.get('LON')) else None,
                    visn=int(row['visn_int']) if pd.notna(row.get('visn_int')) else None,
                    surgical_complexity=complexity_raw if complexity_raw else None,
                    complexity_category=category,
                    is_inpatient_surgical=is_inpatient,
                    complexity_tier=tier,
                )
                records.append(rec)
            except (ValidationError, ValueError) as e:
                self.logger.warning("Record skipped", station=sta_no, error=str(e))

        self.logger.info(f"Transformed {len(records)} VA surgical facility records")
        return records

    def _normalize_city(self, location: str) -> str:
        """Extract city name, stripping campus notes in parentheses."""
        if not isinstance(location, str):
            return ''
        # Strip parenthetical notes: "San Francisco (Ft. Miley)" → "San Francisco"
        city = re.sub(r'\s*\(.*?\)', '', location).strip()
        return city.upper()

    # ------------------------------------------------------------------
    # Load
    # ------------------------------------------------------------------

    def load(self, data: List[VASurgicalRecord]) -> int:
        """Upsert into va_surgical_facilities, then link to facilities table."""
        if not data:
            self.logger.warning("No records to load")
            return 0

        upsert_sql = text("""
            INSERT INTO va_surgical_facilities (
                station_number, facility_name, city, state, address, zip_code,
                lat, lon, visn, surgical_complexity, complexity_category,
                is_inpatient_surgical, complexity_tier, source_run_id, metadata, updated_at
            ) VALUES (
                :station_number, :facility_name, :city, :state, :address, :zip_code,
                :lat, :lon, :visn, :surgical_complexity, :complexity_category,
                :is_inpatient_surgical, :complexity_tier, :source_run_id,
                CAST(:metadata AS jsonb), :updated_at
            )
            ON CONFLICT (station_number) DO UPDATE SET
                facility_name         = EXCLUDED.facility_name,
                city                  = EXCLUDED.city,
                state                 = EXCLUDED.state,
                address               = EXCLUDED.address,
                zip_code              = EXCLUDED.zip_code,
                lat                   = EXCLUDED.lat,
                lon                   = EXCLUDED.lon,
                visn                  = EXCLUDED.visn,
                surgical_complexity   = EXCLUDED.surgical_complexity,
                complexity_category   = EXCLUDED.complexity_category,
                is_inpatient_surgical = EXCLUDED.is_inpatient_surgical,
                complexity_tier       = EXCLUDED.complexity_tier,
                source_run_id         = EXCLUDED.source_run_id,
                metadata              = va_surgical_facilities.metadata || CAST(EXCLUDED.metadata AS jsonb),
                updated_at            = EXCLUDED.updated_at
        """)

        rows = [
            {
                'station_number':       r.station_number,
                'facility_name':        r.facility_name,
                'city':                 r.city,
                'state':                r.state,
                'address':              r.address,
                'zip_code':             r.zip_code,
                'lat':                  r.lat,
                'lon':                  r.lon,
                'visn':                 r.visn,
                'surgical_complexity':  r.surgical_complexity,
                'complexity_category':  r.complexity_category,
                'is_inpatient_surgical': r.is_inpatient_surgical,
                'complexity_tier':      r.complexity_tier,
                'source_run_id':        self.run_id,
                'metadata':             json.dumps({'extracted_at': datetime.utcnow().isoformat()}),
                'updated_at':           datetime.utcnow(),
            }
            for r in data
        ]

        with session_scope() as session:
            session.execute(upsert_sql, rows)
            session.flush()

        self.logger.info(f"Upserted {len(rows)} VA surgical facility records")

        # Link back to the main facilities table
        linked = self._link_to_facilities()
        self.logger.info(f"Linked {linked} VA surgical facilities to facilities table")

        return len(rows)

    def _link_to_facilities(self) -> int:
        """
        Update va_surgical_facilities.facility_id by matching to facilities table.
        Match strategy: exact city+state match on is_va=true facilities from DH.
        Also writes va_station_number back to the facilities table.
        """
        link_sql = text("""
            UPDATE va_surgical_facilities vsf
            SET facility_id = f.facility_id
            FROM facilities f
            WHERE vsf.facility_id IS NULL
              AND f.is_va = TRUE
              AND UPPER(TRIM(f.city)) = UPPER(TRIM(vsf.city))
              AND UPPER(TRIM(f.state)) = UPPER(TRIM(vsf.state))
        """)

        # Write station number back to facilities for matched records
        station_sql = text("""
            UPDATE facilities f
            SET va_station_number = vsf.station_number
            FROM va_surgical_facilities vsf
            WHERE vsf.facility_id = f.facility_id
              AND f.va_station_number IS NULL
        """)

        with session_scope() as session:
            result = session.execute(link_sql)
            linked = result.rowcount
            session.execute(station_sql)

        return linked
