from __future__ import annotations

import argparse
import csv
import time
import win32clipboard
from collections import Counter
from datetime import datetime, timezone
import os
from pathlib import Path

from pywinauto import Application, Desktop


PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_DATA_ROOT = Path(
    os.getenv("CISS_DATA_ROOT", str(PROJECT_ROOT / "data"))
).expanduser().resolve()
DEFAULT_BOSCH_EXE = Path(
    os.getenv(
        "BOSCH_CDR_EXE",
        r"C:\Program Files (x86)\Bosch\Crash Data Retrieval\CDR.EXE",
    )
).expanduser()
BOSCH_WEBSITE = "https://cdr.boschdiagnostics.com/"
BOSCH_DISTRIBUTORS = "https://cdr.boschdiagnostics.com/cdr/cdr-distributors"


def resolve_inventory_path(raw: str, data_root: Path) -> Path:
    """Resolve inventory paths written relative to the project directory."""
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path.resolve()
    return (PROJECT_ROOT / path).resolve()


def existing_export(path: Path) -> Path | None:
    """Find an export, allowing case-insensitive file extension variants."""
    if not path.parent.is_dir():
        return None
    for candidate in path.parent.iterdir():
        if (candidate.is_file()
                and candidate.name.casefold() == path.name.casefold()):
            return candidate
    return None


def copy_to_clipboard(text: str) -> None:
    for _ in range(5):
        try:
            win32clipboard.OpenClipboard()

            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText(text)
            finally:
                win32clipboard.CloseClipboard()

            return

        except Exception:
            time.sleep(0.5)

    raise RuntimeError("Could not access the Windows clipboard.")


def dismiss_report_generation_error() -> str | None:
    """Dismiss Bosch's internal report-generation failure dialog."""

    dialog = Desktop(backend="uia").window(
        title="GenerateReportAutomated"
    )

    if not dialog.exists(timeout=0.1):
        return None

    try:
        dialog.set_focus()

        ok_button = dialog.child_window(
            title="OK",
            control_type="Button",
        )

        if ok_button.exists(timeout=1):
            ok_button.click_input()
        else:
            dialog.type_keys("{ENTER}")

        time.sleep(0.5)

    except Exception as error:
        return (
            "Bosch CDR report-generation error dialog appeared, "
            f"but could not be dismissed: {type(error).__name__}: {error}"
        )

    return (
        "Bosch CDR report-generation error: "
        "GenerateReportAutomated, Error 91 "
        "(Object variable or With block variable not set)."
    )


def raise_if_report_generation_error() -> None:
    error_message = dismiss_report_generation_error()

    if error_message is not None:
        raise RuntimeError(error_message)


def wait_for_completed_file(
    file_path: Path,
    timeout_seconds: float = 45,
    poll_seconds: float = 0.5,
) -> bool:
    """Wait until a non-empty output file has a stable size."""

    deadline = time.monotonic() + timeout_seconds
    previous_size = -1
    stable_checks = 0

    while time.monotonic() < deadline:
        raise_if_report_generation_error()

        if file_path.is_file():
            current_size = file_path.stat().st_size

            if current_size > 0 and current_size == previous_size:
                stable_checks += 1

                if stable_checks >= 2:
                    return True
            else:
                stable_checks = 0
                previous_size = current_size

        time.sleep(poll_seconds)

    return False


def get_main_window(app: Application):
    main_window = app.window(
        title_re=r".*Crash Data Retrieval.*"
    )

    main_window.wait("visible", timeout=30)
    main_window.set_focus()

    return main_window


def navigate_top_address_bar(
    dialog,
    folder_path: Path,
) -> None:
    """Navigate using the dialog's top address bar."""

    copy_to_clipboard(str(folder_path))

    dialog.set_focus()
    dialog.type_keys("^l")
    time.sleep(0.4)

    dialog.type_keys("^v")
    time.sleep(0.4)

    dialog.type_keys("{ENTER}")
    time.sleep(1.5)


def get_file_name_box(dialog):
    file_name_combo = dialog.child_window(
        auto_id="1148",
        control_type="ComboBox",
    )

    return file_name_combo.child_window(
        control_type="Edit",
    )


