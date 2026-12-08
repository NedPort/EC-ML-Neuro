
"""Batch acquisition-integrity audit for NHTSA CISS packages (Paper 1)."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from src.audit.acquisition_auditor import AcquisitionAuditor


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument(
        "--data-root",
        default=os.getenv("CISS_DATA_ROOT", "data"),
    )
    parser.add_argument("--case-id", type=int, default=None)
    parser.add_argument("--case-ids", type=int, nargs="+", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--output", default=None)

    args = parser.parse_args()

    if args.case_id is not None and args.case_ids is not None:
        parser.error("Use either --case-id or --case-ids")

    root = Path(args.data_root).expanduser().resolve()
    raw = root / "raw"

    if not raw.is_dir():
        parser.error(f"Raw directory does not exist: {raw}")

    if args.case_id is not None:
        case_ids = [args.case_id]
    elif args.case_ids is not None:
        case_ids = list(dict.fromkeys(args.case_ids))
    else:
        case_ids = sorted(
            int(path.name)
            for path in raw.iterdir()
            if path.is_dir() and path.name.isdigit()
        )

    if args.limit is not None:
        if args.limit < 1:
            parser.error("--limit must be positive")
        case_ids = case_ids[:args.limit]

    if not case_ids:
        parser.error("No cases selected")

    auditor = AcquisitionAuditor(root)
    results = []

    for index, case_id in enumerate(case_ids, 1):
        try:
            report = auditor.audit_case(case_id)

            acquisition = report.get("acquisition", {})
            assets = report["assets"]

            result = {
                "case_id": case_id,
                "run_status": "completed",
                "status": report["status"],
                "error_count": len(report["errors"]),
                "warning_count": len(report["warnings"]),
                "export_warning_count": len(
                    report.get("export_warnings", [])
                ),
                "registered_assets": assets["registered"],
                "verified_assets": assets["verified"],
                "local_cdrx_files": report["cdrx"]["local_file_count"],
                "metadata_only": acquisition.get("metadata_only"),
                "extraction_policy": acquisition.get(
                    "extraction_policy"
                ),
                "archive_file_set_check": acquisition.get(
                    "archive_file_set_check"
                ),
                "audit_limitation_count": len(
                    report.get("audit_limitations", [])
                ),
            }

            results.append(result)

            print(
                f"[{index}/{len(case_ids)}] {case_id}: "
                f"{report['status']} | "
                f"assets={assets['verified']}/{assets['registered']} | "
                f"errors={len(report['errors'])} | "
                f"warnings={len(report['warnings'])} | "
                f"export_warnings={len(report.get('export_warnings', []))}"
            )

        except Exception as exc:
            result = {
                "case_id": case_id,
                "run_status": "failed",
                "status": "audit_execution_failed",
                "error": f"{type(exc).__name__}: {exc}",
            }

            results.append(result)
            print(
                f"[{index}/{len(case_ids)}] {case_id}: "
                f"execution failed: {exc}"
            )

    completed = [
        result for result in results
        if result["run_status"] == "completed"
    ]

    summary = {
        "schema_version": "2.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "audit_type": "ciss_acquisition",
        "case_count": len(case_ids),
        "execution_failed": sum(
            result["run_status"] == "failed"
            for result in results
        ),
        "status_counts": dict(
            Counter(result["status"] for result in results)
        ),
        "policy_counts": dict(
            Counter(
                result["extraction_policy"] or "unknown"
                for result in completed
            )
        ),
        "metadata_only_count": sum(
            result["metadata_only"] is True
            for result in completed
        ),
        "total_registered_assets": sum(
            result["registered_assets"] for result in completed
        ),
        "total_verified_assets": sum(
            result["verified_assets"] for result in completed
        ),
        "total_acquisition_errors": sum(
            result["error_count"] for result in completed
        ),
        "total_export_warnings": sum(
            result["export_warning_count"] for result in completed
        ),
        "results": results,
    }

    target = (
        Path(args.output).expanduser().resolve()
        if args.output
        else root / "processed" / "acquisition_audit_batch_summary.json"
    )

    target.parent.mkdir(parents=True, exist_ok=True)
    pending = target.with_suffix(target.suffix + ".part")
    pending.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    pending.replace(target)

    print()
    print("Batch audit complete")
    print(f"Cases: {summary['case_count']}")
    print(f"Status counts: {summary['status_counts']}")
    print(
        f"Verified assets: {summary['total_verified_assets']}/"
        f"{summary['total_registered_assets']}"
    )
    print(f"Acquisition errors: {summary['total_acquisition_errors']}")
    print(f"Bosch export warnings: {summary['total_export_warnings']}")
    print(f"Summary: {target}")

    if any(
        result["status"] in ("audit_failed", "audit_execution_failed")
        for result in results
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
