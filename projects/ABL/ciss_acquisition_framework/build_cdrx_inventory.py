from __future__ import annotations

import argparse
import csv
import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent

DEFAULT_DATA_ROOT = Path(
    os.getenv(
        "CISS_DATA_ROOT",
        str(PROJECT_ROOT / "data"),
    )
).expanduser().resolve()

INVENTORY_SCHEMA_VERSION = "1.1"

VEHICLE_DIRECTORY_PATTERN = re.compile(
    r"^Vehicle\s+(\d+)$",
    re.IGNORECASE,
)

FIELDNAMES = [
    "case_id",
    "vehicle_number",
    "vehicle_id",
    "cdrx_filename",
    "cdrx_source_path",
    "vehicle_directory",
    "planned_export_directory",
    "planned_pdf_path",
    "planned_csv_path",
    "pdf_exists",
    "csv_exists",
    "cdr_export_status",
]


def resolve_path(value: str | Path) -> Path:
    """Resolve user-supplied paths from the current directory."""
    return Path(value).expanduser().resolve()


def portable_path(path: Path) -> str:
    """Use project-relative paths when possible."""
    path = path.resolve()

    try:
        return str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def export_status(
    pdf_exists: bool,
    csv_exists: bool,
) -> str:
    """Classify export availability based on existing files."""
    if pdf_exists and csv_exists:
        return "pdf_and_csv_available"

    if pdf_exists:
        return "pdf_only_available"

    if csv_exists:
        return "csv_only_available"

    return "needs_cdr_export"


def find_export_file(
    export_directory: Path,
    stem: str,
    extension: str,
) -> Path | None:
    """
    Find an existing export with case-insensitive extension
    matching, while preserving the actual filename.
    """
    if not export_directory.is_dir():
        return None

    matches = sorted(
        (
            path
            for path in export_directory.iterdir()
            if path.is_file()
            and path.stem.casefold() == stem.casefold()
            and path.suffix.casefold() == extension.casefold()
        ),
        key=lambda path: path.name.casefold(),
    )

    return matches[0] if matches else None


def scan_cdrx_files(
    temp_root: Path,
    export_subdirectory: str,
) -> list[dict[str, object]]:
    """Discover CDRX files and assess existing exports."""
    rows: list[dict[str, object]] = []

    for case_directory in sorted(temp_root.iterdir()):
        if not case_directory.is_dir():
            continue

        if not case_directory.name.isdigit():
            continue

        case_id = int(case_directory.name)

        docs_directory = (
            case_directory / "extracted" / "Docs"
        )

        if not docs_directory.is_dir():
            continue

        for vehicle_directory in sorted(
            docs_directory.iterdir()
        ):
            if not vehicle_directory.is_dir():
                continue

            match = VEHICLE_DIRECTORY_PATTERN.fullmatch(
                vehicle_directory.name
            )

            if match is None:
                continue

            vehicle_number = int(match.group(1))

            cdrx_files = sorted(
                (
                    path
                    for path in vehicle_directory.rglob("*")
                    if path.is_file()
                    and path.suffix.casefold() == ".cdrx"
                ),
                key=lambda path: str(path).casefold(),
            )

            for cdrx_file in cdrx_files:
                export_directory = (
                    cdrx_file.parent / export_subdirectory
                )

                expected_pdf = (
                    export_directory
                    / f"{cdrx_file.stem}.PDF"
                )

                expected_csv = (
                    export_directory
                    / f"{cdrx_file.stem}.CSV"
                )

                existing_pdf = find_export_file(
                    export_directory,
                    cdrx_file.stem,
                    ".pdf",
                )

                existing_csv = find_export_file(
                    export_directory,
                    cdrx_file.stem,
                    ".csv",
                )

                pdf_exists = existing_pdf is not None
                csv_exists = existing_csv is not None

                rows.append(
                    {
                        "case_id": case_id,
                        "vehicle_number": vehicle_number,
                        "vehicle_id": (
                            f"{case_id}-V{vehicle_number}"
                        ),
                        "cdrx_filename": cdrx_file.name,
                        "cdrx_source_path": portable_path(
                            cdrx_file
                        ),
                        "vehicle_directory": portable_path(
                            vehicle_directory
                        ),
                        "planned_export_directory": portable_path(
                            export_directory
                        ),
                        "planned_pdf_path": portable_path(
                            existing_pdf or expected_pdf
                        ),
                        "planned_csv_path": portable_path(
                            existing_csv or expected_csv
                        ),
                        "pdf_exists": pdf_exists,
                        "csv_exists": csv_exists,
                        "cdr_export_status": export_status(
                            pdf_exists,
                            csv_exists,
                        ),
                    }
                )

    return rows


