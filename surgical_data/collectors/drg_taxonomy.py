"""
CMS DRG Taxonomy Collector

Updates is_surgical on DRG procedure codes using the authoritative
MS-DRG partition published in the CMS IPPS Final Rule Table 5.

The Table 5 Excel contains one row per DRG with a 'Type' column
that is 'SURG' or 'MED'. Pre-MDC DRGs (transplants, ECMO, etc.)
have a blank Type and are classified via _PRE_MDC_SURGICAL_DRGS.

Data Source:
    CMS IPPS Final Rule Table 5 (ZIP containing Excel)
    Configure zip_url in sources.yaml. Update the URL each year when
    CMS publishes the new IPPS Final Rule.

    FY2023: https://www.cms.gov/files/zip/fy2023-ipps-fr-table-5.zip
    FY2024: https://www.cms.gov/files/zip/fy2024-ipps-fr-table-5.zip

Column structure (Table 5 Excel):
    MS-DRG | Post-Acute DRG | Special Pay DRG | MDC | Type | MS-DRG Title |
    Weights | Geometric Mean LOS | Arithmetic Mean LOS | ...
    Type values: SURG, MED, or blank (pre-MDC)

Also loads:
    relative_weight     (Weights column) into procedures.relative_weight
    geometric_mean_los  (Geometric Mean LOS) into procedures.geometric_mean_los

These enable:
    - Case mix-adjusted OR efficiency benchmarking (weighted cases per OR)
    - Seeding duration estimates for Periop Planner Procedure Duration feature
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

# Pre-MDC DRGs that are in the surgical partition.
# These have no MDC in Table 5 and their Type cell is blank.
# Source: CMS MS-DRG v40/v41 Appendix A Definitions Manual.
_PRE_MDC_SURGICAL_DRGS = {
    "001", "003", "004", "005", "006", "007",
    "008", "010", "011", "012", "013", "014", "016", "017",
    "020", "021", "022",
}


class Collector(BaseCollector):
    """Updates is_surgical on DRG procedures from CMS IPPS Table 5.

    This is a taxonomy fixup collector — it does not insert new rows into
    procedure_volumes. It only sets the is_surgical flag on existing DRG
    records in the procedures table using the authoritative CMS partition.

    Run after cms_inpatient_hospital to correct any heuristic-assigned flags.
    Configuration (sources.yaml):
        zip_url: Direct URL to the IPPS Final Rule Table 5 ZIP file.
                 Update this URL each year when CMS publishes new IPPS Final Rule.
    """

    REQUEST_TIMEOUT = 60.0

    def __init__(self, source_code: Optional[str] = None, run_type: str = "FULL_REFRESH"):
        super().__init__(source_code=source_code or "drg_taxonomy", run_type=run_type)
        source_cfg = app_config.sources.get("sources", {}).get(self.source_code, {})
        self.zip_url = source_cfg.get("zip_url", "").strip()
        if not self.zip_url:
            raise ValueError(
                f"zip_url not set for '{self.source_code}' in config/sources.yaml. "
                "Set it to the CMS IPPS Final Rule Table 5 ZIP URL, e.g.: "
                "https://www.cms.gov/files/zip/fy2023-ipps-fr-table-5.zip"
            )
        self.http_client = httpx.Client(timeout=self.REQUEST_TIMEOUT, follow_redirects=True)

    def __del__(self):
        if hasattr(self, "http_client"):
            self.http_client.close()

    def extract(self) -> List[Dict[str, Any]]:
        """Download Table 5 ZIP and parse the Excel into raw DRG rows."""
        self.logger.info("downloading_table5", url=self.zip_url)
        response = self.http_client.get(self.zip_url)
        response.raise_for_status()

        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            xlsx_names = [n for n in zf.namelist() if n.lower().endswith(".xlsx")]
            if not xlsx_names:
                raise ValueError(
                    f"No .xlsx file found in ZIP. Contents: {zf.namelist()}"
                )
            xlsx_name = xlsx_names[0]
            self.logger.info("parsing_xlsx", filename=xlsx_name)
            xlsx_bytes = zf.read(xlsx_name)

        # Read with header detection — CMS Table 5 has title rows before the data header.
        # Load all rows as strings, find the header row, then re-read.
        df_raw = pd.read_excel(io.BytesIO(xlsx_bytes), header=None, dtype=str)

        header_row = None
        for i, row in df_raw.iterrows():
            row_vals = [str(v).strip().upper() for v in row if pd.notna(v)]
            if "MS-DRG" in row_vals or "DRG" in row_vals:
                header_row = i
                break

        if header_row is None:
            raise ValueError("Could not locate header row in Table 5 Excel")

        df = pd.read_excel(
            io.BytesIO(xlsx_bytes),
            header=header_row,
            dtype=str,
        )
        df.columns = [str(c).strip().upper() for c in df.columns]

        # Locate required columns by name (resilient to minor column renames)
        drg_col = next(
            (c for c in df.columns if "DRG" in c and "POST" not in c and "SPECIAL" not in c),
            None,
        )
        type_col = next((c for c in df.columns if c == "TYPE"), None)

        if drg_col is None or type_col is None:
            raise ValueError(
                f"Required columns not found. Available columns: {list(df.columns)}"
            )

        # Locate optional relative weight and LOS columns
        weight_col = next(
            (c for c in df.columns if "WEIGHT" in c and "POST" not in c),
            None,
        )
        geo_los_col = next(
            (c for c in df.columns if "GEOMETRIC" in c and "LOS" in c or "MEAN" in c and "GEO" in c),
            None,
        )
        # Fallback: any column containing "GEOMETRIC"
        if geo_los_col is None:
            geo_los_col = next((c for c in df.columns if "GEOMETRIC" in c), None)

        if weight_col:
            self.logger.info("found_weight_column", column=weight_col)
        if geo_los_col:
            self.logger.info("found_geo_los_column", column=geo_los_col)

        rows = []
        for _, row in df.iterrows():
            drg_val = str(row[drg_col]).strip() if pd.notna(row[drg_col]) else ""
            # DRG cells are integers like 1, 3, 23 — normalize to zero-padded 3-digit string
            if not drg_val or not drg_val.split(".")[0].isdigit():
                continue
            drg = str(int(float(drg_val))).zfill(3)
            rtype = str(row[type_col]).strip().upper() if pd.notna(row[type_col]) else ""

            # Parse relative weight (may be formatted as "1.2345" or "1,234.5")
            weight = None
            if weight_col and pd.notna(row[weight_col]):
                try:
                    weight = float(str(row[weight_col]).replace(",", "").strip())
                    if weight <= 0 or weight > 100:  # sanity check
                        weight = None
                except (ValueError, TypeError):
                    weight = None

            # Parse geometric mean LOS
            geo_los = None
            if geo_los_col and pd.notna(row[geo_los_col]):
                try:
                    geo_los = float(str(row[geo_los_col]).replace(",", "").strip())
                    if geo_los <= 0 or geo_los > 365:
                        geo_los = None
                except (ValueError, TypeError):
                    geo_los = None

            rows.append({"drg": drg, "type": rtype, "weight": weight, "geo_los": geo_los})

        self.logger.info("extract_completed", rows=len(rows))
        return rows

    def validate(self, data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Drop rows without a valid 3-digit DRG code."""
        valid = [r for r in data if r["drg"].isdigit() and len(r["drg"]) == 3]
        dropped = len(data) - len(valid)
        if dropped:
            self.logger.warning("validate_dropped_rows", count=dropped)
        self.logger.info("validate_completed", valid=len(valid))
        return valid

    def transform(self, data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Map CMS Table 5 'Type' column to is_surgical boolean."""
        results = []
        for row in data:
            rtype = row["type"]
            drg = row["drg"]
            if rtype == "SURG":
                is_surgical = True
            elif rtype == "MED":
                is_surgical = False
            else:
                # Blank type = pre-MDC DRG; classify by known list
                is_surgical = drg in _PRE_MDC_SURGICAL_DRGS

            results.append({
                "drg": drg,
                "is_surgical": is_surgical,
                "weight": row.get("weight"),
                "geo_los": row.get("geo_los"),
            })

        surgical = sum(1 for r in results if r["is_surgical"])
        with_weight = sum(1 for r in results if r.get("weight") is not None)
        self.logger.info(
            "transform_completed",
            total=len(results),
            surgical=surgical,
            medical=len(results) - surgical,
            with_weight=with_weight,
        )
        return results

    def load(self, data: List[Dict[str, Any]]) -> int:
        """Bulk-update is_surgical on existing DRG rows in procedures."""
        self.logger.info("load_started", records=len(data))
        updated = 0

        with session_scope() as session:
            for row in data:
                result = session.execute(
                    text("""
                        UPDATE procedures
                        SET is_surgical      = :is_surgical,
                            relative_weight  = COALESCE(:relative_weight, relative_weight),
                            geometric_mean_los = COALESCE(:geo_los, geometric_mean_los)
                        WHERE code_type = 'DRG' AND code = :drg
                    """),
                    {
                        "is_surgical": row["is_surgical"],
                        "drg": row["drg"],
                        "relative_weight": row.get("weight"),
                        "geo_los": row.get("geo_los"),
                    },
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
