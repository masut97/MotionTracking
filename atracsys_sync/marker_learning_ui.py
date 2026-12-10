"""Live marker capture and management from the Tools menu."""
import logging
import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (QDialog, QFormLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QSpinBox)

from .learned_geometry import LearnedLibrary, MarkerCapture

LOGGER = logging.getLogger(__name__)


class MarkerLearning:
    def __init__(self, window):
        self.window = window
        self.library = LearnedLibrary(window.geometry_library.project_directory)
        self.dialog = None
        self.capture = None
        self.refresh()

    def refresh(self):
        self.markers = self.library.markers()
        try:
            self.disabled = self.library.disabled_ids()
        except ValueError as error:
            self.settings_error = str(error)
            self.disabled = {entry.geometry_id for entry in self.window.geometry_library.entries}
        else:
            self.settings_error = getattr(self.window.geometry_library, 'marker_settings_error', None)
        warning = getattr(self.window, 'marker_settings_warning', None)
        if warning is not None:
            warning.setVisible(bool(self.settings_error))
            if self.settings_error:
                warning.setToolTip(self.settings_error)

    def available(self):
        w = self.window
        return (w.recorder.stats().state == 'Gestoppt' and w.script_panel.pending is None
                and not w.update_controller.busy()
                and w._calibration_dialog is None and w._step_converter_dialog is None)

    def show(self):
        self.refresh()
        if self.settings_error:
            QMessageBox.warning(self.window, 'Invalid marker settings',
                                f'{self.settings_error}\n\nCorrect the file and restart Motion Tracking.')
            return
        if not self.available():
            QMessageBox.information(self.window, 'Learn marker',
                                    'Finish the recording, update, or open geometry dialog first.')
            return
        if self.dialog is not None:
            self.dialog.raise_()
            self.dialog.activateWindow()
            return
        dialog = self.dialog = QDialog(self.window)
        dialog.setObjectName('markerLearningDialog')
        dialog.setWindowTitle('Learn and manage markers')
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QFormLayout(dialog)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setVerticalSpacing(10)
        layout.setHorizontalSpacing(12)
        instructions = QLabel('Hold one new marker still in view. Clear other markers and reflective '
                              'objects from the scene.')
        instructions.setWordWrap(True)
        layout.addRow(instructions)
        self.name = QLineEdit(dialog)
        self.name.setMaxLength(80)
        self.geometry_id = QSpinBox(dialog)
        self.geometry_id.setRange(0, 2147483647)
        self.geometry_id.setToolTip('Choose an unused geometry ID. The number is stored in the measurement data.')
        reserved = self.reserved_ids()
        self.geometry_id.setValue(next(i for i in range(1000, 2147483648) if i not in reserved))
        self.count = QSpinBox(dialog)
        self.count.setRange(2, 64)
        self.count.setSpecialValueText('Auto')
        layout.addRow('Name', self.name)
        layout.addRow('Geometry ID', self.geometry_id)
        layout.addRow('Sphere count', self.count)
        self.status = QLabel(dialog)
        self.status.setWordWrap(True)
        self.start = QPushButton('Learn marker', dialog)
        self.start.clicked.connect(self.begin)
        self.geometry_id.valueChanged.connect(lambda _: self.validate_id(warn=True))
        layout.addRow(self.start)
        layout.addRow(self.status)
        self.items = QListWidget(dialog)
        self.items.currentItemChanged.connect(self.update_button)
        layout.addRow('Marker library', self.items)
        self.toggle = QPushButton(dialog)
        self.toggle.clicked.connect(self.toggle_selected)
        layout.addRow(self.toggle)
        self.restore_button = QPushButton('Restore all', dialog)
        self.restore_button.clicked.connect(self.restore_all)
        layout.addRow(self.restore_button)
        close = QPushButton('Close', dialog)
        close.clicked.connect(dialog.close)
        layout.addRow(close)
        self.timer = QTimer(dialog)
        self.timer.timeout.connect(self.collect)
        dialog.finished.connect(self.closed)
        self.populate()
        dialog.resize(500, 390)
        dialog.show()

    def closed(self):
        self.timer.stop()
        self.capture = None
        self.initial_frame = None
        self.dialog = None

    def populate(self):
        self.refresh()
        self.items.clear()
        for geometry_id, (name, active) in sorted(self.entries().items()):
            item = QListWidgetItem(f'{name} · ID {geometry_id} · {"active" if active else "removed"}')
            item.setData(Qt.ItemDataRole.UserRole, geometry_id)
            self.items.addItem(item)
        self.update_button()
        for geometry_id, (name, active) in self.markers.items():
            if not active:
                continue
            try:
                match = self.library.similar_marker(self.library.points(geometry_id, True),
                                                    active_only=True, exclude=geometry_id)
            except (OSError, ValueError, KeyError):
                LOGGER.exception('Could not compare learned marker %s', geometry_id)
                continue
            if match:
                self.status.setText(f'“{name}” and “{match[1]}” have nearly identical sphere positions. '
                                    'Keep only one active for reliable identification.')
                break
        self.validate_id()

    def update_button(self, *_):
        if not hasattr(self, 'toggle'):
            return
        item = self.items.currentItem()
        entries = self.entries()
        active = item is not None and entries[item.data(Qt.ItemDataRole.UserRole)][1]
        self.toggle.setText('Remove from tracking' if active else 'Restore to tracking')
        self.toggle.setEnabled(item is not None and self.capture is None and not self.settings_error)
        if hasattr(self, 'restore_button'):
            self.restore_button.setEnabled(self.capture is None and not self.settings_error and (
                bool(self.window._dismissed_markers) or any(not active for _, active in entries.values())))

    def entries(self):
        geometry = self.window.geometry_library
        entries = {entry.geometry_id: (f'Geometry {entry.geometry_id}', entry.geometry_id not in self.disabled)
                   for entry in geometry.entries if entry.valid and
                   (entry.enabled or entry.geometry_id in self.disabled)}
        entries.update(self.markers)
        return entries

    def reserved_ids(self):
        return ({entry.geometry_id for entry in self.window.geometry_library.entries}
                | set(self.library.markers()) | self.library.disabled_ids())

    def validate_id(self, *, warn=False):
        try:
            occupied = self.geometry_id.value() in self.reserved_ids()
        except ValueError as error:
            self.status.setText(str(error))
            self.start.setEnabled(False)
            return False
        self.start.setEnabled(not occupied and self.capture is None and not self.settings_error)
        if occupied and (warn or not self.status.text()):
            self.status.setText(f'Geometry ID {self.geometry_id.value()} is already in use. Choose a different ID.')
        elif not occupied and self.status.text().startswith('Geometry ID '):
            self.status.clear()
        return not occupied and not self.settings_error

    def begin(self):
        if not self.validate_id(warn=True):
            return
        self.capture_name = self.name.text().strip()
        if not self.capture_name:
            self.status.setText('Enter a name.')
            return
        if not self.available():
            return
        self.capture = MarkerCapture(self.count.value() if self.count.value() >= 3 else 0)
        self.capture_id = self.geometry_id.value()
        self.geometry_id.setEnabled(False)
        self.initial_frame = self.window._last_frame
        self.deadline = time.monotonic() + 12
        self.start.setEnabled(False)
        self.update_button()
        self.status.setText('Waiting for stable 3D sphere positions…')
        self.timer.start(80)

    def collect(self):
        if not self.available() or time.monotonic() >= self.deadline:
            self.finish('No stable geometry found. Check visibility, sphere count, and reflections.')
            return
        frame = self.window._last_frame
        if frame is None or frame is self.initial_frame:
            return
        points = self.capture.offer(frame)
        if points is None:
            return
        from atracsys_tracker.step_geometry import geometry_payload, StepGeometryError
        try:
            match = self.library.similar_marker(points)
            if match:
                self.finish(f'These sphere positions match “{match[1]}” (ID {match[0]}). '
                            'Use the existing marker in the library.')
                return
            geometry_id = self.capture_id
            if geometry_id in self.reserved_ids():
                raise ValueError(f'Geometry ID {geometry_id} is already in use.')
            payload = geometry_payload(geometry_id, points)
            path = self.library.add(geometry_id, self.capture_name, payload)
            self.reload(geometry_id, True, path)
        except (OSError, ValueError, KeyError, StopIteration, StepGeometryError) as error:
            self.finish(f'Could not learn marker. {error}')
            return
        self.finish(f'“{self.capture_name}” saved · ID {geometry_id} · {len(points)} spheres. '
                    'The camera is reloading the geometries.')

    def finish(self, message):
        self.timer.stop()
        self.capture = None
        self.initial_frame = None
        self.geometry_id.setEnabled(True)
        self.status.setText(message)
        self.populate()

    def reload(self, geometry_id, active, path):
        from .instance_visibility import drop_card, prune_registry

        w = self.window
        if active:
            self.prepare_activation({geometry_id})
        for key, card in tuple(w._marker_cards.items()):
            if card.geometry_id == geometry_id:
                drop_card(w, key)
        removed = prune_registry(w.marker_registry, lambda state: state.pose.geometry_id == geometry_id)
        w._dismissed_markers.difference_update(removed)
        self.refresh()
        w._sync_marker_cards(w.marker_registry.states())
        w._step_geometry_saved((path,))

    def prepare_activation(self, ids):
        w = self.window
        w.geometry_library._requested_marker_activation = ids
        configured = w.config.enabled_geometry_ids
        if configured is not None or not w.config.auto_enable_geometries:
            w.config.enabled_geometry_ids = sorted(set(configured or ()) | ids)
            w._save_preferences()

    def toggle_selected(self):
        item = self.items.currentItem()
        if item is None or not self.available() or self.capture is not None:
            return
        geometry_id = item.data(Qt.ItemDataRole.UserRole)
        active = not self.entries()[geometry_id][1]
        self.set_tracking(geometry_id, active, self.status.setText)
        self.populate()

    def change_tracking(self, geometry_id, active):
        disabled = self.library.disabled_ids()
        if geometry_id in self.markers:
            if active:
                match = self.library.similar_marker(self.library.points(geometry_id, False),
                                                    active_only=True, exclude=geometry_id)
                if match:
                    raise ValueError(f'“{match[1]}” (ID {match[0]}) has nearly identical geometry.')
            return self.library.set_active(geometry_id, active)
        if active:
            disabled.discard(geometry_id)
        else:
            disabled.add(geometry_id)
        self.library.set_disabled_ids(disabled)
        return None

    def set_tracking(self, geometry_id, active, report):
        if not self.available() or self.capture is not None:
            report('Stop recording or finish the current geometry operation first.')
            return
        try:
            path = self.change_tracking(geometry_id, active)
            self.reload(geometry_id, active, path)
        except (OSError, ValueError, KeyError) as error:
            report(str(error))
            return
        report('Marker restored to tracking.' if active else 'Marker removed from tracking.')

    def remove_from_card(self, geometry_id):
        if not self.available():
            QMessageBox.information(self.window, 'Remove from tracking',
                                    'Stop recording or finish the current geometry operation first.')
            return
        self.set_tracking(geometry_id, False, lambda text: self.window.statusBar().showMessage(text, 7000))

    def restore_all(self):
        if not self.available() or self.capture is not None:
            return
        restored, skipped = [], []
        for geometry_id, (name, active) in sorted(self.entries().items()):
            if not active:
                try:
                    restored.append((geometry_id, self.change_tracking(geometry_id, True)))
                except (OSError, ValueError, KeyError) as error:
                    skipped.append(f'{name}: {error}')
        w = self.window
        if restored:
            self.prepare_activation({geometry_id for geometry_id, _ in restored})
            self.refresh()
            w._step_geometry_saved(tuple(path for _, path in restored if path is not None))
        w._dismissed_markers.clear()
        w._sync_marker_cards(w.marker_registry.states())
        self.populate()
        message = f'Restored {len(restored)} marker geometries.'
        self.status.setText(message + (' Kept inactive: ' + ' · '.join(skipped) if skipped else ''))
