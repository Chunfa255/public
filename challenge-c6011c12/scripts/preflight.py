#!/usr/bin/env python3
"""Preflight validator for Bohrium Playground Harbor Skill submission packages."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

MAX_FILES = 50
MAX_FILE_BYTES = 500 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024

# Strict safe text-only allowlist (avoids binary instant-0 and Harbor fixture preflight traps)
SAFE_EXTENSIONS = {".md", ".txt", ".json", ".yaml", ".yml", ".toml", ".py", ".sh", ".js", ".html", ".css"}
WARN_EXTENSIONS = {".csv", ".tex", ".svg"}
FORBIDDEN_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tiff",
    ".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls",
    ".zip", ".tar", ".gz", ".7z", ".rar", ".pyc", ".pyo", ".so", ".dll", ".exe",
}

SECRET_PATTERNS = [
    (re.compile(r"\basp_[A-Za-z0-9_]{10,}\b"), "Playground token (asp_...)"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "API key (sk-...)"),
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), "GitHub PAT (ghp_...)"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "GitHub fine-grained PAT"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}"), "Bearer credential"),
]


def check_frontmatter(skill_md: Path) -> list[str]:
    errs: list[str] = []
    text = skill_md.read_text(encoding="utf-8")
    if not text.startswith("---\n") and not text.startswith("---\r\n"):
        return ["SKILL.md missing opening YAML frontmatter '---'"]
    parts = re.split(r"^---\s*$", text, maxsplit=2, flags=re.MULTILINE)
    if len(parts) < 3:
        return ["SKILL.md YAML frontmatter is not closed with '---'"]
    fm = parts[1]
    if not re.search(r"^\s*name\s*:\s*\S+", fm, flags=re.MULTILINE):
        errs.append("SKILL.md frontmatter missing 'name'")
    if not re.search(r"^\s*description\s*:\s*\S+", fm, flags=re.MULTILINE):
        errs.append("SKILL.md frontmatter missing 'description'")
    return errs


def check_submission_md(sub_md: Path) -> list[str]:
    errs: list[str] = []
    text = sub_md.read_text(encoding="utf-8")
    for heading in ("好任务", "好作品", "好效果"):
        if not re.search(rf"^#+\s*.*{heading}", text, flags=re.MULTILINE):
            errs.append(f"SUBMISSION.md missing required section heading containing '{heading}'")
    return errs


def check_github_url(gh_file: Path) -> tuple[list[str], list[str]]:
    errs: list[str] = []
    warns: list[str] = []
    lines = [ln.strip() for ln in gh_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        errs.append("GITHUB_URL.txt is empty")
    elif not re.match(r"^https://github\.com/[^/\s]+/[^/\s]+", lines[0]):
        errs.append(f"GITHUB_URL.txt line 1 is not a valid https://github.com/... URL: {lines[0]}")
    return errs, warns


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate Harbor Skill submission directory.")
    parser.add_argument("submission_dir", help="Path to submission directory")
    args = parser.parse_args()

    root = Path(args.submission_dir).resolve()
    errors: list[str] = []
    warnings: list[str] = []

    if not root.is_dir():
        print(json.dumps({"passed": False, "errors": [f"Not a directory: {root}"]}, ensure_ascii=False, indent=2))
        sys.exit(1)

    files: list[Path] = []
    for p in sorted(root.rglob("*")):
        if "__pycache__" in p.parts:
            errors.append(f"Forbidden __pycache__ directory/file present: {p.relative_to(root)}")
            continue
        if p.is_symlink():
            errors.append(f"Symlink forbidden: {p.relative_to(root)}")
            continue
        if p.is_file():
            files.append(p)

    total_bytes = 0
    if len(files) > MAX_FILES:
        errors.append(f"Too many files: {len(files)} > {MAX_FILES}")

    for f in files:
        rel = f.relative_to(root).as_posix()
        sz = f.stat().st_size
        total_bytes += sz
        if sz > MAX_FILE_BYTES:
            errors.append(f"File exceeds 500 KB: {rel} ({sz} bytes)")

        suf = f.suffix.lower()
        if f.name == "LICENSE" and suf == "":
            pass
        elif suf in FORBIDDEN_EXTENSIONS:
            errors.append(f"Forbidden binary/non-text extension (0-score risk): {rel}")
        elif suf in WARN_EXTENSIONS:
            warnings.append(f"Fixture-like extension '{suf}' may trigger Harbor preflight allowlist: {rel}")
        elif suf not in SAFE_EXTENSIONS:
            errors.append(f"Unrecognized extension '{suf}': {rel}")

        try:
            content = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            errors.append(f"File is not valid UTF-8: {rel}")
            continue

        if "\x00" in content:
            errors.append(f"Null byte detected (binary content): {rel}")

        # Skip scanning preflight.py's own pattern definitions
        if rel != "scripts/preflight.py":
            for pat, label in SECRET_PATTERNS:
                if pat.search(content):
                    errors.append(f"Potential secret detected ({label}) in {rel}")

    if total_bytes > MAX_TOTAL_BYTES:
        errors.append(f"Total size exceeds 2 MB: {total_bytes} bytes")

    skill_md = root / "SKILL.md"
    if not skill_md.is_file():
        errors.append("Missing required root file: SKILL.md")
    else:
        errors.extend(check_frontmatter(skill_md))

    sub_md = root / "SUBMISSION.md"
    if not sub_md.is_file():
        errors.append("Missing required root file: SUBMISSION.md")
    else:
        errors.extend(check_submission_md(sub_md))

    gh_file = root / "GITHUB_URL.txt"
    if not gh_file.is_file():
        warnings.append("Missing GITHUB_URL.txt (5 points will be 0 without public GitHub link)")
    else:
        e, w = check_github_url(gh_file)
        errors.extend(e)
        warnings.extend(w)

    report = {
        "passed": len(errors) == 0,
        "submission_dir": str(root),
        "file_count": len(files),
        "total_bytes": total_bytes,
        "files": [f.relative_to(root).as_posix() for f in files],
        "errors": errors,
        "warnings": warnings,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()
