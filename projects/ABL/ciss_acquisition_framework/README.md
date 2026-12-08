## EDR Acquisition and Integrity Verification

The framework supports metadata-driven acquisition of Event Data
Recorder (EDR) materials from NHTSA CISS, configurable archive
extraction, persistent source provenance, independent integrity
auditing, and optional Bosch CDR report generation.

### Workflow

```text
CISS Case Discovery
        |
        v
Metadata Screening
        |
        +-- Metadata-negative --> Metadata-only package
        |
        +-- Metadata-positive
                |
                v
        ZIP Acquisition
                |
                v
        Policy-Aware Extraction
                |
                v
        Extraction Verification
                |
                v
        Source Inventory and Package Validation
                |
                v
        CDRX Confirmation
                |
                v
        Acquisition-Integrity Audit
                |
                v
        Optional CDRX Inventory and Bosch Export
```

All commands below are executed from the project root using `uv`.

## 1. EDR-Focused Acquisition

**Entry point:** `edr_main.py`

The acquisition workflow screens case metadata using
`evCdc[].edrObtained` before retrieving complete case archives.
Metadata-negative cases retain their metadata and navigation records
without ZIP acquisition. Metadata-positive cases proceed to package
acquisition and physical `.cdrx` file confirmation.

### Usage

```powershell
# Display available options
uv run python edr_main.py --help

# Register specific cases
uv run python edr_main.py --add-case 6028 --add-case 6295

# Discover and register new cases
uv run python edr_main.py --discover-cases 5

# Process pending cases
uv run python edr_main.py --run --limit 5

# Acquire newly confirmed CDRX-containing cases
uv run python edr_main.py --target-cdrx 10 --max-cases-scanned 200

# Retry failed cases
uv run python edr_main.py --run --retry-failed --limit 5

# Rebuild the acquisition summary
uv run python edr_main.py --summary
```

### Command-Line Options

| Option | Description |
|---|---|
| `--data-root PATH` | Override the data directory. |
| `--manifest PATH` | Specify an alternative acquisition manifest. |
| `--add-case ID` | Register a case; repeatable. |
| `--discover-cases N` | Discover and register new cases. |
| `--run` | Process pending cases. |
| `--limit N` | Maximum pending cases processed. |
| `--target-cdrx N` | Target number of newly confirmed CDRX cases. |
| `--max-cases-scanned N` | Screening budget in target mode; default: 200. |
| `--retry-failed` | Include previously failed cases. |
| `--extraction-policy POLICY` | Select the archive extraction policy. |
| `--headless` | Enable headless browser execution. |
| `--summary` | Rebuild the acquisition summary. |

Discovery registers case identifiers without immediately downloading
their complete packages. The `--limit` option counts processed
candidates, whereas `--target-cdrx` counts newly confirmed cases.

The `--discover-all` option is currently disabled.

### Acquisition Statuses

| Status | Meaning |
|---|---|
| `discovered` | Registered and awaiting processing. |
| `metadata_no_edr_candidate` | Metadata screening criterion not satisfied. |
| `metadata_positive_no_cdrx` | Metadata-positive case without a local CDRX file. |
| `cdrx_confirmed` | At least one local CDRX file identified. |
| `failed` | Acquisition or processing failure. |

Metadata screening is a retrieval heuristic, not definitive evidence
of EDR presence or absence.

## 2. Selective Archive Extraction

The framework supports three extraction policies:

| Policy | Retained archive contents |
|---|---|
| `full` | All files (default). |
| `no_images` | All files except recognized image formats. |
| `edr_only` | Files with the `.cdrx` extension only. |

```powershell
uv run python edr_main.py --run --limit 3 --extraction-policy full

uv run python edr_main.py --run --limit 3 --extraction-policy no_images

uv run python edr_main.py --run --limit 3 --extraction-policy edr_only
```

