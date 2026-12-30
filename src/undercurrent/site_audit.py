"""Static site integrity audit wrapper with graceful Python fallback.

Runs the compiled Blood ``uc-audit`` binary when available (via ``UNDERCURRENT_AUDIT_BIN``
or ``<repo>/blood/build/uc-audit``) and otherwise falls back to a compact pure-Python
validator checking required root files, forbidden external asset hosts, and valid
JSON/XML/ICS output.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

_REQUIRED_ROOT_FILES: tuple[str, ...] = (
    "index.html",
    "robots.txt",
    "sitemap.xml",
    "404.html",
    "feed.xml",
    "calendar.ics",
)

_FORBIDDEN_ASSET_HOSTS: tuple[str, ...] = (
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "googletagmanager.com",
    "google-analytics.com",
)

_EXTERNAL_SCRIPT_RE = re.compile(
    r"""<script\b[^>]*\bsrc\s*=\s*["']https?://""",
    re.IGNORECASE,
)
_EXTERNAL_IFRAME_RE = re.compile(
    r"""<iframe\b[^>]*\bsrc\s*=\s*["']https?://""",
    re.IGNORECASE,
)
_LINK_TAG_RE = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
_LINK_REL_RE = re.compile(r"""\brel\s*=\s*["']([^"']*)["']""", re.IGNORECASE)
_LINK_HREF_RE = re.compile(r"""\bhref\s*=\s*["']https?://""", re.IGNORECASE)


def _repo_root() -> Path:
    """Return the repository root inferred from this module's path."""
    return Path(__file__).resolve().parents[2]


def find_binary() -> Path | None:
    """Locate the native ``uc-audit`` binary if installed or built locally."""
    env_bin = os.environ.get("UNDERCURRENT_AUDIT_BIN")
    if env_bin:
        candidate = Path(env_bin)
        if candidate.is_file():
            return candidate
        return None
    build_dir = _repo_root() / "blood" / "build"
    for name in ("uc-audit", "uc-audit.exe"):
        candidate = build_dir / name
        if candidate.is_file():
            return candidate
    return None


def _finding(severity: str, code: str, file: str, detail: str) -> dict[str, str]:
    return {"severity": severity, "code": code, "file": file, "detail": detail}


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token}")


def _check_html(rel: str, text: str) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    lower = text.lower()
    for host in _FORBIDDEN_ASSET_HOSTS:
        if host in lower:
            findings.append(
                _finding("error", "external_asset", rel, f"forbidden external host {host}")
            )
    if _EXTERNAL_SCRIPT_RE.search(text):
        findings.append(_finding("error", "external_asset", rel, "external <script src=http...>"))
    if _EXTERNAL_IFRAME_RE.search(text):
        findings.append(_finding("error", "external_asset", rel, "external <iframe src=http...>"))
    for tag in _LINK_TAG_RE.findall(text):
        if not _LINK_HREF_RE.search(tag):
            continue
        rel_match = _LINK_REL_RE.search(tag)
        rel_val = rel_match.group(1).lower() if rel_match else ""
        if "stylesheet" in rel_val or "preconnect" in rel_val or "preload" in rel_val:
            findings.append(
                _finding(
                    "error",
                    "external_asset",
                    rel,
                    f"external <link rel={rel_val!r} href=http...>",
                )
            )
    return findings


def _check_json(rel: str, text: str) -> list[dict[str, str]]:
    try:
        json.loads(text, parse_constant=_reject_json_constant)
    except ValueError as exc:
        code = "json_nonfinite" if "non-finite" in str(exc) else "json_invalid"
        return [_finding("error", code, rel, str(exc))]
    return []


def _check_xml(rel: str, text: str) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    try:
        ET.fromstring(text)
    except ET.ParseError as exc:
        findings.append(_finding("error", "xml_invalid", rel, str(exc)))
        return findings
    if Path(rel).name == "sitemap.xml" and "404.html" in text:
        findings.append(_finding("error", "sitemap_404", rel, "sitemap.xml must not list 404.html"))
    return findings


