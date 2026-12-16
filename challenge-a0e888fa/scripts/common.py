"""Shared helpers for encoding detection, deterministic Decimal parsing, units, and atomic I/O."""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import csv
import hashlib
import io
import json
import os
import re
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# Default missing/censoring/Excel-error tokens (lower-case lookup).
# Excludes overly ambiguous numbers like "9999" unless explicitly declared in rules.json.
DEFAULT_MISSING_TOKENS: Dict[str, str] = {
    "": "missing_entry",
    "na": "missing_entry",
    "n/a": "missing_entry",
    "nan": "missing_entry",
    "null": "missing_entry",
    "none": "missing_entry",
    "--": "missing_entry",
    "-": "missing_entry",
    "—": "missing_entry",
    "–": "missing_entry",
    "nd": "unmeasured",
    "n.d.": "unmeasured",
    "not detected": "unmeasured",
    "bdl": "below_lod",
    "未检出": "unmeasured",
    "未检测": "unmeasured",
    "blq": "below_lod",
    "<lod": "below_lod",
    "<loq": "below_lod",
    "bql": "below_lod",
    "低于检出限": "below_lod",
    "-999": "missing_entry",
    "-9999": "missing_entry",
    "-999.0": "missing_entry",
    "-9999.0": "missing_entry",
    "n/app": "not_applicable",
    "不适用": "not_applicable",
    "#n/a": "missing_entry",
    "#na": "missing_entry",
    "#value!": "invalid_token",
    "#ref!": "invalid_token",
    "#div/0!": "invalid_token",
    "#name?": "invalid_token",
    "#num!": "invalid_token",
    "#null!": "invalid_token",
}

# Tokens that frequently have legitimate domain meanings (e.g. Na=Sodium, None=Control, ND=North Dakota).
AMBIGUOUS_DOMAIN_TOKENS = {"Na", "ND", "None", "NA", "-999", "-9999", "9999", "999"}

# Censored inequality patterns. Require ^ or explicit sign after 10 in ×10^ notation so "2 × 100 mL" never misparses.
BELOW_LOD_PATTERN = re.compile(
    r"^\s*([<≤])\s*([+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?(?:\s*[xX×\*]\s*10(?:\s*\^\s*[+-]?\d+|\s*[+-]\d+))?)\s*(.*)$"
)
ABOVE_ULOQ_PATTERN = re.compile(
    r"^\s*([>≥])\s*([+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?(?:\s*[xX×\*]\s*10(?:\s*\^\s*[+-]?\d+|\s*[+-]\d+))?)\s*(.*)$"
)
BELOW_LOD_EU_PATTERN = re.compile(
    r"^\s*([<≤])\s*([+-]?(?:[1-9]\d{0,2}(?:\.\d{3})+|\d+),\d+(?:[eE][+-]?\d+)?(?:\s*[xX×\*]\s*10(?:\s*\^\s*[+-]?\d+|\s*[+-]\d+))?)\s*(.*)$"
)
ABOVE_ULOQ_EU_PATTERN = re.compile(
    r"^\s*([>≥])\s*([+-]?(?:[1-9]\d{0,2}(?:\.\d{3})+|\d+),\d+(?:[eE][+-]?\d+)?(?:\s*[xX×\*]\s*10(?:\s*\^\s*[+-]?\d+|\s*[+-]\d+))?)\s*(.*)$"
)

# Scientific notation like "1.5 × 10^-3 mg/L", "2.4x10^4", or "1.2 × 10-3" (requires ^ or explicit sign after 10).
SCI_TIMES_TEN_PATTERN = re.compile(
    r"^([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|[+-]?\.\d+)\s*[xX×\*]\s*10(?:\s*\^\s*([+-]?\d+)|\s*([+-]\d+))\s*(.*)$"
)

# Convert superscript exponents after 10 before NFKC so "1.5×10³" -> "1.5×10^3" while "2×100" stays "2×100".
SUPERSCRIPT_TRANS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻", "0123456789+-")
TEN_SUPERSCRIPT_RE = re.compile(r"([xX×\*]\s*10)([⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)")

# Mojibake markers commonly seen when UTF-8 bytes are decoded as Latin-1 / CP1252.
MOJIBAKE_MARKERS = (
    "Âµ",
    "Â°",
    "Â±",
    "Â·",
    "Â²",
    "Â³",
    "Î¼",
    "Î±",
    "Î²",
    "Î³",
    "Î”",
    "Î©",
    "Ïƒ",
    "âˆ’",
    "â‰¤",
    "â‰¥",
    "â€“",
    "â€”",
    "â€°",
    "â„ƒ",
    "Ã—",
    "Ã·",
    "Ã…",
    "Ã©",
    "Ã¨",
    "Ã¶",
    "Ã¼",
    "Ã¤",
    "Ã±",
    "ï»¿",
)

PLACEHOLDER_RE = re.compile(
    r"\b(?:TODO|TBD|FIXME|PLACEHOLDER)\b|<INSERT[^>]*>",
    re.IGNORECASE,
)

# Case-sensitive unit disambiguation BEFORE lowercasing (solves M/mM/uM/nM vs m/mm/um/nm, mPa vs MPa, mA vs MA, mV vs MV, mW vs MW, mJ vs MJ, mS vs ms, S vs s).
CASE_SENSITIVE_UNITS: Dict[str, str] = {
    "M": "mol/l",
    "mM": "mmol/l",
    "uM": "umol/l",
    "μM": "umol/l",
    "µM": "umol/l",
    "nM": "nmol/l",
    "pM": "pmol/l",
    "m": "m_len",
    "mm": "mm_len",
    "um": "um_len",
    "μm": "um_len",
    "µm": "um_len",
    "nm": "nm_len",
    "pm": "pm_len",
    "mS": "ms_cond",
    "ms": "ms_time",
    "S": "s_cond",
    "s": "s_time",
    "mPa": "mpa_small",
    "MPa": "mpa",
    "mA": "ma",
    "MA": "ma_mega",
    "mV": "mv",
    "MV": "mv_mega",
    "mW": "mw_small",
    "MW": "mw",
    "mJ": "mj_small",
    "MJ": "mj",
    "C": "degc",
    "°C": "degc",
    "K": "kelvin",
    "F": "degf",
    "°F": "degf",
}

