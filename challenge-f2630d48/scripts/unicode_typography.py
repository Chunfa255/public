#!/usr/bin/env python3
"""Shared Unicode homoglyph guard, fontTools glyph verifier, and DP scientific line wrapper.

Pure UTF-8 helper module for sci-figure-text-bilingual (challenge-f2630d48).
Sets sys.dont_write_bytecode = True to guarantee zero __pycache__ / .pyc artifacts.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import hashlib
import math
import os
import re
import shutil
import subprocess
import unicodedata as ud
from functools import lru_cache
from pathlib import Path
from typing import Any


# Pairs/groups of visually confusable characters common in scientific figures
CONFUSABLE_SPEC: dict[str, dict[str, str]] = {
    "\u03bc": {
        "group": "mu",
        "label": "GREEK SMALL LETTER MU (μ, U+03BC)",
        "contrast": "Do NOT confuse with MICRO SIGN (µ, U+00B5) or Latin 'u'.",
    },
    "\u00b5": {
        "group": "mu",
        "label": "MICRO SIGN (µ, U+00B5)",
        "contrast": "Do NOT confuse with GREEK SMALL LETTER MU (μ, U+03BC).",
    },
    "\u2212": {
        "group": "dash_minus",
        "label": "MINUS SIGN (−, U+2212)",
        "contrast": "True math minus; do NOT silently replace with ASCII hyphen-minus (-, U+002D).",
    },
    "\u002d": {
        "group": "dash_minus",
        "label": "HYPHEN-MINUS (-, U+002D)",
        "contrast": "ASCII hyphen-minus; distinguish from true math MINUS SIGN (−, U+2212) and EN DASH (–, U+2013).",
    },
    "\u2013": {
        "group": "dash_minus",
        "label": "EN DASH (–, U+2013)",
        "contrast": "Range/en-dash; distinguish from hyphen (-) and minus (−).",
    },
    "\u2014": {
        "group": "dash_minus",
        "label": "EM DASH (—, U+2014)",
        "contrast": "Em-dash; distinguish from en-dash (–) and hyphen (-).",
    },
    "\u00b0": {
        "group": "degree",
        "label": "DEGREE SIGN (°, U+00B0)",
        "contrast": "Do NOT confuse with MASCULINE ORDINAL (º, U+00BA) or RING ABOVE (˚, U+02DA).",
    },
    "\u00ba": {
        "group": "degree",
        "label": "MASCULINE ORDINAL INDICATOR (º, U+00BA)",
        "contrast": "Often mistakenly typed instead of DEGREE SIGN (°, U+00B0).",
    },
    "\u00d7": {
        "group": "multiply",
        "label": "MULTIPLICATION SIGN (×, U+00D7)",
        "contrast": "Do NOT confuse with Latin letter 'x' or 'X'.",
    },
    "\u2032": {
        "group": "prime",
        "label": "PRIME (′, U+2032)",
        "contrast": "Distinguish from ASCII apostrophe (', U+0027).",
    },
    "\u00a0": {
        "group": "space",
        "label": "NO-BREAK SPACE (U+00A0)",
        "contrast": "Non-breaking space; preserve spacing before units.",
    },
    "\u2009": {
        "group": "space",
        "label": "THIN SPACE (U+2009)",
        "contrast": "Thin space often used in SI unit formatting.",
    },
}

CONFUSABLE_FOLD_TABLE = str.maketrans(
    {
        "\u00b5": "\u03bc",  # µ -> μ
        "\u2212": "-",       # − -> -
        "\u2013": "-",       # – -> -
        "\u2014": "-",       # — -> -
        "\u2010": "-",       # ‐ -> -
        "\u00ba": "\u00b0",  # º -> °
        "\u2032": "'",       # ′ -> '
        "\u00a0": " ",       # NBSP -> space
        "\u2009": " ",       # thin space -> space
        "\u202f": " ",       # narrow NBSP -> space
    }
)

SCIENTIFIC_SPECIAL_CHARS = set(
    "αβγδεζηθικλμνξοπρστυφχψωΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ"
    "±×÷−–—°℃℉ÅΩµμ≤≥≈≠≡∞√∑∏∫∂∇→←↔⇒⇔"
    "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎"
)


class TypographyError(Exception):
    """Structured error raised by deterministic font/layout routines."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def fold_confusables(text: str) -> str:
    """Fold visually similar scientific characters to detect silent codepoint swaps."""
    return ud.normalize("NFKC", text).translate(CONFUSABLE_FOLD_TABLE)


