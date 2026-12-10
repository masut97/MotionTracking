from types import SimpleNamespace as NS

from atracsys_sync.instance_visibility import distinct_poses, install, install_registry, remove_instance
from atracsys_sync.marker_selection import visible_marker_choices


def test_remove_one_instance_does_not_hide_sibling_or_filter_recording():
    events=[]
    def widget(name):
        return NS(deleteLater=lambda:events.append(('delete',name)),
                  setVisible=lambda value:events.append((name,value)),
                  setText=lambda value:events.append((name,value)))
    first,second=widget('first'),widget('second')
    window=NS(_marker_cards={(301,1):first,(301,2):second},_dismissed_markers=set(),
              _dismissed_geometry_ids=set(),_focused_marker=(301,1),
              marker_layout=NS(removeWidget=lambda card:events.append(('remove',card))),
              _clear_focus=lambda:events.append(('clear_focus',True)),
              _refresh_marker_colors_and_instances=lambda:None,
              empty_marker_label=widget('empty'),marker_count_label=widget('count'),
              restore_markers_button=widget('restore'))
    # No recorder is supplied: hiding a card must never touch recording filters.
    remove_instance(window,(301,1))
    assert window._marker_cards=={(301,2):second}
    assert window._dismissed_markers=={(301,1)}
    assert not window._dismissed_geometry_ids
    assert ('count','1 marker') in events
    remove_instance(window,(301,1))  # repeated click is harmless
    assert window._marker_cards=={(301,2):second}


def test_hidden_instance_stays_hidden_until_restored_and_sibling_is_selectable():
    class Window:
        def _sync_marker_cards(self,states):
            self.received=states
        _remove_marker=None
    install(Window)
    window=Window()
    window._dismissed_markers={(301,1)};window._dismissed_geometry_ids=set()
    window.restore_markers_button=NS(setVisible=lambda _:None)
    def state(identity,tracking):
        return NS(identity_key=(301,identity),identity_id=identity,visible=True,
                  age_ms=lambda:0,pose=NS(valid=True,geometry_id=301,tracking_id=tracking))
    states=(state(1,20),state(2,21))
    window._sync_marker_cards(states)
    assert window.received==(states[1],)
    window.status_store=NS(get=lambda:NS(connected=True))
    window.marker_registry=NS(states=lambda:states)
    assert list(visible_marker_choices(window))==['301:21']
    window._dismissed_markers.clear()
    window._sync_marker_cards(states)
    assert window.received==states
    assert list(visible_marker_choices(window))==['301:20','301:21']


def test_overlapping_hypotheses_are_deduplicated_but_separate_markers_are_preserved():
    def pose(track, x, error):
        return NS(key=(451, track), geometry_id=451, valid=True,
                  position_mm=(x, 0, 0), registration_error_mm=error)
    duplicate = pose(11, 0, 0.2)
    best = pose(12, 0.3, 0.1)
    sibling = pose(13, 30, 0.3)
    assert distinct_poses([duplicate, sibling, best]) == [best, sibling]


def test_expired_track_is_pruned_but_hidden_identity_can_be_reacquired():
    gone = NS(identity_key=(451, 1), last_seen_monotonic_s=3)
    hidden = NS(identity_key=(451, 2), last_seen_monotonic_s=3)
    registry = NS(update=lambda _poses, _now: None,
                  _states={gone.identity_key: gone, hidden.identity_key: hidden},
                  _raw_to_identity={(451, 10): gone.identity_key, (451, 20): hidden.identity_key})
    install_registry(registry, {hidden.identity_key})
    registry.update([], 8)
    assert registry._states == {hidden.identity_key: hidden}
    assert registry._raw_to_identity == {(451, 20): hidden.identity_key}