# Unit canonical name -> list of (dimension, multiplier_to_base) tuples.
UNIT_DIMENSIONS: Dict[str, List[Tuple[str, Decimal]]] = {
    # Mass concentration (base: mg/L)
    "kg/m3": [("conc_mass", Decimal("1000")), ("density", Decimal("1"))],
    "g/l": [("conc_mass", Decimal("1000")), ("density", Decimal("1"))],
    "mg/ml": [("conc_mass", Decimal("1000")), ("density", Decimal("1"))],
    "mg/l": [("conc_mass", Decimal("1"))],
    "g/m3": [("conc_mass", Decimal("1"))],
    "ug/ml": [("conc_mass", Decimal("1"))],
    "mcg/ml": [("conc_mass", Decimal("1"))],
    "ppm": [("conc_mass", Decimal("1")), ("mass_frac", Decimal("1"))],
    "ug/l": [("conc_mass", Decimal("0.001"))],
    "mg/m3": [("conc_mass", Decimal("0.001"))],
    "mcg/l": [("conc_mass", Decimal("0.001"))],
    "ppb": [("conc_mass", Decimal("0.001")), ("mass_frac", Decimal("0.001"))],
    "ng/ml": [("conc_mass", Decimal("0.001"))],
    "ng/l": [("conc_mass", Decimal("0.000001"))],
    "ug/m3": [("conc_mass", Decimal("0.000001"))],
    "pg/ml": [("conc_mass", Decimal("0.000001"))],
    "ppt": [("conc_mass", Decimal("0.000001")), ("mass_frac", Decimal("0.000001"))],
    # Mass fraction / solid concentration (base: mg/kg = ppm)
    "kg/kg": [("mass_frac", Decimal("1000000")), ("ratio", Decimal("100"))],
    "g/g": [("mass_frac", Decimal("1000000")), ("ratio", Decimal("100"))],
    "g/100g": [("mass_frac", Decimal("10000")), ("ratio", Decimal("1"))],
    "wt%": [("mass_frac", Decimal("10000")), ("ratio", Decimal("1"))],
    "%": [("ratio", Decimal("1")), ("mass_frac", Decimal("10000"))],
    "permille": [("ratio", Decimal("0.1")), ("mass_frac", Decimal("1000"))],
    "‰": [("ratio", Decimal("0.1")), ("mass_frac", Decimal("1000"))],
    "fraction": [("ratio", Decimal("100"))],
    "decimal": [("ratio", Decimal("100"))],
    "mg/g": [("mass_frac", Decimal("1000"))],
    "g/kg": [("mass_frac", Decimal("1000"))],
    "mg/kg": [("mass_frac", Decimal("1"))],
    "ug/g": [("mass_frac", Decimal("1"))],
    "ug/kg": [("mass_frac", Decimal("0.001"))],
    "ng/g": [("mass_frac", Decimal("0.001"))],
    "ng/kg": [("mass_frac", Decimal("0.000001"))],
    # Molar concentration (base: mmol/L)
    "mol/l": [("conc_molar", Decimal("1000"))],
    "mmol/l": [("conc_molar", Decimal("1"))],
    "mol/m3": [("conc_molar", Decimal("1"))],
    "umol/l": [("conc_molar", Decimal("0.001"))],
    "mmol/m3": [("conc_molar", Decimal("0.001"))],
    "nmol/l": [("conc_molar", Decimal("0.000001"))],
    "pmol/l": [("conc_molar", Decimal("0.000000001"))],
    # Molality (base: mmol/kg)
    "mol/kg": [("molality", Decimal("1000"))],
    "mmol/kg": [("molality", Decimal("1"))],
    "umol/kg": [("molality", Decimal("0.001"))],
    # Mass (base: mg)
    "t": [("mass", Decimal("1000000000"))],
    "tonne": [("mass", Decimal("1000000000"))],
    "kg": [("mass", Decimal("1000000"))],
    "g": [("mass", Decimal("1000"))],
    "mg": [("mass", Decimal("1"))],
    "ug": [("mass", Decimal("0.001"))],
    "mcg": [("mass", Decimal("0.001"))],
    "ng": [("mass", Decimal("0.000001"))],
    "pg": [("mass", Decimal("0.000000001"))],
    # Volume (base: mL)
    "m3": [("volume", Decimal("1000000"))],
    "l": [("volume", Decimal("1000"))],
    "dm3": [("volume", Decimal("1000"))],
    "ml": [("volume", Decimal("1"))],
    "cm3": [("volume", Decimal("1"))],
    "cc": [("volume", Decimal("1"))],
    "ul": [("volume", Decimal("0.001"))],
    "nl": [("volume", Decimal("0.000001"))],
    # Density (base: kg/m3 = g/L)
    "g/cm3": [("density", Decimal("1000"))],
    "g/ml": [("density", Decimal("1000"))],
    "kg/l": [("density", Decimal("1000"))],
    "mg/cm3": [("density", Decimal("1"))],
    # Length (base: mm)
    "km": [("length", Decimal("1000000"))],
    "m_len": [("length", Decimal("1000"))],
    "dm": [("length", Decimal("100"))],
    "cm": [("length", Decimal("10"))],
    "mm_len": [("length", Decimal("1"))],
    "um_len": [("length", Decimal("0.001"))],
    "nm_len": [("length", Decimal("0.000001"))],
    "pm_len": [("length", Decimal("0.000000001"))],
    "angstrom": [("length", Decimal("0.0000001"))],
    # Area (base: m2)
    "km2": [("area", Decimal("1000000"))],
    "ha": [("area", Decimal("10000"))],
    "m2": [("area", Decimal("1"))],
    "dm2": [("area", Decimal("0.01"))],
    "cm2": [("area", Decimal("0.0001"))],
    "mm2": [("area", Decimal("0.000001"))],
    # Specific surface area (base: m2/g)
    "m2/g": [("spec_area", Decimal("1"))],
    "cm2/g": [("spec_area", Decimal("0.0001"))],
    "m2/kg": [("spec_area", Decimal("0.001"))],
    # Time (base: s)
    "d": [("time", Decimal("86400"))],
    "day": [("time", Decimal("86400"))],
    "days": [("time", Decimal("86400"))],
    "h": [("time", Decimal("3600"))],
    "hr": [("time", Decimal("3600"))],
    "hrs": [("time", Decimal("3600"))],
    "min": [("time", Decimal("60"))],
    "s_time": [("time", Decimal("1"))],
    "sec": [("time", Decimal("1"))],
    "ms_time": [("time", Decimal("0.001"))],
    "us": [("time", Decimal("0.000001"))],
    "ns": [("time", Decimal("0.000000001"))],
    # Pressure (base: Pa)
    "gpa": [("pressure", Decimal("1000000000"))],
    "mpa": [("pressure", Decimal("1000000"))],
    "kpa": [("pressure", Decimal("1000"))],
    "hpa": [("pressure", Decimal("100"))],
    "pa": [("pressure", Decimal("1"))],
    "mpa_small": [("pressure", Decimal("0.001"))],
    "bar": [("pressure", Decimal("100000"))],
    "mbar": [("pressure", Decimal("100"))],
    "atm": [("pressure", Decimal("101325"))],
    "torr": [("pressure", Decimal("133.32236842105263"))],
    "mmhg": [("pressure", Decimal("133.322387415"))],
    "psi": [("pressure", Decimal("6894.757293168"))],
    # Energy (base: J)
    "mj": [("energy", Decimal("1000000"))],
    "kj": [("energy", Decimal("1000"))],
    "j": [("energy", Decimal("1"))],
    "mj_small": [("energy", Decimal("0.001"))],
    "kwh": [("energy", Decimal("3600000"))],
    "wh": [("energy", Decimal("3600"))],
    "kcal": [("energy", Decimal("4184"))],
    "cal": [("energy", Decimal("4.184"))],
    # Molar energy (base: kJ/mol)
    "kj/mol": [("molar_energy", Decimal("1"))],
    "j/mol": [("molar_energy", Decimal("0.001"))],
    "kcal/mol": [("molar_energy", Decimal("4.184"))],
    "cal/mol": [("molar_energy", Decimal("0.004184"))],
    # Specific energy (base: J/g = kJ/kg)
    "j/g": [("spec_energy", Decimal("1"))],
    "kj/kg": [("spec_energy", Decimal("1"))],
    "wh/kg": [("spec_energy", Decimal("3.6"))],
    "kwh/kg": [("spec_energy", Decimal("3600"))],
    "wh/g": [("spec_energy", Decimal("3600"))],
    # Power (base: W)
    "gw": [("power", Decimal("1000000000"))],
    "mw": [("power", Decimal("1000000"))],
    "kw": [("power", Decimal("1000"))],
    "w": [("power", Decimal("1"))],
    "mw_small": [("power", Decimal("0.001"))],
    "uw": [("power", Decimal("0.000001"))],
    # Electrical current / voltage / conductance / conductivity
    "ma_mega": [("current", Decimal("1000000"))],
    "ka": [("current", Decimal("1000"))],
    "a": [("current", Decimal("1"))],
    "ma": [("current", Decimal("0.001"))],
    "ua": [("current", Decimal("0.000001"))],
    "mv_mega": [("voltage", Decimal("1000000"))],
    "kv": [("voltage", Decimal("1000"))],
    "v": [("voltage", Decimal("1"))],
    "mv": [("voltage", Decimal("0.001"))],
    "uv": [("voltage", Decimal("0.000001"))],
    "s_cond": [("conductance", Decimal("1"))],
    "ms_cond": [("conductance", Decimal("0.001"))],
    "us_cond": [("conductance", Decimal("0.000001"))],
    "s/m": [("conductivity", Decimal("1"))],
    "s/cm": [("conductivity", Decimal("100"))],
    "ms/cm": [("conductivity", Decimal("0.1"))],
    "us/cm": [("conductivity", Decimal("0.0001"))],
    # Specific capacity (base: mAh/g)
    "mah/g": [("spec_cap", Decimal("1"))],
    "ah/g": [("spec_cap", Decimal("1000"))],
    "mah/kg": [("spec_cap", Decimal("0.001"))],
    "ah/kg": [("spec_cap", Decimal("1"))],
    # Current density (base: mA/cm2)
    "ma/cm2": [("curr_density", Decimal("1"))],
    "a/cm2": [("curr_density", Decimal("1000"))],
    "a/m2": [("curr_density", Decimal("0.1"))],
    "ua/cm2": [("curr_density", Decimal("0.001"))],
}