def find_codepoint_diffs(expected: str, observed: str) -> list[dict[str, Any]]:
    """Compare two strings that may look similar but differ in exact Unicode codepoints."""
    diffs: list[dict[str, Any]] = []
    if expected == observed:
        return diffs
    max_len = max(len(expected), len(observed))
    for idx in range(max_len):
        ce = expected[idx] if idx < len(expected) else ""
        co = observed[idx] if idx < len(observed) else ""
        if ce != co:
            diffs.append(
                {
                    "index": idx,
                    "expected_char": ce,
                    "expected_cp": f"U+{ord(ce):04X}" if ce else "<EOF>",
                    "expected_name": ud.name(ce, "UNKNOWN") if ce else "<EOF>",
                    "observed_char": co,
                    "observed_cp": f"U+{ord(co):04X}" if co else "<EOF>",
                    "observed_name": ud.name(co, "UNKNOWN") if co else "<EOF>",
                }
            )
            if len(diffs) >= 12:
                break
    return diffs


def analyze_unicode_risks(entries: list[dict[str, str]]) -> dict[str, Any]:
    """Scan label/term entries for scientific symbols, homoglyphs, and cross-label variant drift."""
    findings: list[dict[str, Any]] = []
    group_variants: dict[str, set[str]] = {}
    special_chars_seen: dict[str, dict[str, str]] = {}

    for idx, entry in enumerate(entries):
        entry_id = str(entry.get("id") or f"E{idx + 1:02d}")
        for role in ("source", "target", "before", "zh", "en", "expected"):
            val = entry.get(role)
            if not isinstance(val, str) or not val:
                continue
            chars_flagged: list[dict[str, str]] = []
            for pos, ch in enumerate(val):
                # Distinguish ASCII hyphen used as numeric minus vs hyphenated word
                is_numeric_ascii_minus = (
                    ch == "-"
                    and pos + 1 < len(val)
                    and val[pos + 1].isdigit()
                    and (pos == 0 or val[pos - 1] in " (=<>≤≥±/,[")
                )
                is_confusable_hit = (ch in CONFUSABLE_SPEC and ch != "-") or is_numeric_ascii_minus
                is_sci_symbol = ch in SCIENTIFIC_SPECIAL_CHARS or (ord(ch) > 127 and not ("\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef"))
                if is_confusable_hit or is_sci_symbol:
                    cp = f"U+{ord(ch):04X}"
                    uname = ud.name(ch, "UNKNOWN")
                    spec = CONFUSABLE_SPEC.get(ch)
                    if spec:
                        grp = spec["group"]
                        # Only track dash_minus variants in numeric/standalone contexts or true minus/dashes
                        if grp != "dash_minus" or ch != "-" or is_numeric_ascii_minus:
                            group_variants.setdefault(grp, set()).add(f"{ch} ({cp})")
                    info = {
                        "char": ch,
                        "codepoint": cp,
                        "unicode_name": uname,
                        "hint": spec["contrast"] if spec else "Preserve exact Unicode glyph and baseline position.",
                    }
                    special_chars_seen[cp] = info
                    if len(chars_flagged) < 12 and not any(x["codepoint"] == cp for x in chars_flagged):
                        chars_flagged.append(info)
            if chars_flagged:
                findings.append(
                    {
                        "entry_id": entry_id,
                        "field": role,
                        "text": val,
                        "special_characters": chars_flagged,
                    }
                )

    mixed_warnings: list[str] = []
    for grp, variants in sorted(group_variants.items()):
        if len(variants) > 1:
            mixed_warnings.append(
                f"Mixed confusable variants for '{grp}' across entries: {sorted(variants)}. "
                "Keep each label's exact codepoint verbatim—do NOT normalize μ/µ or −/- across labels."
            )

    return {
        "entries_with_special_chars": findings,
        "unique_special_chars": list(special_chars_seen.values()),
        "mixed_variant_warnings": mixed_warnings,
    }


def _run_cmd(args: list[str], timeout: int = 30) -> tuple[int, str, str]:
    proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _discover_font_dirs() -> list[Path]:
    dirs: list[Path] = []
    if os.name == "nt":
        win_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        local_fonts = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Windows/Fonts"
        dirs.extend([win_dir, local_fonts])
    else:
        dirs.extend([Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".fonts", Path.home() / ".local/share/fonts"])
    return [d for d in dirs if d.exists() and d.is_dir()]