def open_cdrx_report(
    app: Application,
    cdrx_file: Path,
) -> None:
    main_window = get_main_window(app)
    raise_if_report_generation_error()

    main_window.type_keys("^o")
    time.sleep(2)

    open_dialog = Desktop(backend="uia").window(
        title="OPEN CDR FILE"
    )

    open_dialog.wait("visible", timeout=15)
    open_dialog.set_focus()

    navigate_top_address_bar(
        dialog=open_dialog,
        folder_path=cdrx_file.parent,
    )

    file_name_box = get_file_name_box(open_dialog)
    file_name_box.set_edit_text(cdrx_file.name)
    file_name_box.set_focus()
    file_name_box.type_keys("{ENTER}")

    # Allow Bosch CDR time to load the selected CDRX.
    time.sleep(5)
    raise_if_report_generation_error()


def wait_for_export_dialog_or_bosch_error(
    dialog_title_pattern: str,
    timeout_seconds: float = 20,
):
    deadline = time.monotonic() + timeout_seconds

    while time.monotonic() < deadline:
        cdr_error = dismiss_report_generation_error()

        if cdr_error is not None:
            raise RuntimeError(cdr_error)

        for backend in ("win32", "uia"):
            try:
                save_dialog = Desktop(backend=backend).window(
                    title_re=dialog_title_pattern
                )

                if save_dialog.exists(timeout=0.2):
                    save_dialog.wait("visible", timeout=2)
                    save_dialog.set_focus()
                    return save_dialog

            except Exception:
                continue

        time.sleep(0.3)

    raise TimeoutError(
        f"Timed out waiting for export dialog: "
        f"{dialog_title_pattern}"
    )


def open_export_dialog(
    main_window,
    menu_down_count: int,
    dialog_title_pattern: str,
):
    main_window.set_focus()
    main_window.type_keys("%f")
    time.sleep(0.4)

    main_window.type_keys(
        f"{{DOWN {menu_down_count}}}"
    )
    main_window.type_keys("{ENTER}")

    return wait_for_export_dialog_or_bosch_error(
        dialog_title_pattern=dialog_title_pattern,
    )


def cancel_overwrite_confirmation() -> bool:
    """Click No if Bosch asks to overwrite an existing export."""

    confirmation_titles = [
        r"(?i)^pdf write$",
        r"(?i)^confirm save as$",
    ]

    for title_pattern in confirmation_titles:
        dialog = Desktop(backend="uia").window(
            title_re=title_pattern
        )

        if not dialog.exists(timeout=0.5):
            continue

        try:
            dialog.set_focus()

            no_button = dialog.child_window(
                title="No",
                control_type="Button",
            )

            if no_button.exists(timeout=1):
                no_button.click_input()
            else:
                dialog.type_keys("{ESC}")

            time.sleep(1)
            return True

        except Exception:
            dialog.type_keys("{ESC}")
            time.sleep(1)
            return True

    return False


def save_to_export_directory(
    save_dialog,
    export_directory: Path,
) -> bool:
    """Navigate to cdr_exports and save using Bosch's native filename."""

    navigate_top_address_bar(
        dialog=save_dialog,
        folder_path=export_directory,
    )

    save_dialog.type_keys("%s")
    time.sleep(1)

    return cancel_overwrite_confirmation()


def save_report_as_pdf(
    app: Application,
    pdf_file: Path,
) -> str:
    if existing_export(pdf_file):
        return "already_present"

    pdf_file.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    main_window = get_main_window(app)

    # File -> Save CDR Report as PDF.
    save_dialog = open_export_dialog(
        main_window=main_window,
        menu_down_count=6,
        dialog_title_pattern=r"(?i)^save report$",
    )

    if save_to_export_directory(
        save_dialog=save_dialog,
        export_directory=pdf_file.parent,
    ):
        return "already_present_not_overwritten"

    if wait_for_completed_file(pdf_file):
        return "exported"

    return "not_created"


class CSVAutomationError(RuntimeError):
    """CSV export could not be completed by GUI automation."""


def csv_menu_enabled(main_window) -> bool | None:
    """Inspect the Bosch File menu; return None when state is inconclusive.

    Do not infer unsupported CSV from a dialog timeout. The existing
    keyboard export sequence remains authoritative when inspection fails.
    """
    try:
        main_window.set_focus()
        main_window.type_keys("%f")
        time.sleep(0.4)
        candidates = []
        for menu in Desktop(backend="uia").windows(control_type="Menu"):
            try:
                for item in menu.descendants(control_type="MenuItem"):
                    name = item.window_text().lower()
                    if "csv" in name and ("save" in name or "export" in name):
                        candidates.append(item)
            except Exception:
                continue
        if len(candidates) == 1:
            return bool(candidates[0].is_enabled())
    except Exception:
        pass
    finally:
        try:
            main_window.type_keys("{ESC}")
        except Exception:
            pass
    return None


