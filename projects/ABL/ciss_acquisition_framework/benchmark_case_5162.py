"""Isolated real-archive integration benchmark for CISS case 5162."""
import json
import shutil
import time
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from src.pipeline.case_processor import CaseProcessor

CASE_ID = 5162
SOURCE = Path('data/temp/5162/case_5162.zip').resolve()
assert SOURCE.is_file() and zipfile.is_zipfile(SOURCE), f'Missing or invalid source ZIP: {SOURCE}'

with zipfile.ZipFile(SOURCE) as z:
    members = [m for m in z.infolist() if not m.is_dir()]
    assert members, 'Archive contains no files'
    print(f'SOURCE: {SOURCE}\nZIP files: {len(members)}')

with TemporaryDirectory(prefix='ciss_5162_benchmark_') as tmp:
    root = Path(tmp)
    case_tmp = root / 'temp' / str(CASE_ID)
    case_raw = root / 'raw' / str(CASE_ID)
    case_tmp.mkdir(parents=True)
    case_raw.mkdir(parents=True)
    archive = case_tmp / f'case_{CASE_ID}.zip'
    extracted = case_tmp / 'extracted'
    backup = case_tmp / 'extracted_backup'
    recovery = case_tmp / 'extracted_recovery'
    shutil.copy2(SOURCE, archive)
    for name in ('metadata.json', 'navigation_tree.json'):
        (case_raw / name).write_text(json.dumps({'case_id': CASE_ID}), encoding='utf-8')

    processor = CaseProcessor(api=None, data_root=root)
    processor.file_downloader.download_case_zip = Mock(side_effect=AssertionError('Unexpected ZIP download'))
    processor.file_downloader.download_case_export = Mock(side_effect=AssertionError('Unexpected Excel download'))
    processor.registry_builder.build = Mock()
    processor.validator.validate = Mock(return_value={'status': 'benchmark_passed'})
    processor._is_valid_xlsx = Mock(return_value=True)

    start = time.perf_counter()
    result = processor.process_case(CASE_ID, extraction_policy='full')
    initial_s = time.perf_counter() - start
    assert result['status'] == 'benchmark_passed'
    assert processor._read_extraction_state(case_tmp / 'extraction_state.json')['policy'] == 'full'
    assert not backup.exists() and not recovery.exists()
    print(f'PASS: initial real-ZIP extraction and pipeline ({initial_s:.3f} s)')

    start = time.perf_counter()
    assert processor._extraction_matches_archive(archive, extracted, 'full')
    crc_s = time.perf_counter() - start
    print(f'PASS: standalone full CRC verification ({crc_s:.3f} s)')

    start = time.perf_counter()
    processor.process_case(CASE_ID, extraction_policy='full')
    resume_s = time.perf_counter() - start
    assert not backup.exists() and not recovery.exists()
    print(f'PASS: resumed pipeline without re-extraction ({resume_s:.3f} s)')

    try:
        processor.process_case(CASE_ID, extraction_policy='edr_only')
    except RuntimeError as error:
        assert 'policy conflict' in str(error).lower(), str(error)
    else:
        raise AssertionError('Policy change should have been rejected')
    assert processor._extraction_matches_archive(archive, extracted, 'full')
    print('PASS: policy conflict blocked without altering extraction')

    with zipfile.ZipFile(archive) as z:
        member = next(m for m in z.infolist() if not m.is_dir() and m.file_size > 0)
    relative = Path(member.filename.replace('\\', '/'))
    target = extracted / relative
    original = target.read_bytes()
    damaged = bytearray(original)
    damaged[0] ^= 0xFF
    target.write_bytes(damaged)
    assert target.stat().st_size == len(original)
    assert not processor._extraction_matches_archive(archive, extracted, 'full')

    start = time.perf_counter()
    processor.process_case(CASE_ID, extraction_policy='full')
    recovery_s = time.perf_counter() - start
    assert processor._extraction_matches_archive(archive, extracted, 'full')
    assert target.read_bytes() == original
    assert (backup / relative).read_bytes() == bytes(damaged)
    assert not recovery.exists()
    processor.file_downloader.download_case_zip.assert_not_called()
    processor.file_downloader.download_case_export.assert_not_called()
    print(f'PASS: CRC-triggered recovery and backup preservation ({recovery_s:.3f} s)')

    print('\nBENCHMARK SUMMARY (seconds)')
    print(f'initial_pipeline: {initial_s:.3f}')
    print(f'crc_only:         {crc_s:.3f}')
    print(f'resumed_pipeline: {resume_s:.3f}')
    print(f'crc_recovery:     {recovery_s:.3f}')
    print('ALL REAL-ARCHIVE ISOLATED BENCHMARK TESTS PASSED')

print('Temporary workspace removed. Original case 5162 archive unchanged.')
