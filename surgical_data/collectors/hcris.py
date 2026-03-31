"""
CMS HCRIS Hospital Cost Report Collector

Extracts Operating Room (OR) cost center data from the CMS Healthcare Cost
Report Information System (HCRIS) Hospital form 2552-10 annual files.

Data Source:
    CMS HCRIS Hospital (Form 2552-10) Annual Files.
    Configure zip_url in sources.yaml. Update each year when CMS publishes
    the new fiscal year data (typically spring of following year).

    FY2021: https://www.cms.gov/files/zip/hosp10fy2021.zip
    FY2022: https://www.cms.gov/files/zip/hosp10fy2022.zip

File structure inside ZIP:
    HOSP10_RPT_{year}.CSV   — Report headers (CCN, fiscal year, status)
    HOSP10_NMRC_{year}.CSV  — Numeric worksheet data (wksht, line, col, value)
    HOSP10_ALPHA_{year}.CSV — Alphanumeric data (not needed)

HCRIS worksheet targeting:
    Worksheet A (Reclassification and Adjustment of Trial Balance):
        WKSHT_CD = 'A', LINE_NUM = '3600'  → Operating Room (cost center 36)
        CLMN_NUM = '0100' → Salaries/wages (labor costs)
        CLMN_NUM = '0200' → Other costs (supplies, overhead)
        CLMN_NUM = '0300' → Total direct costs

    Worksheet S-3, Part I (Statistical Data):
        WKSHT_CD = 'S300001', LINE_NUM = '3600' → OR departmental stats
        CLMN_NUM = '0100' → Total salary costs for OR dept
        CLMN_NUM = '0200' → Contract labor costs

    Note: Column semantics vary slightly across MACs and cost report years.
    The collector stores ALL columns for line 3600 in metadata JSONB so that
    the analysis layer can select the most appropriate column.

RPT status codes (report status):
    2500 = Final
    2520 = Amended  (more current than Final — use if available)
    2540 = Settlement (use in preference to Final/Amended)
    Status priority: 2540 > 2520 > 2500 (keep highest per CCN)

Loads into:
    facility_costs table — one row per CCN/fiscal year/cost_center/source
    cost_center = 'OR'
    total_costs = sum of Worksheet A line 3600 columns (best-effort total)
    labor_costs = Worksheet A col 0100 (salaries)
    supply_costs = Worksheet A col 0200 (supplies/other)
    metadata = all extracted columns for that row
"""

import io
import zipfile
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

import httpx
import pandas as pd
from sqlalchemy import text

from surgical_data.config import config as app_config
from surgical_data.core.base_collector import BaseCollector
from surgical_data.database import session_scope
from surgical_data.logger import get_logger

logger = get_logger(__name__)

# Report status codes — higher means more final/authoritative
_RPT_STATUS_PRIORITY = {"2500": 1, "2520": 2, "2540": 3}

# OR cost center line number in HCRIS Worksheet A000000.
# In CMS-2552-10, line 50 = Operating Room, stored as '05000' in HCRIS.
# (This is the pre-defined ancillary cost center line, not sequential.)
_OR_LINE_NUM = "05000"

# Worksheets to extract OR data from:
#   A000000 = Worksheet A (Trial Balance of Expenses) — direct departmental costs
#   B100000 = Worksheet B-1 (Cost Allocation) — fully allocated costs after step-down
_TARGET_WORKSHEETS = {"A000000", "B100000"}

# Column number mappings for Worksheet A000000 (CMS-2552-10) line 05000:
#   00100 = Gross salaries/wages (direct labor cost)
#   00300 = Total direct costs (salaries + benefits + supplies; before reclassification)
#   00700 = Net adjusted costs (after reclassifications; best proxy for true OR cost)
_COL_SALARIES = "00100"   # Gross salaries/wages
_COL_SUPPLIES = "00200"   # Other direct costs (benefits, supplies, contract labor)
_COL_TOTAL    = "00700"   # Total adjusted costs (after reclassification — most accurate)

# Chunk size for reading the large NMRC CSV (typically 500MB-1.5GB uncompressed)
_NMRC_CHUNK_SIZE = 200_000


def _safe_decimal(val: Any) -> Optional[Decimal]:
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    try:
        return Decimal(str(val).strip())
    except InvalidOperation:
        return None


