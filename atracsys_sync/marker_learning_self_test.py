"""Exercise learning and reversible registration through the actual Qt dialog."""
from types import SimpleNamespace as NS

from .learned_geometry import LearnedLibrary


def run(window, output):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QPushButton
    from atracsys_tracker.geometry import GeometryLibrary
    from atracsys_tracker.ui.marker_card import MarkerCard

    learning = window.marker_learning
    previous_library, previous_reload = learning.library, learning.reload
    previous_geometry_library = window.geometry_library
    previous_config = window.config
    previous_frame = window._last_frame
    requests = []
    learning.library = LearnedLibrary(output)
    learning.reload = lambda geometry_id, active, path: requests.append((geometry_id, active, path))
    try:
        learning.show()
        dialog = learning.dialog
        assert dialog is not None
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        learning.name.setText('Synthetic marker')
        existing = next(iter(learning.reserved_ids()), None)
        if existing is not None:
            learning.geometry_id.setValue(existing)
            assert not learning.start.isEnabled() and 'already in use' in learning.status.text()
        chosen = next(i for i in range(450, 1000) if i not in learning.reserved_ids())
        learning.geometry_id.setValue(chosen)
        learning.count.setValue(4)
        learning.start.click()
        learning.timer.stop()
        points = [(0, 0, 900), (0, 45, 900), (55, 0, 900), (55, 55, 900)]
        for i in range(8):
            window._last_frame = NS(frame_counter=i, device_timestamp_us=i*10000, markers=(),
                                    fiducials=[NS(position_mm=p, status='OK') for p in points])
            learning.collect()
        assert len(requests) == 1 and requests[0][1]
        geometry_id = requests[0][0]
        assert geometry_id == chosen
        geometry = learning.library.path(geometry_id)
        original = geometry.read_bytes()
        # A second capture of the same sphere layout must reuse the existing
        # entry rather than adding another competing geometry to the SDK.
        learning.name.setText('Synthetic duplicate')
        learning.geometry_id.setValue(next(i for i in range(1000, 65536) if i not in learning.reserved_ids()))
        learning.start.click()
        learning.timer.stop()
        for i in range(8, 16):
            window._last_frame = NS(frame_counter=i, device_timestamp_us=i*10000, markers=(),
                                    fiducials=[NS(position_mm=p, status='OK') for p in points[::-1]])
            learning.collect()
        assert len(learning.markers) == 1 and len(requests) == 1
        assert 'match' in learning.status.text()
        def select_learned():
            row = next(i for i in range(learning.items.count())
                       if learning.items.item(i).data(Qt.ItemDataRole.UserRole) == geometry_id)
            learning.items.setCurrentRow(row)
        select_learned()
        learning.toggle.click()
        assert not geometry.exists() and not requests[-1][1]
        select_learned()
        learning.toggle.click()
        assert geometry.read_bytes() == original and requests[-1][1]
        learning.dialog.close()
        card = MarkerCard((geometry_id, 1))
        try:
            from .instance_visibility import add_card_remove_action
            add_card_remove_action(card, learning)
            card.findChild(QPushButton, 'disableLearnedMarkerButton').click()
            assert not geometry.exists() and not requests[-1][1]
            learning.show()
            learning.restore_button.click()
            assert geometry.read_bytes() == original
            assert 'Restored 1' in learning.status.text()
        finally:
            card.deleteLater()
        # Exercise the frozen library's sticky enabled-path behavior with an
        # already-scanned, empty project, as when the first marker is learned.
        learning.dialog.close()
        current_library = window.geometry_library = GeometryLibrary(output)
        window.config = NS(auto_enable_geometries=True, enabled_geometry_ids=None)
        learning.library.set_active(geometry_id, False)
        current_library.scan()
        learning.library.set_active(geometry_id, True)
        unavailable = output/'learned_markers'/'disabled_geometry_ids.json'
        unavailable.write_text('null', encoding='utf-8')
        current_library.scan()
        learning.refresh()
        assert current_library.marker_settings_error and not current_library.active_paths()
        assert not window.marker_settings_warning.isHidden()
        assert unavailable.read_text(encoding='utf-8') == 'null'
        unavailable.unlink()
        current_library.scan()
        learning.refresh()
        assert not current_library.active_paths() and window.marker_settings_warning.isHidden()
        learning.prepare_activation({geometry_id})
        current_library.scan()
        assert current_library.active_paths() == (geometry.resolve(),)
        learning.library.set_active(geometry_id, False)
        current_library.scan()
        assert not current_library.active_paths()
        learning.library.set_active(geometry_id, True)
        learning.prepare_activation({geometry_id})
        current_library.scan()
        assert current_library.active_paths() == (geometry.resolve(),)
        return {'passed': True, 'saved_and_restored': True, 'duplicate_rejected': True,
                'card_remove': True,
                'restore_all': True, 'geometry_activation_after_rescan': True,
                'malformed_settings_blocked_and_preserved': True,
                'hardware_used': False}
    finally:
        if learning.dialog is not None:
            learning.dialog.close()
        learning.library, learning.reload = previous_library, previous_reload
        window.geometry_library = previous_geometry_library
        window.config = previous_config
        window._last_frame = previous_frame
        learning.refresh()
