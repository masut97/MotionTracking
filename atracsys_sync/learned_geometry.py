"""Build a marker from stationary stereo observations and keep its files local."""
from pathlib import Path
import json
import logging
import os
from tempfile import NamedTemporaryFile

import numpy as np

LOGGER = logging.getLogger(__name__)


class MarkerCapture:
    def __init__(self, expected=0, frames=8, tolerance_mm=0.5):
        self.expected = expected
        self.frames = frames
        self.tolerance = tolerance_mm
        self.samples = []
        self.identity = None

    def offer(self, frame):
        identity = (frame.frame_counter, frame.device_timestamp_us)
        if self.identity == identity:
            return None
        self.identity = identity
        points = np.asarray([f.position_mm for f in frame.fiducials
                             if str(f.status).strip().lower() in {'ok', '0', '0x00000000'}])
        if (frame.markers or not 3 <= len(points) <= 64 or
                (self.expected and len(points) != self.expected) or
                points.shape != (len(points), 3) or not np.isfinite(points).all()):
            self.samples.clear()
            return None
        if self.samples:
            reference = self.samples[0]
            if len(points) != len(reference):
                self.samples.clear()
            else:
                distances = np.linalg.norm(reference[:, None] - points[None, :], axis=2)
                nearest = distances.argmin(axis=1)
                if (len(set(nearest)) != len(points) or
                        np.max(distances[np.arange(len(reference)), nearest]) > self.tolerance):
                    self.samples.clear()
                else:
                    points = points[nearest]
        self.samples.append(points)
        if len(self.samples) < self.frames:
            return None
        mean = np.mean(self.samples, axis=0)
        return mean - mean.mean(axis=0)


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class LearnedLibrary:
    """Inactive geometries live below the SDK's non-recursive search directory."""
    def __init__(self, geometry_directory):
        self.root = Path(geometry_directory)
        self.storage = self.root / 'learned_markers'

    def path(self, geometry_id, active=True):
        return (self.root if active else self.storage) / f'geometry{geometry_id}.json5'

    def owns_id(self, geometry_id):
        return (self.path(geometry_id, False).exists() or
                (self.storage / f'{geometry_id}.name.json').exists())

    def disabled_ids(self):
        path = self.storage / 'disabled_geometry_ids.json'
        try:
            values = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return set()
        except (OSError, ValueError) as error:
            raise ValueError(f'Cannot read marker settings: {path}') from error
        if not isinstance(values, list) or any(type(value) is not int or not 0 <= value <= 2147483647
                                                for value in values):
            raise ValueError(f'Invalid marker settings: {path}')
        return set(values)

    def set_disabled_ids(self, ids):
        write_json(self.storage / 'disabled_geometry_ids.json', sorted(ids))

    def markers(self):
        result = {}
        for label in self.storage.glob('*.name.json'):
            stem = label.name.removesuffix('.name.json')
            if not stem.isascii() or not stem.isdecimal():
                continue
            geometry_id = int(stem)
            try:
                name = json.loads(label.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                LOGGER.warning('Could not read marker name: %s', label.name)
                continue
            if not isinstance(name, str) or not name.strip():
                continue
            active = self.path(geometry_id).is_file()
            if active or self.path(geometry_id, False).is_file():
                result[geometry_id] = (name, active)
        return result

    def add(self, geometry_id, name, payload):
        name = name.strip()
        if not name:
            raise ValueError('Enter a name.')
        path = self.path(geometry_id)
        label = self.storage / f'{geometry_id}.name.json'
        if path.exists() or self.owns_id(geometry_id):
            raise ValueError(f'Geometry ID {geometry_id} is already in use.')
        write_json(label, name)
        try:
            write_json(path, payload)
        except OSError:
            label.unlink(missing_ok=True)
            raise
        return path

    def similar_marker(self, points, *, active_only=False, exclude=None):
        """Find a learned marker with interchangeable relative sphere positions."""
        from scipy.optimize import linear_sum_assignment

        points = np.asarray(points, dtype=float)
        if not np.isfinite(points).all():
            return None

        def distances(values):
            return np.linalg.norm(values[:, None] - values[None, :], axis=2)

        measured = distances(points)
        fingerprint = np.sort(measured, axis=1)
        for geometry_id, (name, active) in self.markers().items():
            if geometry_id == exclude or (active_only and not active):
                continue
            reference = self.points(geometry_id, active)
            if reference.shape != points.shape or not np.isfinite(reference).all():
                continue
            pairwise = distances(reference)
            errors = np.linalg.norm(fingerprint[:, None] - np.sort(pairwise, axis=1)[None, :], axis=2)
            _, order = linear_sum_assignment(errors)
            if np.max(np.abs(measured - pairwise[np.ix_(order, order)])) <= 0.3:
                return geometry_id, name
        return None

    def points(self, geometry_id, active):
        payload = json.loads(self.path(geometry_id, active).read_text(encoding='utf-8-sig'))
        return np.asarray([point['position'] for point in payload['fiducials']], dtype=float)

    def set_active(self, geometry_id, active):
        current = self.path(geometry_id, not active)
        target = self.path(geometry_id, active)
        if target.exists():
            raise ValueError(f'Geometry ID {geometry_id} is already in use.')
        current.rename(target)
        return target


def install_geometry_filter(library_class):
    from dataclasses import replace

    scan = library_class.scan

    def filtered(library, *args, **kwargs):
        scan(library, *args, **kwargs)
        try:
            disabled = LearnedLibrary(library.project_directory).disabled_ids()
        except ValueError as error:
            library.marker_settings_error = str(error)
            LOGGER.warning('%s. No marker geometries were activated.', error)
            disabled = {entry.geometry_id for entry in library.entries}
        else:
            library.marker_settings_error = None
            requested = getattr(library, '_requested_marker_activation', set()).difference(disabled)
            for entry in library.entries:
                if (entry.geometry_id in requested and entry.valid and
                        entry.duplicate_of is None and not entry.enabled):
                    library.set_enabled(entry.path, True)
            library._requested_marker_activation = set()
        library._entries = [replace(entry, enabled=False) if entry.enabled and entry.geometry_id in disabled else entry
                            for entry in library.entries]
        return library.entries

    library_class.scan = filtered
