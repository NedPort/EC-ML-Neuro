# ABL CISS Data Pipeline

## Purpose

This project builds a reproducible, provenance-rich CISS crash database for
crash-mechanics and injury research.  It preserves raw CISS source records,
validates each downloaded case, creates linked master tables, and produces
task-specific machine-learning datasets without deleting the original evidence.

The initial modelling objective is event-level prediction of:

- total, longitudinal, and lateral Delta-V;
- principal direction of force (PDOF).

The pipeline is designed to scale from the current pilot cohort to thousands
of CISS cases.  CDRX, BLZ, and NIK files are preserved as assets when present;
their contents are not inferred or treated as extracted data until a validated
parser is available.

## Source-of-Truth Rule

Raw CISS records are the source of truth:

1. `metadata.json` and `export.xlsx` provide structured case, vehicle, event,
   roadway, damage, and CDC data.
2. `assets.json` and `navigation_tree.json` describe downloadable evidence and
   case structure.
3. `case_audit.json` validates and summarizes the raw records.  It does not
   replace them.

## Per-Case Raw Package

Each downloaded case is stored under `data/raw/<case_id>/`:

```text
data/raw/<case_id>/
  metadata.json
  export.xlsx
  assets.json
  navigation_tree.json
  manifest.json
```

The initial scalable acquisition profile downloads the core structured package
first.  Large images, sketches, and documents can be downloaded selectively
afterward for visual-evidence modelling.

## End-to-End Workflow

```text
CISS API case discovery
  -> select next unprocessed case IDs
  -> download core raw package
  -> validate files and create manifest
  -> run raw-data audit
  -> rebuild linked master tables
  -> rebuild Model 1 context and target cohorts
  -> report coverage, errors, and eligibility
```

The desired single-command interface is:

```powershell
uv run python main.py --limit 500 --profile core
```

This means: select the next 500 unprocessed eligible case IDs, download the
core package for each, resume safely after interruption, validate and audit
the completed cases, rebuild downstream tables, and write a run report.

`--limit 500` is a count of *new successfully processed cases*, not a fixed
case-ID range.  Existing completed cases are never overwritten.  Failed cases
are recorded for retry rather than silently skipped.

## Linked Master Tables

The pipeline uses linked tables rather than one universal table because CISS
has different entity levels.

| Table | Row unit | Current purpose |
|---|---|---|
| `case_index` | one crash case | case-level conditions, counts, audit status |
| `vehicle_index` | one vehicle within a case | intrinsic vehicle information |
| `vehicle_event_index` | one vehicle-event | collision, event, label, and evidence linkage |
| `occupant_index` | one occupant | future occupant modelling |
| `injury_index` | one injury record | future injury-outcome modelling |
| `edr_summary_index` | one EDR summary | future validated EDR linkage |
| `edr_event_index` | one EDR event | future event-specific EDR data |
| `asset_index` | one evidence asset | image, sketch, document, and file provenance |
| `feature_registry` | one data feature | semantic/model-use decision record |
| `audit_index` | one audit result | quality-control history |

Currently implemented and validated:

- `case_index`: 100 cases;
- `vehicle_index`: 196 vehicles;
- `vehicle_event_index`: 226 vehicle-events;
- event-coverage audit and data dictionaries;
- Model 1 context candidate and target-specific cohorts.

## Current Model 1 Data Views

The rich flat table is never overwritten.  It is the provenance-rich source
for task-specific views.

```text
model1_delta_v_pdof_candidate_flat.parquet
  -> model1_context_candidate_v1.parquet
  -> target-specific cohorts
```

The context-only view contains non-duplicated predictors from four groups:

1. subject-vehicle information;
2. collision configuration;
3. event sequence and crash complexity;
4. roadway and pre-impact context.

It excludes direct Delta-V/PDOF fields, CDC reconstruction outputs, post-crash
injury outcomes, narrative text, audit/path fields, and unvalidated EDR/VLM
features.  Post-crash damage and crush evidence will form a separate expanded
evidence view.