# Lower-case alias map (after normalizing micro/mu, superscripts, and negative exponents).
UNIT_ALIASES: Dict[str, str] = {
    "μg/ml": "ug/ml",
    "µg/ml": "ug/ml",
    "μg/l": "ug/l",
    "µg/l": "ug/l",
    "μg/m3": "ug/m3",
    "µg/m3": "ug/m3",
    "μg/g": "ug/g",
    "µg/g": "ug/g",
    "μg/kg": "ug/kg",
    "µg/kg": "ug/kg",
    "μmol/l": "umol/l",
    "µmol/l": "umol/l",
    "μmol/kg": "umol/kg",
    "µmol/kg": "umol/kg",
    "μg": "ug",
    "µg": "ug",
    "μl": "ul",
    "µl": "ul",
    "μs": "us",
    "µs": "us",
    "μa": "ua",
    "µa": "ua",
    "μv": "uv",
    "µv": "uv",
    "μw": "uw",
    "µw": "uw",
    "μs/cm": "us/cm",
    "µs/cm": "us/cm",
    "μa/cm2": "ua/cm2",
    "µa/cm2": "ua/cm2",
    "å": "angstrom",
    "degc": "degc",
    "°c": "degc",
    "℃": "degc",
    "kelvin": "kelvin",
    "degf": "degf",
    "°f": "degf",
    "℉": "degf",
    "毫克/升": "mg/l",
    "微克/毫升": "ug/ml",
    "微克/升": "ug/l",
    "克/升": "g/l",
    "毫克/毫升": "mg/ml",
    "毫克/千克": "mg/kg",
    "微克/千克": "ug/kg",
    "微克/克": "ug/g",
    "毫摩尔/升": "mmol/l",
    "摩尔/升": "mol/l",
    "微摩尔/升": "umol/l",
    "毫升": "ml",
    "微升": "ul",
    "升": "l",
    "千克": "kg",
    "克": "g",
    "毫克": "mg",
    "微克": "ug",
    "小时": "h",
    "分钟": "min",
    "秒": "s_time",
    "摄氏度": "degc",
    "开尔文": "kelvin",
    "帕": "pa",
    "千帕": "kpa",
    "兆帕": "mpa",
}

FORBIDDEN_IMPUTE_HINTS = ("impute", "mean_fill", "median_fill", "mode_fill", "infer_population")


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
    raw = path.read_bytes()
    _, text, _ = detect_encoding(raw)
    return json.loads(text)


def normalize_cell_text(
    val: Any,
    use_nfkc: bool = True,
    strip_invisible: bool = True,
    strip_ws: bool = True,
    normalize_minus: bool = True,
) -> str:
    if val is None:
        return ""
    s = str(val)
    if strip_invisible:
        for ch in ("\ufeff", "\u200b", "\u200c", "\u200d", "\u2060", "\u00ad", "\x00"):
            s = s.replace(ch, "")
        for sp in ("\u00a0", "\u2002", "\u2003", "\u2004", "\u2005", "\u2006", "\u2007", "\u2008", "\u2009", "\u200a", "\u202f", "\u3000"):
            s = s.replace(sp, " ")
    # Preserve explicit power marker for superscript exponents after 10 (e.g., "1.5×10³" -> "1.5×10^3")
    if use_nfkc:
        s = TEN_SUPERSCRIPT_RE.sub(lambda m: f"{m.group(1)}^{m.group(2).translate(SUPERSCRIPT_TRANS)}", s)
        s = unicodedata.normalize("NFKC", s)
    if normalize_minus:
        s = s.replace("\u2212", "-").replace("\u2010", "-").replace("\u2011", "-").replace("\uff0d", "-")
    return s.strip() if strip_ws else s


def detect_mojibake(text: str) -> List[str]:
    return [m for m in MOJIBAKE_MARKERS if m in text]


def parse_censored_value(
    raw: str,
    decimal_comma: bool = False,
) -> Optional[Tuple[str, str, Decimal, str]]:
    """Parse '<LOD' or '>ULOQ' strings (including ×10^ scientific & optional EU comma decimals).

    Returns (semantic_category, operator, threshold_decimal, inline_unit) or None.
    """
    s = normalize_cell_text(raw)
    if not s or s[0] not in ("<", "≤", ">", "≥"):
        return None
    patterns: List[Tuple[str, re.Pattern[str], bool]] = []
    if decimal_comma:
        patterns.extend([
            ("below_lod", BELOW_LOD_EU_PATTERN, True),
            ("above_uloq", ABOVE_ULOQ_EU_PATTERN, True),
        ])
    patterns.extend([
        ("below_lod", BELOW_LOD_PATTERN, False),
        ("above_uloq", ABOVE_ULOQ_PATTERN, False),
    ])
    for sem, pat, is_eu in patterns:
        m = pat.match(s)
        if not m:
            continue
        op, num_raw, unit_str = m.group(1), m.group(2).strip(), m.group(3).strip()
        if not _is_valid_unit_suffix(unit_str):
            continue
        m_t10 = re.match(r"^([+-]?[\d.,]+)\s*[xX×\*]\s*10(?:\s*\^\s*([+-]?\d+)|\s*([+-]\d+))$", num_raw)
        if m_t10:
            mant = m_t10.group(1)
            exp = m_t10.group(2) if m_t10.group(2) is not None else m_t10.group(3)
            mant = mant.replace(".", "").replace(",", ".") if is_eu else mant.replace(",", "")
            num_norm = f"{mant}e{exp}"
        else:
            num_norm = num_raw.replace(".", "").replace(",", ".") if is_eu else num_raw.replace(",", "")
        try:
            return sem, op, Decimal(num_norm), unit_str
        except InvalidOperation:
            continue
    return None


