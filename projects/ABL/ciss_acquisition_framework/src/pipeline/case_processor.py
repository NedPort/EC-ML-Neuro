
"""Resumable CISS case processing with verified, policy-aware ZIP extraction."""

import hashlib
import json
import os
import zipfile
import zlib
from pathlib import Path

from src.downloader.case_downloader import CaseDownloader
from src.downloader.file_downloader import FileDownloader
from src.registry.asset_registry import AssetRegistry
from src.validator.case_validator import CaseValidator


class CaseProcessor:
    """Acquire and validate a case while preserving interrupted extraction data."""

    VALID_EXTRACTION_POLICIES = {"full", "no_images", "edr_only"}
    IMAGE_EXTENSIONS = {
        ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".webp"
    }

    def __init__(self, api, data_root="data"):
        self.api = api
        self.data_root = Path(data_root)
        self.file_downloader = FileDownloader(api)
        self.case_downloader = CaseDownloader(api)
        self.registry_builder = AssetRegistry()
        self.validator = CaseValidator()

    def _is_valid_json(self, file_path):
        try:
            with Path(file_path).open("r", encoding="utf-8") as stream:
                return bool(json.load(stream))
        except (OSError, ValueError, TypeError):
            return False

    def _is_valid_xlsx(self, file_path):
        path = Path(file_path)
        if not path.is_file() or not zipfile.is_zipfile(path):
            return False
        try:
            with zipfile.ZipFile(path) as archive:
                return {"[Content_Types].xml", "xl/workbook.xml"}.issubset(
                    archive.namelist()
                )
        except (OSError, zipfile.BadZipFile):
            return False

    def _validate_extraction_policy(self, extraction_policy):
        if extraction_policy not in self.VALID_EXTRACTION_POLICIES:
            raise ValueError(
                f"Unsupported extraction policy {extraction_policy!r}; "
                f"choose from {sorted(self.VALID_EXTRACTION_POLICIES)}"
            )

    def _selected_members(self, archive, extraction_policy):
        self._validate_extraction_policy(extraction_policy)
        for member in archive.infolist():
            if member.is_dir():
                continue
            extension = Path(member.filename).suffix.lower()
            if extraction_policy == "no_images" and extension in self.IMAGE_EXTENSIONS:
                continue
            if extraction_policy == "edr_only" and extension != ".cdrx":
                continue
            yield member

    def _verify_extracted_file_crc(self, extracted_file, expected_crc):
        path = Path(extracted_file)
        if not path.is_file() or path.is_symlink():
            return False
        checksum = 0
        try:
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    checksum = zlib.crc32(chunk, checksum)
        except OSError:
            return False
        return (checksum & 0xFFFFFFFF) == expected_crc

    def _extraction_matches_archive(
        self, archive_path, extracted_directory, extraction_policy="full"
    ):
        self._validate_extraction_policy(extraction_policy)
        archive_path = Path(archive_path)
        extracted_directory = Path(extracted_directory)
        if not extracted_directory.is_dir() or not zipfile.is_zipfile(archive_path):
            return False
        try:
            with zipfile.ZipFile(archive_path) as archive:
                members = list(self._selected_members(archive, extraction_policy))
                expected = {}
                for member in members:
                    name = member.filename.replace("\\", "/")
                    parts = Path(name).parts
                    if (
                        not name or name.startswith("/") or ".." in parts
                        or ":" in name or name in expected
                    ):
                        return False
                    expected[name] = member

                actual = {}
                for path in extracted_directory.rglob("*"):
                    if path.is_symlink():
                        return False
                    if path.is_file():
                        actual[path.relative_to(extracted_directory).as_posix()] = path
                if set(expected) != set(actual):
                    return False
                for name, member in expected.items():
                    path = actual[name]
                    if path.stat().st_size != member.file_size:
                        return False
                    if not self._verify_extracted_file_crc(path, member.CRC):
                        return False
                return True
        except (OSError, zipfile.BadZipFile, ValueError):
            return False

    def _write_source_inventory(
        self, archive_path, inventory_path, case_id, extraction_policy
    ):
        """Persist verified ZIP membership, including policy-excluded entries.

        Call only after _extraction_matches_archive has succeeded.
        An existing inventory is never silently overwritten with different evidence.
        """
        self._validate_extraction_policy(extraction_policy)
        archive_path = Path(archive_path)
        inventory_path = Path(inventory_path)
        selected = set()
        members = []
        seen = set()

        with zipfile.ZipFile(archive_path) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                name = info.filename.replace("\\", "/")
                parts = Path(name).parts
                if (
                    not name or name.startswith("/") or ".." in parts
                    or ":" in name or name in seen
                ):
                    raise RuntimeError(f"Unsafe or duplicate ZIP member: {name!r}")
                seen.add(name)
                extension = Path(name).suffix.lower()
                reason = None
                if extraction_policy == "no_images" and extension in self.IMAGE_EXTENSIONS:
                    reason = "image_excluded"
                elif extraction_policy == "edr_only" and extension != ".cdrx":
                    reason = "non_cdrx_excluded"
                if reason is None:
                    selected.add(name)
                members.append({
                    "relative_path": name,
                    "size_bytes": info.file_size,
                    "crc32": f"{info.CRC:08x}",
                    "selected": reason is None,
                    "exclusion_reason": reason,
                })

        sha256 = hashlib.sha256()
        with archive_path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                sha256.update(chunk)

        inventory = {
            "schema_version": "1.0",
            "case_id": int(case_id),
            "extraction_policy": extraction_policy,
            "source_zip_sha256": sha256.hexdigest(),
            "total_members": len(members),
            "selected_members": len(selected),
            "excluded_members": len(members) - len(selected),
            "extraction_verified_against_zip": True,
            "members": members,
        }

        if inventory_path.exists():
            try:
                with inventory_path.open("r", encoding="utf-8") as stream:
                    existing = json.load(stream)
            except (OSError, ValueError) as exc:
                raise RuntimeError(
                    f"Existing source inventory is invalid: {inventory_path}"
                ) from exc
            if existing != inventory:
                raise RuntimeError(
                    f"Source inventory conflicts with verified ZIP: {inventory_path}"
                )
            return inventory

        inventory_path.parent.mkdir(parents=True, exist_ok=True)
        pending = inventory_path.with_name(inventory_path.name + ".pending")
        if pending.exists():
            raise RuntimeError(f"Inspect unfinished inventory write: {pending}")
        with pending.open("x", encoding="utf-8") as stream:
            json.dump(inventory, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(inventory_path)
        return inventory

    def _registry_matches_extraction(self, registry_path, extracted_directory, case_id):
        if not self._is_valid_json(registry_path):
            return False
        try:
            with Path(registry_path).open("r", encoding="utf-8") as stream:
                registry = json.load(stream)
            if registry.get("case_id") != int(case_id):
                return False
            registered = {
                asset["relative_path"]
                for asset in registry.get("assets", [])
                if asset.get("relative_path")
            }
            extracted = {
                path.relative_to(extracted_directory).as_posix()
                for path in Path(extracted_directory).rglob("*")
                if path.is_file()
            }
            return registered == extracted
        except (OSError, ValueError, TypeError, KeyError):
            return False

    def _read_extraction_state(self, state_path):
        path = Path(state_path)
        if not path.exists():
            return None
        try:
            with path.open("r", encoding="utf-8") as stream:
                state = json.load(stream)
            if (
                not isinstance(state, dict)
                or state.get("version") != 1
                or state.get("policy") not in self.VALID_EXTRACTION_POLICIES
            ):
                raise ValueError("invalid extraction state")
            return state
        except (OSError, ValueError, TypeError) as error:
            raise RuntimeError(f"Inspect invalid extraction state: {path}") from error

    def _write_extraction_state(self, state_path, extraction_policy):
        """Atomically record policy after a verified extraction is promoted."""
        self._validate_extraction_policy(extraction_policy)
        state_path = Path(state_path)
        pending = state_path.with_name(state_path.name + ".pending")
        if pending.exists():
            raise RuntimeError(f"Inspect unfinished state write: {pending}")
        try:
            with pending.open("x", encoding="utf-8") as stream:
                json.dump({"version": 1, "policy": extraction_policy}, stream, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            pending.replace(state_path)
        except BaseException:
            raise

    def _matching_existing_policy(self, archive_path, extracted_directory):
        """Identify a complete legacy extraction without guessing its policy."""
        return {
            policy for policy in sorted(self.VALID_EXTRACTION_POLICIES)
            if self._extraction_matches_archive(archive_path, extracted_directory, policy)
        }

    def _prepare_extraction_recovery(
        self, archive_path, recovery_directory, extraction_policy
    ):
        recovery_directory = Path(recovery_directory)
        if recovery_directory.exists():
            raise RuntimeError(f"Inspect existing recovery directory: {recovery_directory}")
        self.case_downloader.extract_case_zip(
            zip_path=archive_path,
            extraction_directory=recovery_directory,
            extraction_policy=extraction_policy,
        )
        if not self._extraction_matches_archive(
            archive_path, recovery_directory, extraction_policy
        ):
            raise RuntimeError(f"Recovery verification failed: {recovery_directory}")
        print("Recovery extraction verified successfully.")
        return recovery_directory

    def _replace_extraction_with_recovery(
        self, extracted_directory, recovery_directory, backup_directory,
        archive_path=None, extraction_policy="full",
    ):
        extracted_directory = Path(extracted_directory)
        recovery_directory = Path(recovery_directory)
        backup_directory = Path(backup_directory)
        if not recovery_directory.is_dir():
            raise RuntimeError(f"Missing recovery directory: {recovery_directory}")
        if backup_directory.exists():
            raise RuntimeError(f"Inspect existing backup directory: {backup_directory}")
        if archive_path is not None and not self._extraction_matches_archive(
            archive_path, recovery_directory, extraction_policy
        ):
            raise RuntimeError("Recovery failed verification before promotion")

        original_moved = False
        if extracted_directory.exists():
            extracted_directory.rename(backup_directory)
            original_moved = True
        try:
            recovery_directory.rename(extracted_directory)
        except OSError:
            if original_moved:
                try:
                    backup_directory.rename(extracted_directory)
                except OSError as rollback_error:
                    raise RuntimeError(
                        f"Promotion and rollback failed; inspect {backup_directory}"
                    ) from rollback_error
            raise
        print("Verified recovery promoted successfully.")
        if original_moved:
            print(f"Original extraction preserved at: {backup_directory}")

    def _restore_interrupted_promotion(
        self, archive_path, extracted_directory, recovery_directory,
        backup_directory, extraction_policy,
    ):
        """Restore a backup only when the primary extraction is missing.

        Never delete or overwrite ambiguous existing directories.
        """
        if extracted_directory.exists() or not backup_directory.exists():
            return
        if recovery_directory.exists():
            raise RuntimeError(
                "Both recovery and backup directories exist while extraction is "
                f"missing. Inspect {recovery_directory} and {backup_directory}"
            )
        backup_directory.rename(extracted_directory)
        print("Interrupted promotion detected; original extraction restored.")

    def process_case(self, case_id, extraction_policy="full"):
        self._validate_extraction_policy(extraction_policy)
        case_id = int(case_id)
        case_directory = self.data_root / "raw" / str(case_id)
        temporary_directory = self.data_root / "temp" / str(case_id)
        archive_path = temporary_directory / f"case_{case_id}.zip"
        extracted_directory = temporary_directory / "extracted"
        recovery_directory = temporary_directory / "extracted_recovery"
        backup_directory = temporary_directory / "extracted_backup"
        state_path = temporary_directory / "extraction_state.json"
        metadata_path = case_directory / "metadata.json"
        tree_path = case_directory / "navigation_tree.json"
        registry_path = case_directory / "assets.json"
        inventory_path = case_directory / "source_inventory.json"
        export_path = case_directory / "export.xlsx"
        case_directory.mkdir(parents=True, exist_ok=True)
        temporary_directory.mkdir(parents=True, exist_ok=True)

        print(f"\nProcessing CISS case {case_id}\n" + "=" * 50)
        # Stage 1: metadata and navigation
        if self._is_valid_json(metadata_path) and self._is_valid_json(tree_path):
            print("Metadata and navigation tree already exist.")
        else:
            self.case_downloader.save_case_records(
                case_id=case_id, output_directory=case_directory
            )

        # Reject recorded policy conflicts before any ZIP download.
        state = self._read_extraction_state(state_path)
        if state and state["policy"] != extraction_policy:
            raise RuntimeError(
                f"Extraction policy conflict for case {case_id}: "
                f"recorded={state['policy']!r}, requested={extraction_policy!r}. "
                "Do not replace an existing extraction implicitly."
            )

        # Stage 2: reuse ZIP or download it
        if zipfile.is_zipfile(archive_path):
            print(f"Case ZIP already exists: {archive_path}")
        else:
            self.file_downloader.download_case_zip(
                case_id=case_id, destination=archive_path
            )
        if not zipfile.is_zipfile(archive_path):
            raise RuntimeError(f"Invalid case ZIP: {archive_path}")

        # Stage 3: policy-aware, verified extraction and recovery
        self._restore_interrupted_promotion(
            archive_path, extracted_directory, recovery_directory,
            backup_directory, extraction_policy,
        )
        if not state and extracted_directory.is_dir():
            matching = self._matching_existing_policy(archive_path, extracted_directory)
            if matching and extraction_policy not in matching:
                raise RuntimeError(
                    f"Existing extraction matches policy {sorted(matching)}, "
                    f"not requested policy {extraction_policy!r}. "
                    "Choose the original policy; no files were changed."
                )

        if self._extraction_matches_archive(
            archive_path, extracted_directory, extraction_policy
        ):
            print("Existing extraction is complete and CRC-verified.")
        elif extracted_directory.exists() and any(extracted_directory.iterdir()):
            if recovery_directory.exists() or backup_directory.exists():
                raise RuntimeError(
                    "Recovery/backup artifacts already exist; inspect before retrying: "
                    f"{recovery_directory}, {backup_directory}"
                )
            print("Incomplete or corrupted extraction detected; recovering.")
            self._prepare_extraction_recovery(
                archive_path, recovery_directory, extraction_policy
            )
            self._replace_extraction_with_recovery(
                extracted_directory, recovery_directory, backup_directory,
                archive_path=archive_path, extraction_policy=extraction_policy,
            )
        else:
            if recovery_directory.exists() or backup_directory.exists():
                raise RuntimeError(
                    "Unresolved recovery/backup artifacts; inspect before extracting: "
                    f"{recovery_directory}, {backup_directory}"
                )
            self.case_downloader.extract_case_zip(
                zip_path=archive_path,
                extraction_directory=extracted_directory,
                extraction_policy=extraction_policy,
            )

        if not self._extraction_matches_archive(
            archive_path, extracted_directory, extraction_policy
        ):
            raise RuntimeError(
                f"Final extraction CRC verification failed: {extracted_directory}"
            )
        if not state:
            self._write_extraction_state(state_path, extraction_policy)
            print(f"Extraction policy recorded: {extraction_policy}")

        # Preserve independently auditable source membership before ZIP cleanup.
        inventory = self._write_source_inventory(
            archive_path, inventory_path, case_id, extraction_policy
        )
        print(
            "Verified source inventory saved: "
            f"{inventory['selected_members']}/{inventory['total_members']} selected"
        )

        # Stage 4: asset registry
        if self._registry_matches_extraction(registry_path, extracted_directory, case_id):
            print("Existing asset registry matches extraction.")
        else:
            self.registry_builder.build(
                case_id=case_id,
                extracted_directory=extracted_directory,
                output_path=registry_path,
            )

        # Stage 5: Excel export
        if self._is_valid_xlsx(export_path):
            print(f"Excel export already exists: {export_path}")
        else:
            self.file_downloader.download_case_export(
                case_id=case_id, destination=export_path
            )

        # Stage 6: final validation
        manifest = self.validator.validate(
            case_id=case_id,
            case_directory=case_directory,
            extracted_directory=extracted_directory,
            extraction_policy=extraction_policy,
        )
        print("=" * 50)
        print(f"Case {case_id} finished with status: {manifest['status']}")
        return manifest