def _extract_ttf_families(font_path: Path, index: int = 0) -> tuple[set[str], int]:
    """Return (family_names_casefold, num_fonts_in_file) while closing file handles deterministically."""
    try:
        import logging
        from fontTools.ttLib import TTFont  # type: ignore

        logging.getLogger("fontTools").setLevel(logging.ERROR)
        names: set[str] = set()
        with open(font_path, "rb") as fh:
            # Check TTC header font count if .ttc so we never probe out-of-range face indices
            num_fonts = 1
            if font_path.suffix.lower() == ".ttc":
                hdr = fh.read(12)
                fh.seek(0)
                if len(hdr) == 12 and hdr[:4] == b"ttcf":
                    num_fonts = int.from_bytes(hdr[8:12], "big")
            if index >= num_fonts:
                return set(), num_fonts
            with TTFont(fh, fontNumber=index, lazy=True) as tt:
                name_tbl = tt.get("name")
                if name_tbl is not None:
                    for rec in name_tbl.names:
                        if rec.nameID in (1, 4, 16):
                            try:
                                val = rec.toUnicode().strip()
                                if val:
                                    names.add(val.casefold())
                            except Exception:
                                continue
        return names, num_fonts
    except Exception:
        return set(), 1


def _resolve_without_fc_match(family: str) -> tuple[str, int, str] | None:
    """Fallback font resolution when fontconfig (fc-match) is unavailable (e.g., Windows)."""
    target_cf = family.strip().casefold()
    # Quick filename hints for common families on Windows/Linux
    hint_map: dict[str, list[str]] = {
        "arial": ["arial.ttf", "arialbd.ttf"],
        "times new roman": ["times.ttf"],
        "microsoft yahei": ["msyh.ttc"],
        "simhei": ["simhei.ttf"],
        "simsun": ["simsun.ttc"],
        "noto sans cjk sc": ["NotoSansCJK-Regular.ttc", "NotoSansCJKsc-Regular.otf", "NotoSansSC-Regular.ttf"],
        "noto sans cjk": ["NotoSansCJK-Regular.ttc"],
        "dejavu sans": ["DejaVuSans.ttf"],
        "segoe ui": ["segoeui.ttf"],
        "calibri": ["calibri.ttf"],
    }
    font_dirs = _discover_font_dirs()
    # 1. Check hinted filenames first for O(1) resolution
    for fname in hint_map.get(target_cf, []):
        for d in font_dirs:
            cand = d / fname
            if cand.exists() and cand.is_file():
                fams, _ = _extract_ttf_families(cand, 0)
                if not fams or target_cf in fams or any(target_cf in f for f in fams):
                    return str(cand), 0, family

    # 2. Scan font files via fontTools name table if needed
    for d in font_dirs:
        for ext in ("*.ttf", "*.otf", "*.ttc"):
            for fp in d.rglob(ext):
                fams, num_fonts = _extract_ttf_families(fp, 0)
                if target_cf in fams:
                    return str(fp), 0, family
                if num_fonts > 1:
                    for face_idx in range(1, min(num_fonts, 8)):
                        sub_fams, _ = _extract_ttf_families(fp, face_idx)
                        if target_cf in sub_fams:
                            return str(fp), face_idx, family
    return None


