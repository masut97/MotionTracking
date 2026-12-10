from types import SimpleNamespace as NS

import numpy as np
import pytest

from atracsys_sync.learned_geometry import LearnedLibrary, MarkerCapture, install_geometry_filter


def frame(number, points, markers=()):
    return NS(frame_counter=number, device_timestamp_us=number*5000, markers=markers,
              fiducials=[NS(position_mm=p, status='OK') for p in points])


def test_capture_requires_distinct_stable_frames_and_matches_reordered_points():
    points = np.array([[10., 20, 500], [55, 21, 503], [16, 75, 501]])
    capture = MarkerCapture(expected=3, frames=3)
    assert capture.offer(frame(1, points)) is None
    assert capture.offer(frame(1, points)) is None
    assert capture.offer(frame(2, points+3)) is None
    assert capture.offer(frame(3, points, markers=(object(),))) is None
    assert capture.offer(frame(4, points)) is None
    assert capture.offer(frame(5, points[::-1]+0.1)) is None
    learned = capture.offer(frame(6, points))
    assert np.allclose(learned, points-points.mean(axis=0))


def test_library_preserves_payload_across_remove_and_restore(tmp_path):
    library = LearnedLibrary(tmp_path)
    path = library.add(1000, 'Prüfmarker', {'geometry': {'id': 1000}})
    original = path.read_bytes()
    assert library.markers() == {1000: ('Prüfmarker', True)}
    inactive = library.set_active(1000, False)
    assert not path.exists() and inactive.read_bytes() == original
    assert LearnedLibrary(tmp_path).markers() == {1000: ('Prüfmarker', False)}
    with pytest.raises(ValueError):
        library.add(1000, 'duplicate', {})
    library.set_active(1000, True)
    assert path.read_bytes() == original and not inactive.exists()


def test_library_detects_reordered_near_duplicate_across_activation_states(tmp_path):
    library = LearnedLibrary(tmp_path)
    points = np.array([[10., 20, 500], [55, 21, 503], [16, 75, 501], [61, 55, 510]])
    library.add(1000, '451', {'fiducials': [{'position': p.tolist()} for p in points]})
    measured = points[[2, 0, 3, 1]] + [20, 50, 100]
    assert library.similar_marker(measured) == (1000, '451')
    assert library.similar_marker(measured * 1.05) is None
    library.set_active(1000, False)
    assert library.similar_marker(measured, active_only=True) is None
    assert library.similar_marker(measured) == (1000, '451')


def test_disabled_project_geometry_survives_rescan_and_restore(tmp_path):
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class Entry:
        geometry_id: int
        enabled: bool = True

    class Library:
        project_directory = tmp_path

        @property
        def entries(self):
            return tuple(self._entries)

        def scan(self, auto_enable=True):
            self._entries = [Entry(351, auto_enable), Entry(451, auto_enable)]

    store = LearnedLibrary(tmp_path)
    store.set_disabled_ids({351})
    install_geometry_filter(Library)
    assert Library().scan() == (Entry(351, False), Entry(451))
    store.set_disabled_ids(set())
    assert Library().scan() == (Entry(351), Entry(451))


@pytest.mark.parametrize('malformed', ['', '{', 'null', '451', '{"451": true}', '[true]', '["451"]', '[2147483648]'])
def test_invalid_exclusion_list_blocks_geometries_without_overwriting_file(tmp_path, malformed):
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class Entry:
        geometry_id: int
        enabled: bool = True

    class Library:
        project_directory = tmp_path

        @property
        def entries(self):
            return tuple(self._entries)

        def scan(self):
            self._entries = [Entry(351), Entry(451)]

    store = LearnedLibrary(tmp_path)
    store.storage.mkdir()
    path = store.storage / 'disabled_geometry_ids.json'
    path.write_text(malformed)
    install_geometry_filter(Library)
    library = Library()
    assert library.scan() == (Entry(351, False), Entry(451, False))
    assert 'marker settings' in library.marker_settings_error
    assert path.read_text() == malformed
    store.set_disabled_ids({451})
    assert library.scan() == (Entry(351), Entry(451, False))
    assert library.marker_settings_error is None
