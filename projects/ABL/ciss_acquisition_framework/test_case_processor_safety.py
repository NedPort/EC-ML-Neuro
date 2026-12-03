"""Standalone smoke/regression tests for case_processor.py (no network)."""
import importlib.util
import json
import shutil
import sys
import tempfile
import types
import zipfile
from pathlib import Path
from unittest.mock import Mock

# Supply only constructor dependencies; use the real extraction verification logic.
for name, cls in [
    ('src.downloader.case_downloader', 'CaseDownloader'),
    ('src.downloader.file_downloader', 'FileDownloader'),
    ('src.registry.asset_registry', 'AssetRegistry'),
    ('src.validator.case_validator', 'CaseValidator'),
]:
    module = types.ModuleType(name)
    setattr(module, cls, lambda *a, **kw: Mock())
    sys.modules[name] = module
spec = importlib.util.spec_from_file_location(
    'case_processor',
    Path(__file__).resolve().parent / 'src' / 'pipeline' / 'case_processor.py',
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    case = 5162
    raw = root / 'raw' / str(case)
    td = root / 'temp' / str(case)
    raw.mkdir(parents=True)
    td.mkdir(parents=True)
    for name in ('metadata.json', 'navigation_tree.json'):
        (raw / name).write_text(json.dumps({'case_id': case}))
    archive = td / f'case_{case}.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('a.txt', b'123456')
        z.writestr('Images/photo.jpg', b'abcdef')
        z.writestr('record.cdrx', b'1234')
    processor = mod.CaseProcessor(None, data_root=root)
    def extract_case_zip(zip_path, extraction_directory, extraction_policy):
        target = Path(extraction_directory)
        target.mkdir()
        with zipfile.ZipFile(zip_path) as z:
            for m in processor._selected_members(z, extraction_policy):
                p = target / m.filename
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(z.read(m))
    processor.case_downloader.extract_case_zip.side_effect = extract_case_zip
    processor.validator.validate.return_value = {'status': 'test_passed'}
    processor._is_valid_xlsx = Mock(return_value=True)
    processor._registry_matches_extraction = Mock(return_value=True)
    processor.file_downloader.download_case_zip.side_effect = AssertionError('Network call')
    assert processor.process_case(case, 'full')['status'] == 'test_passed'
    assert (td / 'extraction_state.json').exists()
    assert processor.process_case(case, 'full')['status'] == 'test_passed'
    try:
        processor.process_case(case, 'edr_only')
        raise AssertionError('Policy change not blocked')
    except RuntimeError as e:
        assert 'policy conflict' in str(e)
    print('PASS: state, resume, policy conflict')
    target = td / 'extracted' / 'a.txt'
    target.write_bytes(b'X23456')
    assert not processor._extraction_matches_archive(archive, td / 'extracted')
    processor.process_case(case, 'full')
    assert target.read_bytes() == b'123456'
    assert (td / 'extracted_backup' / 'a.txt').read_bytes() == b'X23456'
    print('PASS: same-size corruption recovered and backup retained')
    # Reproduce crash after original directory moved to backup (separate workspace).
    crash_root = root / 'crash'
    crash_td = crash_root / 'temp' / str(case)
    crash_raw = crash_root / 'raw' / str(case)
    crash_td.mkdir(parents=True)
    crash_raw.mkdir(parents=True)
    shutil.copy2(archive, crash_td / archive.name)
    for name in ('metadata.json', 'navigation_tree.json'):
        shutil.copy2(raw / name, crash_raw / name)
    p2 = mod.CaseProcessor(None, data_root=crash_root)
    p2.case_downloader.extract_case_zip.side_effect = extract_case_zip
    p2.validator.validate.return_value = {'status': 'test_passed'}
    p2._is_valid_xlsx = Mock(return_value=True)
    p2._registry_matches_extraction = Mock(return_value=True)
    backup = crash_td / 'extracted_backup'
    backup.mkdir()
    (backup / 'a.txt').write_bytes(b'123456')
    (backup / 'Images').mkdir()
    (backup / 'Images' / 'photo.jpg').write_bytes(b'abcdef')
    (backup / 'record.cdrx').write_bytes(b'1234')
    p2.process_case(case, 'full')
    assert (crash_td / 'extracted' / 'a.txt').read_bytes() == b'123456'
    assert not backup.exists()
    print('PASS: interrupted promotion restores backup')
print('ALL SAFETY REGRESSION TESTS PASSED')