class FontResolver:
    """Resolve an exact installed font family and verify Unicode glyph coverage via fontTools."""

    def __init__(self, family: str, strict_family: bool = True) -> None:
        if not isinstance(family, str) or not family.strip() or len(family) > 256:
            raise TypographyError("font", "Invalid font family string")
        if not re.fullmatch(r"[\w .,-]+", family.strip()):
            raise TypographyError("font", f"Use a plain font family name, got: {family!r}")
        self.family = family.strip()
        self.resolution_method = "unavailable"
        self.coverage: set[int] | None = None
        self.sizes: dict[int, Any] = {}

        if shutil.which("fc-match"):
            try:
                rc, out, err = _run_cmd(["fc-match", "-f", "%{file}\n%{index}\n%{family}", "--", self.family])
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise TypographyError("dependency_error", f"fc-match failed: {exc}") from exc
            lines = out.splitlines()
            if rc != 0 or len(lines) < 3:
                raise TypographyError("font_missing", f"fc-match could not resolve '{self.family}': {err}")
            path, index_str, families = lines[0], lines[1], lines[2]
            matched_list = [x.strip() for x in families.split(",") if x.strip()]
            if strict_family and self.family.casefold() not in [x.casefold() for x in matched_list]:
                raise TypographyError(
                    "font_missing",
                    f"Requested font '{self.family}', but fc-match substituted {matched_list}",
                )
            self.path = path
            self.index = int(index_str)
            self.resolution_method = "fc-match"
        else:
            found = _resolve_without_fc_match(self.family)
            if not found:
                raise TypographyError(
                    "font_missing",
                    f"Font '{self.family}' not found (fc-match unavailable and local font scan missed).",
                )
            self.path, self.index, _ = found
            self.resolution_method = "local_font_scan"

        # Load Unicode cmap via fontTools if available
        try:
            from fontTools.ttLib import TTFont  # type: ignore

            with TTFont(self.path, fontNumber=self.index, lazy=True) as tt:
                cmap = tt.getBestCmap()
                self.coverage = set(cmap.keys()) if cmap else None
        except ImportError:
            self.coverage = None
        except Exception as exc:
            raise TypographyError("font_error", f"Failed to inspect font '{self.path}': {exc}") from exc

        sha = hashlib.sha256(Path(self.path).read_bytes()).hexdigest() if Path(self.path).is_file() else None
        self.meta = {
            "family": self.family,
            "path": self.path,
            "index": self.index,
            "sha256": sha,
            "resolution_method": self.resolution_method,
            "cmap_verified": self.coverage is not None,
        }

    def missing_glyphs(self, text_str: str) -> list[dict[str, str]]:
        """Return list of characters missing from font Unicode cmap (empty if cmap unavailable or all present)."""
        if self.coverage is None:
            return []
        missing: list[dict[str, str]] = []
        seen: set[str] = set()
        for ch in text_str:
            if ch in seen or ch in ("\n", "\r", "\t"):
                continue
            if ord(ch) not in self.coverage:
                seen.add(ch)
                missing.append({"char": ch, "codepoint": f"U+{ord(ch):04X}", "name": ud.name(ch, "UNKNOWN")})
        return missing

    def verify_glyphs(self, text_str: str) -> None:
        missing = self.missing_glyphs(text_str)
        if missing:
            desc = ", ".join(f"{m['char']} {m['codepoint']}" for m in missing)
            raise TypographyError("missing_glyph", f"Font '{self.family}' lacks glyphs: {desc}")

    def pil_font(self, size: int) -> Any:
        from PIL import ImageFont  # type: ignore

        if size not in self.sizes:
            self.sizes[size] = ImageFont.truetype(self.path, size, index=self.index)
        return self.sizes[size]


# Protect scientific numbers, signs, tolerances, Greek variables, and units from mid-expression line breaks.
_CJK_CHAR_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_NUM_PAT = r"[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?"
_EXPRESSION_RE = re.compile(
    rf"(?:[\wΔφΦαβγλΩ]+ *[=≈<>≤≥] *)?[（(]?{_NUM_PAT}(?: *± *{_NUM_PAT})?[）)]?"
    r"(?: *(?:%|°[CF]?|[A-Za-zµμΩÅ℃]+(?:[./·⁻¹²³⁰⁴⁵⁶⁷⁸⁹⁺^−0-9A-Za-zμµΩ]*)?))?"
)


def legal_break_points(s: str) -> list[int]:
    """Compute legal line-break indices while locking scientific expressions and punctuation rules."""
    locked: set[int] = set()
    for match in _EXPRESSION_RE.finditer(s):
        locked.update(range(match.start() + 1, match.end()))
    points = [0]
    for i in range(1, len(s)):
        prev, cur = s[i - 1], s[i]
        if i in locked or cur in "，。；、！？：）〉】.,:;!?)]°%" or prev in "《（【([":
            continue
        if cur.isspace() or ud.combining(cur):
            continue
        if prev == " " or _CJK_CHAR_RE.match(prev) or _CJK_CHAR_RE.match(cur):
            points.append(i)
    return points + [len(s)]