def _check_ics(rel: str, raw: bytes) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [_finding("error", "ics_structure", rel, f"invalid UTF-8: {exc}")]
    if "BEGIN:VCALENDAR" not in text or "END:VCALENDAR" not in text:
        findings.append(
            _finding("error", "ics_structure", rel, "missing BEGIN:VCALENDAR or END:VCALENDAR")
        )
    if re.search(r"(?<!\r)\n", text):
        findings.append(_finding("error", "ics_crlf", rel, "found bare LF line ending"))
    for idx, line in enumerate(re.split(r"\r\n|\r|\n", text), start=1):
        byte_len = len(line.encode("utf-8"))
        if byte_len > 75:
            findings.append(
                _finding("error", "ics_line_len", rel, f"line {idx} is {byte_len} bytes (> 75)")
            )
    return findings


def _fallback_audit(site_dir: Path, base_path: str) -> dict[str, Any]:
    findings: list[dict[str, str]] = []
    if not site_dir.is_dir():
        findings.append(_finding("error", "missing_site", str(site_dir), "site dir does not exist"))
        return {
            "ok": False,
            "root": str(site_dir),
            "base_path": base_path,
            "files_scanned": 0,
            "html_files": 0,
            "json_files": 0,
            "xml_files": 0,
            "ics_files": 0,
            "errors": 1,
            "warnings": 0,
            "findings": findings,
            "engine": "python-fallback",
        }
    for req in _REQUIRED_ROOT_FILES:
        if not (site_dir / req).is_file():
            findings.append(_finding("error", "missing_required_file", req, f"missing {req}"))

    files_scanned = 0
    html_files = 0
    json_files = 0
    xml_files = 0
    ics_files = 0
    for path in sorted(p for p in site_dir.rglob("*") if p.is_file()):
        files_scanned += 1
        rel = path.relative_to(site_dir).as_posix()
        suffix = path.suffix.lower()
        if suffix in {".html", ".htm"}:
            html_files += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            findings.extend(_check_html(rel, text))
        elif suffix == ".json":
            json_files += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            findings.extend(_check_json(rel, text))
        elif suffix == ".xml":
            xml_files += 1
            text = path.read_text(encoding="utf-8", errors="replace")
            findings.extend(_check_xml(rel, text))
        elif suffix == ".ics":
            ics_files += 1
            findings.extend(_check_ics(rel, path.read_bytes()))

    errors = sum(1 for f in findings if f["severity"] == "error")
    warnings = sum(1 for f in findings if f["severity"] == "warn")
    return {
        "ok": errors == 0,
        "root": str(site_dir),
        "base_path": base_path,
        "files_scanned": files_scanned,
        "html_files": html_files,
        "json_files": json_files,
        "xml_files": xml_files,
        "ics_files": ics_files,
        "errors": errors,
        "warnings": warnings,
        "findings": findings,
        "engine": "python-fallback",
    }


def audit_site(
    site_dir: Path,
    *,
    base_path: str = "/undercurrent/",
    require_native: bool = False,
) -> dict[str, Any]:
    """Audit a generated static site directory with ``uc-audit`` or Python fallback.

    Args:
        site_dir: Root directory of the built static site (e.g. ``_site``).
        base_path: Deployment URL path prefix stripped from root-relative links.
        require_native: If ``True``, raise ``FileNotFoundError`` when ``uc-audit`` is missing.

    Returns:
        Parsed JSON report dictionary with ``engine`` set to ``"blood"`` or
        ``"python-fallback"``, finding counts, and a ``findings`` list.

    """
    binary = find_binary()
    if binary is None:
        if require_native:
            raise FileNotFoundError(
                "uc-audit binary not found "
                "(set UNDERCURRENT_AUDIT_BIN or build blood/build/uc-audit)"
            )
        return _fallback_audit(site_dir, base_path)

    proc = subprocess.run(
        [str(binary), str(site_dir), "--json", "--base-path", base_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if not proc.stdout.strip():
        raise RuntimeError(
            f"uc-audit produced no JSON output (exit {proc.returncode}): {proc.stderr.strip()}"
        )
    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"uc-audit returned invalid JSON (exit {proc.returncode}): {exc}"
        ) from exc
    if not isinstance(parsed, dict):
        raise RuntimeError(f"uc-audit returned unexpected JSON root: {type(parsed).__name__}")
    result: dict[str, Any] = dict(parsed)
    result.setdefault("engine", "blood")
    result.setdefault("exit_code", proc.returncode)
    return result
