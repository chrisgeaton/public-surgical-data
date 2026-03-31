"""
CMS OPPS APC Taxonomy Collector

Updates is_surgical on APC procedure codes using the authoritative
CMS Hospital Outpatient Prospective Payment System (OPPS) Final Rule
Addendum A, which assigns a Status Indicator (SI) to each APC group.

Surgical status indicators (is_surgical = True):
    T  - Significant Procedure, Multiple Reduction Applies
    S  - Significant Procedure, Not Discounted When Multiple
    J1 - Comprehensive APC (billed separately)
    J2 - Comprehensive APC (certain implant procedures)

Non-surgical status indicators (is_surgical = False):
    V  - Medical Visit to Clinic or Emergency Department
    X  - Ancillary Service
    Q1-Q3 - Packaged service/item
    R  - Blood and blood products
    U  - Brachytherapy source
    P  - Partial hospitalization per diem
    N  - Non-pass-through drug/nonimplantable biological
    G  - Pass-through drug/biological/device

Data Source:
    CMS OPPS Final Rule Addendum A (ZIP containing Excel).
    Configure zip_url in sources.yaml. Update the URL each year when
    CMS publishes the new OPPS Final Rule (typically November).

    CY2023: https://www.cms.gov/files/zip/2023-nfrm-opps-addenda.zip
    CY2024: https://www.cms.gov/files/zip/2024-nfrm-opps-addenda.zip

Addendum A column structure (Excel):
    APC | Short Descriptor | SI | Relative Weight | Payment Rate | Copayment
"""

import io
import zipfile
from typing import Any, Dict, List, Optional

import httpx
import pandas as pd
from sqlalchemy import text

from surgical_data.config import config as app_config
from surgical_data.core.base_collector import BaseCollector
from surgical_data.database import session_scope
from surgical_data.logger import get_logger

logger = get_logger(__name__)

# OPPS status indicators that indicate a surgical/significant procedure.
# Source: CMS OPPS payment indicator definitions.
_SURGICAL_STATUS_INDICATORS = {"T", "S", "J1", "J2"}

# APC codes that carry a "surgical" status indicator but are not OR-based procedures.
# These are explicitly overridden to is_surgical = False.
#   5627 - Radiation Therapy (SI=S: significant but not surgical)
#   8011 - Comprehensive Observation Services (SI=J1: comprehensive APC, not OR)
_NON_SURGICAL_APC_OVERRIDES = {"5627", "8011"}


