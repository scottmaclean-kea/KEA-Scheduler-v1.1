import io
import re
import zipfile
from typing import Dict, Any, List, Tuple

import numpy as np
import pandas as pd
from fastapi import FastAPI, UploadFile, File
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="Scheduler Audit API", version="2.0")


# ---------------------------
# Schedule parsing
# ---------------------------
def _day_to_int(x) -> int | None:
    m = re.search(r"(\d+)", str(x))
    return int(m.group(1)) if m else None


def parse_schedule(schedule_bytes: bytes) -> pd.DataFrame:
    """
    Expected schedule grid: first column is shift name, columns are day numbers (1..30).
    Returns long DF with columns: Shift, Day(int), Physician(str|NaN)
    """
    df = pd.read_excel(io.BytesIO(schedule_bytes), header=0, engine="openpyxl")
    df = df.rename(columns={df.columns[0]: "Shift"}).dropna(subset=["Shift"])

    # Melt day columns
    day_cols = [c for c in df.columns if c != "Shift"]
    long = df.melt(id_vars="Shift", value_vars=day_cols, var_name="Day", value_name="Physician")

    long["Day"] = long["Day"].apply(_day_to_int)
    long["Physician"] = long["Physician"].astype(str).str.strip()
    long.loc[long["Physician"].str.lower().isin(["", "nan", "none"]), "Physician"] = np.nan

    # Drop helper rows if present
    drop_shifts = {"Shift Slot", "Day on Call", "Night on Call"}
    long = long[~long["Shift"].astype(str).isin(drop_shifts)].copy()

    return long


def classify_site(shift: str) -> str:
    s = str(shift)
    if "NEHC" in s:
        return "NEHC"
    if "Intake" in s:
        return "Intake"
    if "Float" in s:
        return "Float"
    if "Acute" in s:
        return "Acute"
    return "Other"


def is_0600(shift: str) -> bool:
    return str(shift).strip().startswith("0600")


def is_2400(shift: str) -> bool:
    return str(shift).strip().startswith("2400")


def june_weekend(day: int) -> bool:
    """
    Assumes June 1 is Monday (matches our earlier analysis for June 2026 in your sheets).
    """
    if day is None or np.isnan(day):
        return False
    weekday = (int(day) - 1) % 7  # Mon=0
    return weekday >= 5


# ---------------------------
# Preferences parsing (ZIP of individual XLSX files)
# ---------------------------
def parse_one_preference_xlsx(xlsx_bytes: bytes, filename: str) -> Dict[str, Any]:
    """
    Extracts:
      - physician name (cell A1)
      - N (row 38 col 37)  -> AK38
      - min (row 40 col 42) -> AP40
      - max (row 42 col 42) -> AP42
      - nights_want (row 59 col 37) -> AK59
      - mornings_want_0600 (row 61 col 37) -> AK61
      - availability grid: for each shift row, day columns 2..31 (B..AE). Non-empty = available.
        shift name for row r is in col 37 (AK) (e.g. "0600 RAH Acute")
    """
    import openpyxl  # local import for faster cold start

    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    ws = wb[wb.sheetnames[0]]

    def cell_num(r: int, c: int) -> float | None:
        v = ws.cell(r, c).value
        if v is None:
            return None
        try:
            return float(v)
        except Exception:
            return None

    name = ws.cell(1, 1).value
    if not isinstance(name, str) or not name.strip():
        # fallback from filename
        name = filename.split(" - ")[0].replace(".xlsx", "").strip()

    N = cell_num(38, 37)
    min_sh = cell_num(40, 42)
    max_sh = cell_num(42, 42)
    nights_want = cell_num(59, 37)
    mornings_want = cell_num(61, 37)

    # Availability grid rows: 7..29 contain shift availability in this template family.
    # We detect rows with a shift label in col 37.
    availability: Dict[str, List[int]] = {}
    for r in range(1, 200):
        shift_label = ws.cell(r, 37).value
        if isinstance(shift_label, str) and re.match(r"^\d{4}\s", shift_label.strip()):
            days_available = []
            for day_col in range(2, 32):  # B..AE (30 days)
                v = ws.cell(r, day_col).value
                if v is not None and str(v).strip() != "":
                    days_available.append(day_col - 1)  # day number
            availability[shift_label.strip()] = days_available

    return {
        "physician": name.strip(),
        "N": int(N) if N is not None and not np.isnan(N) else None,
        "min": int(min_sh) if min_sh is not None and not np.isnan(min_sh) else None,
        "max": int(max_sh) if max_sh is not None and not np.isnan(max_sh) else None,
        "want_nights_2400": int(nights_want) if nights_want is not None and not np.isnan(nights_want) else None,
        "want_0600": int(mornings_want) if mornings_want is not None and not np.isnan(mornings_want) else None,
        "availability": availability,
    }


