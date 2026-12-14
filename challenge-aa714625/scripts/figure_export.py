"""Headless matplotlib figure loader, spec-compliant adapter, and TIFF/PDF/EPS exporter."""

from __future__ import annotations

import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.dont_write_bytecode = True

import matplotlib

matplotlib.use("Agg")

import matplotlib.colors as mcolors
import matplotlib.font_manager as fm
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.collections import Collection
from matplotlib.figure import Figure
from matplotlib.image import AxesImage
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.text import Text
from PIL import Image

from .spec_utils import MM_PER_INCH

METRIC_FONT_ALIASES: Dict[str, List[str]] = {
    "arial": ["Arial", "Liberation Sans", "Nimbus Sans", "TeX Gyre Heros", "FreeSans", "Helvetica", "DejaVu Sans"],
    "helvetica": ["Helvetica", "Nimbus Sans", "TeX Gyre Heros", "Liberation Sans", "Arial", "DejaVu Sans"],
    "helvetica neue": ["Helvetica Neue", "Helvetica", "Liberation Sans", "Nimbus Sans", "Arial", "DejaVu Sans"],
    "sans-serif": ["DejaVu Sans", "Liberation Sans", "Arial", "Helvetica"],
    "times new roman": ["Times New Roman", "Liberation Serif", "Nimbus Roman", "TeX Gyre Termes", "FreeSerif", "DejaVu Serif"],
    "times": ["Times", "Times New Roman", "Liberation Serif", "Nimbus Roman", "DejaVu Serif"],
    "serif": ["DejaVu Serif", "Liberation Serif", "Times New Roman"],
    "courier new": ["Courier New", "Liberation Mono", "Nimbus Mono PS", "DejaVu Sans Mono"],
    "courier": ["Courier", "Courier New", "Liberation Mono", "DejaVu Sans Mono"],
    "monospace": ["DejaVu Sans Mono", "Liberation Mono", "Courier New"],
    "dejavu sans": ["DejaVu Sans", "Liberation Sans", "Arial"],
    "dejavu serif": ["DejaVu Serif", "Liberation Serif", "Times New Roman"],
    "liberation sans": ["Liberation Sans", "Arial", "Helvetica", "DejaVu Sans"],
    "calibri": ["Calibri", "Carlito", "Liberation Sans", "Arial", "DejaVu Sans"],
}

CJK_FONT_CANDIDATES = [
    "Noto Sans CJK SC",
    "Noto Sans SC",
    "Source Han Sans SC",
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "Droid Sans Fallback",
    "SimHei",
    "Microsoft YaHei",
    "PingFang SC",
    "AR PL UMing CN",
]


def _installed_font_names() -> Dict[str, str]:
    """Map lowercased font family name -> canonical family name installed in matplotlib."""
    mapping: Dict[str, str] = {}
    for f in fm.fontManager.ttflist:
        low = f.name.strip().lower()
        if low not in mapping:
            mapping[low] = f.name
    return mapping


