import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from atracsys_sync.runner import ScriptGroup
from atracsys_sync.protocol import ScriptSpec
from atracsys_sync.status import format_values, synchronization_status
from atracsys_sync.adapter import validate_tracker_contract
from atracsys_sync.integration import _finalize_auxiliary, _rollback_failed_start


DEMO = ScriptSpec.read(Path(__file__).resolve().parents[1] / "measurement_scripts/demo.py")


def test_partial_start_failure_closes_prepared_writer_and_finalizes_now(tmp_path, monkeypatch):
    group = ScriptGroup([(DEMO, DEMO.defaults), (DEMO, DEMO.defaults)], 20)
    # Use real writers but no devices or subprocesses; finalize synchronously.
    for source in group.sources:
        source.ready.set()
        monkeypatch.setattr(source, "join", lambda timeout=4, source=source: source._finalize())
    def deny_open(*args):
        raise PermissionError("simulated disk permission failure")
    monkeypatch.setattr(group.sources[1], "begin_recording", deny_open)
    with pytest.raises(PermissionError):
        group.begin_recording(tmp_path / "trial.csv", "test-session", time.monotonic())
    manifest = tmp_path / "trial.scripts.json"
    before = manifest.read_bytes()
    report = json.loads(before)
    assert report["state"] == "incomplete"
    assert "disk permission" in report["start_error"]
    assert all(source.file is None for source in group.sources)
    assert not group.recording
    assert not list(tmp_path.glob("*.script_*.csv"))
    group.stop()
    assert manifest.read_bytes() == before
    with pytest.raises(RuntimeError):
        group.begin_recording(tmp_path / "another.csv", "other-session", time.monotonic())
    assert not (tmp_path / "another.scripts.json").exists()


def test_double_start_cannot_replace_owned_metadata(tmp_path):
    group = ScriptGroup([], 20)
    first = tmp_path / "first.csv"
    group.begin_recording(first, "one", time.monotonic())
    try:
        with pytest.raises(RuntimeError):
            group.begin_recording(tmp_path / "second.csv", "two", time.monotonic())
        assert group.session["session_id"] == "one"
        assert not (tmp_path / "second.scripts.json").exists()
    finally:
        group.stop()


def test_existing_manifest_temporary_file_is_preserved(tmp_path):
    temporary = tmp_path / "trial.scripts.json.tmp"
    temporary.write_bytes(b"previous interrupted save")
    group = ScriptGroup([], 20)
    with pytest.raises(FileExistsError):
        group.begin_recording(tmp_path / "trial.csv", "new", time.monotonic())
    group.stop()
    assert temporary.read_bytes() == b"previous interrupted save"
    assert not (tmp_path / "trial.scripts.json").exists()


def test_initial_metadata_write_error_never_publishes_partial_final_json(tmp_path, monkeypatch):
    def fail_dump(value, stream, **kwargs):
        stream.write('{"partial":')
        raise OSError("simulated disk full")
    monkeypatch.setattr("atracsys_sync.runner.json.dump", fail_dump)
    group = ScriptGroup([], 20)
    with pytest.raises(OSError, match="disk full"):
        group.begin_recording(tmp_path / "trial.csv", "new", time.monotonic())
    group.stop()
    assert not (tmp_path / "trial.scripts.json").exists()


def test_missing_script_observation_marks_recording_incomplete(tmp_path, monkeypatch):
    group = ScriptGroup([(DEMO, DEMO.defaults)], 20)
    source = group.sources[0]
    source.ready.set()
    monkeypatch.setattr(source, "join", lambda timeout=4: source._finalize())
    group.begin_recording(tmp_path / "trial.csv", "missing", 0)
    tick = group.frame(SimpleNamespace(computer_monotonic_s=1.0, frame_counter=1, device_timestamp_us=100))
    source._sample(tick, {"tick": tick, "values": None, "received_monotonic_s": 1.01})
    stats = SimpleNamespace(frame_count=1, last_error="")
    recorder = SimpleNamespace(stats=lambda: stats, _script_group=group)

    _finalize_auxiliary(recorder, tracker_stats=stats)

    assert source.rows == group.sample_index == 1
    assert json.loads(group.metadata_path.read_text())["state"] == "incomplete"
    assert ".scripts.json" in recorder._last_error
    assert recorder._script_group is None