def parse_preferences_zip(zip_bytes: bytes) -> List[Dict[str, Any]]:
    zf = zipfile.ZipFile(io.BytesIO(zip_bytes))
    xlsx_files = [n for n in zf.namelist() if n.lower().endswith((".xlsx", ".xlsm"))]

    prefs: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    for name in xlsx_files:
        try:
            prefs.append(parse_one_preference_xlsx(zf.read(name), name))
        except Exception as e:
            errors.append({"file": name, "error": str(e)})

    # Put errors at end (frontend can show if needed)
    if errors:
        prefs.append({"_errors": errors})

    return prefs


# ---------------------------
# Audit logic
# ---------------------------
def build_audit(schedule_long: pd.DataFrame, prefs: List[Dict[str, Any]]) -> Dict[str, Any]:
    # Coverage
    total_cells = int(len(schedule_long))
    blank_cells = int(schedule_long["Physician"].isna().sum())

    filled = schedule_long.dropna(subset=["Physician"]).copy()
    filled["Site"] = filled["Shift"].apply(classify_site)
    filled["Is0600"] = filled["Shift"].apply(is_0600)
    filled["Is2400"] = filled["Shift"].apply(is_2400)
    filled["Weekend"] = filled["Day"].apply(june_weekend)

    # Counts from schedule
    by_phys = filled.groupby("Physician").agg(
        assigned_total=("Shift", "size"),
        assigned_0600=("Is0600", "sum"),
        assigned_2400=("Is2400", "sum"),
        weekend_shifts=("Weekend", "sum"),
        acute=("Site", lambda s: int((s == "Acute").sum())),
        nehc=("Site", lambda s: int((s == "NEHC").sum())),
        intake=("Site", lambda s: int((s == "Intake").sum())),
        float=("Site", lambda s: int((s == "Float").sum())),
    ).reset_index()

    # Normalize physician names for joins (simple; extend if needed)
    def norm(n: str) -> str:
        return re.sub(r"\s+", " ", str(n).strip()).lower()

    by_phys["phys_key"] = by_phys["Physician"].apply(norm)

    prefs_rows = [p for p in prefs if "physician" in p]
    pref_df = pd.DataFrame(prefs_rows)
    if not pref_df.empty:
        pref_df["phys_key"] = pref_df["physician"].apply(norm)
    else:
        pref_df = pd.DataFrame(columns=["physician","phys_key","N","min","max","want_nights_2400","want_0600"])

    merged = by_phys.merge(pref_df, on="phys_key", how="left")

    # Fairness comparisons
    merged["requested_N"] = merged["N"]
    merged["min_pref"] = merged["min"]
    merged["max_pref"] = merged["max"]
    merged["want_0600"] = merged["want_0600"]
    merged["want_2400"] = merged["want_nights_2400"]

    # Extras over N
    merged["extra_over_N"] = np.where(
        merged["requested_N"].notna(),
        np.maximum(0, merged["assigned_total"] - merged["requested_N"]),
        np.nan
    )

    # One-free allowance for 0600/2400
    def allowance(req):
        if pd.isna(req):
            return np.nan
        return max(1, int(req))

    merged["allow_0600"] = merged["want_0600"].apply(allowance)
    merged["allow_2400"] = merged["want_2400"].apply(allowance)

    merged["unwanted_0600_over_allow"] = np.where(
        merged["allow_0600"].notna(),
        np.maximum(0, merged["assigned_0600"] - merged["allow_0600"]),
        np.nan
    )
    merged["unwanted_2400_over_allow"] = np.where(
        merged["allow_2400"].notna(),
        np.maximum(0, merged["assigned_2400"] - merged["allow_2400"]),
        np.nan
    )

    # Min/Max violations
    merged["below_min"] = np.where(
        merged["min_pref"].notna(),
        np.maximum(0, merged["min_pref"] - merged["assigned_total"]),
        np.nan
    )
    merged["above_max"] = np.where(
        merged["max_pref"].notna(),
        np.maximum(0, merged["assigned_total"] - merged["max_pref"]),
        np.nan
    )

    # Summary distributions
    dist = merged["assigned_total"].value_counts().sort_index().to_dict()

    # Biggest issues
    # (1) People whose assigned_total far from requested_N
    merged["abs_diff_N"] = np.where(
        merged["requested_N"].notna(),
        (merged["assigned_total"] - merged["requested_N"]).abs(),
        np.nan
    )
    top_N_miss = (
        merged.dropna(subset=["abs_diff_N"])
        .sort_values(["abs_diff_N","assigned_total"], ascending=[False, False])
        .head(15)[["Physician","requested_N","assigned_total","min_pref","max_pref","below_min","above_max"]]
        .to_dict(orient="records")
    )

    # (2) Unwanted 0600/2400 beyond allowance
    top_unwanted = (
        merged.dropna(subset=["unwanted_0600_over_allow","unwanted_2400_over_allow"])
        .assign(total_unwanted=lambda d: d["unwanted_0600_over_allow"] + d["unwanted_2400_over_allow"])
        .sort_values(["total_unwanted","unwanted_2400_over_allow","unwanted_0600_over_allow"], ascending=False)
        .head(15)[["Physician","want_0600","assigned_0600","allow_0600","unwanted_0600_over_allow",
                   "want_2400","assigned_2400","allow_2400","unwanted_2400_over_allow"]]
        .to_dict(orient="records")
    )

    # Coverage blanks by shift/day
    blanks = schedule_long[schedule_long["Physician"].isna()].copy()
    blanks = blanks.sort_values(["Day","Shift"])
    blanks_list = blanks[["Day","Shift"]].head(50).to_dict(orient="records")

    # Return a compact payload + full table (frontend can render)
    full_table = merged.drop(columns=["phys_key","physician","N","min","max","want_nights_2400"]).to_dict(orient="records")

    return {
        "coverage": {
            "cells_total": total_cells,
            "cells_blank": blank_cells,
            "blank_rate": (blank_cells / total_cells) if total_cells else 0,
        },
        "distribution": {"assigned_total_counts": dist},
        "highlights": {
            "top_requestedN_misses": top_N_miss,
            "top_unwanted_0600_2400": top_unwanted,
            "blank_slots_sample": blanks_list,
        },
        "table": full_table,
        "notes": [
            "Allowance rule implemented: allow_0600 = max(1, want_0600); allow_2400 = max(1, want_2400).",
            "Unwanted counts are assigned minus allowance (floored at 0).",
            "Requested N comparison uses the N cell from each preference file. If N is missing, those rows will show nulls.",
        ],
    }


# ---------------------------
# API
# ---------------------------
@app.post("/api/audit")
async def audit(schedule: UploadFile = File(...), preferences_zip: UploadFile = File(...)):
    schedule_bytes = await schedule.read()
    zip_bytes = await preferences_zip.read()

    sched_long = parse_schedule(schedule_bytes)
    prefs = parse_preferences_zip(zip_bytes)

    result = build_audit(sched_long, prefs)
    return JSONResponse(result)


# ---------------------------
# Static frontend
# ---------------------------
app.mount("/", StaticFiles(directory="frontend/dist", html=True), name="static")