## Data-Growth Principle

Feature decisions must be scalable.  A feature that is constant or missing in
the current 100-case pilot is not deleted from the rich dataset.  It is marked
as inactive for the current cohort and re-evaluated after each larger batch.

One physical concept should have one canonical modelling predictor, while all
source-specific copies remain in the rich table for provenance and agreement
checks.  For example, a standardized Excel vehicle-specification measurement
may be the canonical predictor, while the equivalent metadata value remains
available for traceability.

## Download Profiles

### `core` profile (default for scaling)

Download and validate:

- case metadata;
- Excel export;
- navigation tree;
- asset registry;
- manifest and audit files.

This profile supports case, vehicle, vehicle-event, and initial Model 1 data
construction without downloading every image.

### `assets` profile (later)

Download selected evidence assets after the core package is valid.  This is for
post-crash damage, sketch, scene, and validated VLM evidence studies.

### `full` profile (later)

Download all eligible assets.  This profile should be used only after storage,
bandwidth, retry, and duplicate-handling behavior have been validated on
smaller batches.

## Required Run Ledger

Every batch run must produce a durable ledger containing:

- run ID and start/end time;
- requested number of cases;
- selected case IDs;
- completed, skipped, failed, and retryable case IDs;
- source-file availability;
- audit status counts;
- linked-table row counts;
- Model 1 target availability after rebuild.

This makes every download batch reproducible and prevents accidental duplicate
work.

## Safety Rules

- Never overwrite an existing validated raw package without an explicit
  refresh option.
- Write files atomically using temporary files before renaming.
- Record failures and continue the batch when safe.
- Validate Excel files before treating them as valid sources.
- Keep raw values and source copies; standardize into separate derived fields.
- Split machine-learning data by `case_id`, never by individual vehicle-event
  row.
- Do not use labels, label-derived fields, or CDC Delta-V/PDOF reconstruction
  outputs as Model 1 predictors.

## Next Implementation Step

Implement the orchestration entry point in `main.py` with:

```text
main.py
  --limit <number of new cases>
  --profile core|assets|full
  --resume
  --rebuild-linked-tables
  --rebuild-model1
```

Before writing that entry point, inspect the current case-search and downloader
modules so the orchestrator calls the existing API and storage code rather
than duplicating it.

uv run python pilot_main.py --discover-cases #
uv run python pilot_main.py --run --limit #
uv run python audit_all.py

# 1. Discover and download new cases
uv run python pilot_main.py --discover-cases 20 --headless
uv run python pilot_main.py --run --limit 20 --headless

# 2. Refresh all audits
uv run python audit_all.py

# 3. Rebuild the standardized vehicle-event base table
uv run python standardize_main.py --output-directory data/processed/standardized

# 4. Rebuild the rich evidence table
uv run python enrich_metadata_main.py
uv run python enrich_excel_main.py
uv run python enrich_evidence_main.py

# 5. Rebuild linked master tables
uv run python build_linked_tables_main.py

# 6. Rebuild Model 1 candidate flat table
uv run python Build_model1_flat_table.py

# 7. Refresh the Model 1 feature registry
uv run python build_model1_feature_registry.py

# 8. Rebuild the non-duplicated context-only Model 1 dataset
uv run python build_model1_context_view.py

# 9. Rebuild the four target-specific Model 1 cohorts
uv run python build_model1_target_cohorts.py

# 10. Refresh the feature-quality diagnostic
uv run python build_model1_feature_quality_audit.py




#######   EDR-Related Processing

# 0. One-time dependency installation
uv add pywinauto pywin32

# 1. Find every .cdrx file under downloaded case folders
uv run python build_cdrx_inventory.py

# 2. Build a queue of CDRX files still needing PDF and/or CSV export
uv run python edr_cdr/build_cdrx_conversion_queue.py

# 3. Test the Bosch automation on a very small batch first
uv run python batch_cdr_exports.py --limit 3