def save_report_as_csv(
    app: Application,
    csv_file: Path,
) -> str:
    if existing_export(csv_file):
        return "already_present"

    csv_file.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    main_window = get_main_window(app)

    # A disabled CSV menu item is direct evidence of unavailability.
    enabled = csv_menu_enabled(main_window)
    if enabled is False:
        return "csv_unavailable"

    # Preserve the previously tested Bosch keyboard navigation.
    try:
        save_dialog = open_export_dialog(
            main_window=main_window,
            menu_down_count=8,
            dialog_title_pattern=r"(?i)^save as csv file$",
        )
    except TimeoutError as error:
        raise CSVAutomationError(str(error)) from error

    if save_to_export_directory(
        save_dialog=save_dialog,
        export_directory=csv_file.parent,
    ):
        return "already_present_not_overwritten"

    if wait_for_completed_file(csv_file):
        return "exported"

    return "csv_automation_failed"


def close_cdr(app: Application) -> None:
    try:
        for backend in ("win32", "uia"):
            for title_pattern in (
                r"(?i)^save report$",
                r"(?i)^save as csv file$",
                r"(?i)^open cdr file$",
            ):
                dialog = Desktop(backend=backend).window(
                    title_re=title_pattern
                )

                if dialog.exists(timeout=0.2):
                    dialog.set_focus()
                    dialog.type_keys("{ESC}")
                    time.sleep(0.5)

        dismiss_report_generation_error()

        main_window = get_main_window(app)
        main_window.type_keys("%{F4}")
        time.sleep(1)

        app.kill()

    except Exception:
        try:
            app.kill()
        except Exception:
            pass

def write_attempt_log(
    case_id: int,
    vehicle_number: int,
    cdrx_file: Path,
    pdf_file: Path,
    csv_file: Path,
    pdf_status: str,
    csv_status: str,
    error_message: str,
    attempt_log_file: Path,
) -> None:
    attempt_log_file.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    row = {
        "attempted_at_utc": datetime.now(
            timezone.utc
        ).isoformat(),
        "case_id": case_id,
        "vehicle_number": vehicle_number,
        "cdrx_source_path": str(cdrx_file),
        "pdf_export_path": str(pdf_file),
        "pdf_export_status": pdf_status,
        "csv_export_path": str(csv_file),
        "csv_export_status": csv_status,
        "error_message": error_message,
    }

    write_header = not attempt_log_file.exists()

    with attempt_log_file.open(
        "a",
        newline="",
        encoding="utf-8",
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=row.keys(),
        )

        if write_header:
            writer.writeheader()

        writer.writerow(row)


def export_one_cdrx(
    case_id: int,
    vehicle_number: int,
    cdrx_file: Path,
    cdr_exe: Path,
    attempt_log_file: Path,
    export_subdir: str,
) -> dict[str, str]:
    export_directory = cdrx_file.parent / export_subdir

    pdf_file = export_directory / f"{cdrx_file.stem}.PDF"
    csv_file = export_directory / f"{cdrx_file.stem}.CSV"

    if existing_export(pdf_file) and existing_export(csv_file):
        return {
            "pdf_status": "already_present",
            "csv_status": "already_present",
            "error_message": "",
        }

    pdf_status = "not_attempted"
    csv_status = "not_attempted"
    error_message = ""
    app = None

    try:
        app = Application(backend="uia").start(
            cmd_line=f'"{cdr_exe}"'
        )

        open_cdrx_report(
            app=app,
            cdrx_file=cdrx_file,
        )

        pdf_status = save_report_as_pdf(
            app=app,
            pdf_file=pdf_file,
        )

        if pdf_status in {
            "exported",
            "already_present",
            "already_present_not_overwritten",
        }:
            csv_status = save_report_as_csv(
                app=app,
                csv_file=csv_file,
            )
        else:
            csv_status = "not_attempted_pdf_not_available"

    except Exception as error:
        error_message = (
            f"{type(error).__name__}: {error}"
        )

        if pdf_status == "not_attempted":
            pdf_status = "failed"

        if csv_status == "not_attempted":
            csv_status = (
                "csv_automation_failed"
                if isinstance(error, CSVAutomationError)
                else "not_attempted_due_to_error"
            )

    finally:
        write_attempt_log(
            case_id=case_id,
            vehicle_number=vehicle_number,
            cdrx_file=cdrx_file,
            pdf_file=pdf_file,
            csv_file=csv_file,
            pdf_status=pdf_status,
            csv_status=csv_status,
            error_message=error_message,
            attempt_log_file=attempt_log_file,
        )

        if app is not None:
            close_cdr(app)

    return {
        "pdf_status": pdf_status,
        "csv_status": csv_status,
        "error_message": error_message,
    }


