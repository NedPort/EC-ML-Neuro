"""Batch acquisition-only audit for NHTSA CISS packages (Paper 1)."""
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
    parser.add_argument("--data-root", default=os.getenv("CISS_DATA_ROOT", "data"))
    parser.add_argument("--case-id", type=int, default=None)
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    root = Path(args.data_root).expanduser().resolve()
    raw = root / "raw"
    if not raw.is_dir():
        parser.error(f"Raw case directory does not exist: {raw}")
    if args.case_id is not None:
        case_ids = [args.case_id]
    else:
        case_ids = sorted(int(p.name) for p in raw.iterdir() if p.is_dir() and p.name.isdigit())
    if args.limit is not None:
        if args.limit < 1:
            parser.error("--limit must be positive")
        case_ids = case_ids[:args.limit]
    if not case_ids:
        parser.error("No cases found")
    auditor = AcquisitionAuditor(root)
    results = []
    for i, case_id in enumerate(case_ids, 1):
        try:
            report = auditor.audit_case(case_id)
            results.append({"case_id": case_id, "run_status": "completed", "status": report["status"],
                            "error_count": len(report["errors"]), "warning_count": len(report["warnings"]),
                            "registered_assets": report["assets"]["registered"], "verified_assets": report["assets"]["verified"],
                            "local_cdrx_files": report["cdrx"]["local_file_count"]})
            print(f"[{i}/{len(case_ids)}] {case_id}: {report['status']} | errors={len(report['errors'])} warnings={len(report['warnings'])}")
        except Exception as exc:
            results.append({"case_id": case_id, "run_status": "failed", "status": "audit_execution_failed", "error": str(exc)})
            print(f"[{i}/{len(case_ids)}] {case_id}: execution failed: {exc}")
    summary = {"schema_version": "1.0", "created_at": datetime.now(timezone.utc).isoformat(),
               "audit_type": "ciss_acquisition", "case_count": len(case_ids),
               "execution_failed": sum(r["run_status"] == "failed" for r in results),
               "status_counts": dict(Counter(r["status"] for r in results)), "results": results}
    target = root / "processed" / "acquisition_audit_batch_summary.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"Summary: {target}")
    if any(r["status"] in ("audit_failed", "audit_execution_failed") for r in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