Policies operate on the complete downloaded ZIP archive. Selective
extraction reduces retained disk usage, not the initial ZIP transfer
size.

### Integrity and Recovery

The case-processing pipeline provides:

- ZIP validation and policy-aware extraction.
- Verification of file membership, uncompressed sizes, and CRC-32.
- Detection of incomplete or corrupted extractions.
- Verified recovery extraction before replacement.
- Backup preservation during recovery.
- Persistent extraction-policy enforcement.
- Asset-registry and package validation.

Existing packages cannot be implicitly converted to an incompatible
extraction policy. Use separate data roots when comparing policies
on the same cases.

### Persistent Source Provenance

Following successful archive-based extraction verification, the
framework generates `source_inventory.json`, recording:

- Complete archive membership, including excluded files.
- Relative paths, uncompressed sizes, and CRC-32 values.
- Extraction policy, selection decisions, and exclusion reasons.
- Archive SHA-256 fingerprint and verification outcome.

The source inventory preserves archive-membership evidence after
temporary ZIP removal. Conflicting inventories are not silently
overwritten.

Historical packages may lack this artifact.

## 3. Independent Acquisition-Integrity Audit

**Core implementation:** `src/audit/acquisition_auditor.py`

The acquisition auditor independently examines locally retained
packages and their persisted acquisition evidence. It supports both
metadata-only cases and policy-selected archive extractions.

The audit covers:

| Verification area | Checks |
|---|---|
| Required documents | Existence, readability, structure, and case identity. |
| Asset integrity | File membership, sizes, and available SHA-256 checksums. |
| Extraction policy | Consistency and compliance with the recorded policy. |
| Source inventory | Membership, selection decisions, counts, sizes, and CRC-32. |
| Original ZIP | Archive membership and fingerprint reconciliation, when available. |
| Package manifest | Consistency with registered and retained assets. |
| CDRX references | Metadata references and physical CDRX availability. |
| Export readiness | Basic PDF/CSV availability and readability checks. |

### Programmatic Usage

```python
from pathlib import Path
from src.audit.acquisition_auditor import AcquisitionAuditor

auditor = AcquisitionAuditor(Path("data").resolve())
report = auditor.audit_case(7009)

print(report["status"])
print(report["errors"])
print(report["warnings"])
```

### Batch Audit

The batch audit entry point supports individual cases, explicit case
collections, and automatic enumeration of numeric case directories
under `<data-root>/raw`.

| Option | Description |
|---|---|
| `--data-root PATH` | Data directory to audit. |
| `--case-id ID` | Audit one case. |
| `--case-ids ID [ID ...]` | Audit selected cases. |
| `--limit N` | Restrict the number of audited cases. |
| `--output PATH` | Override the batch summary destination. |

Omitting case-selection arguments audits the locally represented
case population.

The batch summary is written by default to:

```text
data/processed/acquisition_audit_batch_summary.json
```

It contains case-level outcomes, extraction-policy distributions,
metadata-only counts, registered and verified asset totals,
acquisition errors, export warnings, and execution failures.

### Audit Outcomes

| Status | Meaning |
|---|---|
| `audit_passed` | No acquisition errors or warnings detected. |
| `audit_passed_with_warnings` | Warnings detected without acquisition errors. |
| `audit_failed` | One or more acquisition errors detected. |
| `audit_execution_failed` | Audit execution could not be completed. |

The batch runner returns a nonzero exit status if any case fails
the acquisition audit or encounters an audit execution failure.

Audit limitations and Bosch export warnings are reported separately
from acquisition errors. Missing source evidence may limit the
strength of verification without necessarily causing audit failure.

The verified asset count includes checksum-verified assets and
assets satisfying available existence and size checks.

## 4. CDRX Inventory

**Entry point:** `build_cdrx_inventory.py`

The inventory utility discovers locally retained CDRX files and
records their case and vehicle identifiers, source paths, expected
report destinations, and existing export availability.

