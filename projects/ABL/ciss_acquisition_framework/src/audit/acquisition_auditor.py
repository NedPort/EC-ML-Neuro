"""Independent, acquisition-only validation of downloaded CISS cases."""
from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


def _load(path: Path):
    with path.open(encoding="utf-8") as stream:
        return json.load(stream)


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _safe_path(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"Asset path escapes extraction root: {relative}")
    return path


class AcquisitionAuditor:
    """Check disk evidence; never infer a download from registry status='discovered'."""

    def __init__(self, data_root="data"):
        self.data_root = Path(data_root).expanduser().resolve()

    def audit_case(self, case_id: int) -> dict:
        case_id = int(case_id)
        raw = self.data_root / "raw" / str(case_id)
        extracted = self.data_root / "temp" / str(case_id) / "extracted"
        output = self.data_root / "processed" / str(case_id) / "audit" / "acquisition_audit.json"
        errors, warnings = [], []
        documents = {}
        for filename in ("manifest.json", "assets.json", "metadata.json", "navigation_tree.json", "export.xlsx"):
            path = raw / filename
            documents[filename] = {"exists": path.is_file(), "size_bytes": path.stat().st_size if path.is_file() else None}
            if not path.is_file():
                errors.append(f"Missing required raw file: {filename}")
            elif path.stat().st_size == 0:
                errors.append(f"Empty raw file: {filename}")
        loaded = {}
        for name in ("manifest.json", "assets.json", "metadata.json", "navigation_tree.json"):
            if documents[name]["exists"]:
                try:
                    loaded[name] = _load(raw / name)
                except (ValueError, OSError) as exc:
                    errors.append(f"Invalid {name}: {exc}")
        manifest = loaded.get("manifest.json", {})
        registry = loaded.get("assets.json", {})
        metadata = loaded.get("metadata.json", {})
        for name, obj in (("manifest", manifest), ("asset registry", registry)):
            if obj and str(obj.get("case_id")) != str(case_id):
                errors.append(f"{name} case_id mismatch")
        assets = registry.get("assets", []) if isinstance(registry, dict) else []
        if not isinstance(assets, list):
            errors.append("Asset registry 'assets' is not a list")
            assets = []
        asset_checks = []
        types = Counter()
        actual_bytes = 0
        for index, asset in enumerate(assets):
            if not isinstance(asset, dict):
                errors.append(f"Asset {index} is not an object")
                continue
            relative = asset.get("relative_path")
            kind = asset.get("asset_type", "unknown")
            types[kind] += 1
            check = {"asset_id": asset.get("asset_id"), "relative_path": relative, "asset_type": kind}
            if not isinstance(relative, str) or not relative.strip():
                errors.append(f"Asset {index} has no relative_path")
                check["status"] = "invalid_path"
            else:
                try:
                    path = _safe_path(extracted, relative)
                    if not path.is_file():
                        errors.append(f"Missing registered asset: {relative}")
                        check["status"] = "missing"
                    else:
                        size = path.stat().st_size
                        actual_bytes += size
                        check["actual_size_bytes"] = size
                        expected_size = asset.get("size_bytes")
                        if expected_size is not None and size != expected_size:
                            errors.append(f"Size mismatch: {relative}")
                            check["status"] = "size_mismatch"
                        else:
                            expected_hash = asset.get("sha256")
                            if expected_hash and _hash(path).lower() != str(expected_hash).lower():
                                errors.append(f"SHA-256 mismatch: {relative}")
                                check["status"] = "hash_mismatch"
                            else:
                                check["status"] = "verified" if expected_hash else "present_size_checked"
                except (ValueError, OSError) as exc:
                    errors.append(f"Invalid asset {relative}: {exc}")
                    check["status"] = "invalid_path_or_io"
            asset_checks.append(check)
        summary = registry.get("summary", {}) if isinstance(registry, dict) else {}
        for label, value in (("registry.summary.total_assets", summary.get("total_assets")),
                             ("manifest.asset_summary.total_assets", manifest.get("asset_summary", {}).get("total_assets"))):
            if value is not None and value != len(assets):
                errors.append(f"{label} differs from registered asset count")
        if summary.get("total_bytes") is not None:
            expected_bytes = sum(a.get("size_bytes", 0) for a in assets if isinstance(a, dict) and isinstance(a.get("size_bytes"), int))
            if summary["total_bytes"] != expected_bytes:
                errors.append("Asset registry total_bytes differs from asset size sum")
        if manifest.get("asset_summary", {}).get("total_bytes") is not None and manifest["asset_summary"]["total_bytes"] != summary.get("total_bytes"):
            errors.append("Manifest and registry total_bytes disagree")
        if manifest.get("asset_summary", {}).get("assets_by_type") is not None and manifest["asset_summary"]["assets_by_type"] != dict(types):
            errors.append("Manifest asset type counts differ from registry")
        if manifest.get("validation", {}).get("passed") is False:
            warnings.append("Original manifest reports failed validation")
        # CISS metadata references are distinct from files physically found on disk.
        refs = metadata.get("edrCdrs", []) if isinstance(metadata, dict) else []
        if not isinstance(refs, list):
            refs = []
            errors.append("metadata.edrCdrs must be a list")
        local_cdrx = sorted(extracted.glob("Docs/Vehicle */**/*.cdrx")) if extracted.is_dir() else []
        local_by_name = {}
        for path in local_cdrx:
            local_by_name.setdefault(path.name.lower(), []).append(path)
        cdrx_checks = []
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            name = ref.get("fileName")
            if not name:
                warnings.append("CDRX metadata entry without fileName")
                continue
            matches = local_by_name.get(str(name).lower(), [])
            if not matches:
                errors.append(f"Referenced CDRX not found locally: {name}")
            elif len(matches) > 1:
                warnings.append(f"Multiple local CDRX files named {name}; check vehicle association")
            cdrx_checks.append({"file_name": name, "object_id": ref.get("objectId"), "local_match_count": len(matches)})
        exports = []
        for path in local_cdrx:
            folder = path.parent / "cdr_exports"
            pdf = folder / f"{path.stem}.PDF"
            csv_path = folder / f"{path.stem}.CSV"
            record = {"cdrx_path": path.relative_to(self.data_root).as_posix(), "cdrx_size_bytes": path.stat().st_size,
                      "pdf_exists": pdf.is_file(), "csv_exists": csv_path.is_file()}
            for ext, target in (("pdf", pdf), ("csv", csv_path)):
                if target.is_file():
                    record[f"{ext}_size_bytes"] = target.stat().st_size
                    if target.stat().st_size == 0:
                        errors.append(f"Empty Bosch {ext.upper()} export: {target.name}")
                    elif ext == "pdf":
                        with target.open("rb") as stream:
                            if not stream.read(5).startswith(b"%PDF-"):
                                errors.append(f"Invalid PDF header: {target.name}")
                    else:
                        try:
                            with target.open(encoding="utf-8-sig", newline="") as stream:
                                next(csv.reader(stream), None)
                        except (UnicodeError, csv.Error) as exc:
                            errors.append(f"Unreadable CSV export {target.name}: {exc}")
            if not pdf.is_file() or not csv_path.is_file():
                warnings.append(f"Bosch export not fully available for {path.name} (not automatically an acquisition failure)")
            record["export_status"] = ("pdf_and_csv_available" if pdf.is_file() and csv_path.is_file()
                                       else "pdf_only_available" if pdf.is_file()
                                       else "csv_only_available" if csv_path.is_file() else "needs_cdr_export")
            exports.append(record)
        report = {"schema_version": "1.0", "case_id": case_id, "created_at": datetime.now(timezone.utc).isoformat(),
                  "status": "audit_failed" if errors else "audit_passed_with_warnings" if warnings else "audit_passed",
                  "errors": errors, "warnings": warnings, "input_files": documents,
                  "assets": {"registered": len(assets), "verified": sum(c["status"] in ("verified", "present_size_checked") for c in asset_checks),
                             "actual_bytes_present": actual_bytes, "by_type": dict(types), "checks": asset_checks},
                  "cdrx": {"metadata_reference_count": len(refs), "local_file_count": len(local_cdrx),
                           "reference_checks": cdrx_checks, "exports": exports},
                  "scope_note": "Acquisition integrity and export file availability only; no EDR semantic correctness assessment."}
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_suffix(".json.part")
        temporary.write_text(json.dumps(report, indent=2), encoding="utf-8")
        temporary.replace(output)
        return report