def write_inventory(
    rows: list[dict[str, object]],
    output_directory: Path,
    temp_root: Path,
    export_subdirectory: str,
    scan_total: int | None = None,
    limit: int | None = None,
) -> tuple[Path, Path]:
    """Write the inventory CSV and metadata JSON."""
    output_directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    csv_path = (
        output_directory / "cdrx_file_inventory.csv"
    )

    with csv_path.open(
        "w",
        newline="",
        encoding="utf-8",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=FIELDNAMES,
        )
        writer.writeheader()
        writer.writerows(rows)

    status_counts = Counter(
        str(row["cdr_export_status"])
        for row in rows
    )

    case_ids = sorted(
        {int(row["case_id"]) for row in rows}
    )

    metadata = {
        "inventory_name": "cdrx_file_inventory",
        "schema_version": INVENTORY_SCHEMA_VERSION,
        "created_at_utc": datetime.now(
            timezone.utc
        ).isoformat(),
        "source_root": str(temp_root),
        "output_directory": str(output_directory),
        "export_subdirectory": export_subdirectory,
        "scan_rule": (
            "<source_root>/<case_id>/extracted/"
            "Docs/Vehicle */**/*.cdrx"
        ),
        "cdrx_file_count": len(rows),
        "total_cdrx_files_discovered": scan_total if scan_total is not None else len(rows),
        "selection_limit": limit,
        "is_partial_inventory": limit is not None,
        "case_count_with_cdrx": len(case_ids),
        "case_ids_with_cdrx": case_ids,
        "export_status_counts": dict(status_counts),
        "csv_inventory": str(csv_path),
        "bosch_license_required": False,
        "note": (
            "This inventory only discovers files and "
            "checks export availability. It does not "
            "open or decode proprietary CDRX files."
        ),
    }

    json_path = (
        output_directory
        / "cdrx_file_inventory_metadata.json"
    )

    with json_path.open(
        "w",
        encoding="utf-8",
    ) as file:
        json.dump(
            metadata,
            file,
            indent=2,
        )

    return csv_path, json_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Build a license-independent inventory "
            "of locally available CDRX files."
        )
    )

    parser.add_argument(
        "--data-root",
        type=Path,
        default=DEFAULT_DATA_ROOT,
        help="Root directory containing temp/.",
    )

    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help=(
            "Inventory output directory. Defaults to "
            "<data-root>/processed/edr."
        ),
    )

    parser.add_argument(
        "--export-subdir",
        default="cdr_exports",
        help="Subdirectory containing PDF/CSV exports.",
    )

    parser.add_argument(
        "--limit", type=int, default=None,
        help="Include only the first N CDRX files in deterministic scan order. "
             "By default, limited inventories use a separate output directory.",
    )

    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")

    data_root = resolve_path(args.data_root)
    temp_root = data_root / "temp"

    full_inventory_directory = (data_root / "processed" / "edr").resolve()
    output_directory = (
        resolve_path(args.output_dir)
        if args.output_dir is not None
        else (full_inventory_directory / "inventory_samples" / f"limit_{args.limit}"
              if args.limit is not None else full_inventory_directory)
    )
    if args.limit is not None and output_directory.resolve() == full_inventory_directory:
        parser.error(
            "A limited inventory cannot overwrite the default full inventory. "
            "Choose another --output-dir or omit --limit."
        )

    export_subdirectory = args.export_subdir.strip()

    if (
        not export_subdirectory
        or export_subdirectory in {".", ".."}
        or Path(export_subdirectory).is_absolute()
        or len(Path(export_subdirectory).parts) != 1
        or "/" in export_subdirectory
        or "\\" in export_subdirectory
    ):
        parser.error(
            "--export-subdir must be a single "
            "directory name."
        )

    if not temp_root.is_dir():
        raise FileNotFoundError(
            f"Downloaded-case directory not found: "
            f"{temp_root}"
        )

    rows = scan_cdrx_files(
        temp_root=temp_root,
        export_subdirectory=export_subdirectory,
    )

    scan_total = len(rows)
    if args.limit is not None:
        rows = rows[:args.limit]

    csv_path, json_path = write_inventory(
        rows=rows,
        output_directory=output_directory,
        temp_root=temp_root,
        export_subdirectory=export_subdirectory,
        scan_total=scan_total,
        limit=args.limit,
    )

    status_counts = Counter(
        str(row["cdr_export_status"])
        for row in rows
    )

    case_count = len(
        {int(row["case_id"]) for row in rows}
    )

    print("CDRX inventory completed.")
    print(f"CDRX files discovered: {scan_total}")
    print(f"CDRX files included in inventory: {len(rows)}")
    if args.limit is not None:
        print("Partial inventory: yes (full inventory preserved)")
    print(
        "Cases containing CDRX files: "
        f"{case_count}"
    )
    print(f"CSV: {csv_path}")
    print(f"Metadata: {json_path}")
    print("Status counts:")

    for status, count in sorted(
        status_counts.items()
    ):
        print(f"  {status}: {count}")


if __name__ == "__main__":
    main()