def _has_cjk(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0x3000 <= code <= 0x303F:
            return True
    return False


def resolve_font_chain(
    preferred_family: Optional[str],
    allowed_fonts: Sequence[str],
    need_cjk: bool = False,
) -> Tuple[List[str], Dict[str, Any]]:
    """Build an installed matplotlib font fallback list and record exact vs substituted match."""
    installed = _installed_font_names()
    requested: List[str] = []
    if preferred_family:
        requested.append(preferred_family)
    for af in allowed_fonts:
        if af and af not in requested:
            requested.append(af)

    chain: List[str] = []
    exact_match = False
    primary_used: Optional[str] = None
    substitution_note: Optional[str] = None

    def _add_if_installed(name: str) -> bool:
        canonical = installed.get(name.strip().lower())
        if canonical and canonical not in chain:
            chain.append(canonical)
            return True
        return False

    for req in requested:
        if _add_if_installed(req):
            if primary_used is None:
                primary_used = chain[-1]
                exact_match = True
        else:
            for alias in METRIC_FONT_ALIASES.get(req.strip().lower(), []):
                if _add_if_installed(alias):
                    if primary_used is None:
                        primary_used = chain[-1]
                        substitution_note = (
                            f"Requested font '{req}' not installed; substituted with metric-compatible '{primary_used}'."
                        )
                    break

    if need_cjk:
        for cjk in CJK_FONT_CANDIDATES:
            if _add_if_installed(cjk):
                break

    # Always append DejaVu Sans (and DejaVu Serif if serif requested) for Greek/math/symbol coverage
    wants_serif = any(
        r.strip().lower() in ("serif", "times", "times new roman", "dejavu serif", "liberation serif", "georgia")
        for r in requested
    )
    if wants_serif:
        _add_if_installed("DejaVu Serif")
    _add_if_installed("DejaVu Sans")

    if not chain:
        chain = ["DejaVu Sans"]
    if primary_used is None:
        primary_used = chain[0]

    info = {
        "requested": requested,
        "resolved_chain": chain,
        "primary_font": primary_used,
        "exact_match": exact_match if requested else True,
        "substitution_note": substitution_note,
        "wants_serif": wants_serif,
    }
    return chain, info


def configure_rcparams(spec: Dict[str, Any], font_chain: List[str], wants_serif: bool) -> None:
    """Apply safe pre-figure matplotlib rcParams."""
    font_spec = spec.get("fonts", {})
    fonttype = 3 if font_spec.get("font_type") in ("type3", "3") else 42
    plt.rcParams["pdf.fonttype"] = fonttype
    plt.rcParams["ps.fonttype"] = fonttype
    plt.rcParams["svg.fonttype"] = "path" if font_spec.get("text_as_outlines") else "none"
    plt.rcParams["axes.unicode_minus"] = True
    plt.rcParams["mathtext.fontset"] = "dejavuserif" if wants_serif else "dejavusans"
    if wants_serif:
        plt.rcParams["font.family"] = "serif"
        plt.rcParams["font.serif"] = font_chain
        plt.rcParams["font.sans-serif"] = ["DejaVu Sans"] + [f for f in font_chain if f != "DejaVu Sans"]
    else:
        plt.rcParams["font.family"] = "sans-serif"
        plt.rcParams["font.sans-serif"] = font_chain


def load_figure_from_script(script_path: Path) -> Figure:
    """Import user script and call make_figure() safely."""
    script_abs = script_path.resolve()
    if not script_abs.is_file():
        raise FileNotFoundError(f"Figure script not found: {script_abs}")

    parent_dir = str(script_abs.parent)
    added_sys_path = False
    if parent_dir not in sys.path:
        sys.path.insert(0, parent_dir)
        added_sys_path = True

    old_cwd = os.getcwd()
    old_show = plt.show
    old_use = matplotlib.use
    pre_fignums = set(plt.get_fignums())
    try:
        plt.show = lambda *a, **k: None  # Prevent interactive GUI hang inside headless runner
        matplotlib.use = lambda *a, **k: None  # Prevent backend switch away from Agg
        os.chdir(parent_dir)
        mod_name = f"_artwork_src_{script_abs.stem}_{abs(hash(str(script_abs))) % 100000}"
        module_spec = importlib.util.spec_from_file_location(mod_name, str(script_abs))
        if module_spec is None or module_spec.loader is None:
            raise ImportError(f"Unable to load module spec from {script_abs}")
        module = importlib.util.module_from_spec(module_spec)
        sys.modules[mod_name] = module
        module_spec.loader.exec_module(module)
        if not hasattr(module, "make_figure") or not callable(module.make_figure):
            raise AttributeError(f"Script {script_abs.name} does not expose a callable make_figure() function.")
        result = module.make_figure()
    finally:
        plt.show = old_show
        matplotlib.use = old_use
        os.chdir(old_cwd)
        if added_sys_path and parent_dir in sys.path:
            sys.path.remove(parent_dir)

    if isinstance(result, Figure):
        return result
    if isinstance(result, tuple) and result and isinstance(result[0], Figure):
        return result[0]
    if result is None:
        new_figs = [n for n in plt.get_fignums() if n not in pre_fignums]
        if new_figs:
            return plt.figure(new_figs[-1])
        if plt.get_fignums():
            return plt.gcf()
    raise TypeError(f"make_figure() must return a matplotlib.figure.Figure, got {type(result).__name__}")


def _collect_all_texts(fig: Figure) -> List[Text]:
    texts: List[Text] = []
    seen = set()

    def _add(t: Any) -> None:
        if isinstance(t, Text) and id(t) not in seen:
            seen.add(id(t))
            texts.append(t)

    for t in fig.texts:
        _add(t)
    for leg in fig.legends:
        for t in leg.get_texts():
            _add(t)
        if leg.get_title() is not None:
            _add(leg.get_title())
    for ax in fig.axes:
        for t in ax.texts:
            _add(t)
        for t in (ax.title, getattr(ax, "_left_title", None), getattr(ax, "_right_title", None), ax.xaxis.label, ax.yaxis.label):
            _add(t)
        for t in ax.get_xticklabels() + ax.get_yticklabels():
            _add(t)
        for t in ax.xaxis.get_minorticklabels() + ax.yaxis.get_minorticklabels():
            _add(t)
        _add(ax.xaxis.get_offset_text())
        _add(ax.yaxis.get_offset_text())
        leg = ax.get_legend()
        if leg is not None:
            for t in leg.get_texts():
                _add(t)
            if leg.get_title() is not None:
                _add(leg.get_title())
    return texts


def _blend_rgba_over_rgb(rgba: Tuple[float, float, float, float], bg_rgb: Tuple[float, float, float]) -> Tuple[float, float, float, float]:
    r, g, b, a = rgba
    a = max(0.0, min(1.0, float(a)))
    return (
        a * r + (1.0 - a) * bg_rgb[0],
        a * g + (1.0 - a) * bg_rgb[1],
        a * b + (1.0 - a) * bg_rgb[2],
        1.0,
    )


def _to_grayscale_rgba(rgba: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    r, g, b, a = rgba
    y = 0.299 * r + 0.587 * g + 0.114 * b
    return (y, y, y, a)


def _normalize_color_rgba(color: Any, extra_alpha: Optional[float] = None) -> Optional[Tuple[float, float, float, float]]:
    if color is None:
        return None
    if isinstance(color, str) and color.strip().lower() in ("none", ""):
        return None
    try:
        r, g, b, a = mcolors.to_rgba(color)
    except Exception:
        return None
    if extra_alpha is not None:
        a = a * float(extra_alpha)
    return (float(r), float(g), float(b), float(a))


def flatten_figure_transparency(fig: Figure, adaptations: List[str]) -> int:
    """Flatten alpha transparency across all artists into opaque RGB while preserving vectors."""
    flattened_count = 0

    fig_fc = _normalize_color_rgba(fig.get_facecolor(), fig.patch.get_alpha())
    if fig_fc is None or fig_fc[3] < 1.0:
        bg_rgb = (1.0, 1.0, 1.0) if fig_fc is None else _blend_rgba_over_rgb(fig_fc, (1.0, 1.0, 1.0))[:3]
        fig.patch.set_alpha(1.0)
        fig.patch.set_facecolor(bg_rgb)
        flattened_count += 1
    else:
        bg_rgb = fig_fc[:3]
        fig.patch.set_alpha(1.0)

    def _flatten_line(line: Line2D, local_bg: Tuple[float, float, float]) -> None:
        nonlocal flattened_count
        l_alpha = line.get_alpha()
        c = _normalize_color_rgba(line.get_color(), l_alpha)
        changed = False
        if c is not None and (c[3] < 1.0 or (l_alpha is not None and l_alpha < 1.0)):
            if c[3] == 0.0:
                line.set_visible(False)
            else:
                line.set_color(_blend_rgba_over_rgb(c, local_bg)[:3])
            changed = True
        for attr_get, attr_set in [
            (line.get_markerfacecolor, line.set_markerfacecolor),
            (line.get_markeredgecolor, line.set_markeredgecolor),
        ]:
            mc = _normalize_color_rgba(attr_get(), l_alpha)
            if mc is not None and mc[3] < 1.0:
                if mc[3] == 0.0:
                    attr_set("none")
                else:
                    attr_set(_blend_rgba_over_rgb(mc, local_bg)[:3])
                changed = True
        if l_alpha is not None and l_alpha < 1.0:
            line.set_alpha(1.0)
            changed = True
        if changed:
            flattened_count += 1

    def _flatten_patch(patch: Patch, local_bg: Tuple[float, float, float]) -> None:
        nonlocal flattened_count
        p_alpha = patch.get_alpha()
        changed = False
        fc = _normalize_color_rgba(patch.get_facecolor(), p_alpha)
        ec = _normalize_color_rgba(patch.get_edgecolor(), p_alpha)
        if p_alpha is not None and p_alpha < 1.0:
            patch.set_alpha(1.0)
            changed = True
        if fc is not None and fc[3] < 1.0:
            if fc[3] == 0.0:
                patch.set_facecolor("none")
            else:
                patch.set_facecolor(_blend_rgba_over_rgb(fc, local_bg))
            changed = True
        if ec is not None and ec[3] < 1.0:
            if ec[3] == 0.0:
                patch.set_edgecolor("none")
            else:
                patch.set_edgecolor(_blend_rgba_over_rgb(ec, local_bg))
            changed = True
        if changed:
            flattened_count += 1

    def _flatten_collection(coll: Collection, local_bg: Tuple[float, float, float]) -> None:
        nonlocal flattened_count
        c_alpha = coll.get_alpha()
        changed = False

        # Preserve ScalarMappable (e.g. scatter(c=z), pcolormesh) attached colorbars by blending colormap over local_bg
        if coll.get_array() is not None:
            if c_alpha is not None and np.ndim(c_alpha) == 0 and float(c_alpha) < 1.0:
                try:
                    cmap = coll.get_cmap()
                    samples = cmap(np.linspace(0.0, 1.0, 256))
                    a = np.clip(samples[:, 3:4] * float(c_alpha), 0.0, 1.0)
                    bg = np.array(local_bg, dtype=float).reshape(1, 3)
                    samples[:, :3] = a * samples[:, :3] + (1.0 - a) * bg
                    samples[:, 3] = 1.0
                    coll.set_cmap(mcolors.ListedColormap(samples))
                    coll.set_alpha(1.0)
                    flattened_count += 1
                    return
                except Exception:
                    pass
            coll.update_scalarmappable()

        def _process_rgba_array(arr: np.ndarray) -> Tuple[Optional[np.ndarray], bool]:
            if arr is None or arr.size == 0:
                return None, False
            arr_f = np.array(arr, dtype=float, copy=True)
            if arr_f.ndim == 1 and arr_f.size == 4:
                arr_f = arr_f.reshape(1, 4)
            if arr_f.ndim != 2 or arr_f.shape[1] != 4:
                return None, False
            if c_alpha is not None:
                if np.ndim(c_alpha) == 0:
                    arr_f[:, 3] = np.clip(arr_f[:, 3] * float(c_alpha), 0.0, 1.0)
                else:
                    a_arr = np.asarray(c_alpha, dtype=float)
                    if a_arr.shape[0] == arr_f.shape[0]:
                        arr_f[:, 3] = np.clip(arr_f[:, 3] * a_arr, 0.0, 1.0)
            if np.all(arr_f[:, 3] == 0.0):
                return np.empty((0, 4)), True
            if np.any(arr_f[:, 3] < 1.0):
                a = arr_f[:, 3:4]
                bg = np.array(local_bg, dtype=float).reshape(1, 3)
                arr_f[:, :3] = a * arr_f[:, :3] + (1.0 - a) * bg
                arr_f[:, 3] = 1.0
                return arr_f, True
            return arr_f, False

        fc_new, fc_changed = _process_rgba_array(coll.get_facecolor())
        ec_new, ec_changed = _process_rgba_array(coll.get_edgecolor())

        # Detach scalar mappable alpha if needed so update_scalarmappable won't restore alpha
        if c_alpha is not None:
            coll.set_alpha(1.0)
            changed = True
        if fc_changed and fc_new is not None:
            if fc_new.shape[0] == 0:
                coll.set_facecolor("none")
            else:
                coll.set_array(None)
                coll.set_facecolor(fc_new)
            changed = True
        if ec_changed and ec_new is not None:
            if ec_new.shape[0] == 0:
                coll.set_edgecolor("none")
            else:
                coll.set_edgecolor(ec_new)
            changed = True
        if changed:
            flattened_count += 1

    def _flatten_text(txt: Text, local_bg: Tuple[float, float, float]) -> None:
        nonlocal flattened_count
        t_alpha = txt.get_alpha()
        changed = False
        c = _normalize_color_rgba(txt.get_color(), t_alpha)
        if t_alpha is not None and t_alpha < 1.0:
            txt.set_alpha(1.0)
            changed = True
        if c is not None and c[3] < 1.0:
            txt.set_color(_blend_rgba_over_rgb(c, local_bg)[:3])
            changed = True
        bbox_patch = txt.get_bbox_patch()
        if bbox_patch is not None:
            _flatten_patch(bbox_patch, local_bg)
        if changed:
            flattened_count += 1

    def _flatten_image(im: AxesImage, local_bg: Tuple[float, float, float]) -> None:
        nonlocal flattened_count
        im_alpha = im.get_alpha()
        arr = im.get_array()
        needs = (im_alpha is not None and float(im_alpha) < 1.0)
        if arr is not None and getattr(arr, "ndim", 0) == 3 and arr.shape[2] == 4:
            needs = True
        if needs:
            rgba = im.to_rgba(arr, bytes=False) if arr is not None else None
            if rgba is not None and rgba.ndim == 3 and rgba.shape[2] == 4:
                a = rgba[:, :, 3:4]
                if im_alpha is not None and float(im_alpha) < 1.0:
                    a = a * float(im_alpha)
                bg = np.array(local_bg, dtype=float).reshape(1, 1, 3)
                rgb = np.clip(a * rgba[:, :, :3] + (1.0 - a) * bg, 0.0, 1.0)
                im.set_data(rgb)
                im.set_alpha(1.0)
                flattened_count += 1

    for p in fig.patches:
        if p is not fig.patch:
            _flatten_patch(p, bg_rgb)
    for l in fig.lines:
        _flatten_line(l, bg_rgb)
    for t in fig.texts:
        _flatten_text(t, bg_rgb)

    for ax in fig.axes:
        ax_fc = _normalize_color_rgba(ax.get_facecolor(), ax.patch.get_alpha())
        if ax_fc is None or ax_fc[3] < 1.0:
            ax_bg = bg_rgb if ax_fc is None else _blend_rgba_over_rgb(ax_fc, bg_rgb)[:3]
            ax.patch.set_alpha(1.0)
            ax.patch.set_facecolor(ax_bg)
            flattened_count += 1
        else:
            ax_bg = ax_fc[:3]
            ax.patch.set_alpha(1.0)

        for spine in ax.spines.values():
            _flatten_patch(spine, ax_bg)
        for line in ax.lines + ax.get_xgridlines() + ax.get_ygridlines():
            _flatten_line(line, ax_bg)
        for patch in ax.patches:
            _flatten_patch(patch, ax_bg)
        for coll in ax.collections:
            _flatten_collection(coll, ax_bg)
        for im in ax.images:
            _flatten_image(im, ax_bg)
        for txt in ax.texts + [t for t in (ax.title, getattr(ax, "_left_title", None), getattr(ax, "_right_title", None), ax.xaxis.label, ax.yaxis.label) if t is not None]:
            _flatten_text(txt, ax_bg)
        leg = ax.get_legend()
        if leg is not None:
            _flatten_patch(leg.get_frame(), ax_bg)
            handles = getattr(leg, "legend_handles", None) or getattr(leg, "legendHandles", [])
            for h in handles:
                if isinstance(h, Line2D):
                    _flatten_line(h, ax_bg)
                elif isinstance(h, Patch):
                    _flatten_patch(h, ax_bg)
                elif isinstance(h, Collection):
                    _flatten_collection(h, ax_bg)

    for leg in fig.legends:
        _flatten_patch(leg.get_frame(), bg_rgb)
        handles = getattr(leg, "legend_handles", None) or getattr(leg, "legendHandles", [])
        for h in handles:
            if isinstance(h, Line2D):
                _flatten_line(h, bg_rgb)
            elif isinstance(h, Patch):
                _flatten_patch(h, bg_rgb)
            elif isinstance(h, Collection):
                _flatten_collection(h, bg_rgb)

    if flattened_count > 0:
        adaptations.append(f"Flattened alpha transparency on {flattened_count} artists via opaque background compositing (vectors preserved).")
    return flattened_count


def convert_figure_to_grayscale(fig: Figure, adaptations: List[str]) -> None:
    """Convert vector/text/image artist colors to luminance grayscale for Grayscale PDF/EPS export."""
    def _gray_rgb(color: Any) -> Any:
        c = _normalize_color_rgba(color)
        if c is None:
            return color
        return _to_grayscale_rgba(c)

    fig.patch.set_facecolor(_gray_rgb(fig.patch.get_facecolor()))
    for t in _collect_all_texts(fig):
        t.set_color(_gray_rgb(t.get_color()))
        bp = t.get_bbox_patch()
        if bp is not None:
            bp.set_facecolor(_gray_rgb(bp.get_facecolor()))
            bp.set_edgecolor(_gray_rgb(bp.get_edgecolor()))

    for ax in fig.axes:
        ax.patch.set_facecolor(_gray_rgb(ax.patch.get_facecolor()))
        for spine in ax.spines.values():
            spine.set_edgecolor(_gray_rgb(spine.get_edgecolor()))
        for line in ax.lines + ax.get_xgridlines() + ax.get_ygridlines():
            line.set_color(_gray_rgb(line.get_color()))
            if line.get_markerfacecolor() not in (None, "none", "None"):
                line.set_markerfacecolor(_gray_rgb(line.get_markerfacecolor()))
            if line.get_markeredgecolor() not in (None, "none", "None"):
                line.set_markeredgecolor(_gray_rgb(line.get_markeredgecolor()))
        for patch in ax.patches:
            patch.set_facecolor(_gray_rgb(patch.get_facecolor()))
            patch.set_edgecolor(_gray_rgb(patch.get_edgecolor()))
        for coll in ax.collections:
            if coll.get_array() is not None:
                coll.update_scalarmappable()
                coll.set_array(None)
            fc = coll.get_facecolor()
            if fc is not None and fc.size > 0:
                fc2 = np.array(fc, dtype=float, copy=True)
                y = 0.299 * fc2[:, 0] + 0.587 * fc2[:, 1] + 0.114 * fc2[:, 2]
                fc2[:, 0] = y
                fc2[:, 1] = y
                fc2[:, 2] = y
                coll.set_facecolor(fc2)
            ec = coll.get_edgecolor()
            if ec is not None and ec.size > 0:
                ec2 = np.array(ec, dtype=float, copy=True)
                y = 0.299 * ec2[:, 0] + 0.587 * ec2[:, 1] + 0.114 * ec2[:, 2]
                ec2[:, 0] = y
                ec2[:, 1] = y
                ec2[:, 2] = y
                coll.set_edgecolor(ec2)
        for im in ax.images:
            arr = im.get_array()
            if arr is not None:
                rgba = im.to_rgba(arr, bytes=False)
                y = 0.299 * rgba[:, :, 0] + 0.587 * rgba[:, :, 1] + 0.114 * rgba[:, :, 2]
                gray_rgb = np.stack([y, y, y], axis=-1)
                im.set_data(gray_rgb)
    adaptations.append("Converted figure artist colors to luminance grayscale for Grayscale vector export.")


def enforce_and_measure_line_widths(
    fig: Figure,
    min_lw_pt: Optional[float],
    adaptations: List[str],
) -> Optional[float]:
    """Clamp all visible positive stroke widths up to min_lw_pt and return measured minimum visible linewidth."""
    bumped = 0
    measured_widths: List[float] = []

    def _handle_lw(current: float, setter: Any) -> None:
        nonlocal bumped
        if current is None or current <= 0:
            return
        lw = float(current)
        if min_lw_pt is not None and lw < min_lw_pt:
            setter(min_lw_pt)
            lw = min_lw_pt
            bumped += 1
        measured_widths.append(lw)

    def _is_visible_color(c: Any) -> bool:
        rgba = _normalize_color_rgba(c)
        return rgba is not None and rgba[3] > 0.0

    for line in fig.lines:
        if line.get_visible() and line.get_linestyle() not in ("None", "none", ""):
            _handle_lw(line.get_linewidth(), line.set_linewidth)

    for ax in fig.axes:
        for spine in ax.spines.values():
            if spine.get_visible() and _is_visible_color(spine.get_edgecolor()):
                _handle_lw(spine.get_linewidth(), spine.set_linewidth)

        for axis in (ax.xaxis, ax.yaxis):
            for tick in axis.get_major_ticks() + axis.get_minor_ticks():
                for tline in (tick.tick1line, tick.tick2line):
                    if tline.get_visible() and tline.get_markersize() > 0:
                        _handle_lw(tline.get_markeredgewidth(), tline.set_markeredgewidth)
                if tick.gridline.get_visible():
                    _handle_lw(tick.gridline.get_linewidth(), tick.gridline.set_linewidth)

        for line in ax.lines:
            if not line.get_visible():
                continue
            if line.get_linestyle() not in ("None", "none", "") and _is_visible_color(line.get_color()):
                _handle_lw(line.get_linewidth(), line.set_linewidth)
            if line.get_marker() not in (None, "", "None", "none") and _is_visible_color(line.get_markeredgecolor()):
                mew = line.get_markeredgewidth()
                if mew is not None and mew > 0:
                    _handle_lw(mew, line.set_markeredgewidth)

        for patch in ax.patches:
            if patch.get_visible() and _is_visible_color(patch.get_edgecolor()):
                _handle_lw(patch.get_linewidth(), patch.set_linewidth)

        for coll in ax.collections:
            if not coll.get_visible():
                continue
            ec = coll.get_edgecolor()
            has_visible_edge = ec is not None and ec.size > 0 and np.any(ec[:, 3] > 0)
            if not has_visible_edge:
                continue
            lws = list(coll.get_linewidths())
            if not lws:
                continue
            new_lws = []
            changed = False
            for lw in lws:
                lw_f = float(lw)
                if lw_f > 0:
                    if min_lw_pt is not None and lw_f < min_lw_pt:
                        lw_f = min_lw_pt
                        bumped += 1
                        changed = True
                    measured_widths.append(lw_f)
                new_lws.append(lw_f)
            if changed:
                coll.set_linewidths(new_lws)

        leg = ax.get_legend()
        if leg is not None and leg.get_visible():
            frame = leg.get_frame()
            if frame.get_visible() and _is_visible_color(frame.get_edgecolor()):
                _handle_lw(frame.get_linewidth(), frame.set_linewidth)
            handles = getattr(leg, "legend_handles", None) or getattr(leg, "legendHandles", [])
            for h in handles:
                if isinstance(h, Line2D) and h.get_linestyle() not in ("None", "none", ""):
                    _handle_lw(h.get_linewidth(), h.set_linewidth)
                elif isinstance(h, Patch) and _is_visible_color(h.get_edgecolor()):
                    _handle_lw(h.get_linewidth(), h.set_linewidth)

    if bumped > 0 and min_lw_pt is not None:
        adaptations.append(f"Raised {bumped} visible stroke width(s) below {min_lw_pt} pt up to {min_lw_pt} pt.")

    return round(min(measured_widths), 4) if measured_widths else None


def enforce_fonts_on_figure(
    fig: Figure,
    spec: Dict[str, Any],
    font_chain: List[str],
    adaptations: List[str],
) -> Dict[str, Any]:
    """Ensure figure Text artists use resolved font chain and honor optional font size limits."""
    font_spec = spec.get("fonts", {})
    min_pt = font_spec.get("min_font_size_pt")
    max_pt = font_spec.get("max_font_size_pt")
    all_texts = _collect_all_texts(fig)

    cjk_needed = any(_has_cjk(t.get_text()) for t in all_texts if t.get_visible())
    if cjk_needed:
        installed = _installed_font_names()
        for cjk in CJK_FONT_CANDIDATES:
            canon = installed.get(cjk.lower())
            if canon and canon not in font_chain:
                font_chain = list(font_chain) + [canon]
                plt.rcParams["font.sans-serif"] = font_chain
                adaptations.append(f"Added CJK fallback font '{canon}' for CJK text coverage.")
                break

    size_adjusted = 0
    family_adjusted = 0
    visible_texts: List[str] = []
    measured_sizes: List[float] = []

    for txt in all_texts:
        s = txt.get_text()
        if txt.get_visible() and s and s.strip():
            visible_texts.append(s.strip())
            sz = float(txt.get_fontsize())
            if min_pt is not None and sz < min_pt:
                txt.set_fontsize(min_pt)
                sz = min_pt
                size_adjusted += 1
            if max_pt is not None and sz > max_pt:
                txt.set_fontsize(max_pt)
                sz = max_pt
                size_adjusted += 1
            measured_sizes.append(sz)
        if font_spec.get("preferred_family") or font_spec.get("allowed_fonts") or cjk_needed:
            txt.set_fontfamily(font_chain)
            family_adjusted += 1

    if family_adjusted > 0 and (font_spec.get("preferred_family") or font_spec.get("allowed_fonts")):
        adaptations.append(f"Applied resolved font fallback chain {font_chain[:3]} to {family_adjusted} text artist(s).")
    if size_adjusted > 0:
        adaptations.append(f"Adjusted {size_adjusted} text artist font size(s) to satisfy configured bounds.")

    return {
        "visible_text_count": len(visible_texts),
        "sample_texts": visible_texts[:12],
        "min_font_size_pt": round(min(measured_sizes), 3) if measured_sizes else None,
        "max_font_size_pt": round(max(measured_sizes), 3) if measured_sizes else None,
        "cjk_detected": cjk_needed,
    }


def _measure_tight_bbox_norm(fig: Figure) -> Tuple[float, float, float, float]:
    """Return (x0, y0, x1, y1) of all figure artists in figure-normalized [0, 1] coordinates."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    tight_in = fig.get_tightbbox(renderer)
    if tight_in is None:
        return (0.0, 0.0, 1.0, 1.0)
    w_in, h_in = fig.get_size_inches()
    return (
        float(tight_in.x0 / w_in),
        float(tight_in.y0 / h_in),
        float(tight_in.x1 / w_in),
        float(tight_in.y1 / h_in),
    )


def _has_subplot_overlap(fig: Figure) -> bool:
    """Detect whether any subplot's tightbbox (labels/ticks/titles) collides with another subplot's box."""
    if len(fig.axes) < 2:
        return False
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    tight_boxes = []
    frame_boxes = []
    for ax in fig.axes:
        if not ax.get_visible():
            continue
        try:
            tb = ax.get_tightbbox(renderer)
            fb = ax.get_window_extent(renderer)
            if tb is not None and fb is not None:
                tight_boxes.append(tb)
                frame_boxes.append(fb)
        except Exception:
            continue
    for i in range(len(tight_boxes)):
        for j in range(len(tight_boxes)):
            if i == j:
                continue
            # Check if subplot i's labels/ticks intrude into subplot j's frame or vice versa
            if tight_boxes[i].overlaps(frame_boxes[j]):
                return True
            if i < j and tight_boxes[i].overlaps(tight_boxes[j]):
                # Allow tiny 2px touch, flag genuine overlap
                inter_w = min(tight_boxes[i].x1, tight_boxes[j].x1) - max(tight_boxes[i].x0, tight_boxes[j].x0)
                inter_h = min(tight_boxes[i].y1, tight_boxes[j].y1) - max(tight_boxes[i].y0, tight_boxes[j].y0)
                if inter_w > 3.0 and inter_h > 3.0:
                    return True
    return False


def _scale_figure_fonts(fig: Figure, factor: float, min_floor_pt: float) -> int:
    """Scale all visible text artist font sizes proportionally without dropping below min_floor_pt."""
    changed = 0
    for txt in _collect_all_texts(fig):
        if not txt.get_visible():
            continue
        cur = float(txt.get_fontsize())
        new_sz = max(min_floor_pt, round(cur * factor, 2))
        if abs(new_sz - cur) >= 0.05:
            txt.set_fontsize(new_sz)
            changed += 1
    return changed


def prevent_edge_clipping_keep_size(
    fig: Figure,
    orig_w_in: float,
    orig_h_in: float,
    target_w_in: float,
    target_h_in: float,
    min_font_size_pt: Optional[float],
    adaptations: List[str],
) -> Dict[str, Any]:
    """Prevent edge clipping and inter-subplot label collisions while keeping exact physical size."""
    font_floor = float(min_font_size_pt) if min_font_size_pt is not None else 6.5

    # Step 0: If target canvas is significantly smaller than source script figsize, scale typography proportionally
    size_ratio = min(
        target_w_in / max(orig_w_in, 1e-6),
        target_h_in / max(orig_h_in, 1e-6),
    )
    if size_ratio < 0.85:
        scale_factor = max(0.62, size_ratio * 1.05)
        n_scaled = _scale_figure_fonts(fig, scale_factor, font_floor)
        if n_scaled > 0:
            adaptations.append(
                f"Proportionally scaled {n_scaled} text artist(s) by {scale_factor:.2f}x (floor {font_floor} pt) for smaller target canvas."
            )

    fig.set_size_inches(target_w_in, target_h_in, forward=True)
    pad = 0.015
    x0, y0, x1, y1 = _measure_tight_bbox_norm(fig)
    subplot_overlap = _has_subplot_overlap(fig)

    def _is_overflow(box: Tuple[float, float, float, float]) -> bool:
        return box[0] < 0.004 or box[1] < 0.004 or box[2] > 0.996 or box[3] > 0.996

    has_suptitle = any(t.get_visible() and t.get_text().strip() and t.get_position()[1] > 0.85 for t in fig.texts)
    tl_rect = [0.0, 0.0, 1.0, 0.93] if has_suptitle else [0.0, 0.0, 1.0, 1.0]

    # Step 1: Run tight_layout whenever outer overflow OR inter-subplot label collision exists
    if _is_overflow((x0, y0, x1, y1)) or subplot_overlap:
        engine = fig.get_layout_engine() if hasattr(fig, "get_layout_engine") else None
        engine_name = type(engine).__name__ if engine is not None else "None"
        if engine is None or engine_name == "TightLayoutEngine":
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                try:
                    fig.tight_layout(pad=0.7, w_pad=1.1, h_pad=0.9, rect=tl_rect)
                except Exception:
                    pass
            fig.set_size_inches(target_w_in, target_h_in, forward=True)
            x0, y0, x1, y1 = _measure_tight_bbox_norm(fig)
            adaptations.append("Applied tight_layout to prevent edge clipping and subplot label overlap at exact target size.")

    # Step 2: Iterative proportional axes/margin fitting (with gentle typography downscale if still cramped)
    if _is_overflow((x0, y0, x1, y1)):
        if hasattr(fig, "set_layout_engine"):
            try:
                fig.set_layout_engine(None)
            except Exception:
                pass
        for it in range(6):
            if not _is_overflow((x0, y0, x1, y1)):
                break
            over_l = max(0.0, pad - x0)
            over_r = max(0.0, x1 - (1.0 - pad))
            over_b = max(0.0, pad - y0)
            over_t = max(0.0, y1 - (1.0 - pad))

            # If margins are still tight after 2 passes (e.g., long axis title or wide outside legend), gently reduce font size
            if it in (2, 4):
                _scale_figure_fonts(fig, 0.88, font_floor)

            # Shift and shrink axes boxes proportionally to absorb overflow
            ax_positions = [ax.get_position() for ax in fig.axes]
            if ax_positions:
                min_ax_x0 = min(p.x0 for p in ax_positions)
                max_ax_x1 = max(p.x1 for p in ax_positions)
                min_ax_y0 = min(p.y0 for p in ax_positions)
                max_ax_y1 = max(p.y1 for p in ax_positions)

                ax_span_x = max(0.10, max_ax_x1 - min_ax_x0)
                ax_span_y = max(0.10, max_ax_y1 - min_ax_y0)

                new_min_x0 = min_ax_x0 + over_l
                new_max_x1 = max_ax_x1 - over_r
                new_min_y0 = min_ax_y0 + over_b
                new_max_y1 = max_ax_y1 - over_t

                if new_max_x1 - new_min_x0 < 0.22:
                    center_x = 0.5 * (new_min_x0 + new_max_x1)
                    new_min_x0 = max(pad, center_x - 0.14)
                    new_max_x1 = min(1.0 - pad, center_x + 0.14)
                if new_max_y1 - new_min_y0 < 0.22:
                    center_y = 0.5 * (new_min_y0 + new_max_y1)
                    new_min_y0 = max(pad, center_y - 0.14)
                    new_max_y1 = min(1.0 - pad, center_y + 0.14)

                sx = (new_max_x1 - new_min_x0) / ax_span_x
                sy = (new_max_y1 - new_min_y0) / ax_span_y

                for ax, pos in zip(fig.axes, ax_positions):
                    nx0 = new_min_x0 + (pos.x0 - min_ax_x0) * sx
                    ny0 = new_min_y0 + (pos.y0 - min_ax_y0) * sy
                    nw = max(0.06, pos.width * sx)
                    nh = max(0.06, pos.height * sy)
                    ax.set_position([nx0, ny0, nw, nh])

            for ft in fig.texts:
                fx, fy = ft.get_position()
                nfx = min(1.0 - pad, max(pad, fx + 0.5 * (over_l - over_r)))
                nfy = min(1.0 - pad, max(pad, fy + 0.5 * (over_b - over_t)))
                ft.set_position((nfx, nfy))

            fig.set_size_inches(target_w_in, target_h_in, forward=True)
            x0, y0, x1, y1 = _measure_tight_bbox_norm(fig)

        adaptations.append(
            f"Adjusted axes/text canvas margins to fit tight bounding box [{x0:.3f}, {y0:.3f}, {x1:.3f}, {y1:.3f}] inside exact physical canvas."
        )

    return {
        "tight_bbox_norm": [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)],
        "clipped": bool(_is_overflow((x0, y0, x1, y1))),
    }


def _rgb_to_cmyk_neutral_preserving(rgb_arr: np.ndarray) -> np.ndarray:
    """Convert uint8 RGB (H, W, 3) to uint8 CMYK (H, W, 4) keeping pure black/gray in K channel."""
    rgb = rgb_arr.astype(np.float32) / 255.0
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
    k = 1.0 - np.maximum(np.maximum(r, g), b)
    denom = np.where(k < 1.0 - 1e-6, 1.0 - k, 1.0)
    c = np.where(k < 1.0 - 1e-6, (1.0 - r - k) / denom, 0.0)
    m = np.where(k < 1.0 - 1e-6, (1.0 - g - k) / denom, 0.0)
    y = np.where(k < 1.0 - 1e-6, (1.0 - b - k) / denom, 0.0)
    cmyk = np.stack([c, m, y, k], axis=-1)
    return np.clip(np.round(cmyk * 255.0), 0, 255).astype(np.uint8)


def _select_tiff_compression(req_comp: Any) -> Tuple[str, str]:
    """Return (pillow_compression_arg, canonical_name)."""
    if isinstance(req_comp, list) and req_comp:
        choice = req_comp[0]
    elif isinstance(req_comp, str):
        choice = req_comp
    else:
        choice = "lzw"

    if choice in ("lzw", "lossless"):
        return "tiff_lzw", "lzw"
    if choice == "deflate":
        return "tiff_adobe_deflate", "deflate"
    if choice == "packbits":
        return "packbits", "packbits"
    if choice == "none":
        return "raw", "none"
    return "tiff_lzw", "lzw"


def _find_ghostscript() -> Optional[str]:
    for cand in ("gs", "gswin64c", "gswin32c"):
        path = shutil.which(cand)
        if path:
            return path
    return None


def _export_tiff(
    fig: Figure,
    out_path: Path,
    dpi: int,
    target_w_in: float,
    target_h_in: float,
    spec: Dict[str, Any],
    adaptations: List[str],
) -> Dict[str, Any]:
    transparent_bg = bool(spec["transparency"]["transparent_background"]) and spec.get("color_mode") == "RGBA"
    buf = io.BytesIO()
    fig.savefig(
        buf,
        format="png",
        dpi=dpi,
        facecolor=fig.get_facecolor(),
        edgecolor="none",
        transparent=transparent_bg,
    )
    buf.seek(0)
    img = Image.open(buf)
    img.load()

    expected_w = int(round(target_w_in * dpi))
    expected_h = int(round(target_h_in * dpi))
    if img.size != (expected_w, expected_h) and abs(img.size[0] - expected_w) <= 2 and abs(img.size[1] - expected_h) <= 2:
        # 1-2 px exact canvas alignment by padding/cropping background (never resampling!)
        canvas = Image.new(img.mode, (expected_w, expected_h), (255, 255, 255, 255) if "A" in img.mode else (255, 255, 255))
        canvas.paste(img.crop((0, 0, min(img.size[0], expected_w), min(img.size[1], expected_h))), (0, 0))
        img = canvas

    target_mode = spec.get("color_mode") or "RGB"
    if target_mode == "RGBA":
        out_img = img.convert("RGBA")
    else:
        if img.mode in ("RGBA", "LA"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            rgba_img = img.convert("RGBA")
            bg.paste(rgba_img, mask=rgba_img.split()[3])
            rgb_img = bg
        else:
            rgb_img = img.convert("RGB")

        if target_mode == "CMYK":
            cmyk_arr = _rgb_to_cmyk_neutral_preserving(np.asarray(rgb_img))
            out_img = Image.fromarray(cmyk_arr, mode="CMYK")
        elif target_mode == "Grayscale":
            out_img = rgb_img.convert("L")
        else:
            out_img = rgb_img

    pil_comp, comp_canon = _select_tiff_compression(spec.get("compression"))
    out_img.save(out_path, format="TIFF", compression=pil_comp, dpi=(float(dpi), float(dpi)))

    # If file exceeds max_file_size_bytes and compression wasn't forced to 'none', try stronger lossless deflate
    max_bytes = spec.get("max_file_size_bytes")
    if max_bytes and out_path.stat().st_size > max_bytes:
        req_comp = spec.get("compression")
        can_try_deflate = req_comp is None or req_comp == "lossless" or (isinstance(req_comp, list) and "deflate" in req_comp)
        if can_try_deflate and pil_comp != "tiff_adobe_deflate":
            out_img.save(out_path, format="TIFF", compression="tiff_adobe_deflate", dpi=(float(dpi), float(dpi)))
            adaptations.append("Switched TIFF lossless compression to adobe_deflate to stay within file size limit.")

    return {
        "native_rendered_dpi": dpi,
        "pixel_size": list(out_img.size),
        "export_color_mode": out_img.mode,
        "export_compression": comp_canon,
    }


def _export_pdf(
    fig: Figure,
    out_path: Path,
    dpi: int,
    spec: Dict[str, Any],
    adaptations: List[str],
) -> Dict[str, Any]:
    transparent_bg = bool(spec["transparency"]["transparent_background"]) and spec["transparency"].get("allow_transparency") is not False
    fig.savefig(
        out_path,
        format="pdf",
        dpi=dpi,
        facecolor=fig.get_facecolor(),
        edgecolor="none",
        transparent=transparent_bg,
    )

    max_bytes = spec.get("max_file_size_bytes")
    if max_bytes and out_path.stat().st_size > max_bytes:
        # Selectively rasterize only very dense data collections (> 1500 vertices/items) keeping axes/text vector
        rasterized_heavy = 0
        for ax in fig.axes:
            for coll in ax.collections:
                paths = coll.get_paths()
                if len(paths) > 1500 or sum(len(p.vertices) for p in paths[:200]) > 15000:
                    coll.set_rasterized(True)
                    rasterized_heavy += 1
        if rasterized_heavy > 0:
            fig.savefig(
                out_path,
                format="pdf",
                dpi=dpi,
                facecolor=fig.get_facecolor(),
                edgecolor="none",
                transparent=transparent_bg,
            )
            adaptations.append(
                f"Selectively rasterized {rasterized_heavy} dense data collection(s) at {dpi} DPI to meet PDF size limit while keeping text/axes vector."
            )

    cmyk_converted = False
    cmyk_note = None
    gray_converted = False
    target_cs = spec.get("color_mode")
    if target_cs in ("CMYK", "Grayscale"):
        gs_bin = _find_ghostscript()
        if gs_bin:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            try:
                gs_model = "DeviceCMYK" if target_cs == "CMYK" else "DeviceGray"
                gs_strat = "CMYK" if target_cs == "CMYK" else "Gray"
                cmd = [
                    gs_bin,
                    "-dBATCH",
                    "-dNOPAUSE",
                    "-dQUIET",
                    "-sDEVICE=pdfwrite",
                    "-dCompatibilityLevel=1.5",
                    f"-sProcessColorModel={gs_model}",
                    f"-sColorConversionStrategy={gs_strat}",
                    "-dEmbedAllFonts=true",
                    "-dSubsetFonts=true",
                    f"-sOutputFile={tmp_path}",
                    str(out_path),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
                if proc.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 0:
                    shutil.move(str(tmp_path), str(out_path))
                    if target_cs == "CMYK":
                        cmyk_converted = True
                    else:
                        gray_converted = True
                    adaptations.append(
                        f"Converted PDF color space to {gs_model} via Ghostscript while preserving vectors and embedded fonts."
                    )
                else:
                    cmyk_note = f"Ghostscript {gs_model} conversion failed (exit {proc.returncode}): {proc.stderr.strip()[:200]}"
            finally:
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
        else:
            cmyk_note = f"Ghostscript not installed in runtime environment; Matplotlib PDF backend outputs DeviceRGB."

    return {
        "native_rendered_dpi": dpi,
        "cmyk_converted": cmyk_converted,
        "gray_converted": gray_converted,
        "cmyk_note": cmyk_note,
    }


def _export_eps(
    fig: Figure,
    out_path: Path,
    dpi: int,
    spec: Dict[str, Any],
    adaptations: List[str],
) -> Dict[str, Any]:
    fig.savefig(
        out_path,
        format="eps",
        dpi=dpi,
        facecolor=fig.get_facecolor(),
        edgecolor="none",
        transparent=False,
    )
    return {"native_rendered_dpi": dpi}


def export_figure_by_spec(
    spec: Dict[str, Any],
    script_path: Path,
    output_dir: Path,
) -> Dict[str, Any]:
    """Full end-to-end figure loading, adaptation, and format-compliant export."""
    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / spec["file_name"]
    adaptations: List[str] = []
    captured_warnings: List[str] = []
    missing_glyph_warnings: List[str] = []

    font_spec = spec["fonts"]
    script_has_cjk = False
    try:
        script_has_cjk = _has_cjk(script_path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        script_has_cjk = False
    font_chain, font_info = resolve_font_chain(
        font_spec.get("preferred_family"),
        font_spec.get("allowed_fonts", []),
        need_cjk=script_has_cjk,
    )
    configure_rcparams(spec, font_chain, font_info["wants_serif"])

    with warnings.catch_warnings(record=True) as warn_list:
        warnings.simplefilter("always")
        fig = load_figure_from_script(script_path)

        # Target physical size (preserve aspect ratio when only one axis is specified)
        cur_w_in, cur_h_in = fig.get_size_inches()
        dims = spec["dimensions"]
        if dims["width_in"] is not None and dims["height_in"] is not None:
            target_w_in = float(dims["width_in"])
            target_h_in = float(dims["height_in"])
        elif dims["width_in"] is not None:
            target_w_in = float(dims["width_in"])
            target_h_in = target_w_in * (float(cur_h_in) / max(float(cur_w_in), 1e-6))
        elif dims["height_in"] is not None:
            target_h_in = float(dims["height_in"])
            target_w_in = target_h_in * (float(cur_w_in) / max(float(cur_h_in), 1e-6))
        else:
            target_w_in = float(cur_w_in)
            target_h_in = float(cur_h_in)

        # Respect optional max_width_mm / max_height_mm if exact dimensions weren't specified
        if dims["width_in"] is None and dims["max_width_mm"] is not None:
            max_w_in = dims["max_width_mm"] / MM_PER_INCH
            if target_w_in > max_w_in:
                scale = max_w_in / target_w_in
                target_w_in = max_w_in
                target_h_in *= scale
        if dims["height_in"] is None and dims["max_height_mm"] is not None:
            max_h_in = dims["max_height_mm"] / MM_PER_INCH
            if target_h_in > max_h_in:
                scale = max_h_in / target_h_in
                target_h_in = max_h_in
                target_w_in *= scale

        target_dpi = spec["dpi"]["target_dpi"] or 300
        fig.set_dpi(target_dpi)

        # 1. Fonts & glyph coverage
        text_telemetry = enforce_fonts_on_figure(fig, spec, font_chain, adaptations)

        # 2. Minimum line width
        min_lw_measured = enforce_and_measure_line_widths(fig, spec.get("min_line_width_pt"), adaptations)

        # 3. Transparency flattening (vector-preserving!)
        fmt = spec["format"]
        must_flatten = (
            spec["transparency"]["flatten_transparency"]
            or spec["transparency"]["allow_transparency"] is False
            or fmt == "EPS"
            or (fmt == "TIFF" and (spec.get("color_mode") or "RGB") != "RGBA")
        )
        if must_flatten:
            flatten_figure_transparency(fig, adaptations)

        # 4. Grayscale conversion for vector formats
        if fmt in ("PDF", "EPS") and spec.get("color_mode") == "Grayscale":
            convert_figure_to_grayscale(fig, adaptations)

        # 5. Physical size & edge-clipping prevention
        layout_telemetry = prevent_edge_clipping_keep_size(
            fig,
            float(cur_w_in),
            float(cur_h_in),
            target_w_in,
            target_h_in,
            font_spec.get("min_font_size_pt"),
            adaptations,
        )

        # 6. Export target format
        if fmt == "TIFF":
            fmt_telemetry = _export_tiff(fig, out_path, target_dpi, target_w_in, target_h_in, spec, adaptations)
        elif fmt == "PDF":
            fmt_telemetry = _export_pdf(fig, out_path, target_dpi, spec, adaptations)
        elif fmt == "EPS":
            fmt_telemetry = _export_eps(fig, out_path, target_dpi, spec, adaptations)
        else:
            fig.savefig(out_path, dpi=target_dpi, facecolor=fig.get_facecolor(), edgecolor="none")
            fmt_telemetry = {"native_rendered_dpi": target_dpi}

        plt.close(fig)

    for w in warn_list:
        msg = f"{w.category.__name__}: {w.message}"
        if msg not in captured_warnings:
            captured_warnings.append(msg)
        if "missing from font" in msg.lower() or "glyph" in msg.lower():
            if msg not in missing_glyph_warnings:
                missing_glyph_warnings.append(msg)

    return {
        "output_path": str(out_path),
        "file_name": out_path.name,
        "format": fmt,
        "target_size_in": [round(target_w_in, 6), round(target_h_in, 6)],
        "target_size_mm": [round(target_w_in * MM_PER_INCH, 4), round(target_h_in * MM_PER_INCH, 4)],
        "target_dpi": target_dpi,
        "font_resolution": font_info,
        "text_telemetry": text_telemetry,
        "pre_export_min_line_width_pt": min_lw_measured,
        "layout_telemetry": layout_telemetry,
        "format_telemetry": fmt_telemetry,
        "adaptations_applied": adaptations,
        "captured_warnings": captured_warnings,
        "missing_glyph_warnings": missing_glyph_warnings,
    }