def repair_mojibake_cell(text: str) -> Tuple[str, bool]:
    """Deterministically repair UTF-8-misdecoded-as-CP1252/Latin1 mojibake (supports mixed CJK/Latin cells)."""
    if not text or not any(m in text for m in MOJIBAKE_MARKERS):
        return text, False
    for codec in ("cp1252", "latin1"):
        try:
            candidate = text.encode(codec).decode("utf-8")
            if candidate != text and "\ufffd" not in candidate:
                return candidate, True
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
    repaired_parts: List[str] = []
    buf: List[str] = []
    changed = False

    def _flush() -> None:
        nonlocal changed
        if not buf:
            return
        seg = "".join(buf)
        buf.clear()
        if any(m in seg for m in MOJIBAKE_MARKERS):
            for codec in ("cp1252", "latin1"):
                try:
                    cand = seg.encode(codec).decode("utf-8")
                    if cand != seg and "\ufffd" not in cand:
                        repaired_parts.append(cand)
                        changed = True
                        return
                except (UnicodeEncodeError, UnicodeDecodeError):
                    continue
        repaired_parts.append(seg)

    for ch in text:
        try:
            ch.encode("cp1252")
            buf.append(ch)
        except UnicodeEncodeError:
            _flush()
            repaired_parts.append(ch)
    _flush()
    out = "".join(repaired_parts)
    return (out, True) if changed else (text, False)


def canonicalize_unit(unit: Optional[str]) -> str:
    if not unit:
        return ""
    u = normalize_cell_text(unit, use_nfkc=True, strip_invisible=True, strip_ws=True, normalize_minus=True)
    if len(u) >= 2 and ((u[0] == "(" and u[-1] == ")") or (u[0] == "[" and u[-1] == "]")):
        u = u[1:-1].strip()
    if not u:
        return ""

    u_nospace = u.replace(" ", "")
    if u_nospace in CASE_SENSITIVE_UNITS:
        return CASE_SENSITIVE_UNITS[u_nospace]
    if u_nospace in ("uS", "μS", "µS"):
        return "us_cond"

    # Normalize negative exponent unit forms like "mg L-1", "mg·L^-1", "g cm-3", "mAh g-1"
    u_exp = re.sub(r"\s*[·•⋅\*]\s*", " ", u)
    u_exp = re.sub(r"\^", "", u_exp)
    m_neg = re.match(r"^([A-Za-zμµ%°0-9]+)\s+([A-Za-zμµ%°]+)-([123])$", u_exp)
    if m_neg:
        num_u, den_u, power = m_neg.group(1), m_neg.group(2), m_neg.group(3)
        u_exp = f"{num_u}/{den_u}" if power == "1" else f"{num_u}/{den_u}{power}"
    else:
        u_exp = u_exp.replace(" ", "")

    if u_exp in CASE_SENSITIVE_UNITS:
        return CASE_SENSITIVE_UNITS[u_exp]
    if u_exp in ("uS", "μS", "µS"):
        return "us_cond"

    low = u_exp.lower().replace("µ", "μ")
    if low in UNIT_ALIASES:
        return UNIT_ALIASES[low]
    low_u = low.replace("μ", "u")
    if low_u in UNIT_ALIASES:
        return UNIT_ALIASES[low_u]
    return low_u


def is_known_unit(unit: Optional[str]) -> bool:
    if not unit:
        return False
    canon = canonicalize_unit(unit)
    return canon in UNIT_DIMENSIONS or canon in ("degc", "kelvin", "degf")


def resolve_unit_transform(from_unit: Optional[str], to_unit: Optional[str]) -> Optional[Tuple[Decimal, Decimal]]:
    """Return exact (factor, offset) such that target = source * factor + offset, or None."""
    fu = canonicalize_unit(from_unit)
    tu = canonicalize_unit(to_unit)
    if not fu or not tu:
        return None
    if fu == tu:
        return Decimal("1"), Decimal("0")

    temp_units = {"degc", "kelvin", "degf"}
    if fu in temp_units and tu in temp_units:
        if fu == "kelvin" and tu == "degc":
            return Decimal("1"), Decimal("-273.15")
        if fu == "degc" and tu == "kelvin":
            return Decimal("1"), Decimal("273.15")
        if fu == "degf" and tu == "degc":
            return Decimal("5") / Decimal("9"), Decimal("-160") / Decimal("9")
        if fu == "degc" and tu == "degf":
            return Decimal("9") / Decimal("5"), Decimal("32")
        if fu == "degf" and tu == "kelvin":
            return Decimal("5") / Decimal("9"), Decimal("273.15") - (Decimal("160") / Decimal("9"))
        if fu == "kelvin" and tu == "degf":
            return Decimal("9") / Decimal("5"), Decimal("32") - Decimal("273.15") * Decimal("9") / Decimal("5")

    if fu in UNIT_DIMENSIONS and tu in UNIT_DIMENSIONS:
        for dim_f, mult_f in UNIT_DIMENSIONS[fu]:
            for dim_t, mult_t in UNIT_DIMENSIONS[tu]:
                if dim_f == dim_t:
                    return mult_f / mult_t, Decimal("0")
    return None


def resolve_unit_factor(from_unit: Optional[str], to_unit: Optional[str]) -> Optional[Decimal]:
    """Backward-compatible multiplicative factor lookup (returns None if affine offset needed)."""
    tr = resolve_unit_transform(from_unit, to_unit)
    if tr is None or tr[1] != Decimal("0"):
        return None
    return tr[0]


