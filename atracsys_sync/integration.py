"""Explicit hooks into the inspected installed version; original modules stay intact."""
from __future__ import annotations

from contextlib import contextmanager
import time


def _finalize_auxiliary(recorder, tracker_stats=None, failure=None):
    """Close both sidecar writers independently and retain any prior error."""
    fiducials = getattr(recorder, "_fiducial_session", None)
    group = getattr(recorder, "_script_group", None)
    recorder._fiducial_session = recorder._script_group = None
    problems = []
    if fiducials is not None:
        if failure is not None and not fiducials.info["error"]:
            fiducials.info["error"] = str(failure) or type(failure).__name__
        try:
            if not fiducials.close()["complete"] and failure is None:
                problems.append("Fiducial export is incomplete. See the .fiducials.json file.")
        except Exception as error:
            problems.append(f"Could not finalize fiducial export: {error}")
    if group is not None:
        if failure is not None and group.metadata_path is not None:
            group.session.setdefault("tracker_error", str(failure) or type(failure).__name__)
        try:
            group.stop(tracker_stats=tracker_stats)
            if group.session.get("state") == "incomplete" and failure is None:
                problems.append("Measurement script recording is incomplete. See the .scripts.json file.")
        except Exception as error:
            problems.append(f"Could not finalize measurement scripts: {error}")
    if problems:
        if failure is not None:
            for problem in problems:
                failure.add_note(problem)
        previous_error = getattr(recorder, "_last_error", "")
        recorder._last_error = " ".join(dict.fromkeys(filter(None, [previous_error, *problems])))


@contextmanager
def _rollback_failed_start(recorder, stop_tracker):
    try:
        yield
    except Exception as error:
        tracker_stats = None
        try:
            if recorder.stats().state != "Gestoppt":
                tracker_stats = stop_tracker(recorder)
        except Exception as cleanup_error:
            error.add_note(f"Could not finalize tracker recording: {cleanup_error}")
        _finalize_auxiliary(recorder, tracker_stats=tracker_stats, failure=error)
        raise


