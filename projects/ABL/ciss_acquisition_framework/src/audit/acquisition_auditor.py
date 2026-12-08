
"""Independent, policy-aware audit of locally acquired CISS cases."""

from __future__ import annotations

import csv
import hashlib
import json
import zipfile
import zlib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

POLICIES = {"full", "no_images", "edr_only"}
IMAGES = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".tif", ".tiff", ".webp",
}
RAW_NAMES = (
    "manifest.json", "assets.json", "metadata.json",
    "navigation_tree.json", "export.xlsx",
)


def _load(path: Path):
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _crc32(path: Path) -> int:
    checksum = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum = zlib.crc32(chunk, checksum)
    return checksum & 0xFFFFFFFF


def _safe_path(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError("Missing relative path")

    name = relative.replace("\\", "/")
    parts = name.split("/")

    if (
        name.startswith("/")
        or ":" in name
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise ValueError(f"Unsafe relative path: {relative}")

    root = root.resolve()
    path = root.joinpath(*parts).resolve()

    if not path.is_relative_to(root):
        raise ValueError(f"Path escapes extraction root: {relative}")

    return path


def _metadata_positive(metadata: dict) -> bool:
    events = metadata.get("evCdc", [])
    if isinstance(events, dict):
        events = [events]
    if not isinstance(events, list):
        return False

    for event in events:
        if isinstance(event, dict):
            try:
                if int(event.get("edrObtained")) == 1:
                    return True
            except (TypeError, ValueError):
                pass
    return False


def _find_export(folder: Path, stem: str, suffix: str):
    if not folder.is_dir():
        return None
    matches = sorted(
        (
            path for path in folder.iterdir()
            if path.is_file()
            and path.stem.casefold() == stem.casefold()
            and path.suffix.casefold() == suffix
        ),
        key=lambda path: path.name.casefold(),
    )
    return matches[0] if matches else None


class AcquisitionAuditor:
    """Audit local acquisition evidence without decoding EDR contents."""

    def __init__(self, data_root="data"):
        self.data_root = Path(data_root).expanduser().resolve()

    def audit_case(self, case_id: int) -> dict:
        case_id = int(case_id)
        raw = self.data_root / "raw" / str(case_id)
        temp = self.data_root / "temp" / str(case_id)
        extracted = temp / "extracted"
        output = (
            self.data_root / "processed" / str(case_id)
            / "audit" / "acquisition_audit.json"
        )

        errors = []
        warnings = []
        export_warnings = []
        limitations = []

        # 1. Read the EDR screening manifest, if available.
        edr_record = None
        edr_path = self.data_root / "manifests" / "edr_cases.json"

        if edr_path.is_file():
            try:
                edr_data = _load(edr_path)
                if not isinstance(edr_data, dict):
                    raise ValueError("Expected JSON object")
                for entry in edr_data.get("cases", []):
                    if (
                        isinstance(entry, dict)
                        and str(entry.get("case_id")) == str(case_id)
                    ):
                        edr_record = entry
                        break
            except (OSError, ValueError, TypeError) as exc:
                warnings.append(f"Cannot read EDR manifest: {exc}")

        edr_status = edr_record.get("status") if edr_record else None
        metadata_only = edr_status == "metadata_no_edr_candidate"

        required = (
            {"metadata.json", "navigation_tree.json"}
            if metadata_only else set(RAW_NAMES)
        )

        # 2. Validate raw documents and load JSON.
        documents = {}
        loaded = {}

        for name in RAW_NAMES:
            path = raw / name
            exists = path.is_file()
            size = path.stat().st_size if exists else None

            documents[name] = {
                "exists": exists,
                "size_bytes": size,
                "required": name in required,
            }

            if name in required and not exists:
                errors.append(f"Missing required raw file: {name}")
            elif exists and size == 0:
                errors.append(f"Empty raw file: {name}")

            if exists and name.endswith(".json"):
                try:
                    value = _load(path)
                    valid = (
                        isinstance(value, (dict, list))
                        if name == "navigation_tree.json"
                        else isinstance(value, dict)
                    )
                    if not valid:
                        errors.append(f"Invalid JSON structure: {name}")
                    else:
                        loaded[name] = value
                except (OSError, ValueError, TypeError) as exc:
                    errors.append(f"Invalid {name}: {exc}")

        manifest = loaded.get("manifest.json", {})
        registry = loaded.get("assets.json", {})
        metadata = loaded.get("metadata.json", {})
        tree = loaded.get("navigation_tree.json")

        if not metadata:
            errors.append("Missing or empty metadata object")
        else:
            metadata_id = metadata.get("crashSummary", {}).get("caseId")
            if metadata_id != case_id:
                errors.append(
                    f"Metadata case ID mismatch: {metadata_id}"
                )

        if tree is not None and not tree:
            errors.append("Navigation tree is empty")

        for label, obj in (
            ("Manifest", manifest),
            ("Asset registry", registry),
        ):
            if obj and str(obj.get("case_id")) != str(case_id):
                errors.append(f"{label} case ID mismatch")

        if metadata_only and _metadata_positive(metadata):
            errors.append(
                "EDR-negative status conflicts with metadata"
            )

        # 3. Read and reconcile extraction policy.
        policy = None
        state_path = temp / "extraction_state.json"

        if state_path.is_file():
            try:
                state = _load(state_path)
                if (
                    not isinstance(state, dict)
                    or state.get("version") != 1
                    or state.get("policy") not in POLICIES
                ):
                    errors.append("Invalid extraction state")
                else:
                    policy = state["policy"]
            except (OSError, ValueError, TypeError) as exc:
                errors.append(f"Invalid extraction state: {exc}")
        elif not metadata_only:
            warnings.append(
                "Extraction state missing; policy not independently recorded"
            )

        manifest_policy = manifest.get("extraction_policy")
        if manifest_policy is not None:
            if manifest_policy not in POLICIES:
                errors.append("Invalid manifest extraction policy")
            elif policy is not None and manifest_policy != policy:
                errors.append(
                    "Manifest and extraction state policies disagree"
                )
            elif policy is None:
                policy = manifest_policy

        if not metadata_only and not extracted.is_dir():
            errors.append("Missing extracted directory")

        # 4. Validate every registered asset.
        assets = registry.get("assets", [])
        if not isinstance(assets, list):
            errors.append("Registry assets must be a list")
            assets = []

        if not metadata_only and not assets and policy != "edr_only":
            errors.append("Package asset registry is empty")

        checks = []
        registered = set()
        asset_ids = set()
        types = Counter()
        actual_bytes = 0

        for index, asset in enumerate(assets):
            if not isinstance(asset, dict):
                errors.append(f"Asset {index} is not an object")
                continue

            relative = asset.get("relative_path")
            asset_id = asset.get("asset_id")
            kind = asset.get("asset_type", "unknown")
            types[kind] += 1

            check = {
                "asset_id": asset_id,
                "relative_path": relative,
                "asset_type": kind,
            }

            if asset_id is not None:
                if asset_id in asset_ids:
                    errors.append(f"Duplicate asset ID: {asset_id}")
                asset_ids.add(asset_id)

            try:
                path = _safe_path(extracted, relative)
                key = path.relative_to(extracted.resolve()).as_posix()

                if key in registered:
                    errors.append(f"Duplicate asset path: {relative}")
                registered.add(key)

                if not path.is_file():
                    errors.append(f"Missing asset: {relative}")
                    check["status"] = "missing"
                else:
                    size = path.stat().st_size
                    actual_bytes += size
                    check["actual_size_bytes"] = size

                    if (
                        asset.get("size_bytes") is not None
                        and size != asset["size_bytes"]
                    ):
                        errors.append(f"Size mismatch: {relative}")
                        check["status"] = "size_mismatch"
                    elif (
                        asset.get("sha256")
                        and _sha256(path).casefold()
                        != str(asset["sha256"]).casefold()
                    ):
                        errors.append(f"SHA-256 mismatch: {relative}")
                        check["status"] = "hash_mismatch"
                    else:
                        check["status"] = (
                            "verified" if asset.get("sha256")
                            else "present_size_checked"
                        )

            except (OSError, ValueError) as exc:
                errors.append(f"Invalid asset {relative}: {exc}")
                check["status"] = "invalid_path_or_io"

            checks.append(check)

        # 5. Compare extracted files against registry.
        actual = set()

        if extracted.is_dir():
            for path in extracted.rglob("*"):
                relative = path.relative_to(extracted).as_posix()

                if path.is_symlink():
                    errors.append(f"Symlink in extraction: {relative}")
                elif path.is_file():
                    # Bosch exports are not acquired ZIP assets.
                    if "cdr_exports" not in path.relative_to(extracted).parts:
                        actual.add(relative)

        if not metadata_only:
            for name in sorted(actual - registered):
                errors.append(f"Unregistered extracted file: {name}")
            for name in sorted(registered - actual):
                if not any(
                    error == f"Missing asset: {name}"
                    for error in errors
                ):
                    errors.append(f"Registered asset absent: {name}")

        # 5b. Independently verify extraction-policy compliance.
        # This check does not require the original ZIP archive.
        policy_violations = []

        if not metadata_only:
            if policy is None:
                warnings.append(
                    "Extraction policy could not be established; "
                    "file-type compliance cannot be verified"
                )

            elif policy == "no_images":
                for relative in sorted(actual):
                    extension = Path(relative).suffix.casefold()

                    if extension in IMAGES:
                        policy_violations.append(
                            f"Image extracted under no_images policy: "
                            f"{relative}"
                        )

            elif policy == "edr_only":
                for relative in sorted(actual):
                    extension = Path(relative).suffix.casefold()

                    if extension != ".cdrx":
                        policy_violations.append(
                            f"Non-CDRX file extracted under edr_only "
                            f"policy: {relative}"
                        )

        errors.extend(policy_violations)

        # 6. Optional ZIP-level independent verification.
        archive_path = temp / f"case_{case_id}.zip"
        archive_check = "not_available"

        if archive_path.is_file() and policy:
            try:
                expected = {}

                with zipfile.ZipFile(archive_path) as archive:
                    for member in archive.infolist():
                        if member.is_dir():
                            continue

                        name = member.filename.replace("\\", "/")
                        _safe_path(extracted, name)

                        if name in expected:
                            raise ValueError(
                                f"Duplicate ZIP member: {name}"
                            )

                        extension = Path(name).suffix.casefold()
                        if policy == "no_images" and extension in IMAGES:
                            continue
                        if policy == "edr_only" and extension != ".cdrx":
                            continue

                        expected[name] = member

                archive_check = "matched"

                if set(expected) != actual:
                    archive_check = "mismatch"
                    errors.append(
                        "Extracted file set differs from ZIP policy selection"
                    )
                else:
                    for name, member in expected.items():
                        path = _safe_path(extracted, name)
                        if (
                            path.stat().st_size != member.file_size
                            or _crc32(path) != member.CRC
                        ):
                            archive_check = "mismatch"
                            errors.append(
                                f"ZIP size/CRC mismatch: {name}"
                            )

            except (
                OSError, ValueError, zipfile.BadZipFile,
            ) as exc:
                archive_check = "error"
                errors.append(f"ZIP verification failed: {exc}")

        elif not metadata_only:
            limitations.append(
                "Original ZIP unavailable or policy unknown; "
                "archive-level file-set verification not performed"
            )

        # 6b. Verify persistent ZIP source inventory when available.
        inventory_path = raw / "source_inventory.json"
        inventory_check = "not_available"
        inventory_counts = None

        if not metadata_only and inventory_path.is_file():
            inventory_check = "matched"

            try:
                inventory = _load(inventory_path)

                if not isinstance(inventory, dict):
                    raise ValueError(
                        "Inventory must be a JSON object"
                    )

                if inventory.get("schema_version") != "1.0":
                    raise ValueError(
                        "Unsupported source inventory schema"
                    )

                if str(inventory.get("case_id")) != str(case_id):
                    raise ValueError(
                        "Source inventory case ID mismatch"
                    )

                if policy is None:
                    inventory_check = "not_verifiable"
                    warnings.append(
                        "Cannot verify source inventory: "
                        "extraction policy unknown"
                    )

                elif inventory.get("extraction_policy") != policy:
                    raise ValueError(
                        "Source inventory extraction policy mismatch"
                    )

                else:
                    members = inventory.get("members")

                    if not isinstance(members, list):
                        raise ValueError(
                            "Invalid source inventory members"
                        )

                    expected = {}
                    names = set()
                    excluded = 0

                    for member in members:
                        if not isinstance(member, dict):
                            raise ValueError(
                                "Invalid source inventory member"
                            )

                        name = member.get("relative_path")
                        _safe_path(extracted, name)

                        if name in names:
                            raise ValueError(
                                f"Duplicate source inventory path: {name}"
                            )

                        names.add(name)
                        extension = Path(name).suffix.casefold()

                        reason = (
                            "image_excluded"
                            if (
                                policy == "no_images"
                                and extension in IMAGES
                            )
                            else "non_cdrx_excluded"
                            if (
                                policy == "edr_only"
                                and extension != ".cdrx"
                            )
                            else None
                        )

                        if member.get("selected") is not (
                            reason is None
                        ):
                            raise ValueError(
                                f"Incorrect inventory selection: {name}"
                            )

                        if member.get("exclusion_reason") != reason:
                            raise ValueError(
                                f"Incorrect exclusion reason: {name}"
                            )

                        if reason is not None:
                            excluded += 1
                            continue

                        size = member.get("size_bytes")
                        crc = member.get("crc32")

                        if type(size) is not int or size < 0:
                            raise ValueError(
                                f"Invalid inventory size: {name}"
                            )

                        if not isinstance(crc, str) or len(crc) != 8:
                            raise ValueError(
                                f"Invalid inventory CRC: {name}"
                            )

                        try:
                            crc_int = int(crc, 16)
                        except ValueError as exc:
                            raise ValueError(
                                f"Invalid inventory CRC: {name}"
                            ) from exc

                        expected[name] = (size, crc_int)

                    if (
                        inventory.get("total_members") != len(members)
                        or inventory.get("selected_members") != len(expected)
                        or inventory.get("excluded_members") != excluded
                        or inventory.get(
                            "extraction_verified_against_zip"
                        ) is not True
                    ):
                        raise ValueError(
                            "Source inventory summary mismatch"
                        )

                    inventory_counts = {
                        "total": len(members),
                        "selected": len(expected),
                        "excluded": excluded,
                    }

                    if set(expected) != actual:
                        inventory_check = "mismatch"
                        errors.append(
                            "Extracted file set differs from "
                            "source inventory policy selection"
                        )

                    else:
                        for name, (size, crc) in expected.items():
                            path = _safe_path(extracted, name)

                            if (
                                path.stat().st_size != size
                                or _crc32(path) != crc
                            ):
                                inventory_check = "mismatch"
                                errors.append(
                                    "Source inventory size/CRC "
                                    f"mismatch: {name}"
                                )

                    if archive_path.is_file():
                        recorded_sha = inventory.get(
                            "source_zip_sha256"
                        )

                        if (
                            not isinstance(recorded_sha, str)
                            or _sha256(archive_path) != recorded_sha
                        ):
                            inventory_check = "mismatch"
                            errors.append(
                                "Source ZIP SHA-256 differs "
                                "from source inventory"
                            )

            except (OSError, ValueError, TypeError) as exc:
                inventory_check = "error"
                errors.append(
                    "Source inventory verification failed: "
                    f"{exc}"
                )

        if inventory_check == "matched":
            limitations = [
                item
                for item in limitations
                if not item.startswith(
                    "Original ZIP unavailable or policy unknown;"
                )
            ]

            if not archive_path.is_file():
                limitations.append(
                    "Source inventory is a preserved record "
                    "generated during ZIP verification; "
                    "the deleted ZIP cannot be independently "
                    "re-inspected"
                )

        # 7. Check registry and final manifest consistency.
        summary = registry.get("summary", {})
        msummary = manifest.get("asset_summary", {})

        if not isinstance(summary, dict):
            errors.append("Invalid registry summary")
            summary = {}

        if not isinstance(msummary, dict):
            errors.append("Invalid manifest asset summary")
            msummary = {}

        for label, value in (
            ("Registry total assets", summary.get("total_assets")),
            ("Manifest total assets", msummary.get("total_assets")),
        ):
            if value is not None and value != len(assets):
                errors.append(f"{label} mismatch")

        expected_bytes = sum(
            asset["size_bytes"]
            for asset in assets
            if (
                isinstance(asset, dict)
                and isinstance(asset.get("size_bytes"), int)
            )
        )

        if (
            summary.get("total_bytes") is not None
            and summary["total_bytes"] != expected_bytes
        ):
            errors.append("Registry total bytes mismatch")

        if (
            msummary.get("total_bytes") is not None
            and msummary["total_bytes"] != expected_bytes
        ):
            errors.append("Manifest total bytes mismatch")

        if (
            msummary.get("assets_by_type") is not None
            and msummary["assets_by_type"] != dict(types)
        ):
            errors.append("Manifest asset type counts mismatch")

        if not metadata_only and manifest:
            if manifest.get("status") != "ready_for_semantic_processing":
                warnings.append(
                    "Original package manifest does not report readiness"
                )

            validation = manifest.get("validation", {})
            if isinstance(validation, dict):
                if validation.get("passed") is False:
                    warnings.append(
                        "Original package validation reported failure"
                    )

        # 8. Cross-check CDRX references and EDR manifest.
        refs = metadata.get("edrCdrs", [])

        if not isinstance(refs, list):
            errors.append("metadata.edrCdrs must be a list")
            refs = []

        local_cdrx = (
            sorted(
                (
                    path for path in extracted.rglob("*")
                    if path.is_file()
                    and path.suffix.casefold() == ".cdrx"
                    and "cdr_exports" not in path.relative_to(extracted).parts
                ),
                key=lambda path: str(path).casefold(),
            )
            if extracted.is_dir() else []
        )

        by_name = {}

        for path in local_cdrx:
            by_name.setdefault(
                path.name.casefold(), []
            ).append(path)

        cdrx_checks = []

        for ref in refs:
            if not isinstance(ref, dict):
                continue

            name = ref.get("fileName")

            if not name:
                warnings.append(
                    "CDRX reference without fileName"
                )
                continue

            matches = by_name.get(
                str(name).casefold(), []
            )

            if not metadata_only and not matches:
                errors.append(
                    f"Referenced CDRX missing: {name}"
                )
            elif len(matches) > 1:
                warnings.append(
                    f"Multiple local CDRX files named {name}"
                )

            cdrx_checks.append({
                "file_name": name,
                "object_id": ref.get("objectId"),
                "local_match_count": len(matches),
            })

        if edr_record and not metadata_only:
            expected_count = edr_record.get(
                "cdrx_file_count"
            )

            if edr_status == "cdrx_confirmed" and not local_cdrx:
                errors.append(
                    "EDR manifest confirms CDRX "
                    "but no local CDRX found"
                )

            if (
                edr_status == "metadata_positive_no_cdrx"
                and local_cdrx
            ):
                errors.append(
                    "EDR manifest reports no CDRX "
                    "but local CDRX exists"
                )

            if (
                edr_status in (
                    "cdrx_confirmed",
                    "metadata_positive_no_cdrx",
                )
                and expected_count is not None
                and expected_count != len(local_cdrx)
            ):
                errors.append(
                    "EDR manifest CDRX count mismatch"
                )

        # 9. Bosch export readiness is independent of acquisition.
        exports = []

        for path in local_cdrx:
            folder = path.parent / "cdr_exports"
            pdf = _find_export(
                folder, path.stem, ".pdf"
            )
            csv_path = _find_export(
                folder, path.stem, ".csv"
            )

            record = {
                "cdrx_path": path.relative_to(
                    self.data_root
                ).as_posix(),
                "cdrx_size_bytes": path.stat().st_size,
                "pdf_exists": pdf is not None,
                "csv_exists": csv_path is not None,
            }

            for extension, target in (
                ("pdf", pdf),
                ("csv", csv_path),
            ):
                if target is None:
                    continue

                try:
                    size = target.stat().st_size
                    record[
                        f"{extension}_size_bytes"
                    ] = size

                    if size == 0:
                        export_warnings.append(
                            f"Empty Bosch "
                            f"{extension.upper()}: {target.name}"
                        )

                    elif extension == "pdf":
                        with target.open("rb") as stream:
                            if stream.read(5) != b"%PDF-":
                                export_warnings.append(
                                    f"Invalid PDF header: {target.name}"
                                )

                    else:
                        with target.open(
                            encoding="utf-8-sig",
                            newline="",
                        ) as stream:
                            next(csv.reader(stream), None)

                except (
                    OSError, UnicodeError, csv.Error
                ) as exc:
                    export_warnings.append(
                        f"Cannot read Bosch "
                        f"{extension.upper()} "
                        f"{target.name}: {exc}"
                    )

            if pdf is None or csv_path is None:
                export_warnings.append(
                    f"Bosch exports incomplete for {path.name}"
                )

            record["export_status"] = (
                "pdf_and_csv_available"
                if pdf and csv_path
                else "pdf_only_available"
                if pdf
                else "csv_only_available"
                if csv_path
                else "needs_cdr_export"
            )

            exports.append(record)

        export_counts = Counter(
            record["export_status"]
            for record in exports
        )

        # 10. Produce the audit report.
        verified = sum(
            check.get("status") in (
                "verified",
                "present_size_checked",
            )
            for check in checks
        )

        report = {
            "schema_version": "2.0",
            "case_id": case_id,
            "created_at": datetime.now(
                timezone.utc
            ).isoformat(),

            "status": (
                "audit_failed"
                if errors
                else "audit_passed_with_warnings"
                if warnings
                else "audit_passed"
            ),

            "errors": errors,
            "warnings": warnings,
            "audit_limitations": limitations,
            "input_files": documents,

            "acquisition": {
                "edr_manifest_status": edr_status,
                "metadata_only": metadata_only,
                "extraction_policy": policy,
                "archive_file_set_check": archive_check,
                "source_inventory_check": inventory_check,
                "source_inventory_counts": inventory_counts,

                "policy_compliance": (
                    "not_applicable"
                    if metadata_only
                    else "unknown"
                    if policy is None
                    else "failed"
                    if policy_violations
                    else "passed"
                ),

                "policy_violations": policy_violations,
            },

            "assets": {
                "registered": len(assets),
                "verified": verified,
                "actual_bytes_present": actual_bytes,
                "by_type": dict(types),
                "checks": checks,
            },

            "cdrx": {
                "metadata_reference_count": len(refs),
                "local_file_count": len(local_cdrx),
                "reference_checks": cdrx_checks,
                "exports": exports,
            },

            "export_warnings": export_warnings,

            "export_readiness": {
                "cdrx_count": len(exports),
                "fully_available_count": export_counts.get(
                    "pdf_and_csv_available", 0
                ),
                "status_counts": dict(export_counts),
                "warnings": export_warnings,
            },

            "scope_note": (
                "Local acquisition integrity and optional "
                "Bosch export readiness; "
                "no EDR semantic correctness assessment."
            ),
        }

        output.parent.mkdir(
            parents=True, exist_ok=True
        )

        pending = output.with_suffix(
            ".json.part"
        )

        pending.write_text(
            json.dumps(
                report,
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        pending.replace(output)

        return report