def detect_encoding(raw_bytes: bytes, preferred: Optional[str] = None) -> Tuple[str, str, List[str]]:
    warnings: List[str] = []
    if not raw_bytes:
        return "utf-8", "", ["empty_file_bytes"]

    if preferred:
        try:
            text = raw_bytes.decode(preferred)
            if preferred.lower() not in ("utf-8", "utf-8-sig", "utf8"):
                warnings.append(f"non_utf8_source_encoding:{preferred}")
            return _finalize_encoding_warnings(preferred, text, warnings)
        except (UnicodeDecodeError, LookupError):
            warnings.append(f"preferred_encoding_failed:{preferred}")

    # 1. Explicit BOM checks (all guarded against corrupted BOM payloads)
    if raw_bytes.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        try:
            text = raw_bytes.decode("utf-32")
            warnings.append("non_utf8_source_encoding:utf-32")
            return _finalize_encoding_warnings("utf-32", text, warnings)
        except UnicodeDecodeError:
            warnings.append("utf32_bom_with_invalid_bytes")
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        try:
            text = raw_bytes.decode("utf-8-sig")
            warnings.append("utf8_bom_detected")
            return _finalize_encoding_warnings("utf-8-sig", text, warnings)
        except UnicodeDecodeError:
            warnings.append("utf8_bom_with_invalid_utf8_bytes")
    elif raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = raw_bytes.decode("utf-16")
            warnings.append("utf16_bom_detected")
            warnings.append("non_utf8_source_encoding:utf-16")
            return _finalize_encoding_warnings("utf-16", text, warnings)
        except UnicodeDecodeError:
            warnings.append("utf16_bom_with_invalid_bytes")

    # 2. BOM-less UTF-16 heuristic (many NUL bytes in alternating positions)
    sample_b = raw_bytes[:4096]
    if b"\x00" in sample_b and len(sample_b) >= 4:
        even_nuls = sum(1 for i in range(0, len(sample_b), 2) if sample_b[i] == 0)
        odd_nuls = sum(1 for i in range(1, len(sample_b), 2) if sample_b[i] == 0)
        half = len(sample_b) // 2
        if odd_nuls > half * 0.3 and even_nuls < half * 0.1:
            try:
                text = raw_bytes.decode("utf-16-le")
                warnings.append("non_utf8_source_encoding:utf-16-le")
                return _finalize_encoding_warnings("utf-16-le", text, warnings)
            except UnicodeDecodeError:
                pass
        elif even_nuls > half * 0.3 and odd_nuls < half * 0.1:
            try:
                text = raw_bytes.decode("utf-16-be")
                warnings.append("non_utf8_source_encoding:utf-16-be")
                return _finalize_encoding_warnings("utf-16-be", text, warnings)
            except UnicodeDecodeError:
                pass
        else:
            nul_cnt = raw_bytes.count(b"\x00")
            warnings.append(f"nul_bytes_detected:{nul_cnt}")

    # 3. Clean UTF-8
    try:
        text = raw_bytes.decode("utf-8")
        return _finalize_encoding_warnings("utf-8", text, warnings)
    except UnicodeDecodeError:
        pass

    # 4. Smart GB18030 vs CP1252/Latin-1 disambiguation
    try:
        raw_bytes.decode("gb2312")
        text = raw_bytes.decode("gb18030")
        warnings.append("non_utf8_source_encoding:gb18030")
        return _finalize_encoding_warnings("gb18030", text, warnings)
    except UnicodeDecodeError:
        pass

    gb_text: Optional[str] = None
    try:
        gb_text = raw_bytes.decode("gb18030")
    except UnicodeDecodeError:
        pass

    west_enc: Optional[str] = None
    west_text: Optional[str] = None
    for enc in ("cp1252", "latin1"):
        try:
            west_text = raw_bytes.decode(enc)
            west_enc = enc
            break
        except UnicodeDecodeError:
            continue

    if gb_text is not None and west_text is not None and west_enc is not None:
        gb2312_ok = 0
        gb_ext = 0
        for ch in gb_text[:10000]:
            if ord(ch) > 127:
                try:
                    ch.encode("gb2312")
                    gb2312_ok += 1
                except UnicodeEncodeError:
                    gb_ext += 1
        if gb_ext > gb2312_ok:
            warnings.append(f"non_utf8_source_encoding:{west_enc}")
            return _finalize_encoding_warnings(west_enc, west_text, warnings)
        warnings.append("non_utf8_source_encoding:gb18030")
        return _finalize_encoding_warnings("gb18030", gb_text, warnings)

    if west_text is not None and west_enc is not None:
        warnings.append(f"non_utf8_source_encoding:{west_enc}")
        return _finalize_encoding_warnings(west_enc, west_text, warnings)
    if gb_text is not None:
        warnings.append("non_utf8_source_encoding:gb18030")
        return _finalize_encoding_warnings("gb18030", gb_text, warnings)

    text = raw_bytes.decode("utf-8", errors="replace")
    warnings.append("decode_fallback_with_replacement_chars")
    return _finalize_encoding_warnings("utf-8-replace", text, warnings)


def _finalize_encoding_warnings(enc: str, text: str, warnings: List[str]) -> Tuple[str, str, List[str]]:
    if "\ufffd" in text:
        warnings.append(f"replacement_char_count:{text.count(chr(0xFFFD))}")
    moji = detect_mojibake(text[:20000])
    if moji:
        warnings.append(f"mojibake_markers_detected:{','.join(moji[:5])}")
    has_crlf = "\r\n" in text
    without_crlf = text.replace("\r\n", "")
    has_lf = "\n" in without_crlf
    has_cr = "\r" in without_crlf
    if sum([has_crlf, has_lf, has_cr]) > 1:
        warnings.append("mixed_line_endings_detected")
    return enc, text, warnings


def sniff_delimiter(text: str, preferred: Optional[str] = None) -> Tuple[str, List[str]]:
    warnings: List[str] = []
    if preferred:
        return preferred, warnings

    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")][:30]
    if not lines:
        return ",", ["delimiter_uncertain_default_comma"]

    best_delim: Optional[str] = None
    best_score = (-1.0, 0)
    for d in (",", "\t", ";", "|"):
        widths: List[int] = []
        for ln in lines[:25]:
            try:
                parsed = next(csv.reader([ln], delimiter=d))
                widths.append(len(parsed))
            except csv.Error:
                widths.append(1)
        multi = [w for w in widths if w > 1]
        if not multi:
            continue
        freq: Dict[int, int] = {}
        for w in multi:
            freq[w] = freq.get(w, 0) + 1
        mode_w, mode_cnt = max(freq.items(), key=lambda kv: (kv[1], kv[0]))
        consistency = mode_cnt / len(lines[:25])
        score = (consistency, mode_w)
        if score > best_score:
            best_score = score
            best_delim = d

    if best_delim is not None and best_score[0] >= 0.4:
        return best_delim, warnings

    sample = "\n".join(lines[:25])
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


def _detect_preamble_rows(raw_rows: List[List[str]]) -> int:
    """Detect leading comment/title banner rows before the actual multi-column table header."""
    if len(raw_rows) < 2:
        return 0
    probe = raw_rows[:25]
    non_empty_widths = [sum(1 for c in r if normalize_cell_text(c)) for r in probe]
    multi_widths = [w for w in non_empty_widths if w >= 2]
    if not multi_widths:
        return 0
    freq: Dict[int, int] = {}
    for w in multi_widths:
        freq[w] = freq.get(w, 0) + 1
    target_w = max(freq.items(), key=lambda kv: (kv[1], kv[0]))[0]

    skip = 0
    for idx, row in enumerate(raw_rows[:10]):
        cells = [normalize_cell_text(c) for c in row]
        non_empty = [c for c in cells if c]
        if not non_empty:
            skip += 1
            continue
        if non_empty[0].startswith("#"):
            skip += 1
            continue
        if len(non_empty) == 1 and target_w >= 2 and idx + 1 < len(raw_rows):
            next_non_empty = sum(1 for c in raw_rows[idx + 1] if normalize_cell_text(c))
            if next_non_empty >= 2 or (idx + 2 < len(raw_rows) and sum(1 for c in raw_rows[idx + 2] if normalize_cell_text(c)) >= 2):
                skip += 1
                continue
        break
    return skip