def install():
    from atracsys_tracker import recording
    from atracsys_tracker.ui.main_window import MainWindow
    from atracsys_tracker.ui import main_window
    from .external_control import RegistryControl
    from .layout import organize_window
    from .analysis_selection import populate
    from .panel import ScriptPanel
    from .adapter import validate_tracker_contract
    from atracsys_tracker.adapters.native_bridge import NativeBridgeAdapter
    from .network import discover_camera
    from atracsys_tracker.acquisition import AcquisitionWorker
    from atracsys_tracker.adapters.base import FrameTimeoutError
    from .camera_health import CameraGuard, GuardedAdapter, StreamHealth
    from .overlay_performance import install as install_fast_outlines
    from .fiducial_export import ObservedAdapter, FiducialSession, load_geometries

    Worker = recording.RecordingWorker
    if getattr(Worker, "_measurement_extension_installed", False):
        return
    from .english import install as install_english
    install_english()
    from atracsys_tracker.geometry import GeometryLibrary
    from .learned_geometry import install_geometry_filter
    install_geometry_filter(GeometryLibrary)
    install_fast_outlines()
    from .step_import import install as install_step_import
    install_step_import()
    main_window.WindowsRegistryControl = RegistryControl
    validate_tracker_contract(recording, MainWindow, NativeBridgeAdapter)
    from .instance_visibility import install as install_instance_visibility
    install_instance_visibility(MainWindow)

    start_original = Worker.start_session
    enqueue_original = Worker.enqueue
    write_original = Worker._write_frame
    stop_original = Worker.stop
    window_init = MainWindow.__init__
    window_start = MainWindow._start_recording
    window_toggle = MainWindow._toggle_recording
    window_refresh = MainWindow._refresh_recording_status
    window_close = MainWindow.closeEvent
    bridge_connect = NativeBridgeAdapter.connect
    new_adapter = AcquisitionWorker._new_adapter
    launch_analysis = MainWindow._maybe_launch_analysis

    def guarded_adapter(self, *args, **kwargs):
        if not hasattr(self, "_camera_health"):
            self._camera_health = StreamHealth()
        return ObservedAdapter(GuardedAdapter(new_adapter(self, *args, **kwargs),
                                             self._camera_health, FrameTimeoutError), self)

    def maybe_analyze(self, *args, **kwargs):
        if getattr(self.recorder, "_camera_abort", False):
            return
        return launch_analysis(self, *args, **kwargs)

    def connect_bridge(self, *args, **kwargs):
        discover_camera(self.sdk_root)
        return bridge_connect(self, *args, **kwargs)

    extra_columns = ["shared_sample_index", "time_since_start_s", "synchronization"]
    recording.CSV_COLUMNS.extend(c for c in extra_columns if c not in recording.CSV_COLUMNS)

    def start_session(self, *args, **kwargs):
        group = getattr(self, "_script_group", None)
        context = None
        fiducial_definitions, fiducial_info = {}, {}
        with _rollback_failed_start(self, stop_original):
            root = getattr(self, '_coordinate_project_root', None)
            if root is not None:
                # Read local files before establishing either recording clock.
                # The fixed RecordingWorker contract puts metadata third, or in a keyword.
                from .coordinate_context import snapshot
                metadata = kwargs.get('metadata', args[2] if len(args) > 2 else {})
                names = metadata.get('geometry_files', ()) if isinstance(metadata, dict) else ()
                context = snapshot(root, names)
                fiducial_definitions, fiducial_info = load_geometries(root, names)
            # Hold the existing re-entrant lock until auxiliary writers are initialized.
            # The acquisition and write hooks acquire it before consuming a frame.
            with self._lock:
                health = self._camera_source._camera_health.snapshot()
                if not health["stable"]:
                    raise RuntimeError("The camera stream is still stabilizing. Start again once it is ready.")
                self._camera_epoch = health["epoch"]
                self._camera_last_sample = time.monotonic()
                self._camera_abort = False
                self._overflow_interval_open = False
                self._sync_ticks = {}
                result = start_original(self, *args, **kwargs)
                from .project_identity import VERSION
                self._metadata['base_application_version']=getattr(recording,'__version__',None)
                self._metadata['motion_tracking_version']=VERSION
                camera_adapter = getattr(self._camera_source, '_adapter', None)
                info = getattr(camera_adapter, 'measurement_info', lambda: {})()
                fiducial_info.update(info)
                self._fiducial_session = FiducialSession(
                    self._csv_path, self._session_id, self._started_monotonic,
                    fiducial_definitions, fiducial_info)
                self._metadata['fiducial_export'] = {
                    'csv': str(self._fiducial_session.path),
                    'manifest': str(self._fiducial_session.manifest),
                    'source': fiducial_info.get('source', 'received_stereo_image_frames'),
                    'sampling': fiducial_info.get('sampling', 'Independent image rate, not high-rate pose samples'),
                    'coordinates': 'Measured camera coordinates in mm; no synthesized positions',
                    'point_numbering': ('Original SDK correspondences' if info else
                                        'Unique geometric matching, not original SDK correspondences')}
                if group is not None:
                    self._script_started_counter = time.perf_counter()
                    group.begin_recording(self._csv_path, self._session_id, self._script_started_counter)
                    self._metadata["measurement_scripts"] = {
                        "manifest": str(group.metadata_path), "hardware_synchronized": False,
                        "mode": group.synchronization, "clock": "Windows QueryPerformanceCounter"}
                if context is not None:
                    self._metadata['coordinate_context'] = context
                return result

    def enqueue(self, frame):
        with self._lock:
            group = getattr(self, "_script_group", None)
            if frame.computer_monotonic_s < getattr(self, "_started_monotonic", 0):
                return False
            from .measurement_channel import enqueue_joint_frame
            accepted = enqueue_joint_frame(self, frame, enqueue_original)
            if accepted:
                self._camera_last_sample = time.monotonic()
            if accepted and group is not None and group.recording:
                tick = group.frame(frame, reference_time_s=time.perf_counter())
                self._sync_ticks[(frame.frame_counter, frame.computer_monotonic_s)] = tick
            return accepted

    def write_frame(self, writer, frame):
        fiducials = getattr(self, '_fiducial_session', None)
        if fiducials is not None and getattr(frame, 'pixel_format', '') == 'MEASUREMENT_V1':
            fiducials.offer(frame)
            if fiducials.info['measurement_ring_drops']:
                self._metadata['camera_data_incomplete'] = True
            if fiducials.info['incomplete_sdk_frames']:
                self._metadata['fiducial_data_incomplete'] = True
        with self._lock:
            group = getattr(self, "_script_group", None)
            tick = getattr(self, "_sync_ticks", {}).pop((frame.frame_counter, frame.computer_monotonic_s), None)
        if tick is None:
            return write_original(self, writer, frame)
        synchronization = group.synchronization if group is not None else "not_synchronized"

        class Writer:
            def writerow(_, row):
                row.update(computer_monotonic_s=tick["computer_monotonic_s"],
                           shared_sample_index=tick["sample_index"], time_since_start_s=tick["time_s"],
                           synchronization=synchronization)
                return writer.writerow(row)

        return write_original(self, Writer(), frame)

    def stop(self, *args, **kwargs):
        try:
            result = stop_original(self, *args, **kwargs)
        except Exception as error:
            _finalize_auxiliary(self, failure=error)
            raise
        _finalize_auxiliary(self, tracker_stats=result)
        return self.stats()

    def init_window(self, *args, **kwargs):
        window_init(self, *args, **kwargs)
        from .instance_visibility import install_registry
        install_registry(self.marker_registry, self._dismissed_markers)
        self.recorder._camera_source = self.acquisition
        self.acquisition._fiducial_recorder = self.recorder
        self.recorder._coordinate_project_root = self.project_root
        self.camera_guard = CameraGuard(self)
        self.script_panel = ScriptPanel(self, window_start)
        self.centralWidget().layout().insertWidget(3, self.script_panel)
        organize_window(self, self.script_panel)
        from .measurement_ui import MeasurementRateController
        self.measurement_rate_controller = MeasurementRateController(self)
        from .branding import apply as apply_branding
        apply_branding(self)
        from .bootstrap import NORMAL_GUI_START
        if NORMAL_GUI_START:
            from .version_store import retire_in_background
            retire_in_background(self.project_root)

    def start_window(self, *args, **kwargs):
        if (getattr(self.geometry_library, 'marker_settings_error', None)
                or self.marker_learning.settings_error):
            self._set_recording_message('Marker settings are invalid. See the marker warning below.', 'error')
            return False
        if self.marker_learning.dialog is not None:
            self._set_recording_message('Close the marker library before recording.', 'ready')
            return
        free = getattr(self, 'free_analysis_controller', None)
        if free is not None and free.busy():
            self._set_recording_message('Finish the current marker assignment or analysis first.', 'ready')
            return
        updater = getattr(self, "update_controller", None)
        if updater is not None and updater.busy():
            self._set_recording_message("Wait for the update to finish.", "ready")
            return
        return self.script_panel.start_recording(*args, **kwargs)

    def toggle_window(self):
        if self.script_panel.pending is not None:
            self.script_panel.cancel()
            return
        return window_toggle(self)

    def refresh_window(self, *args, **kwargs):
        result = window_refresh(self, *args, **kwargs)
        panel = getattr(self, "script_panel", None)
        if panel is not None and panel.pending is not None:
            self._set_recording_message("Preparing devices…", "ready")
        zwick = getattr(self, 'zwick_controller', None)
        if zwick is not None:
            zwick.refresh()
        return result

    def poll_external(self, now):
        controller = getattr(self, 'zwick_controller', None)
        if controller is not None:
            controller.poll(now)

    def close_window(self, event):
        free = getattr(self, 'free_analysis_controller', None)
        if free is not None and free.busy():
            self._set_recording_message('Wait for the custom analysis to finish before closing.', 'ready')
            event.ignore()
            return
        retrospective = getattr(self, 'retrospective_controller', None)
        if retrospective is not None and retrospective.busy():
            self._set_recording_message('Wait for historical ROM analysis to finish before closing.', 'ready')
            event.ignore()
            return
        updater = getattr(self, "update_controller", None)
        if updater is not None and updater.busy():
            updater.status.setText("Wait for the update to finish before closing.")
            event.ignore()
            return
        try:
            window_close(self, event)
        finally:
            self.script_panel.shutdown()

    Worker.start_session = start_session
    Worker.enqueue = enqueue
    Worker._write_frame = write_frame
    Worker.stop = stop
    Worker._measurement_extension_installed = True
    MainWindow.__init__ = init_window
    MainWindow._start_recording = start_window
    MainWindow._toggle_recording = toggle_window
    MainWindow._refresh_recording_status = refresh_window
    MainWindow._poll_external_control = poll_external
    MainWindow.closeEvent = close_window
    MainWindow._maybe_launch_analysis = maybe_analyze
    MainWindow._populate_analysis_scripts = populate
    AcquisitionWorker._new_adapter = guarded_adapter
    NativeBridgeAdapter.connect = connect_bridge