MANUAL_CSV_FIELDS = (
    "recorded_at_utc", "case_id", "vehicle_number", "cdrx_source_path",
    "csv_availability", "evidence_source", "note",
)


def read_manual_csv_disabled(path: Path) -> dict[str, dict[str, str]]:
    """Read manually confirmed limitations, keyed by resolved CDRX path.

    Evidence is user-entered, not an automated Bosch capability claim.
    """
    if not path.is_file():
        return {}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not {"cdrx_source_path", "csv_availability"}.issubset(reader.fieldnames or []):
            raise ValueError(f"Invalid manual CSV evidence schema: {path}")
        evidence = {}
        for row in reader:
            source = row.get("cdrx_source_path", "").strip()
            if not source:
                continue
            key = str(Path(source).expanduser().resolve()).casefold()
            # Later entries supersede earlier ones, allowing corrections.
            evidence[key] = row
    return evidence


def record_manual_csv_disabled(
    evidence_file: Path, case_id: int, vehicle_number: int,
    cdrx_file: Path, note: str,
) -> None:
    """Append a user's direct Bosch GUI observation to an audit file."""
    evidence_file.parent.mkdir(parents=True, exist_ok=True)
    if evidence_file.exists():
        # Validate existing schema before appending.
        read_manual_csv_disabled(evidence_file)
        with evidence_file.open(newline="", encoding="utf-8-sig") as handle:
            columns = csv.DictReader(handle).fieldnames
        if columns != list(MANUAL_CSV_FIELDS):
            raise ValueError(f"Unexpected manual evidence columns: {columns}")
    row = {
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "case_id": case_id,
        "vehicle_number": vehicle_number,
        "cdrx_source_path": str(cdrx_file.resolve()),
        "csv_availability": "disabled_in_bosch_gui",
        "evidence_source": "manual_gui_observation",
        "note": note,
    }
    with evidence_file.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=MANUAL_CSV_FIELDS)
        if handle.tell() == 0:
            writer.writeheader()
        writer.writerow(row)