def looks_like_units_row(row: List[str]) -> bool:
    """Heuristic check for a dedicated units row immediately beneath headers (avoids plain-word false positives)."""
    non_empty = [normalize_cell_text(c) for c in row if normalize_cell_text(c)]
    if len(non_empty) < 2:
        return False
    unit_hits = 0
    for cell in non_empty:
        stripped = cell.strip("()[] ")
        if not stripped:
            continue
        if re.match(r"^[+-]?\d+(?:\.\d+)?$", stripped):
            return False
        canon = canonicalize_unit(stripped)
        if canon in UNIT_DIMENSIONS or canon in ("degc", "kelvin", "degf"):
            unit_hits += 1
        elif (
            (cell.startswith("(") and cell.endswith(")"))
            or (cell.startswith("[") and cell.endswith("]"))
            or any(sym in stripped for sym in ("/", "°", "%", "μ", "µ", "^", "·"))
        ) and len(stripped) <= 14:
            unit_hits += 1
    return unit_hits >= max(2, (len(non_empty) + 1) // 2)


def load_table(
    path: Path,
    sheet_name: Optional[str] = None,
    encoding: Optional[str] = None,
    delimiter: Optional[str] = None,
    header_row: Optional[int] = None,
    skip_rows: int = 0,
    combine_header_rows: Optional[List[int]] = None,
    units_row: Optional[int] = None,
    fix_header_mojibake: bool = False,
    skip_blank_rows: bool = True,
) -> Dict[str, Any]:
    suffix = path.suffix.lower()
    warnings: List[str] = []
    sheet_names: List[str] = []

    if suffix in (".xlsx", ".xlsm"):
        try:
            import openpyxl
        except ImportError as exc:
            raise RuntimeError(f"openpyxl required to read Excel file {path.name}: {exc}") from exc
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        sheet_names = list(wb.sheetnames)
        if sheet_name and sheet_name not in wb.sheetnames:
            warnings.append(f"requested_sheet_not_found:{sheet_name};fallback={wb.sheetnames[0]}")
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
            return {
                "headers": [],
                "rows": [],
                "source_lines": [],
                "encoding": enc,
                "delimiter": "json",
                "ragged_rows": [],
                "warnings": warnings + ["empty_table"],
                "sheet_names": [],
                "skipped_preamble_rows": [],
                "units_by_header": {},
            }
        if isinstance(records[0], dict):
            raw_keys: List[str] = []
            dict_records: List[Dict[str, Any]] = []
            for r in records:
                if isinstance(r, dict):
                    dict_records.append(r)
                    for k in r.keys():
                        if k not in raw_keys:
                            raw_keys.append(k)
            headers: List[str] = []
            for k in raw_keys:
                hk = str(k)
                if fix_header_mojibake:
                    hk, _ = repair_mojibake_cell(hk)
                headers.append(normalize_cell_text(hk))
            rows = [["" if r.get(rk) is None else str(r.get(rk)) for rk in raw_keys] for r in dict_records]
            return {
                "headers": headers,
                "rows": rows,
                "source_lines": list(range(1, len(rows) + 1)),
                "encoding": enc,
                "delimiter": "json",
                "ragged_rows": [],
                "warnings": warnings,
                "sheet_names": [],
                "skipped_preamble_rows": [],
                "units_by_header": {},
            }
        raw_rows = [["" if c is None else str(c) for c in r] for r in records if isinstance(r, list)]
        delim = "json"
    else:
        raw_bytes = path.read_bytes()
        enc, text, enc_warn = detect_encoding(raw_bytes, encoding)
        warnings.extend(enc_warn)
        if suffix == ".tsv" and not delimiter:
            delimiter = "\t"
        delim, delim_warn = sniff_delimiter(text, delimiter)
        warnings.extend(delim_warn)
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
        raw_rows = [row for row in reader]

    indexed_rows: List[Tuple[int, List[str]]] = [(i + 1, r) for i, r in enumerate(raw_rows)]
    skipped_preamble: List[Dict[str, Any]] = []

    if not indexed_rows:
        return {
            "headers": [],
            "rows": [],
            "source_lines": [],
            "encoding": enc,
            "delimiter": delim,
            "ragged_rows": [],
            "warnings": warnings + ["empty_table"],
            "sheet_names": sheet_names,
            "skipped_preamble_rows": [],
            "units_by_header": {},
        }

    # Resolve header rows vs preamble (always repair mojibake BEFORE NFKC so sequences like Î¼ don't split!)
    units_by_header: Dict[str, str] = {}
    hdr_repaired = 0

    def _clean_hdr_cell(val: str) -> str:
        nonlocal hdr_repaired
        if fix_header_mojibake and val:
            rv, changed = repair_mojibake_cell(val)
            if changed:
                hdr_repaired += 1
                val = rv
        return normalize_cell_text(val)

    if combine_header_rows:
        hdr_indices = sorted({int(x) for x in combine_header_rows if int(x) >= 1})
        max_hdr = max(hdr_indices)
        hdr_rows = [r for ln, r in indexed_rows if ln in hdr_indices]
        if not hdr_rows:
            return {
                "headers": [],
                "rows": [],
                "source_lines": [],
                "encoding": enc,
                "delimiter": delim,
                "ragged_rows": [],
                "warnings": warnings + ["empty_table"],
                "sheet_names": sheet_names,
                "skipped_preamble_rows": [],
                "units_by_header": {},
            }
        max_w = max(len(r) for r in hdr_rows)
        merged: List[str] = []
        for c in range(max_w):
            parts = []
            for hr in hdr_rows:
                val = _clean_hdr_cell(hr[c]) if c < len(hr) else ""
                if val and val not in parts:
                    parts.append(val)
            merged.append(" ".join(parts))
        for ln, r in indexed_rows:
            if ln < min(hdr_indices):
                skipped_preamble.append({"source_line": ln, "preview": " | ".join(r[:3])[:120]})
        data_indexed = [(ln, r) for ln, r in indexed_rows if ln > max_hdr]
        raw_headers = merged
    else:
        if header_row is not None and header_row >= 1:
            for ln, r in indexed_rows:
                if ln < header_row:
                    skipped_preamble.append({"source_line": ln, "preview": " | ".join(r[:3])[:120]})
            remaining = [(ln, r) for ln, r in indexed_rows if ln >= header_row]
        else:
            if skip_rows > 0:
                for ln, r in indexed_rows[:skip_rows]:
                    skipped_preamble.append({"source_line": ln, "preview": " | ".join(r[:3])[:120]})
                remaining = indexed_rows[skip_rows:]
            else:
                auto_skip = _detect_preamble_rows([r for _, r in indexed_rows])
                for ln, r in indexed_rows[:auto_skip]:
                    skipped_preamble.append({"source_line": ln, "preview": " | ".join(r[:3])[:120]})
                remaining = indexed_rows[auto_skip:]
                if auto_skip > 0:
                    warnings.append(f"preamble_rows_skipped:{auto_skip}")

        if not remaining:
            return {
                "headers": [],
                "rows": [],
                "source_lines": [],
                "encoding": enc,
                "delimiter": delim,
                "ragged_rows": [],
                "warnings": warnings + ["empty_table"],
                "sheet_names": sheet_names,
                "skipped_preamble_rows": skipped_preamble,
                "units_by_header": {},
            }
        raw_headers = [_clean_hdr_cell(h) for h in remaining[0][1]]
        data_indexed = remaining[1:]

    if hdr_repaired:
        warnings.append(f"header_mojibake_repaired:{hdr_repaired}")

    # Trim trailing columns that are empty across BOTH header and all data rows (common in Excel exports)
    if raw_headers:
        max_non_empty_col = len(raw_headers)
        while max_non_empty_col > 0 and not raw_headers[max_non_empty_col - 1]:
            col_i = max_non_empty_col - 1
            if any(col_i < len(r) and normalize_cell_text(r[col_i]) for _, r in data_indexed):
                break
            max_non_empty_col -= 1
        trimmed_cols = len(raw_headers) - max_non_empty_col
        if trimmed_cols > 0 and max_non_empty_col > 0:
            raw_headers = raw_headers[:max_non_empty_col]
            data_indexed = [
                (
                    ln,
                    r[:max_non_empty_col]
                    if len(r) <= max_non_empty_col + trimmed_cols and all(not normalize_cell_text(c) for c in r[max_non_empty_col:])
                    else r,
                )
                for ln, r in data_indexed
            ]
            warnings.append(f"trailing_empty_cols_trimmed:{trimmed_cols}")

    seen_headers: Dict[str, int] = {}
    clean_headers: List[str] = []
    for idx, h in enumerate(raw_headers):
        base = h if h else f"unnamed_col_{idx}"
        if base in seen_headers:
            seen_headers[base] += 1
            clean_headers.append(f"{base}__{seen_headers[base]}")
            warnings.append(f"duplicate_header_disambiguated:{base}")
        else:
            seen_headers[base] = 1
            clean_headers.append(base)

    # Extract explicit units_row if configured
    if units_row is not None:
        new_data: List[Tuple[int, List[str]]] = []
        for ln, r in data_indexed:
            if ln == units_row:
                for i, h in enumerate(clean_headers):
                    u_val = _clean_hdr_cell(r[i]) if i < len(r) else ""
                    if u_val:
                        units_by_header[h] = u_val.strip("()[] ")
                warnings.append(f"units_row_extracted:line_{ln}")
            else:
                new_data.append((ln, r))
        data_indexed = new_data
    elif data_indexed and looks_like_units_row(data_indexed[0][1]):
        warnings.append(f"possible_units_row_at_line:{data_indexed[0][0]}")

    n_cols = len(clean_headers)
    rows: List[List[str]] = []
    source_lines: List[int] = []
    ragged_rows: List[Dict[str, Any]] = []
    blank_lines_skipped = 0
    for src_ln, row in data_indexed:
        if skip_blank_rows and all(not normalize_cell_text(c) for c in row):
            blank_lines_skipped += 1
            continue
        if len(row) != n_cols:
            rag_entry: Dict[str, Any] = {
                "source_line": src_ln,
                "expected_cols": n_cols,
                "actual_cols": len(row),
            }
            if len(row) < n_cols:
                row = list(row) + [""] * (n_cols - len(row))
            else:
                rag_entry["extra_cells"] = [normalize_cell_text(c) for c in row[n_cols:]]
                row = list(row[:n_cols])
            ragged_rows.append(rag_entry)
        rows.append(row)
        source_lines.append(src_ln)

    if blank_lines_skipped:
        warnings.append(f"blank_data_lines_skipped:{blank_lines_skipped}")
    if ragged_rows:
        warnings.append(f"ragged_row_count:{len(ragged_rows)}")

    return {
        "headers": clean_headers,
        "rows": rows,
        "source_lines": source_lines,
        "encoding": enc,
        "delimiter": delim,
        "ragged_rows": ragged_rows,
        "warnings": warnings,
        "sheet_names": sheet_names,
        "skipped_preamble_rows": skipped_preamble,
        "units_by_header": units_by_header,
    }


def _decimal_places(dec: Decimal) -> int:
    exp = dec.as_tuple().exponent
    return max(0, -exp) if isinstance(exp, int) else 0


def parse_number_and_unit(
    raw: str,
    strip_thousand_sep: bool = True,
    decimal_comma: bool = False,
    require_known_unit: bool = False,
) -> Tuple[Optional[Decimal], str, Optional[int]]:
    """Parse numeric literal (including ×10^ notation) with optional trailing unit."""
    s = normalize_cell_text(raw)
    if not s:
        return None, "", None
    if s[0] in ("<", ">", "≤", "≥") or "±" in s or "+/-" in s:
        return None, "", None

    if s.startswith(("–", "—")) and len(s) > 1 and (s[1].isdigit() or s[1] == "."):
        s = "-" + s[1:]

    # 1. Handle scientific notation like "1.5 × 10^-3 mg/L", "2.5x10^4", or "1.5×10³"
    m_sci = SCI_TIMES_TEN_PATTERN.match(s)
    if m_sci:
        mant_str = m_sci.group(1)
        exp_str = m_sci.group(2) if m_sci.group(2) is not None else m_sci.group(3)
        unit_str = m_sci.group(4).strip()
        if _is_valid_unit_suffix(unit_str) and (not require_known_unit or not unit_str or is_known_unit(unit_str)):
            if strip_thousand_sep:
                mant_str = mant_str.replace(",", "")
            try:
                dec = Decimal(f"{mant_str}e{exp_str}")
                return dec, unit_str, _decimal_places(dec)
            except InvalidOperation:
                pass

    # 2. Optional European decimal comma mode ("12,5", "1.234,5", "1.234.567").
    # Disallows leading "0." or single-dot dot-decimals ("0.125", "1.250") so normalized dot floats are never multiplied by 1000x.
    if decimal_comma:
        m_eu = re.match(
            r"^([+-]?(?:(?:[1-9]\d{0,2}(?:\.\d{3})+,\d+)|(?:[1-9]\d{0,2}(?:\.\d{3}){2,})|(?:\d+,\d+))(?:[eE][+-]?\d+)?)\s*(.*)$",
            s,
        )
        if m_eu:
            num_str, unit_str = m_eu.group(1), m_eu.group(2).strip()
            if _is_valid_unit_suffix(unit_str) and (not require_known_unit or not unit_str or is_known_unit(unit_str)):
                num_clean = num_str.replace(".", "").replace(",", ".")
                try:
                    dec = Decimal(num_clean)
                    return dec, unit_str, _decimal_places(dec)
                except InvalidOperation:
                    pass

    # 3. Standard number + optional unit (supports ".5", "1,850.0", "1.2e-3", "mg L-1", "(mg/L)", "°C", "%")
    m = re.match(
        r"^([+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)(\s*)(.*)$",
        s,
    )
    if not m:
        return None, "", None

    num_str, sep_ws, unit_str = m.group(1), m.group(2), m.group(3).strip()
    if not _is_valid_unit_suffix(unit_str):
        return None, "", None
    if require_known_unit and unit_str:
        # Reject unspaced single-letter codes like "0A", "1C", "2K", "3M" when column has no explicit unit rule
        if not sep_ws and len(unit_str) == 1 and unit_str.isalpha():
            return None, "", None
        if not is_known_unit(unit_str):
            return None, "", None
    if strip_thousand_sep:
        num_str = num_str.replace(",", "")
    try:
        dec = Decimal(num_str)
    except InvalidOperation:
        return None, "", None

    return dec, unit_str, _decimal_places(dec)


def _is_valid_unit_suffix(unit_str: str) -> bool:
    """Distinguish real trailing unit tokens from dates, ranges, IDs, or prose sentences."""
    if not unit_str:
        return True
    if unit_str[0] in ("-", "/", ":", ".") and len(unit_str) > 1 and unit_str[1].isdigit():
        return False
    if len(unit_str) > 24 or len(unit_str.split()) > 3:
        return False
    return bool(re.match(r"^[(\[]?[A-Za-zμµ%°℃℉‰Å\u4e00-\u9fff][A-Za-zμµ%°℃℉‰Å\u4e00-\u9fff0-9/·•⋅\*\^\-\s()\[\]]*$", unit_str))


def format_decimal(dec: Decimal, precision_digits: Optional[int] = None) -> str:
    if precision_digits is not None and precision_digits >= 0:
        q = Decimal("1") if precision_digits == 0 else Decimal("1." + "0" * precision_digits)
        try:
            dec = dec.quantize(q, rounding=ROUND_HALF_UP)
        except InvalidOperation:
            # Guard high-precision quantize against large exponents (e.g. Decimal('1e30'))
            adj = dec.adjusted() if not dec.is_zero() else 0
            needed = max(28, abs(adj) + precision_digits + 6)
            with localcontext() as ctx:
                ctx.prec = needed
                dec = dec.quantize(q, rounding=ROUND_HALF_UP)
        if dec == 0:
            dec = Decimal("0").quantize(q)
        return format(dec, "f")

    if dec == 0:
        return "0"
    s = format(dec, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "-0.0", "") else s


def parse_output_contract(case_data: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Normalize Harbor case.json output_contract into {field_name: {type, value, required}}.

    Supports dict/list forms, JSON Schema (`properties`/`required`/`schema`), `required_files`,
    `required_fields`, nested containers (`fields`/`files`/`outputs`/`deliverables`/`result_fields`),
    and sibling keys alongside containers.
    """
    if not isinstance(case_data, dict):
        return {}
    raw = case_data.get("output_contract")
    if not raw:
        return {}

    normalized: Dict[str, Dict[str, Any]] = {}
    path_exts = (".csv", ".tsv", ".md", ".json", ".txt", ".jsonl", ".xlsx")
    meta_skip = {"description", "notes", "version", "title", "type", "$schema", "additionalProperties"}
    container_keys = {
        "fields",
        "files",
        "outputs",
        "deliverables",
        "result_fields",
        "properties",
        "schema",
        "required_files",
        "required_fields",
        "required",
    }

    def _is_path_str(val: str) -> bool:
        vl = val.lower()
        return vl.endswith(path_exts) or "/" in val or "\\" in val

    def _norm_type(raw_t: Optional[str], val_hint: Any) -> str:
        t = str(raw_t or "").lower()
        if t in ("path", "file", "filepath", "file_path"):
            return "path"
        if t:
            return t
        if isinstance(val_hint, str) and _is_path_str(val_hint):
            return "path"
        return "string"

    def _add(name: str, spec: Any, default_required: bool = True) -> None:
        if not name or name in meta_skip:
            return
        if isinstance(spec, dict):
            val = spec.get("value") or spec.get("path") or spec.get("filename")
            normalized[name] = {
                "type": _norm_type(spec.get("type"), val),
                "value": val,
                "required": bool(spec.get("required", default_required)),
            }
        elif isinstance(spec, str):
            is_path = _is_path_str(spec)
            normalized[name] = {
                "type": "path" if is_path else "string",
                "value": spec if is_path else None,
                "required": default_required,
            }

    def _mark_required_name(name: str, force_path: bool = False) -> None:
        if not name or name in meta_skip:
            return
        if force_path:
            stem = Path(name).stem or name
            if name in normalized:
                normalized[name]["required"] = True
                normalized[name]["type"] = "path"
                if not normalized[name].get("value"):
                    normalized[name]["value"] = name
            elif stem in normalized:
                normalized[stem]["required"] = True
                normalized[stem]["type"] = "path"
                if not normalized[stem].get("value"):
                    normalized[stem]["value"] = name
            else:
                normalized[stem] = {"type": "path", "value": name, "required": True}
        else:
            if name in normalized:
                normalized[name]["required"] = True
            else:
                is_p = _is_path_str(name)
                normalized[name] = {
                    "type": "path" if is_p else "string",
                    "value": name if is_p else None,
                    "required": True,
                }

    def _parse_obj(obj: Any) -> None:
        if isinstance(obj, list):
            for idx, item in enumerate(obj):
                if isinstance(item, dict):
                    nm = item.get("name") or item.get("key") or item.get("field")
                    if not nm and isinstance(item.get("path"), str):
                        nm = Path(item["path"]).stem
                    _add(str(nm or f"field_{idx}"), item)
                elif isinstance(item, str):
                    _mark_required_name(item, force_path=_is_path_str(item))
            return

        if not isinstance(obj, dict):
            return

        # 1. Parse JSON Schema `schema` / `properties` (default required=False if `required` list exists)
        if isinstance(obj.get("schema"), dict):
            _parse_obj(obj["schema"])
        if isinstance(obj.get("properties"), dict):
            req_list = obj.get("required") if isinstance(obj.get("required"), list) else None
            for k, v in obj["properties"].items():
                _add(str(k), v, default_required=(req_list is None))

        # 2. Parse named nested containers
        for ckey in ("fields", "files", "outputs", "deliverables", "result_fields"):
            sub = obj.get(ckey)
            if isinstance(sub, dict):
                for k, v in sub.items():
                    _add(str(k), v)
            elif isinstance(sub, list):
                for idx, item in enumerate(sub):
                    if isinstance(item, dict):
                        nm = item.get("name") or item.get("key") or item.get("field")
                        if not nm and isinstance(item.get("path"), str):
                            nm = Path(item["path"]).stem
                        _add(str(nm or f"file_{idx}"), item)
                    elif isinstance(item, str):
                        _mark_required_name(item, force_path=(ckey == "files" or _is_path_str(item)))

        # 3. Parse required lists (`required_files`, `required_fields`, `required`)
        if isinstance(obj.get("required_files"), list):
            for fname in obj["required_files"]:
                if isinstance(fname, str):
                    _mark_required_name(fname, force_path=True)
        for rkey in ("required_fields", "required"):
            if isinstance(obj.get(rkey), list):
                for fname in obj[rkey]:
                    if isinstance(fname, str):
                        _mark_required_name(fname, force_path=False)

        # 4. Always parse non-container sibling keys too!
        for k, v in obj.items():
            if k in container_keys or k in meta_skip:
                continue
            _add(str(k), v)

    _parse_obj(raw)
    return normalized