class Collector(BaseCollector):
    """Updates is_surgical on APC procedures from CMS OPPS Addendum A.

    This is a taxonomy fixup collector — it only sets the is_surgical flag
    on existing APC records in the procedures table. Run after
    cms_outpatient_hospital to apply correct surgical classification.

    Configuration (sources.yaml):
        zip_url: Direct URL to the OPPS Final Rule addenda ZIP file.
                 Update each year when CMS publishes the new OPPS Final Rule.
    """

    REQUEST_TIMEOUT = 60.0

    def __init__(self, source_code: Optional[str] = None, run_type: str = "FULL_REFRESH"):
        super().__init__(source_code=source_code or "apc_taxonomy", run_type=run_type)
        source_cfg = app_config.sources.get("sources", {}).get(self.source_code, {})
        self.zip_url = source_cfg.get("zip_url", "").strip()
        if not self.zip_url:
            raise ValueError(
                f"zip_url not set for '{self.source_code}' in config/sources.yaml. "
                "Set it to the CMS OPPS Final Rule addenda ZIP URL, e.g.: "
                "https://www.cms.gov/files/zip/2023-nfrm-opps-addenda.zip"
            )
        self.http_client = httpx.Client(timeout=self.REQUEST_TIMEOUT, follow_redirects=True)

    def __del__(self):
        if hasattr(self, "http_client"):
            self.http_client.close()

    def extract(self) -> List[Dict[str, Any]]:
        """Download OPPS addenda ZIP and parse Addendum A into raw APC rows."""
        self.logger.info("downloading_addendum_a", url=self.zip_url)
        response = self.http_client.get(self.zip_url)
        response.raise_for_status()

        # Verify we got a ZIP, not a redirect to a license/login page
        content_type = response.headers.get("content-type", "")
        if "zip" not in content_type and "octet-stream" not in content_type:
            raise ValueError(
                f"Expected ZIP file but received content-type: {content_type!r}. "
                "The CMS URL may require a license agreement. "
                "Download the file manually and place it at the path configured in zip_url."
            )

        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            # Select Addendum A xlsx (not Addendum B, which maps HCPCS to APCs)
            addendum_a_files = [
                n for n in zf.namelist()
                if "addendum a" in n.lower() and n.lower().endswith(".xlsx")
            ]
            if not addendum_a_files:
                xlsx_files = [n for n in zf.namelist() if n.lower().endswith(".xlsx")]
                raise ValueError(
                    f"Could not find Addendum A xlsx in ZIP. "
                    f"Available xlsx files: {xlsx_files}"
                )
            xlsx_name = addendum_a_files[0]
            self.logger.info("parsing_xlsx", filename=xlsx_name)
            xlsx_bytes = zf.read(xlsx_name)

        # Read all rows as strings, find the header row dynamically
        df_raw = pd.read_excel(io.BytesIO(xlsx_bytes), header=None, dtype=str)

        header_row = None
        for i, row in df_raw.iterrows():
            row_vals = [str(v).strip().upper() for v in row if pd.notna(v)]
            # Header row contains "APC" and "SI" (or "STATUS INDICATOR")
            if "APC" in row_vals and ("SI" in row_vals or any("STATUS" in v for v in row_vals)):
                header_row = i
                break

        if header_row is None:
            raise ValueError("Could not locate header row in Addendum A Excel")

        df = pd.read_excel(io.BytesIO(xlsx_bytes), header=header_row, dtype=str)
        df.columns = [str(c).strip().upper() for c in df.columns]

        # Locate APC and SI columns
        apc_col = next((c for c in df.columns if c == "APC"), None)
        si_col = next(
            (c for c in df.columns if c == "SI" or "STATUS" in c),
            None,
        )

        if apc_col is None or si_col is None:
            raise ValueError(
                f"Required columns not found. Available columns: {list(df.columns)}"
            )

        rows = []
        for _, row in df.iterrows():
            apc_val = str(row[apc_col]).strip() if pd.notna(row[apc_col]) else ""
            if not apc_val or not apc_val.split(".")[0].isdigit():
                continue
            apc = str(int(float(apc_val)))
            si = str(row[si_col]).strip().upper() if pd.notna(row[si_col]) else ""
            rows.append({"apc": apc, "si": si})

        self.logger.info("extract_completed", rows=len(rows))
        return rows

    def validate(self, data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Drop rows without a valid APC code or status indicator."""
        valid = [r for r in data if r["apc"].isdigit() and r["si"]]
        dropped = len(data) - len(valid)
        if dropped:
            self.logger.warning("validate_dropped_rows", count=dropped)
        self.logger.info("validate_completed", valid=len(valid))
        return valid

    def transform(self, data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Map OPPS status indicator to is_surgical boolean."""
        results = []
        for row in data:
            is_surgical = (
                row["si"] in _SURGICAL_STATUS_INDICATORS
                and row["apc"] not in _NON_SURGICAL_APC_OVERRIDES
            )
            results.append({"apc": row["apc"], "is_surgical": is_surgical})

        surgical = sum(1 for r in results if r["is_surgical"])
        self.logger.info(
            "transform_completed",
            total=len(results),
            surgical=surgical,
            non_surgical=len(results) - surgical,
        )
        return results

    def load(self, data: List[Dict[str, Any]]) -> int:
        """Bulk-update is_surgical on existing APC rows in procedures."""
        self.logger.info("load_started", records=len(data))
        updated = 0

        with session_scope() as session:
            for row in data:
                result = session.execute(
                    text("""
                        UPDATE procedures
                        SET is_surgical = :is_surgical
                        WHERE code_type = 'APC' AND code = :apc
                    """),
                    {"is_surgical": row["is_surgical"], "apc": row["apc"]},
                )
                updated += result.rowcount

        self.logger.info("load_completed", updated=updated)
        return updated

    def test_connection(self) -> bool:
        response = self.http_client.head(self.zip_url)
        response.raise_for_status()
        self.logger.info(
            "test_connection_success",
            url=self.zip_url,
            status=response.status_code,
        )
        return True