# 4. Review the results
Get-Content data\processed\edr\cdr_export_attempts.csv
Get-Content data\processed\edr\cdrx_conversion_queue.csv

# 5. Continue with a larger batch after the test is successful
uv run python batch_cdr_exports.py --limit 10

# 6. Repeat until the queue is finished
uv run python edr_cdr/build_cdrx_conversion_queue.py
uv run python batch_cdr_exports.py --limit 10


## Looking for and downloading just cases with .cdrx files


uv run python edr_main.py --target-cdrx 10 --max-cases-scanned 20           

uv run python edr_main.py --summary

uv run python count_all_ciss_cdrx.py --resume

### Using Software and Extracting CSV and PDF files  and Save them

uv run python build_cdrx_inventory.py
uv run python batch_cdr_exports.py --limit 1000

##
uv run python build_cdrx_inventory.py
uv run python build_edr_export_inventory.py   #### Give us information of how many csv and pdf files we converted


uv run python build_edr_csv_family_inventory.py   ## Info regarding the Provisional parser families



uv run python parse_edr_csv_raw_sections.py    ######

uv run python build_edr_crash_signal_timeseries.py  ### This is not reliable now, I ma working on it




#####  
## EDR Extraction Pipeline

The `src/edr_new/` package contains the validated production pipeline for extracting structured EDR information from CISS crash reports.

The pipeline is organized into six extraction groups:

- **Group 1:** report metadata and introductory/documentation fields
- **Group 2:** recorded-event structure, event status, retrieval status, and event context
- **Group 3:** event conditions, restraint/deployment status, occupant-related fields, and other event-state information
- **Group 4:** repeated time-series measurements and signal data
- **Group 5:** scalar crash-event measurements such as Delta-V, peak acceleration, timing, and related summaries
- **Group 6:** technical, module, configuration, readout, identification, and investigation metadata

### Source Selection

The source is selected once per report:

```text
If CSV exists -> use CSV for the entire report
If CSV is absent -> use PDF
```

The pipeline does not fill missing CSV fields from the PDF.

### Validation

Each reusable Group 1–6 extractor was regression-tested against the historical frozen datasets before being used in the production pipeline.

All six groups reproduced their validated historical outputs successfully.

### Production Pipeline

The main runner is:

```text
src/edr_new/pipeline/run_edr_pipeline.py
```

Run the full extraction with:

```powershell
uv run --active python -m src.edr_new.pipeline.run_edr_pipeline --overwrite
```

The pipeline processes the complete EDR inventory and writes results to:

```text
data/processed/edr_new/
```

Main outputs include:

```text
data/processed/edr_new/
├── group1/
├── group2/
├── group3/
├── group4/
├── group5/
├── group6/
├── report_manifest.csv
├── pipeline_errors.csv
├── pipeline_review.csv
└── metadata.json
```

`pipeline_errors.csv` contains true extraction/runtime failures.

`pipeline_review.csv` contains expected review or handoff flags that do not represent pipeline failures.

The historical validation population contains **1,422 reports**. The production inventory contains **1,853 reports**, including **431 newly processed reports**.




## EDR Acquisition, CDRX Inventory, and Bosch Report Export

The framework supports a metadata-guided workflow for acquiring Event Data Recorder (EDR) files from NHTSA Crash Investigation Sampling System (CISS) cases, identifying locally available Bosch Crash Data Retrieval (`.cdrx`) files, and automating their export to PDF and CSV using the Bosch Crash Data Retrieval (CDR) application.

The workflow consists of three sequential stages:

```text
edr_main.py
    |
    | Metadata-guided CISS acquisition
    | Physical CDRX confirmation
    v
Downloaded and extracted CISS packages
    |
    v
build_cdrx_inventory.py
    |
    | Recursive CDRX discovery
    | Export availability assessment
    v
cdrx_file_inventory.csv
    |
    v
batch_cdr_exports.py
    |
    | Bosch CDR GUI automation
    | PDF and CSV report export
    v
PDF / CSV reports + export attempt log
```

### 1. Metadata-Guided EDR Acquisition

