from types import SimpleNamespace

from proofline import gates, orchestrator
from proofline.util import read_json

FAILED_RUN = {'passed': 5, 'failed': 1, 'errors': 0, 'skipped': 0, 'code': 1, 'parsed': True,
              'duration': 1.0, 'cmd': 'pytest -q', 'timed_out': False, 'output': '',
              'failing': ['tests/test_a.py::test_x']}
PASSED_RUN = {'passed': 6, 'failed': 0, 'errors': 0, 'skipped': 0, 'code': 0, 'parsed': True,
              'duration': 1.0, 'cmd': 'pytest -q', 'timed_out': False, 'output': '', 'failing': []}
NO_FILE_RUN = dict(FAILED_RUN, failing=['::test_y'])


def run_baseline(tmp_path, monkeypatch, first_run, second_run):
    calls = []

    def fake_run_tests(ctx, files=None, timeout=None):
        calls.append(files)
        return dict(first_run if len(calls) == 1 else second_run)

    monkeypatch.setattr(gates, 'run_tests', fake_run_tests)
    monkeypatch.setattr(gates, 'type_errors', lambda ctx: None)
    monkeypatch.setattr(orchestrator, 'detect', lambda root, ex: {'test': 'pytest -q', 'lang': 'python', 'framework': 'pytest'})
    monkeypatch.setattr(orchestrator, 'ensure_container', lambda ctx: None)
    monkeypatch.setattr(orchestrator, 'index_build', lambda ctx: None)
    ctx = SimpleNamespace(cfg={'exec': {'install_timeout_s': 10, 'test_timeout_s': 10}}, root=tmp_path,
                          run_dir=tmp_path, state={'limitations': []}, tc={}, save=lambda: None,
                          ev=SimpleNamespace(emit=lambda *a, **k: None), beat=lambda *a, **k: None)
    orchestrator.phase_baseline(ctx, None)
    return calls, read_json(tmp_path / 'baseline.json', {})


def test_targeted_rerun_runs_only_the_failing_file(tmp_path, monkeypatch):
    calls, baseline = run_baseline(tmp_path, monkeypatch, FAILED_RUN, PASSED_RUN)
    assert calls[1] == ['tests/test_a.py'], f'rerun should target the failing file, got {calls}'
    result = baseline.get('baseline_flake_result') or {}
    assert result.get('rerun_mode') == 'targeted', f'rerun_mode was {result.get("rerun_mode")}'
    assert result.get('flaky') == ['tests/test_a.py::test_x'], f'flaky was {result.get("flaky")}'
    assert result.get('pre_existing') == [], f'pre_existing was {result.get("pre_existing")}'


def test_failing_in_both_runs_is_pre_existing(tmp_path, monkeypatch):
    calls, baseline = run_baseline(tmp_path, monkeypatch, FAILED_RUN, FAILED_RUN)
    assert calls[1] == ['tests/test_a.py'], f'rerun should target the failing file, got {calls}'
    result = baseline.get('baseline_flake_result') or {}
    assert result.get('pre_existing') == ['tests/test_a.py::test_x'], f'pre_existing was {result.get("pre_existing")}'
    assert result.get('flaky') == [], f'flaky was {result.get("flaky")}'


def test_unmappable_ids_fall_back_to_full_rerun(tmp_path, monkeypatch):
    calls, baseline = run_baseline(tmp_path, monkeypatch, NO_FILE_RUN, PASSED_RUN)
    assert calls[1] is None, f'without a file part the rerun must be the full suite, got {calls}'
    result = baseline.get('baseline_flake_result') or {}
    assert result.get('rerun_mode') == 'full', f'rerun_mode was {result.get("rerun_mode")}'