def dp_wrap_text(s: str, font: Any, available_w: float, max_lines: int) -> list[str] | None:
    """Wrap text using dynamic programming to minimize raggedness across the fewest lines.

    Retains exact characters (including trailing boundary spaces) so ''.join(lines) == s.
    """
    if max_lines < 1:
        return None
    if font.getlength(s) <= available_w:
        return [s]
    points = legal_break_points(s)
    measure = lru_cache(maxsize=4096)(font.getlength)
    best: dict[int, tuple[float, list[str]]] = {0: (0.0, [])}
    for _ in range(max_lines):
        nxt: dict[int, tuple[float, list[str]]] = {}
        for start, (cost, lines) in best.items():
            for end in points:
                if end <= start:
                    continue
                span = s[start:end]
                width = measure(span)
                if width > available_w:
                    break
                score = cost + (available_w - width) ** 2
                if end not in nxt or score < nxt[end][0]:
                    nxt[end] = (score, lines + [span])
        if len(s) in nxt:
            return nxt[len(s)][1]
        if not nxt:
            break
        best = nxt
    return None


def validate_single_line_text(s: Any, field: str) -> str:
    if not isinstance(s, str) or not s.strip() or len(s) > 512:
        raise TypographyError("invalid_text", f"{field}: expected 1..512 non-empty characters")
    if any(ud.category(c).startswith("C") for c in s):
        raise TypographyError("invalid_text", f"{field}: control/newline characters are forbidden inside single-entry labels")
    return s


def layout_label_lines(
    label: dict[str, Any],
    langs: list[str],
    resolver: FontResolver,
    font_spec: dict[str, Any],
    bounds: tuple[int, int, int, int],
) -> dict[str, Any]:
    """Select the largest integer font size in [min_size, max_size] that cleanly fits inside bounds."""
    left, top, right, bottom = bounds
    pad = int(label.get("padding", 6))
    if not (2 <= pad <= 100):
        raise TypographyError("invalid_input", f"{label['id']}.padding must be 2..100")
    width, height = right - left - 2 * pad, bottom - top - 2 * pad
    if width <= 4 or height <= 4:
        raise TypographyError("bad_box", f"{label['id']}: usable box area after padding is too small")

    small = int(label.get("min_size", font_spec.get("min_size", 10)))
    large = int(label.get("max_size", font_spec.get("max_size", 28)))
    if not (6 <= small <= large <= 500):
        raise TypographyError("invalid_input", f"{label['id']}: invalid font size bounds [{small}, {large}]")

    align = str(label.get("align", "center"))
    if align not in {"left", "center", "right"}:
        raise TypographyError("alignment", f"Unknown alignment '{align}'")

    content: list[tuple[str, str]] = []
    for tag in langs:
        val = label.get(tag)
        if val is None and len(langs) == 1 and "expected" in label:
            val = label["expected"]
        txt = validate_single_line_text(val, f"{label['id']}.{tag}")
        resolver.verify_glyphs(txt)
        content.append((tag, txt))

    for size in range(large, small - 1, -1):
        font = resolver.pil_font(size)
        lines: list[tuple[str, str]] = []
        max_lines = min(12, max(1, int(height / size) + 1))
        failed = False
        for tag, s in content:
            pieces = dp_wrap_text(s, font, width - 2, max_lines - len(lines))
            if not pieces:
                failed = True
                break
            lines.extend((tag, piece) for piece in pieces)
        if failed or not lines:
            continue

        step = math.ceil(1.32 * size)
        metrics = [font.getbbox(piece, anchor="ls") for _, piece in lines]
        low = min(i * step + m[1] for i, m in enumerate(metrics))
        high = max(i * step + m[3] for i, m in enumerate(metrics))
        if high - low > height or any(m[2] - m[0] > width for m in metrics):
            continue

        base = (top + bottom - high - low) // 2
        out_lines: list[dict[str, Any]] = []
        for i, ((tag, piece), (x0, _y0, x1, _y1)) in enumerate(zip(lines, metrics)):
            if align == "center":
                x = (left + right - x0 - x1) // 2
            elif align == "left":
                x = left + pad - x0
            else:
                x = right - pad - x1
            out_lines.append({"lang": tag, "text": piece, "x": int(x), "y": int(base + i * step)})

        # Post-layout exact concatenation invariant
        for tag, s in content:
            if "".join(row["text"] for row in out_lines if row["lang"] == tag) != s:
                raise TypographyError("text_mismatch", f"{label['id']}: wrapped text failed exact roundtrip check")

        return {"size": size, "lines": out_lines, "requested": dict(content)}

    raise TypographyError("no_fit", f"{label['id']}: cannot fit full text inside {width}x{height}px at >= {small}px")