**Script:** `edr_main.py`

The EDR acquisition module identifies candidate cases using CISS metadata before downloading complete case packages.

The metadata field `evCdc[].edrObtained` is used to determine whether a case is potentially associated with EDR data.

For each candidate case, the module:

1. Retrieves and stores case metadata and navigation information.
2. Evaluates the metadata-based EDR indicator.
3. Skips full-package downloading when metadata does not indicate an EDR candidate.
4. Downloads and validates the complete CISS package for metadata-positive candidates.
5. Searches the extracted package for physical `.cdrx` files.
6. Updates the acquisition manifest with the resulting status.

Metadata-based EDR identification is treated as a screening mechanism rather than definitive confirmation. A case is classified as `cdrx_confirmed` only when a physical CDRX file is identified.

#### Example commands

Process two pending cases:

```powershell
uv run python edr_main.py --run --limit 2
```

Acquire up to ten newly confirmed CDRX cases while screening no more than twenty candidates:

```powershell
uv run python edr_main.py --run --target-cdrx 10 --max-cases-scanned 20
```

Retry previously failed cases:

```powershell
uv run python edr_main.py --run --retry-failed --limit 2
```

The script also provides a `--headless` option. However, browser automation may encounter HTTP 403 access restrictions depending on the remote service and session conditions. Visible-browser operation was successfully tested.

The `--discover-all` argument is present but is not currently implemented as an operational full-inventory discovery mode.

#### Acquisition records

| Output | Purpose |
|---|---|
| `data/manifests/edr_cases.json` | Persistent case acquisition statuses |
| `data/processed/edr/edr_acquisition_attempts.csv` | Acquisition attempt history |
| `data/processed/edr/edr_acquisition_summary.json` | Acquisition status summary |

### 2. CDRX File Inventory

**Script:** `build_cdrx_inventory.py`

After acquisition, the inventory module recursively scans downloaded and extracted CISS case directories to identify physical CDRX files.

The default scan structure is:

```text
data/temp/<case_id>/extracted/Docs/Vehicle */
```

Each discovered CDRX file is recorded with its case identifier, vehicle identifier, source filename, source path, planned export paths, and existing export availability.

The inventory distinguishes four export states:

| Status | Description |
|---|---|
| `needs_cdr_export` | Neither PDF nor CSV exists |
| `pdf_only_available` | PDF exists; CSV is absent |
| `csv_only_available` | CSV exists; PDF is absent |
| `pdf_and_csv_available` | Both PDF and CSV exist |

These statuses describe filesystem availability, not the underlying reason an export is absent.

#### Usage

```powershell
uv run python build_cdrx_inventory.py
```

The module generates:

```text
data/processed/edr/
├── cdrx_file_inventory.csv
└── cdrx_file_inventory_metadata.json
```

The CSV contains one row per discovered CDRX file. The JSON metadata summarizes the scan location, number of CDRX files, number of cases containing CDRX files, case identifiers, and export status counts.

The inventory is regenerated from the current filesystem state whenever the script runs.

The data root can be configured using the `CISS_DATA_ROOT` environment variable.

### 3. Automated Bosch CDR Report Export

**Script:** `batch_cdr_exports.py`

The report export module automates the Windows graphical interface of Bosch Crash Data Retrieval software using Python's `pywinauto` and `win32clipboard` packages.

The module does not independently decode the proprietary CDRX format. Instead, it delegates report interpretation and generation to the installed Bosch CDR application.

For each pending CDRX file, the module:

1. Reads the CDRX inventory.
2. Selects eligible files that require export.
3. Launches Bosch CDR.
4. Opens the selected CDRX file.
5. Initiates PDF report generation.
6. Attempts CSV report generation when PDF export is available.
7. Checks whether generated files exist, are nonempty, and have stable file sizes.
8. Records the export statuses and any errors.
9. Closes the Bosch application before processing the next file.

Existing PDF and CSV exports are preserved rather than intentionally overwritten.

#### Requirements

