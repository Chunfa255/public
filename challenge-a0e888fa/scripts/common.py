"""Shared helpers for encoding detection, deterministic numeric parsing, and atomic I/O."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_MISSING_TOKENS: Dict[str, str] = {
    "": "missing_entry",
    "na": "missing_entry",
    "n/a": "missing_entry",
    "nan": "missing_entry",
    "null": "missing_entry",
    "none": "missing_entry",
    "--": "missing_entry",
    "-": "missing_entry",
    "nd": "unmeasured",
    "n.d.": "unmeasured",
    "not detected": "unmeasured",
    "未检出": "unmeasured",
    "未检测": "unmeasured",
    "blq": "below_lod",
    "<lod": "below_lod",
    "lod": "below_lod",
    "bql": "below_lod",
    "-999": "missing_entry",
    "-9999": "missing_entry",
    "-999.0": "missing_entry",
    "9999": "missing_entry",
    "n/app": "not_applicable",
    "不适用": "not_applicable",
}

BELOW_LOD_PATTERN = re.compile(r"^\s*([<≤])\s*([+-]?\d+(?:,\d{3})*(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*(.*)$")

# Unit groups mapping canonical lower-case unit -> (dimension, multiplier_to_base)
UNIT_DIMENSIONS: Dict[str, Tuple[str, Decimal]] = {
    # Mass concentration (base: mg/L)
    "kg/m3": ("conc_mass", Decimal("1000")),
    "g/l": ("conc_mass", Decimal("1000")),
    "mg/ml": ("conc_mass", Decimal("1000")),
    "mg/l": ("conc_mass", Decimal("1")),
    "ug/ml": ("conc_mass", Decimal("1")),
    "μg/ml": ("conc_mass", Decimal("1")),
    "mcg/ml": ("conc_mass", Decimal("1")),
    "ppm": ("conc_mass", Decimal("1")),
    "ug/l": ("conc_mass", Decimal("0.001")),
    "μg/l": ("conc_mass", Decimal("0.001")),
    "ppb": ("conc_mass", Decimal("0.001")),
    "ng/ml": ("conc_mass", Decimal("0.001")),
    "ng/l": ("conc_mass", Decimal("0.000001")),
    # Molar concentration (base: mmol/L)
    "mol/l": ("conc_molar", Decimal("1000")),
    "m": ("conc_molar", Decimal("1000")),
    "mmol/l": ("conc_molar", Decimal("1")),
    "mm": ("conc_molar", Decimal("1")),
    "umol/l": ("conc_molar", Decimal("0.001")),
    "μmol/l": ("conc_molar", Decimal("0.001")),
    "um": ("conc_molar", Decimal("0.001")),
    "μm": ("conc_molar", Decimal("0.001")),
    "nmol/l": ("conc_molar", Decimal("0.000001")),
    "nm_conc": ("conc_molar", Decimal("0.000001")),
    # Mass (base: mg)
    "kg": ("mass", Decimal("1000000")),
    "g": ("mass", Decimal("1000")),
    "mg": ("mass", Decimal("1")),
    "ug": ("mass", Decimal("0.001")),
    "μg": ("mass", Decimal("0.001")),
    "ng": ("mass", Decimal("0.000001")),
    # Length (base: mm)
    "m_len": ("length", Decimal("1000")),
    "cm": ("length", Decimal("10")),
    "mm": ("length", Decimal("1")),
    "um_len": ("length", Decimal("0.001")),
    "nm": ("length", Decimal("0.000001")),
    # Time (base: s)
    "h": ("time", Decimal("3600")),
    "hr": ("time", Decimal("3600")),
    "min": ("time", Decimal("60")),
    "s": ("time", Decimal("1")),
    "ms": ("time", Decimal("0.001")),
    # Specific capacity (base: mAh/g)
    "mah/g": ("spec_cap", Decimal("1")),
    "ah/g": ("spec_cap", Decimal("1000")),
    "mah/kg": ("spec_cap", Decimal("0.001")),
    # Fraction / Percent (base: %)
    "%": ("ratio", Decimal("1")),
    "wt%": ("ratio", Decimal("1")),
    "fraction": ("ratio", Decimal("100")),
}

UNIT_ALIASES: Dict[str, str] = {
    "µg/ml": "ug/ml",
    "μg/ml": "ug/ml",
    "ug/mL": "ug/ml",
    "mg/L": "mg/l",
    "mg/mL": "mg/ml",
    "g/L": "g/l",
    "µg/l": "ug/l",
    "μg/l": "ug/l",
    "ng/mL": "ng/ml",
    "ng/L": "ng/l",
    "µmol/l": "umol/l",
    "μmol/l": "umol/l",
    "µg": "ug",
    "μg": "ug",
    "mah g-1": "mah/g",
    "mah·g-1": "mah/g",
    "mg l-1": "mg/l",
    "mg·l-1": "mg/l",
    "μg ml-1": "ug/ml",
    "ug ml-1": "ug/ml",
}

FORBIDDEN_IMPUTE_HINTS = ("impute", "mean_fill", "median_fill", "infer_population")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(text, encoding=encoding, newline="")
    tmp.replace(path)


def atomic_write_json(path: Path, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_json_safe(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def normalize_cell_text(val: Any, use_nfkc: bool = True, strip_invisible: bool = True) -> str:
    if val is None:
        return ""
    s = str(val)
    if strip_invisible:
        s = s.replace("\ufeff", "").replace("\u200b", "").replace("\u200c", "").replace("\u200d", "")
        s = s.replace("\u00a0", " ")
    if use_nfkc:
        s = unicodedata.normalize("NFKC", s)
    return s.strip()


def canonicalize_unit(unit: Optional[str]) -> str:
    if not unit:
        return ""
    u = normalize_cell_text(unit).replace(" ", "").lower()
    if u in UNIT_ALIASES:
        return UNIT_ALIASES[u]
    # Also map case-normalized literal lookup
    for k, v in UNIT_ALIASES.items():
        if k.lower().replace(" ", "") == u:
            return v
    return u


def resolve_unit_factor(from_unit: Optional[str], to_unit: Optional[str]) -> Optional[Decimal]:
    fu = canonicalize_unit(from_unit)
    tu = canonicalize_unit(to_unit)
    if not fu or not tu:
        return None
    if fu == tu:
        return Decimal("1")
    if fu in UNIT_DIMENSIONS and tu in UNIT_DIMENSIONS:
        dim_f, mult_f = UNIT_DIMENSIONS[fu]
        dim_t, mult_t = UNIT_DIMENSIONS[tu]
        if dim_f == dim_t:
            return mult_f / mult_t
    return None


def detect_encoding(raw_bytes: bytes, preferred: Optional[str] = None) -> Tuple[str, str, List[str]]:
    warnings: List[str] = []
    if not raw_bytes:
        return "utf-8", "", ["empty_file_bytes"]

    candidates = []
    if preferred:
        candidates.append(preferred)
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        candidates.append("utf-8-sig")
    elif raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        candidates.append("utf-16")
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk", "utf-16", "cp1252", "latin1"):
        if enc not in candidates:
            candidates.append(enc)

    best_enc = "utf-8"
    best_text = ""
    for enc in candidates:
        try:
            text = raw_bytes.decode(enc)
            best_enc = enc
            best_text = text
            break
        except UnicodeDecodeError:
            continue
    else:
        best_enc = "utf-8-replace"
        best_text = raw_bytes.decode("utf-8", errors="replace")
        warnings.append("decode_fallback_with_replacement_chars")

    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        warnings.append("utf8_bom_detected")
    if "\ufffd" in best_text:
        warnings.append(f"replacement_char_count:{best_text.count(chr(0xFFFD))}")
    if best_enc in ("gb18030", "gbk", "cp1252", "latin1"):
        warnings.append(f"non_utf8_source_encoding:{best_enc}")
    return best_enc, best_text, warnings


def sniff_delimiter(text: str, preferred: Optional[str] = None) -> Tuple[str, List[str]]:
    warnings: List[str] = []
    if preferred:
        return preferred, warnings
    sample = "\n".join(text.splitlines()[:25])
    for sep in (",", "\t", ";", "|"):
        pass
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
        return dialect.delimiter, warnings
    except csv.Error:
        counts = {d: sample.count(d) for d in (",", "\t", ";", "|")}
        best = max(counts, key=counts.get)
        if counts[best] == 0:
            warnings.append("delimiter_uncertain_default_comma")
            return ",", warnings
        return best, warnings


def load_table(
    path: Path,
    sheet_name: Optional[str] = None,
    encoding: Optional[str] = None,
    delimiter: Optional[str] = None,
) -> Dict[str, Any]:
    suffix = path.suffix.lower()
    warnings: List[str] = []

    if suffix in (".xlsx", ".xlsm"):
        try:
            import openpyxl
        except ImportError as exc:
            raise RuntimeError(f"openpyxl required to read Excel file {path.name}: {exc}") from exc
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        chosen_sheet = sheet_name if (sheet_name and sheet_name in wb.sheetnames) else wb.sheetnames[0]
        ws = wb[chosen_sheet]
        raw_rows = [["" if c is None else str(c) for c in row] for row in ws.iter_rows(values_only=True)]
        wb.close()
        enc = f"xlsx:{chosen_sheet}"
        delim = "xlsx"
    elif suffix == ".json":
        raw_bytes = path.read_bytes()
        enc, text, enc_warn = detect_encoding(raw_bytes, encoding)
        warnings.extend(enc_warn)
        payload = json.loads(text)
        records = payload
        if isinstance(payload, dict):
            for key in ("rows", "records", "data", "items", "table"):
                if isinstance(payload.get(key), list):
                    records = payload[key]
                    break
        if not isinstance(records, list):
            raise ValueError(f"Unsupported JSON table structure in {path.name}")
        if not records:
            return {"headers": [], "rows": [], "encoding": enc, "delimiter": "json", "ragged_rows": [], "warnings": warnings + ["empty_table"]}
        if isinstance(records[0], dict):
            headers = list(records[0].keys())
            for r in records[1:]:
                if isinstance(r, dict):
                    for k in r.keys():
                        if k not in headers:
                            headers.append(k)
            rows = [["" if r.get(h) is None else str(r.get(h)) for h in headers] for r in records]
            return {"headers": headers, "rows": rows, "encoding": enc, "delimiter": "json", "ragged_rows": [], "warnings": warnings}
        raw_rows = [["" if c is None else str(c) for c in r] for r in records]
        delim = "json"
    else:
        raw_bytes = path.read_bytes()
        enc, text, enc_warn = detect_encoding(raw_bytes, encoding)
        warnings.extend(enc_warn)
        if suffix == ".tsv" and not delimiter:
            delimiter = "\t"
        delim, delim_warn = sniff_delimiter(text, delimiter)
        warnings.extend(delim_warn)
        reader = csv.reader(text.splitlines(), delimiter=delim)
        raw_rows = [row for row in reader]

    # Strip completely empty leading rows
    while raw_rows and all(not normalize_cell_text(c) for c in raw_rows[0]):
        raw_rows.pop(0)
        warnings.append("leading_blank_row_skipped")

    if not raw_rows:
        return {"headers": [], "rows": [], "encoding": enc, "delimiter": delim, "ragged_rows": [], "warnings": warnings + ["empty_table"]}

    headers = [normalize_cell_text(h) for h in raw_rows[0]]
    # Deduplicate blank/repeated header names visibly without crashing
    seen_headers: Dict[str, int] = {}
    clean_headers: List[str] = []
    for idx, h in enumerate(headers):
        base = h if h else f"unnamed_col_{idx}"
        if base in seen_headers:
            seen_headers[base] += 1
            clean_headers.append(f"{base}__{seen_headers[base]}")
            warnings.append(f"duplicate_header_disambiguated:{base}")
        else:
            seen_headers[base] = 1
            clean_headers.append(base)

    n_cols = len(clean_headers)
    rows: List[List[str]] = []
    ragged_rows: List[Dict[str, Any]] = []
    for r_idx, row in enumerate(raw_rows[1:], start=2):
        if len(row) != n_cols:
            ragged_rows.append({"source_line": r_idx, "expected_cols": n_cols, "actual_cols": len(row)})
            if len(row) < n_cols:
                row = list(row) + [""] * (n_cols - len(row))
            else:
                row = list(row[:n_cols])
        rows.append(row)

    if ragged_rows:
        warnings.append(f"ragged_row_count:{len(ragged_rows)}")

    return {
        "headers": clean_headers,
        "rows": rows,
        "encoding": enc,
        "delimiter": delim,
        "ragged_rows": ragged_rows,
        "warnings": warnings,
    }


def parse_number_and_unit(
    raw: str,
    strip_thousand_sep: bool = True,
) -> Tuple[Optional[Decimal], str, Optional[int]]:
    """Parse numeric literal with optional trailing unit and detect decimal precision."""
    s = normalize_cell_text(raw)
    if not s:
        return None, "", None
    # Reject range or inequality markers like "<0.05" or "1.2±0.3" from plain numeric collapse
    if s[0] in ("<", ">", "≤", "≥") or "±" in s or "+/-" in s:
        return None, "", None

    m = re.match(
        r"^([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([A-Za-zμµ%°/·\-\d]*)$",
        s,
    )
    if not m:
        return None, "", None

    num_str, unit_str = m.group(1), m.group(2).strip()
    if strip_thousand_sep:
        num_str = num_str.replace(",", "")
    try:
        dec = Decimal(num_str)
    except InvalidOperation:
        return None, "", None

    # Estimate decimal places for display preservation when needed
    exp = dec.normalize().as_tuple().exponent
    decimals = max(0, -exp) if isinstance(exp, int) else 0
    return dec, unit_str, decimals


def format_decimal(dec: Decimal, precision_digits: Optional[int] = None) -> str:
    if precision_digits is not None and precision_digits >= 0:
        q = Decimal("1") if precision_digits == 0 else Decimal("1." + "0" * precision_digits)
        dec = dec.quantize(q, rounding=ROUND_HALF_UP)
    s = format(dec, "f")
    if "." in s and precision_digits is None:
        s = s.rstrip("0").rstrip(".")
    return "0" if s == "-0" else s