Bosch software is not required for inventory construction.

### Usage

```powershell
# Build the complete inventory
uv run python build_cdrx_inventory.py

# Generate a limited inventory
uv run python build_cdrx_inventory.py --limit 3

# Configure input and output locations
uv run python build_cdrx_inventory.py `
    --data-root "D:\CISS\data" `
    --output-dir "D:\CISS\inventory"
```

Limited inventories are stored separately from the complete
inventory. The limit applies to CDRX records, not case counts.

### Export Availability

| Status | Meaning |
|---|---|
| `needs_cdr_export` | Neither report exists. |
| `pdf_only_available` | PDF exists; CSV is absent. |
| `csv_only_available` | CSV exists; PDF is absent. |
| `pdf_and_csv_available` | Both reports exist. |

These statuses describe filesystem availability, not report validity
or Bosch export compatibility.

## 5. Optional Bosch CDR Report Export

**Entry point:** `batch_cdr_exports_generalized.py`

The exporter automates PDF and CSV report generation through the
native graphical interface of an independently installed and
authorized Bosch Crash Data Retrieval (CDR) application.

### Requirements

- Windows with an interactive desktop session.
- Authorized Bosch CDR installation and applicable license.
- Python automation dependencies, including `pywinauto` and `pywin32`.
- A generated CDRX inventory.

The default Bosch executable location is:

```text
C:\Program Files (x86)\Bosch\Crash Data Retrieval\CDR.EXE
```

Set `BOSCH_CDR_EXE` to override this location.

### Usage

```powershell
# Preview eligible exports
uv run python batch_cdr_exports_generalized.py --dry-run

# Process a limited batch
uv run python batch_cdr_exports_generalized.py `
    --limit 3 `
    --acknowledge-license

# Process a specific case and vehicle
uv run python batch_cdr_exports_generalized.py `
    --case-id 7345 `
    --vehicle-number 1 `
    --limit 1 `
    --acknowledge-license
```

Existing reports are preserved, and export attempts are recorded
in an append-only CSV log.

### CSV Availability and Retry

A disabled CSV export command is distinguished from an automation
failure. Dialog timeouts alone do not establish that CSV export
is unsupported.

Record a manually verified CSV limitation:

```powershell
uv run python batch_cdr_exports_generalized.py `
    --case-id 5162 `
    --vehicle-number 2 `
    --record-csv-disabled
```

Explicitly retry a manually excluded PDF-only record:

```powershell
uv run python batch_cdr_exports_generalized.py `
    --case-id 5162 `
    --vehicle-number 2 `
    --retry-pdf-only `
    --override-manual-csv-disabled `
    --acknowledge-license
```

Refresh the inventory after export operations:

```powershell
uv run python build_cdrx_inventory.py
```

### Licensing

The framework does not independently decode proprietary CDRX files,
distribute Bosch software, activate licenses, or bypass licensing
restrictions.

The `--acknowledge-license` flag records the operator's declaration
of authorization; it does not validate a license.

Researchers are responsible for obtaining authorized software access
and complying with applicable licensing terms.

Official resources:

- [Bosch CDR](https://cdr.boschdiagnostics.com/)
- [Software subscription](https://crashdatagroup.com/products/bosch-cdr-tool-software-subscription)
- [Authorized distributors](https://cdr.boschdiagnostics.com/cdr/cdr-distributors)

## 6. Data Organization

The data directory can be configured through `CISS_DATA_ROOT`
or supported command-line arguments.

```text
data/
├── raw/
│   └── <case_id>/
│       ├── metadata.json
│       ├── navigation_tree.json
│       ├── assets.json
│       ├── export.xlsx
│       └── manifest.json
│
├── temp/
│   └── <case_id>/
│       └── extracted/
│           └── Docs/
│               └── Vehicle <n>/
│                   ├── example.cdrx
│                   └── cdr_exports/
│                       ├── example.PDF
│                       └── example.CSV
│
├── manifests/
│   └── edr_cases.json
│
└── processed/
    ├── acquisition_audit_batch_summary.json
    └── edr/
        ├── edr_acquisition_attempts.csv
        ├── edr_acquisition_summary.json
        ├── cdrx_file_inventory.csv
        ├── cdrx_file_inventory_metadata.json
        ├── cdr_export_attempts.csv
        └── cdr_csv_manual_evidence.csv
```

The framework additionally maintains case-level extraction-state,
source-inventory, and acquisition-audit records.

Metadata-only cases contain fewer artifacts by design. Optional
reports and temporary ZIP archives may also be absent.

## 7. Software Validation

The framework has been evaluated through real-case acquisition,
controlled regression tests, synthetic archive tests, and
independent historical package audits.

### Selective Extraction

| Policy | CISS case | Retained / archive files |
|---|---:|---:|
| `full` | 7155 | 82 / 82 |
| `no_images` | 6949 | 5 / 95 |
| `no_images` | 7009 | 5 / 74 |
| `edr_only` | 7051 | 1 / 79 |

All four cases completed package validation and physical CDRX
confirmation.

### Integrity and Provenance

| Evaluation | Result |
|---|---|
| Baseline acquisition-audit regression | 4/4 passed |
| Controlled negative integrity tests | 6/6 passed |
| Metadata-only audit | Passed |
| Extraction-policy conflict protection | Passed |
| Recovery across extraction policies | Passed |
| Legacy extraction compatibility | Passed |
| Source-inventory integration tests | 30/30 passed |
| Repeated source-inventory regression | 30/30 passed |
| Python compilation | Passed |

The source-inventory tests cover all three extraction policies,
corruption detection, inventory consistency, conflicting overwrite
protection, and verification following ZIP removal.

### Historical Acquisition Audit

| Outcome | Cases |
|---|---:|
| Passed | 26 |
| Passed with warnings | 4 |
| Failed | 3 |
| Total | 33 |

The audited population included 13 completed acquisitions passing
integrity checks, 17 validated metadata-only cases, and three
incomplete acquisitions.

These historical packages predate persistent source inventories.

### Final Live Integration

An isolated acquisition of CISS Case 7009 using `edr_only`
successfully completed:

- Metadata and navigation retrieval.
- Complete ZIP acquisition.
- Extraction of one CDRX file from 74 archive members.
- Source-inventory generation.
- Package validation.
- Source-inventory reconciliation (`matched`).
- Independent acquisition audit (`audit_passed`).

### Validation Evidence

Detailed results are retained in:

```text
data/processed/release_validation_v1.json
data/processed/audit_validation_evidence.json
```

The source-inventory integration suite is implemented in
`test_source_inventory.py`.

The generalized Bosch exporter has been tested for inventory
selection, filtering, dry-run execution, and manual CSV evidence
handling. Successful live PDF/CSV generation using the current
generalized exporter remains pending validation.

## 8. Operational Limitations

- CISS availability and browser-session behavior may affect
  acquisition. HTTP 403 was observed during headless execution;
  visible Chrome succeeded in the corresponding live test.
- Metadata screening does not guarantee exhaustive identification
  of CDRX-containing cases.
- Selective extraction reduces local retention, not ZIP bandwidth.
- Source inventories preserve recorded archive evidence but do
  not independently authenticate the remote source.
- Historical packages may have incomplete provenance evidence.
- Bosch report generation depends on authorized software access,
  application behavior, and report-specific export capabilities.
- Acquisition integrity does not establish the semantic accuracy
  of EDR measurements or subsequently extracted research features.


  ## License

This project is licensed under the MIT License.
See [LICENSE](LICENSE) for details.

The license applies to the original framework source code.
Third-party software, acquired datasets, and proprietary
Bosch CDR components remain subject to their respective
licenses and terms of use.