- Windows operating system with an interactive desktop session.
- Installed and appropriately licensed Bosch Crash Data Retrieval software.
- Python dependencies including `pywinauto` and `pywin32`.
- An accessible CDRX inventory generated by `build_cdrx_inventory.py`.

The default Bosch executable location is:

```text
C:\Program Files (x86)\Bosch\Crash Data Retrieval\CDR.EXE
```

A different executable path can be configured using the `BOSCH_CDR_EXE` environment variable.

#### Usage

Process one pending CDRX file:

```powershell
uv run python batch_cdr_exports.py --limit 1
```

Process up to five pending files:

```powershell
uv run python batch_cdr_exports.py --limit 5
```

The default batch limit is three files.

#### Export directory structure

Generated reports are stored alongside their corresponding source CDRX files in a dedicated `cdr_exports` directory.

```text
data/temp/<case_id>/extracted/Docs/Vehicle <n>/
├── example.cdrx
└── cdr_exports/
    ├── example.PDF
    └── example.CSV
```

The exporter also maintains an append-only attempt log:

```text
data/processed/edr/cdr_export_attempts.csv
```

Each attempt records the timestamp, case and vehicle identifiers, source CDRX path, expected export paths, PDF and CSV statuses, and any error message.

### 4. Export Limitations and Recovery

The Bosch export process depends on the behavior of the installed CDR application and the availability of report-specific export functions.

Some CDR reports may support PDF generation without enabling CSV export.

The automation may also encounter failures caused by application dialogs, menu navigation, or response timeouts.

In particular, the current implementation uses fixed File-menu navigation positions and waits for expected export dialogs. An unavailable CSV command may therefore appear as a dialog timeout rather than an explicitly classified unsupported export.

The workflow preserves successfully generated files and records failures for subsequent review.

After an interrupted or partially successful batch, the inventory can be refreshed:

```powershell
uv run python build_cdrx_inventory.py
```

The export script skips files with both outputs available. It also skips records classified as `pdf_only_available` when the PDF remains present.

Consequently, missing CSV reports are not automatically retried after inventory refresh when their status is PDF-only. Such reports require manual inspection or an explicit change to the retry procedure.

### 5. Initial Workflow Validation

The acquisition, inventory, and export stages were tested using locally acquired CISS cases.

The inventory identified seven CDRX files across six CISS cases.

The final export batch included Case 6869, Vehicle 1, for which PDF generation succeeded but automated CSV export encountered a save-dialog timeout.

The following results summarize the observed workflow before the final inventory refresh:

| Metric | Result |
|---|---:|
| CDRX files discovered | 7 |
| CISS cases containing CDRX | 6 |
| PDF reports available | 7 |
| PDF and CSV pairs available | 5 |
| Reports without an automated CSV export | 2 |

For Case 5162, Vehicle 2, manual inspection showed that the Bosch CSV export toolbar control was disabled. This supports a report-specific CSV availability limitation rather than a CDRX acquisition failure.

For Case 6869, Vehicle 1, automated CSV export also timed out. Its precise export availability should be recorded according to the final manual inspection.

These results demonstrate successful integration of metadata-guided EDR acquisition, physical CDRX inventory generation, and Bosch-supported report export.

The results represent an initial functional validation rather than a comprehensive assessment of export compatibility across all CISS EDR reports.

### 6. Recommended Execution Order

```powershell
# Step 1: Acquire EDR candidate cases
uv run python edr_main.py --run --limit 2

# Step 2: Build the CDRX inventory
uv run python build_cdrx_inventory.py

# Step 3: Export one pending report for validation
uv run python batch_cdr_exports.py --limit 1

# Step 4: Process additional pending reports
uv run python batch_cdr_exports.py --limit 5

# Step 5: Refresh the inventory and review statuses
uv run python build_cdrx_inventory.py
```

**Note:** This workflow requires an existing acquisition manifest and accessible CISS services. The inventory and export stages operate on locally available CDRX files and can be rerun independently of new downloads.