@pytest.mark.parametrize("primary_failure", [None, RuntimeError("tracker stop failed")])
def test_cleanup_detaches_both_sidecars_and_retains_all_errors(tmp_path, primary_failure):
    events = []

    def close_fiducials():
        events.append("fiducials")
        raise OSError("fiducial manifest disk full")

    def stop_group(tracker_stats=None):
        events.append("scripts")
        raise OSError("script manifest disk full")

    fiducials = SimpleNamespace(close=close_fiducials, info={"error": ""})
    group = SimpleNamespace(stop=stop_group, session={}, metadata_path=tmp_path / "trial.scripts.json")
    stats = SimpleNamespace(last_error="Prior tracker error.")
    recorder = SimpleNamespace(stats=lambda: stats, _last_error=stats.last_error,
                               _script_group=group, _fiducial_session=fiducials)

    _finalize_auxiliary(recorder, failure=primary_failure)

    assert recorder._script_group is None and recorder._fiducial_session is None
    assert events == ["fiducials", "scripts"]
    assert "Prior tracker error." in recorder._last_error
    assert "fiducial manifest disk full" in recorder._last_error
    assert "script manifest disk full" in recorder._last_error
    if primary_failure is not None:
        assert str(primary_failure) == group.session["tracker_error"] == fiducials.info["error"]
        assert len(primary_failure.__notes__) == 2


@pytest.mark.parametrize('tracker_state', ['Gestoppt', 'Recording'])
def test_failed_start_rolls_back_prepared_sources_and_preserves_root_cause(tracker_state):
    events = []

    def stop_tracker(recorder):
        events.append('tracker')
        raise OSError('tracker cleanup failed')

    group = SimpleNamespace(stop=lambda **kwargs: events.append('scripts'),
                            session={}, metadata_path=None)
    recorder = SimpleNamespace(stats=lambda: SimpleNamespace(state=tracker_state), _script_group=group)

    with pytest.raises(ValueError, match='invalid local configuration') as failure:
        with _rollback_failed_start(recorder, stop_tracker):
            raise ValueError('invalid local configuration')

    assert recorder._script_group is None
    if tracker_state == 'Gestoppt':
        assert events == ['scripts']
    else:
        assert events == ['tracker', 'scripts']
        assert any('tracker cleanup failed' in note for note in failure.value.__notes__)


def test_generic_nullable_measurement_status_does_not_assume_force_sensor():
    assert "temperature_C: 21.500" in format_values({"temperature_C": 21.5, "optional": None})
    assert "optional: —" in format_values({"optional": None})
    assert synchronization_status("best_effort_host_time_v1", {"values": {"temperature_C": 21.5}}) == "Software"
    assert synchronization_status("best_effort_host_time_v1", {"values": {"sensor_to_tracker_ms": None}}) == "Software"
    assert "—" in synchronization_status("atracsys_timestamp_correlated_v1", {"values": {"adc_age_at_exposure_us": None}})
    assert "Error" in synchronization_status("simulation", {"error": "unavailable"})


def test_incompatible_tracker_contract_fails_before_any_hook_is_applied():
    class Worker:
        def start_session(self, name, target, metadata, sample_frequency_hz): pass
        def enqueue(self, frame): pass
        def _write_frame(self, writer, frame): pass
        def stop(self): pass
        def stats(self): pass
    class Window:
        def __init__(self): pass
        def _start_recording(self): pass
        def _toggle_recording(self): pass
        def _refresh_recording_status(self): pass
        def _populate_analysis_scripts(self, selected=None): pass
        def _configured_analysis_script(self): pass
        def closeEvent(self): pass
    recording = SimpleNamespace(RecordingWorker=Worker, CSV_COLUMNS=[])
    original = Worker.enqueue
    validate_tracker_contract(recording, Window)
    assert Worker.enqueue is original
    class IncompatibleWorker(Worker):
        def enqueue(self, renamed_parameter): pass
    with pytest.raises(RuntimeError, match="enqueue"):
        validate_tracker_contract(SimpleNamespace(RecordingWorker=IncompatibleWorker, CSV_COLUMNS=[]), Window)
    assert Worker.enqueue is original
    with pytest.raises(RuntimeError, match="CSV"):
        validate_tracker_contract(SimpleNamespace(RecordingWorker=Worker, CSV_COLUMNS=()), Window)