class Collector(BaseCollector):
    """CMS HCRIS Operating Room cost center data collector.

    Downloads and parses the HCRIS Hospital Form 2552-10 annual ZIP to extract
    OR departmental costs (labor, supply, total) for each hospital. Loads into
    facility_costs table, enabling cost-per-case benchmarking.

    Run AFTER cms_inpatient_hospital and cms_outpatient_hospital so that the
    CCN → facility_id mapping is already populated.

    Configuration (sources.yaml):
        zip_url:      Direct URL to the HCRIS annual ZIP file.
        fiscal_year:  Fiscal year of the data (e.g. 2022).
    """

    REQUEST_TIMEOUT = 300.0  # Large file download

    def __init__(self, source_code: Optional[str] = None, run_type: str = "FULL_REFRESH"):
        super().__init__(source_code=source_code or "hcris", run_type=run_type)
        source_cfg = app_config.sources.get("sources", {}).get(self.source_code, {})
        self.zip_url = source_cfg.get("zip_url", "").strip()
        self.fiscal_year = int(source_cfg.get("fiscal_year", 2022))

        if not self.zip_url:
            raise ValueError(
                f"zip_url not set for '{self.source_code}' in config/sources.yaml. "
                "Set it to the CMS HCRIS annual ZIP URL, e.g.: "
                "https://www.cms.gov/files/zip/hosp10fy2022.zip"
            )
        self.http_client = httpx.Client(timeout=self.REQUEST_TIMEOUT, follow_redirects=True)

    def __del__(self):
        if hasattr(self, "http_client"):
            self.http_client.close()

    def _find_csv_in_zip(self, zf: zipfile.ZipFile, pattern: str) -> Optional[str]:
        """Find a CSV file in the ZIP by case-insensitive pattern match."""
        matches = [n for n in zf.namelist() if pattern.lower() in n.lower() and n.lower().endswith(".csv")]
        return matches[0] if matches else None

    def extract(self) -> List[Dict[str, Any]]:
        """Download HCRIS ZIP and parse OR cost center rows from RPT + NMRC files."""
        self.logger.info("downloading_hcris", url=self.zip_url, fiscal_year=self.fiscal_year)
        response = self.http_client.get(self.zip_url)
        response.raise_for_status()

        content_type = response.headers.get("content-type", "")
        if "zip" not in content_type and "octet-stream" not in content_type:
            raise ValueError(
                f"Expected ZIP but received content-type: {content_type!r}. "
                "The CMS URL may require browser access. Download manually and update zip_url."
            )

        zip_bytes = response.content
        self.logger.info("zip_downloaded", size_mb=round(len(zip_bytes) / 1_048_576, 1))

        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            rpt_name = self._find_csv_in_zip(zf, "_rpt")
            nmrc_name = self._find_csv_in_zip(zf, "_nmrc")

            if not rpt_name or not nmrc_name:
                raise ValueError(
                    f"Could not find RPT and NMRC CSV files in ZIP. "
                    f"Available files: {zf.namelist()}"
                )

            self.logger.info("parsing_rpt", filename=rpt_name)
            rpt_bytes = zf.read(rpt_name)
            self.logger.info("parsing_nmrc_chunks", filename=nmrc_name)
            nmrc_bytes = zf.read(nmrc_name)

        # HCRIS CSV files have NO header row — columns are positional.
        # CMS-2552-10 RPT file column order (19 columns):
        _RPT_COLS = [
            "RPT_REC_NUM", "PRVDR_CTRL_TYPE_CD", "CCN", "NPI",
            "STATUS", "FY_BEGIN", "FY_END", "PROC_DT",
            "INITL_RPT_SW", "LAST_RPT_SW", "TRNSMTL_NUM", "FI_NUM",
            "ADR_VNDR_CD", "FI_CREAT_DT", "UTIL_CD", "NPR_DT",
            "SPEC_IND", "INITL_SMBL", "LAST_SMBL",
        ]

        # Parse RPT: keep one report per CCN, preferring most-final status
        rpt_df = pd.read_csv(
            io.BytesIO(rpt_bytes),
            header=None,
            dtype=str,
            low_memory=False,
        )
        # Assign known column names; truncate or pad if actual count differs
        actual_cols = len(rpt_df.columns)
        rpt_df.columns = _RPT_COLS[:actual_cols] + [f"_col{i}" for i in range(actual_cols - len(_RPT_COLS))]

        required_rpt_cols = {"RPT_REC_NUM", "CCN", "FY_BEGIN", "FY_END", "STATUS"}
        missing = required_rpt_cols - set(rpt_df.columns)
        if missing:
            raise ValueError(f"RPT file missing expected columns: {missing}. Actual shape: {rpt_df.shape}")

        # Keep one row per CCN: highest status priority, then latest report
        rpt_df["_status_rank"] = rpt_df["STATUS"].map(
            lambda s: _RPT_STATUS_PRIORITY.get(str(s).strip(), 0)
        )
        rpt_df = (
            rpt_df.sort_values("_status_rank", ascending=False)
            .groupby("CCN", sort=False)
            .first()
            .reset_index()
        )

        ccn_to_rpt: Dict[str, Dict] = {
            row["CCN"].strip().zfill(6): {
                "rpt_rec_num": str(row["RPT_REC_NUM"]).strip(),
                "fy_begin": str(row["FY_BEGIN"]).strip(),
                "fy_end": str(row["FY_END"]).strip(),
                "status": str(row["STATUS"]).strip(),
            }
            for _, row in rpt_df.iterrows()
            if str(row["CCN"]).strip()
        }
        valid_rec_nums = {v["rpt_rec_num"] for v in ccn_to_rpt.values()}
        self.logger.info("rpt_parsed", hospitals=len(ccn_to_rpt))

        # HCRIS NMRC file column order (5 columns, no header):
        _NMRC_COLS = ["RPT_REC_NUM", "WKSHT_CD", "LINE_NUM", "CLMN_NUM", "ITM_VAL_NUM"]

        # Parse NMRC in chunks; keep only OR cost center rows from target worksheets
        or_rows: List[Dict] = []
        chunks_read = 0
        for chunk in pd.read_csv(
            io.BytesIO(nmrc_bytes),
            header=None,
            names=_NMRC_COLS,
            dtype=str,
            chunksize=_NMRC_CHUNK_SIZE,
            low_memory=False,
        ):
            chunk.columns = [c.strip().upper() for c in chunk.columns]
            mask = (
                chunk.get("RPT_REC_NUM", pd.Series(dtype=str)).isin(valid_rec_nums)
                & chunk.get("LINE_NUM", pd.Series(dtype=str)).str.strip().eq(_OR_LINE_NUM)
                & chunk.get("WKSHT_CD", pd.Series(dtype=str)).str.strip().isin(_TARGET_WORKSHEETS)
            )
            filtered = chunk[mask]
            if not filtered.empty:
                or_rows.extend(filtered.to_dict("records"))
            chunks_read += 1
            if chunks_read % 10 == 0:
                self.logger.info("nmrc_progress", chunks=chunks_read, or_rows_found=len(or_rows))

        self.logger.info("nmrc_parsed", total_chunks=chunks_read, or_rows=len(or_rows))

        # Build rec_num → CCN reverse lookup
        rec_to_ccn = {v["rpt_rec_num"]: ccn for ccn, v in ccn_to_rpt.items()}

        # Group by CCN: aggregate column values for OR cost center
        ccn_data: Dict[str, Dict] = {}
        for row in or_rows:
            rec_num = str(row.get("RPT_REC_NUM", "")).strip()
            ccn = rec_to_ccn.get(rec_num)
            if not ccn:
                continue

            wksht = str(row.get("WKSHT_CD", "")).strip()
            clmn = str(row.get("CLMN_NUM", "")).strip().zfill(4)
            val = _safe_decimal(row.get("ITM_VAL_NUM"))
            if val is None:
                continue

            if ccn not in ccn_data:
                rpt_info = ccn_to_rpt[ccn]
                ccn_data[ccn] = {
                    "ccn": ccn,
                    "fy_begin": rpt_info["fy_begin"],
                    "fy_end": rpt_info["fy_end"],
                    "status": rpt_info["status"],
                    "wksht_a": {},      # col → value (Worksheet A direct costs)
                    "wksht_b": {},      # col → value (Worksheet B allocated costs)
                }

            if wksht == "A000000":
                ccn_data[ccn]["wksht_a"][clmn] = float(val)
            else:
                ccn_data[ccn]["wksht_b"][clmn] = float(val)

        rows = list(ccn_data.values())
        self.logger.info("extract_completed", rows=len(rows))
        return rows

    def validate(self, data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Keep only rows with a valid 6-digit CCN and at least one cost column."""
        valid = []
        for row in data:
            ccn = str(row.get("ccn", "")).strip()
            if len(ccn) != 6 or not ccn.isdigit():
                continue
            # Must have at least one cost value from Worksheet A
            if not row.get("wksht_a") and not row.get("wksht_s3"):
                continue
            valid.append(row)
        dropped = len(data) - len(valid)
        if dropped:
            self.logger.warning("validate_dropped_rows", count=dropped)
        self.logger.info("validate_completed", valid=len(valid))
        return valid

    def transform(self, data: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Extract labor, supply, and total costs from worksheet columns."""
        results = []
        for row in data:
            wksht_a = row.get("wksht_a", {})
            wksht_b = row.get("wksht_b", {})

            # Worksheet A000000 line 05000 (OR) column semantics (CMS-2552-10):
            #   00100 = Gross salaries/wages
            #   00200 = Other direct costs (benefits, supplies)
            #   00700 = Total adjusted costs (after reclassifications) ← preferred total
            labor = wksht_a.get(_COL_SALARIES)
            supply = wksht_a.get(_COL_SUPPLIES)
            total_col = wksht_a.get(_COL_TOTAL)  # col 00700 = adjusted total

            # Best-effort total: use col 00700, fall back to max positive value in A
            if total_col and total_col > 0:
                total_costs = total_col
            elif wksht_a:
                pos_vals = [v for v in wksht_a.values() if v > 0]
                total_costs = max(pos_vals) if pos_vals else None
            elif wksht_b:
                pos_vals = [v for v in wksht_b.values() if v > 0]
                total_costs = max(pos_vals) if pos_vals else None
            else:
                total_costs = None

            # Parse fiscal year end date → fiscal year integer
            fy_end = row.get("fy_end", "")
            try:
                fiscal_year = int(fy_end[:4]) if fy_end else self.fiscal_year
            except (ValueError, TypeError):
                fiscal_year = self.fiscal_year

            results.append({
                "ccn": row["ccn"],
                "fiscal_year": fiscal_year,
                "fy_begin": row.get("fy_begin"),
                "fy_end": row.get("fy_end"),
                "total_costs": Decimal(str(round(total_costs))) if total_costs else None,
                "labor_costs": Decimal(str(round(labor))) if labor else None,
                "supply_costs": Decimal(str(round(supply))) if supply else None,
                "metadata": {
                    "wksht_a": row.get("wksht_a"),
                    "wksht_b": row.get("wksht_b"),
                    "rpt_status": row.get("status"),
                },
            })

        with_total = sum(1 for r in results if r["total_costs"])
        self.logger.info(
            "transform_completed",
            total=len(results),
            with_total_costs=with_total,
        )
        return results

    def load(self, data: List[Dict[str, Any]]) -> int:
        """Upsert OR cost data into facility_costs, joining on CCN → facility_id."""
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

                # Parse period dates
                try:
                    period_begin = (
                        pd.to_datetime(record["fy_begin"]).date()
                        if record.get("fy_begin") else None
                    )
                    period_end = (
                        pd.to_datetime(record["fy_end"]).date()
                        if record.get("fy_end") else None
                    )
                except Exception:
                    period_begin = None
                    period_end = None

                session.execute(
                    text("""
                        INSERT INTO facility_costs (
                            source_id, run_id, facility_id,
                            fiscal_year, cost_report_period_begin, cost_report_period_end,
                            cost_center,
                            total_costs, labor_costs, supply_costs,
                            payer_type, scope_area, metadata
                        ) VALUES (
                            :source_id, :run_id, :facility_id,
                            :fiscal_year, :period_begin, :period_end,
                            'OR',
                            :total_costs, :labor_costs, :supply_costs,
                            'ALL_PAYER', 'COST', :metadata
                        )
                        ON CONFLICT (facility_id, fiscal_year, cost_center, payer_type, source_id)
                        DO UPDATE SET
                            total_costs               = EXCLUDED.total_costs,
                            labor_costs               = EXCLUDED.labor_costs,
                            supply_costs              = EXCLUDED.supply_costs,
                            cost_report_period_begin  = EXCLUDED.cost_report_period_begin,
                            cost_report_period_end    = EXCLUDED.cost_report_period_end,
                            metadata                  = EXCLUDED.metadata,
                            run_id                    = EXCLUDED.run_id
                    """),
                    {
                        "source_id": self.source_id,
                        "run_id": self.run_id,
                        "facility_id": facility_id,
                        "fiscal_year": record["fiscal_year"],
                        "period_begin": period_begin,
                        "period_end": period_end,
                        "total_costs": record["total_costs"],
                        "labor_costs": record["labor_costs"],
                        "supply_costs": record["supply_costs"],
                        "metadata": str(record["metadata"]).replace("'", '"'),
                    },
                )
                loaded += 1

        self.logger.info("load_completed", loaded=loaded)
        return loaded

    def test_connection(self) -> bool:
        """HEAD request to verify the ZIP URL is reachable."""
        response = self.http_client.head(self.zip_url)
        response.raise_for_status()
        content_length = response.headers.get("content-length", "unknown")
        self.logger.info(
            "test_connection_success",
            url=self.zip_url,
            status=response.status_code,
            content_length=content_length,
        )
        return True
