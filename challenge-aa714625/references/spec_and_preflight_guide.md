# Specification Mapping, Format Rules, and Preflight Contract

## 1. Supported Requirement JSON Keys & Aliases

`scripts/spec_utils.py` normalizes common schema variations while keeping original values intact:

| Dimension | Recognized Keys (case-insensitive, top-level or 1-level nested) | Normalization Notes |
|---|---|---|
| Output filename | `file_name`, `filename`, `output_file`, `output_filename`, `target_file` | Defaults to `figure.<ext>` if omitted |
| Target format | `format`, `file_format`, `target_format`, `export_format`, or extension of `file_name` | Canonicalized to `TIFF`, `PDF`, `EPS` |
| Physical size | `width_mm`/`height_mm`, `width_cm`/`height_cm`, `width_in`/`height_in`, `size_mm`, `dimensions`, `physical_size`, `figsize`, `max_width_mm`/`max_height_mm` | Converted to mm & inches; default tolerance `±0.5 mm` unless specified |
| Resolution | `dpi`, `resolution_dpi`, `resolution`, `min_dpi`, `target_dpi`, `raster_dpi` | TIFF renders natively at target DPI; PDF audits embedded image effective DPI |
| Color mode | `color_mode`, `color_space`, `colorspace`, `colour_mode`, `mode` | Canonicalized to `RGB`, `RGBA`, `CMYK`, `Grayscale` |
| Compression | `compression`, `tiff_compression`, `compress` | `lzw`, `deflate`, `packbits`, `none`, `lossless`, or list of allowed methods |
| Line width | `min_line_width_pt`, `min_linewidth_pt`, `min_line_width`, `line_width` | Enforced on all visible strokes (`lw > 0`); invisible `lw == 0` edges stay untouched |
| Fonts | `font_family`, `allowed_fonts`, `embed_fonts`, `forbid_type3`, `font_type`, `min_font_size_pt`, `max_font_size_pt` | Sets `pdf.fonttype=42` / `ps.fonttype=42` and safe Unicode/metric fallback chain |
| Transparency | `allow_transparency`, `flatten_transparency`, `transparency`, `no_transparency`, `transparent_background` | Flattening blends RGBA over opaque background while preserving vector paths |
| Vector | `preserve_vector`, `keep_vector`, `vector_preserved`, `require_vector` | Defaults to `true` for PDF and EPS |
| File size | `max_file_size_mb`, `max_size_mb`, `max_file_size_kb`, `max_file_size_bytes`, `file_size_limit` | Measured via `os.stat` on actual output file |

## 2. Format-Specific Engineering Rules

- **TIFF (`.tif` / `.tiff`)**
  - Always rasterize natively from the vector Matplotlib figure at the exact target DPI (never upscale a low-DPI image or merely rewrite DPI tags).
  - Flatten alpha against opaque canvas background for `RGB`, `CMYK`, and `Grayscale` outputs.
  - For `CMYK`, use neutral-preserving GCR conversion so black text/axes map to pure K ink `(0, 0, 0, 255)` rather than muddy 4-plate rich black.
  - Write explicit TIFF `XResolution`, `YResolution`, `ResolutionUnit`, and requested lossless compression (`tiff_lzw`, `tiff_adobe_deflate`, `packbits`, or `raw`).
- **PDF (`.pdf`)**
  - Use `pdf.fonttype = 42` (TrueType embedded fonts, zero Type 3 bitmap fonts) unless Type 3 is explicitly requested.
  - Keep vector primitives intact. If transparency is disallowed, flatten artist alpha values before saving so PDF `/ExtGState` contains no `/ca < 1`, `/CA < 1`, or `/SMask`.
  - If `CMYK` or `DeviceGray` is required and Ghostscript (`gs`) is available, convert color space via `pdfwrite` while preserving vectors and embedded fonts; if `gs` is absent, report the actual measured PDF color space honestly.
- **EPS (`.eps`)**
  - PostScript does not natively support alpha transparency; always flatten alpha colors onto opaque background before exporting EPS.
  - Use `ps.fonttype = 42` for embedded TrueType fonts and verify `%%HiResBoundingBox` / `%%BoundingBox` matches exact physical size (`1 in = 72 pt`).

## 3. `preflight.json` Schema

Every check entry inside `checks` follows a uniform structure:

```json
{
  "file_name": "fig1.tif",
  "file_path": "/app/output/fig1.tif",
  "format": "TIFF",
  "all_pass": true,
  "summary": {
    "total_checks": 9,
    "passed_checks": 9,
    "failed_checks": []
  },
  "checks": {
    "format": {
      "required": "TIFF",
      "measured": "TIFF",
      "pass": true,
      "method": "file_magic_and_parser",
      "notes": "..."
    }
  },
  "adaptations_applied": [],
  "warnings": [],
  "limitations": [
    "External commercial desktop software (e.g., Adobe Illustrator, Photoshop, Acrobat Pro) was not executed..."
  ]
}
```

## 4. Honesty & Capability Boundaries

1. **No fabricated measurements**: Every `measured` field must come from re-opening and inspecting the actual exported file on disk.
2. **No external software claims**: Never claim compatibility was verified in Adobe Illustrator, Photoshop, Acrobat, or CorelDRAW unless those binaries actually ran.
3. **No fake high-DPI**: Never modify TIFF DPI headers without matching native rasterization, and never claim upsampling restores native detail.
4. **No unsolicited scientific redesign**: Keep the scientific data, curves, labels, and meaning from `make_figure()` intact; restrict adjustments to export compliance, font/glyph safety, linewidth compliance, transparency flattening, and edge-clipping prevention.
