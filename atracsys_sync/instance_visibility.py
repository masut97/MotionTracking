"""Keep the live marker cards tied to current physical observations."""
from math import dist


def prune_registry(registry, predicate):
    removed = {key for key, state in registry._states.items() if predicate(state)}
    for key in removed:
        registry._states.pop(key)
    if removed:
        registry._raw_to_identity = {raw: key for raw, key in registry._raw_to_identity.items()
                                     if key not in removed}
    return removed


def distinct_poses(poses):
    """Discard repeated SDK hypotheses at the same position for display only."""
    ordered = sorted((pose for pose in poses if pose.valid),
                     key=lambda pose: pose.registration_error_mm)
    if len(ordered) < 2:
        return ordered
    result = []
    keys = set()
    for pose in ordered:
        if pose.key in keys or any(
                other.geometry_id == pose.geometry_id
                and dist(other.position_mm, pose.position_mm) <= 1.0 for other in result):
            continue
        result.append(pose)
        keys.add(pose.key)
    return result


def install_registry(registry, hidden_keys):
    from time import monotonic
    original = registry.update

    def update(poses, now=None):
        current = monotonic() if now is None else now
        prune_registry(registry, lambda state: state.identity_key not in hidden_keys
                       and current - state.last_seen_monotonic_s > 4.0)
        return original(distinct_poses(poses), current)

    registry.update = update

def resize_marker_strip(window):
    scroll = getattr(window, 'marker_scroll', None)
    if scroll is None:
        return
    layout = window.marker_layout
    margins = layout.contentsMargins()
    cards = getattr(window, '_marker_cards', {}).values()
    card_height = max((max(card.minimumSizeHint().height(), card.sizeHint().height())
                       for card in cards), default=0)
    height = max(layout.sizeHint().height(), card_height + margins.top() + margins.bottom())
    height += 2 * scroll.frameWidth()
    height += scroll.horizontalScrollBar().sizeHint().height() + 4
    height = max(112, height)
    if scroll.minimumHeight() != height or scroll.maximumHeight() != height:
        scroll.setFixedHeight(height)
    scroll.widget().setMinimumHeight(height - 2 * scroll.frameWidth()
                                     - scroll.horizontalScrollBar().sizeHint().height())


def drop_card(window, key):
    card = window._marker_cards.pop(key, None)
    if card is None:
        return False
    window.marker_layout.removeWidget(card)
    card.deleteLater()
    if window._focused_marker == key:
        window._clear_focus()
    return True


def remove_instance(window, key):
    if not drop_card(window, key):
        return
    window._dismissed_markers.add(key)
    window._refresh_marker_colors_and_instances()
    window.empty_marker_label.setVisible(not window._marker_cards)
    count = len(window._marker_cards)
    window.marker_count_label.setText('1 marker' if count == 1 else f'{count} markers')
    window.restore_markers_button.setVisible(True)
    resize_marker_strip(window)


def add_card_remove_action(card, learning):
    from PySide6.QtWidgets import QPushButton

    hide = card.findChild(QPushButton, 'removeButton')
    if hide is None:
        return
    actions = card.layout().itemAt(card.layout().count() - 1).layout()
    if actions is None or actions.indexOf(hide) < 0:
        return
    remove = QPushButton('Remove', card)
    remove.setObjectName('disableLearnedMarkerButton')
    remove.setToolTip('Stop tracking this geometry, including all its instances. Restore it from the marker library.')
    remove.clicked.connect(lambda _checked=False: learning.remove_from_card(card.geometry_id))
    actions.addWidget(remove)


def install(window_class):
    original_sync = window_class._sync_marker_cards

    def sync_instances(window, states):
        states = tuple(states)
        learning = getattr(window, 'marker_learning', None)
        markers = learning.markers if learning is not None else {}
        # Retain an unmatched card briefly when a marker is occluded. Remove
        # obsolete cards instead of collecting LOST instances indefinitely.
        known = {state.identity_key for state in states}
        window._dismissed_markers.intersection_update(known)
        current = {state.pose.geometry_id for state in states if state.visible}
        visible_states = tuple(state for state in states
                               if state.identity_key not in window._dismissed_markers
                               and (state.visible or state.pose.geometry_id not in current)
                               and (learning is None or state.pose.geometry_id not in learning.disabled)
                               and markers.get(state.pose.geometry_id, ('', True))[1])
        keep = {state.identity_key for state in visible_states}
        existing = set(getattr(window, '_marker_cards', {}))
        for key in tuple(getattr(window, '_marker_cards', {})):
            if key not in keep:
                drop_card(window, key)
        result = original_sync(window, visible_states)
        for card in getattr(window, '_marker_cards', {}).values():
            from PySide6.QtWidgets import QLabel, QPushButton
            if card.geometry_id in markers:
                from PySide6.QtCore import Qt
                label = card.findChild(QLabel, 'markerTitle')
                if label is not None:
                    name = markers[card.geometry_id][0]
                    tooltip = f'{name} · ID {card.geometry_id}'
                    if label.toolTip() != tooltip:
                        label.setText(label.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 155))
                        label.setToolTip(tooltip)
            button = card.findChild(QPushButton, 'removeButton')
            if button is not None and not button.toolTip():
                button.setToolTip('Hide this card. Tracking and recording continue.')
            if learning is not None and card.identity_key not in existing:
                add_card_remove_action(card, learning)
        window.restore_markers_button.setVisible(bool(window._dismissed_markers or window._dismissed_geometry_ids))
        resize_marker_strip(window)
        return result

    window_class._sync_marker_cards = sync_instances
    window_class._remove_marker = remove_instance
