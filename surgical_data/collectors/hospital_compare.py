"""
CMS Hospital Compare / Care Compare Quality Metrics Collector

Extracts surgical quality measures from the CMS Provider Data Catalog
(formerly "Hospital Compare") and loads them into the complications table.

Data Source:
    CMS Provider Data Catalog — Hospital datasets.
    Two datasets are collected:
      1. Complications and Deaths — contains PSI-90, hip/knee complication rates
      2. Healthcare Associated Infections — contains SSI rates (HAI-3, HAI-4)

    Both are available as downloadable CSV ZIP files or via the CMS Provider
    Data SODA-compatible API. Configure csv_zip_url_complications and
    csv_zip_url_hai in sources.yaml.

    Direct download ZIP URLs (update when CMS refreshes quarterly):
        Complications: https://data.cms.gov/provider-data/sites/default/files/resources/
                       {hash}/Complications_and_Deaths-Hospital.zip
        HAI:           https://data.cms.gov/provider-data/sites/default/files/resources/
                       {hash}/Healthcare_Associated_Infections-Hospital.zip

    Stable flat-file alternative (recommended — use archival download):
        https://data.cms.gov/provider-data/sites/default/files/archive/
        Complications_and_Deaths/2024/Complications_and_Deaths-Hospital_FY2024.zip

    NOTE: The simplest approach is to download the current archive ZIPs from:
        https://data.cms.gov/provider-data/topics/hospitals → "Download all"
    and set the extracted CSV paths in sources.yaml.

Surgical quality measures collected:
    Complications and Deaths dataset:
        PSI_90      — Patient Safety and Adverse Events Composite (surgical focus)
        COMP_HIP_KNEE — Hip/Knee Arthroplasty complication rate (30-day)
        MORT_30_CABG  — 30-day mortality after CABG (when available)

    Healthcare Associated Infections dataset:
        HAI_3 — SSI - Colon Surgery (Surgical Site Infection, most surgical-relevant)
        HAI_4 — SSI - Abdominal Hysterectomy

Loads into:
    complications table — one row per facility/measure/reporting_period
    complication_type = CMS measure ID (e.g. "PSI_90", "HAI_3")
    complication_code = CMS measure ID (same)
    risk_adjusted_rate = score/value from CMS (risk-adjusted where applicable)
    national_comparison = "Above", "Same", "Below" national rate (or "Not Available")
    observed_count = number of cases (if provided by CMS)
    metadata = full raw measure row as JSON
"""

import io
import json
import zipfile
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

import httpx
import pandas as pd
from sqlalchemy import text

from surgical_data.config import config as app_config
from surgical_data.core.base_collector import BaseCollector
from surgical_data.database import session_scope
from surgical_data.logger import get_logger

logger = get_logger(__name__)


# Surgical-relevant measure IDs to collect from Complications and Deaths dataset
_SURGICAL_COMPLICATIONS_MEASURES = {
    "PSI_90",        # Patient Safety and Adverse Events Composite
    "COMP_HIP_KNEE", # Hip/Knee arthroplasty complications
    "COMP_HIP_KNEE_READM",  # Hip/Knee readmissions (if present)
    "MORT_30_CABG",  # 30-day mortality CABG
    "MORT_30_COPD",  # included for completeness
    "PSI_04",        # Death among surgical inpatients with serious treatable complications
    "PSI_11",        # Postoperative respiratory failure rate
    "PSI_12",        # Perioperative PE or DVT rate
    "PSI_13",        # Postoperative sepsis rate
    "PSI_14",        # Postoperative wound dehiscence rate
    "PSI_15",        # Abdominopelvic accidental puncture/laceration rate
}

# HAI measure IDs relevant to surgical patients.
# The CMS HAI CSV uses SIR-suffixed IDs: HAI_1_SIR, HAI_3_SIR, etc.
_SURGICAL_HAI_MEASURES = {
    "HAI_1_SIR",   # CLABSI SIR (central line — surgical ICU patients)
    "HAI_2_SIR",   # CAUTI SIR
    "HAI_3_SIR",   # SSI - Colon Surgery SIR  ← most surgical-specific
    "HAI_4_SIR",   # SSI - Abdominal Hysterectomy SIR
    "HAI_5_SIR",   # MRSA bacteremia SIR
    "HAI_6_SIR",   # CDI SIR
}