def load_pending_inventory_rows(
    inventory_file: Path,
    export_subdir: str,
    retry_pdf_only: bool,
    case_id: int | None = None,
    vehicle_number: int | None = None,
    manual_csv_disabled: dict[str, dict[str, str]] | None = None,
    override_manual_csv_disabled: bool = False,
) -> tuple[list[dict[str, str]], int]:
    """Select pending records; never silently retry PDF-only reports."""
    with inventory_file.open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))

    pending_rows = []
    missing_sources = 0
    manual_csv_disabled = manual_csv_disabled or {}
    for row in rows:
        if case_id is not None and int(row["case_id"]) != case_id:
            continue
        if (vehicle_number is not None
                and int(row["vehicle_number"]) != vehicle_number):
            continue
        cdrx_file = resolve_inventory_path(row["cdrx_source_path"],
                                           inventory_file.parent)
        if not cdrx_file.is_file():
            missing_sources += 1
            continue

        export_directory = cdrx_file.parent / export_subdir
        pdf_file = export_directory / f"{cdrx_file.stem}.PDF"
        csv_file = export_directory / f"{cdrx_file.stem}.CSV"
        pdf_present = existing_export(pdf_file) is not None
        csv_present = existing_export(csv_file) is not None

        if pdf_present and csv_present:
            continue
        # Only skip a manually confirmed disabled CSV when PDF is already present.
        # Missing PDFs still need their PDF export, regardless of CSV evidence.
        if (pdf_present and not csv_present
                and str(cdrx_file.resolve()).casefold() in manual_csv_disabled
                and not override_manual_csv_disabled):
            continue
        if pdf_present and not csv_present and not retry_pdf_only:
            continue

        row["cdrx_source_path"] = str(cdrx_file)
        pending_rows.append(row)

    return pending_rows, missing_sources


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export CDRX files using an independently licensed Bosch CDR installation."
    )
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--case-id", type=int, default=None,
                        help="Only process this CISS case ID.")
    parser.add_argument("--vehicle-number", type=int, default=None,
                        help="Only process this vehicle number (requires --case-id).")
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)
    parser.add_argument("--inventory", type=Path, default=None)
    parser.add_argument("--attempt-log", type=Path, default=None)
    parser.add_argument("--bosch-exe", type=Path, default=DEFAULT_BOSCH_EXE)
    parser.add_argument("--manual-csv-status-file", type=Path, default=None,
                        help="CSV of manually verified Bosch CSV availability (default: data/processed/edr/cdr_csv_manual_evidence.csv).")
    parser.add_argument("--record-csv-disabled", action="store_true",
                        help="Record your manual observation that Bosch's CSV command is disabled; requires --case-id and --vehicle-number. Does not launch Bosch.")
    parser.add_argument("--manual-note", default="CSV export menu command disabled when report opened in Bosch CDR.",
                        help="Evidence note used with --record-csv-disabled.")
    parser.add_argument("--override-manual-csv-disabled", action="store_true",
                        help="Explicitly retry a manually confirmed disabled CSV (requires --retry-pdf-only).")
    parser.add_argument("--export-subdir", default="cdr_exports")
    parser.add_argument(
        "--retry-pdf-only", action="store_true",
        help="Explicitly retry CSV for files with PDF but no CSV."
    )
    parser.add_argument(
        "--acknowledge-license", action="store_true",
        help="Confirm you are authorized to use your own Bosch CDR installation."
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="List eligible CDRX files without launching Bosch or exporting."
    )
    arguments = parser.parse_args()

    if arguments.limit < 1:
        parser.error("--limit must be at least 1")
    if arguments.case_id is not None and arguments.case_id < 0:
        parser.error("--case-id must be nonnegative")
    if arguments.vehicle_number is not None:
        if arguments.case_id is None:
            parser.error("--vehicle-number requires --case-id")
        if arguments.vehicle_number < 1:
            parser.error("--vehicle-number must be at least 1")
    if arguments.record_csv_disabled and (arguments.case_id is None or arguments.vehicle_number is None):
        parser.error("--record-csv-disabled requires --case-id and --vehicle-number")
    if arguments.record_csv_disabled and arguments.dry_run:
        parser.error("--record-csv-disabled cannot be combined with --dry-run")
    if arguments.override_manual_csv_disabled and not arguments.retry_pdf_only:
        parser.error("--override-manual-csv-disabled requires --retry-pdf-only")
    subdir = arguments.export_subdir.strip()
    if (not subdir or subdir in {".", ".."}
            or Path(subdir).is_absolute()
            or len(Path(subdir).parts) != 1
            or "/" in subdir or "\\" in subdir):
        parser.error("--export-subdir must be one directory name")

    data_root = arguments.data_root.expanduser().resolve()
    inventory_file = (
        arguments.inventory.expanduser().resolve()
        if arguments.inventory is not None
        else data_root / "processed" / "edr" / "cdrx_file_inventory.csv"
    )
    attempt_log_file = (
        arguments.attempt_log.expanduser().resolve()
        if arguments.attempt_log is not None
        else data_root / "processed" / "edr" / "cdr_export_attempts.csv"
    )
    manual_csv_status_file = (
        arguments.manual_csv_status_file.expanduser().resolve()
        if arguments.manual_csv_status_file is not None
        else data_root / "processed" / "edr" / "cdr_csv_manual_evidence.csv"
    )
    cdr_exe = arguments.bosch_exe.expanduser().resolve()

    if not inventory_file.is_file():
        parser.error(f"Inventory not found: {inventory_file}")

    if arguments.record_csv_disabled:
        with inventory_file.open(newline="", encoding="utf-8-sig") as handle:
            matches = [row for row in csv.DictReader(handle)
                       if int(row["case_id"]) == arguments.case_id
                       and int(row["vehicle_number"]) == arguments.vehicle_number]
        if len(matches) != 1:
            parser.error(f"Expected exactly one inventory record for case {arguments.case_id}, "
                         f"vehicle {arguments.vehicle_number}; found {len(matches)}")
        cdrx_file = resolve_inventory_path(matches[0]["cdrx_source_path"], data_root)
        if not cdrx_file.is_file():
            parser.error(f"CDRX source not found: {cdrx_file}")
        csv_file = cdrx_file.parent / subdir / f"{cdrx_file.stem}.CSV"
        if existing_export(csv_file):
            parser.error("CSV already exists for this report; refusing to mark it disabled")
        record_manual_csv_disabled(
            manual_csv_status_file, arguments.case_id, arguments.vehicle_number,
            cdrx_file, arguments.manual_note,
        )
        print(f"Recorded manual observation: CSV command disabled for case {arguments.case_id}, "
              f"vehicle {arguments.vehicle_number}")
        print(f"Evidence file: {manual_csv_status_file}")
        print("Bosch was not launched. This is user-supplied evidence, not automated detection.")
        return

    try:
        manual_csv_disabled = read_manual_csv_disabled(manual_csv_status_file)
    except ValueError as error:
        parser.error(str(error))
    if manual_csv_disabled:
        print(f"Loaded {len(manual_csv_disabled)} manual CSV availability record(s): "
              f"{manual_csv_status_file}")
    if arguments.override_manual_csv_disabled:
        print("Manual CSV-disabled skip overridden for this run.")

    pending_rows, missing_sources = load_pending_inventory_rows(
        inventory_file, subdir, arguments.retry_pdf_only,
        case_id=arguments.case_id,
        vehicle_number=arguments.vehicle_number,
        manual_csv_disabled=manual_csv_disabled,
        override_manual_csv_disabled=arguments.override_manual_csv_disabled,
    )
    if missing_sources:
        print(f"Warning: {missing_sources} inventory source file(s) were not found.")
    if not pending_rows:
        print("No eligible pending CDRX files were found.")
        print("Use --retry-pdf-only to explicitly retry unclassified PDF-only records.")
        print("Manually confirmed disabled CSV records are skipped unless "
              "--retry-pdf-only --override-manual-csv-disabled are both supplied.")
        if arguments.case_id is not None:
            print("Check the case/vehicle filter and inventory if unexpected.")
        return

    selected_rows = pending_rows[:arguments.limit]
    print(f"Pending eligible CDRX files: {len(pending_rows)}")
    print(f"Selected for this run: {len(selected_rows)}")
    for index, row in enumerate(selected_rows, 1):
        print(f"  {index}. Case {row['case_id']}, Vehicle {row['vehicle_number']}: "
              f"{row['cdrx_source_path']}")

    if arguments.dry_run:
        print("Dry run complete: Bosch was not launched; no files were exported.")
        return

    print(f"Bosch CDR website: {BOSCH_WEBSITE}")
    print(f"Authorized distributors: {BOSCH_DISTRIBUTORS}")
    print("Install and activate your valid Bosch CDR license in Bosch itself.")
    print("A valid Bosch CDR license/subscription is required for report export.")
    print("This program does not activate or verify a software license.")
    if not arguments.acknowledge_license:
        parser.error("Pass --acknowledge-license only if authorized to use Bosch CDR.")
    if not cdr_exe.is_file():
        parser.error(
            f"Bosch CDR executable not found: {cdr_exe}. "
            "Install Bosch CDR and activate your subscription within Bosch, "
            "then supply its executable with --bosch-exe or BOSCH_CDR_EXE."
        )

    summary = Counter()
    for index, row in enumerate(selected_rows, 1):
        case_id = int(row["case_id"])
        vehicle_number = int(row["vehicle_number"])
        cdrx_file = Path(row["cdrx_source_path"])
        print("\n" + "=" * 70)
        print(f"[{index}/{len(selected_rows)}] Case {case_id}, Vehicle {vehicle_number}")
        print(cdrx_file)
        result = export_one_cdrx(
            case_id=case_id,
            vehicle_number=vehicle_number,
            cdrx_file=cdrx_file,
            cdr_exe=cdr_exe,
            attempt_log_file=attempt_log_file,
            export_subdir=subdir,
        )
        summary[f"PDF: {result['pdf_status']}"] += 1
        summary[f"CSV: {result['csv_status']}"] += 1
        print(f"PDF status: {result['pdf_status']}")
        print(f"CSV status: {result['csv_status']}")
        if result["error_message"]:
            print(f"Error: {result['error_message']}")

    print("\nBatch complete.")
    for status, count in sorted(summary.items()):
        print(f"{status}: {count}")
    print(f"\nAttempt log: {attempt_log_file}")


if __name__ == "__main__":
    main()