def _parse_numeric_score(val: Any) -> Optional[float]:
    """Parse a numeric score, returning None for non-numeric markers."""
    if val is None:
        return None
    s = str(val).strip()
    if s in ("", "Not Available", "N/A", "–", "-", "nan"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_count(val: Any) -> Optional[int]:
    """Parse an integer count, returning None for suppressed/unavailable values."""
    if val is None:
        return None
    s = str(val).strip()
    if s in ("", "Not Available", "N/A", "Too Few to Report", "nan"):
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def _normalize_comparison(val: Any) -> Optional[str]:
    """Normalize national comparison text to standard values (case-insensitive)."""
    if val is None:
        return None
    s = str(val).strip().lower()
    if not s or s in ("not available", "n/a", "nan"):
        return None
    if "better" in s or "below" in s:
        return "BETTER"
    if "worse" in s or "above" in s:
        return "WORSE"
    if "no different" in s or "same" in s:
        return "SAME"
    return s[:50]


class Collector(BaseCollector):
    """CMS Hospital Compare / Care Compare surgical quality metrics collector.

    Downloads Complications+Deaths and HAI datasets from CMS Provider Data
    and loads surgical-relevant quality measures into the complications table.

    Configuration (sources.yaml):
        csv_zip_url_complications: URL to Complications_and_Deaths-Hospital ZIP
        csv_zip_url_hai:           URL to Healthcare_Associated_Infections ZIP
        reporting_year:            Year of the data (for reporting_period date)
    """

    REQUEST_TIMEOUT = 120.0
    BATCH_SIZE = 5000

    def __init__(self, source_code: Optional[str] = None, run_type: str = "FULL_REFRESH"):
        super().__init__(source_code=source_code or "hospital_compare", run_type=run_type)
        source_cfg = app_config.sources.get("sources", {}).get(self.source_code, {})

        self.comp_url = source_cfg.get("csv_zip_url_complications", "").strip()
        self.hai_url = source_cfg.get("csv_zip_url_hai", "").strip()
        self.reporting_year = int(source_cfg.get("reporting_year", 2023))

        if not self.comp_url and not self.hai_url:
            raise ValueError(
                f"No URLs configured for '{self.source_code}' in config/sources.yaml. "
                "Set csv_zip_url_complications and/or csv_zip_url_hai to the CMS "
                "Provider Data ZIP download URLs. Find current URLs at: "
                "https://data.cms.gov/provider-data/topics/hospitals"
            )

        self.http_client = httpx.Client(timeout=self.REQUEST_TIMEOUT, follow_redirects=True)

    def __del__(self):
        if hasattr(self, "http_client"):
            self.http_client.close()

    def _download_and_parse_csv(self, url: str, dataset_label: str) -> pd.DataFrame:
        """Download a ZIP containing a CSV and return as DataFrame."""
        self.logger.info("downloading_dataset", dataset=dataset_label, url=url)
        response = self.http_client.get(url)
        response.raise_for_status()

        content_type = response.headers.get("content-type", "")

        # Handle plain CSV response (some CMS URLs return CSV directly)
        if "csv" in content_type or url.lower().endswith(".csv"):
            return pd.read_csv(io.BytesIO(response.content), dtype=str, low_memory=False)

        # Handle ZIP containing CSV
        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            csv_files = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not csv_files:
                raise ValueError(
                    f"No CSV found in ZIP for {dataset_label}. "
                    f"Contents: {zf.namelist()}"
                )
            csv_name = csv_files[0]
            self.logger.info("reading_csv", filename=csv_name)
            return pd.read_csv(io.BytesIO(zf.read(csv_name)), dtype=str, low_memory=False)

    def _parse_dataset(
        self,
        df: pd.DataFrame,
        target_measures: set,
        dataset_label: str,
    ) -> List[Dict[str, Any]]:
        """Parse a CMS quality dataset DataFrame into raw rows."""
        # Normalize column names
        df.columns = [c.strip() for c in df.columns]

        # CMS Provider Data uses different column names across releases
        # Try to find canonical columns by checking multiple name variants
        def find_col(*candidates) -> Optional[str]:
            for c in candidates:
                if c in df.columns:
                    return c
            return None

        ccn_col = find_col(
            "Facility ID", "Provider ID", "CMS Certification Number (CCN)",
            "Provider Number", "PRVDR_NUM", "facilityid"
        )
        measure_col = find_col(
            "Measure ID", "MeasureID", "measure_id", "Measure Name"
        )
        score_col = find_col(
            "Score", "score", "Compared to National", "Value",
            "Standardized Infection Ratio", "SIR"
        )
        comparison_col = find_col(
            "Compared to National", "Compared to national",
            "National Comparison", "Compared To National Rate"
        )
        denominator_col = find_col(
            "Denominator", "Number of Cases", "# of Cases", "Cases"
        )
        footnote_col = find_col("Footnote", "footnote")

        if not ccn_col or not measure_col:
            raise ValueError(
                f"Could not find required columns in {dataset_label}. "
                f"Available columns: {list(df.columns)}"
            )

        rows = []
        for _, row in df.iterrows():
            measure_id = str(row.get(measure_col, "")).strip().upper()
            if measure_id not in target_measures:
                continue

            ccn = str(row.get(ccn_col, "")).strip()
            if not ccn or ccn == "nan":
                continue
            ccn = ccn.zfill(6)

            score = _parse_numeric_score(row.get(score_col)) if score_col else None
            comparison = _normalize_comparison(row.get(comparison_col)) if comparison_col else None
            denominator = _parse_count(row.get(denominator_col)) if denominator_col else None

            # Build metadata from full row
            metadata = {
                k: str(v).strip() for k, v in row.items()
                if pd.notna(v) and str(v).strip() not in ("", "nan")
            }

            rows.append({
                "ccn": ccn,
                "measure_id": measure_id,
                "score": score,
                "national_comparison": comparison,
                "denominator": denominator,
                "dataset": dataset_label,
                "metadata": metadata,
            })

        self.logger.info("dataset_parsed", dataset=dataset_label, rows=len(rows))
        return rows

    def extract(self) -> List[Dict[str, Any]]:
        """Download and parse Complications and HAI datasets."""
        all_rows = []

        if self.comp_url:
            try:
                df = self._download_and_parse_csv(self.comp_url, "complications")
                rows = self._parse_dataset(df, _SURGICAL_COMPLICATIONS_MEASURES, "complications")
                all_rows.extend(rows)
            except Exception as e:
                self.logger.error("complications_download_failed", error=str(e))
                raise

        if self.hai_url:
            try:
                df = self._download_and_parse_csv(self.hai_url, "hai")
                rows = self._parse_dataset(df, _SURGICAL_HAI_MEASURES, "hai")
                all_rows.extend(rows)
            except Exception as e:
                self.logger.error("hai_download_failed", error=str(e))
                raise

        self.logger.info("extract_completed", total_rows=len(all_rows))
        return all_rows

    def validate(self, data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Keep rows with valid CCN and measure ID."""
        valid = [
            r for r in data
            if r.get("ccn") and len(r["ccn"]) == 6 and r["ccn"].isdigit()
            and r.get("measure_id")
        ]
        dropped = len(data) - len(valid)
        if dropped:
            self.logger.warning("validate_dropped_rows", count=dropped)
        self.logger.info("validate_completed", valid=len(valid))
        return valid

    def transform(self, data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Map to complications table schema."""
        reporting_period = date(self.reporting_year, 12, 31)
        results = []
        for row in data:
            results.append({
                "ccn": row["ccn"],
                "measure_id": row["measure_id"],
                "reporting_period": reporting_period,
                "observed_count": row.get("denominator", 0) or 0,
                "risk_adjusted_rate": row.get("score"),
                "national_comparison": row.get("national_comparison"),
                "metadata": row.get("metadata", {}),
                "dataset": row["dataset"],
            })
        self.logger.info("transform_completed", records=len(results))
        return results

    def load(self, data: List[Dict[str, Any]]) -> int:
        """Upsert quality measures into complications table."""
        self.logger.info("load_started", records=len(data))

        with session_scope() as session:
            # Bulk CCN → facility_id lookup
            ccns = list({r["ccn"] for r in data})
            rows = session.execute(
                text("SELECT ccn, facility_id FROM facilities WHERE ccn = ANY(:ccns)"),
                {"ccns": ccns},
            ).fetchall()
            ccn_to_facility_id = {row.ccn: row.facility_id for row in rows}

            matched = sum(1 for r in data if r["ccn"] in ccn_to_facility_id)
            self.logger.info(
                "ccn_match_results",
                matched=matched,
                unmatched=len(data) - matched,
                match_rate=f"{matched / len(data) * 100:.1f}%" if data else "0%",
            )

            loaded = 0
            for record in data:
                facility_id = ccn_to_facility_id.get(record["ccn"])
                if not facility_id:
                    continue

                metadata_json = json.dumps(record.get("metadata", {}))

                session.execute(
                    text("""
                        INSERT INTO complications (
                            source_id, run_id, facility_id,
                            reporting_period, period_type,
                            complication_type, complication_code,
                            observed_count,
                            risk_adjusted_rate, national_comparison,
                            scope_area, metadata
                        ) VALUES (
                            :source_id, :run_id, :facility_id,
                            :reporting_period, 'ANNUAL',
                            :complication_type, :complication_code,
                            :observed_count,
                            :risk_adjusted_rate, :national_comparison,
                            'COMPLICATIONS', :metadata
                        )
                        ON CONFLICT DO NOTHING
                    """),
                    {
                        "source_id": self.source_id,
                        "run_id": self.run_id,
                        "facility_id": facility_id,
                        "reporting_period": record["reporting_period"],
                        "complication_type": record["measure_id"],
                        "complication_code": record["measure_id"],
                        "observed_count": record["observed_count"],
                        "risk_adjusted_rate": record["risk_adjusted_rate"],
                        "national_comparison": record["national_comparison"],
                        "metadata": metadata_json,
                    },
                )
                loaded += 1

        self.logger.info("load_completed", loaded=loaded)
        return loaded

    def test_connection(self) -> bool:
        """Verify at least one configured URL is reachable."""
        test_url = self.comp_url or self.hai_url
        response = self.http_client.head(test_url)
        response.raise_for_status()
        self.logger.info(
            "test_connection_success",
            url=test_url,
            status=response.status_code,
        )
        return True
