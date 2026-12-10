"""Exercise real Windows shortcuts in an isolated synthetic desktop only."""
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess

import pytest

from atracsys_sync.shortcuts import shortcut_targets, switch_shortcut
from atracsys_sync.version_store import retire_versions

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='Windows shortcuts required')


def powershell(tmp_path, code, *args):
    script = tmp_path / 'test-link.ps1'
    script.write_text(code, encoding='utf-8-sig')
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
                             'Bypass', '-File', str(script), *map(str, args)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def make_link(tmp_path, path, target):
    powershell(tmp_path, '''param($Path,$Target)
$s=(New-Object -ComObject WScript.Shell).CreateShortcut($Path)
$s.TargetPath=$Target
$s.Save()
''', path, target)


def test_legacy_shortcut_is_backed_up_and_migrated_without_touching_other_files(tmp_path):
    app = tmp_path / 'new version/App'; app.mkdir(parents=True)
    desktop = tmp_path / 'fake desktop'; desktop.mkdir()
    legacy = desktop / 'Atracsys Tracking.lnk'
    make_link(tmp_path, legacy, tmp_path / 'old/App/AtracsysLiveTracker_Messskripte.exe')
    before = legacy.read_bytes()
    untouched = desktop / 'measurement.csv'; untouched.write_bytes(b'keep data')
    switch_shortcut(app, desktop=desktop)
    assert not legacy.exists()
    assert (app.parent / 'previous-desktop-shortcut.lnk').read_bytes() == before
    target = powershell(tmp_path, '''param($Path)
$s=(New-Object -ComObject WScript.Shell).CreateShortcut($Path)
@{target=$s.TargetPath;arguments=$s.Arguments} | ConvertTo-Json
''', desktop / 'Motion Tracking.lnk')
    info = json.loads(target)
    assert Path(info['target']) == app / 'AtracsysLiveTracker_Messskripte.exe'
    assert info['arguments'] == '--mode hardware'
    assert untouched.read_bytes() == b'keep data'
    first_backup = (app.parent / 'previous-desktop-shortcut.lnk').read_bytes()
    switch_shortcut(app, desktop=desktop)
    assert (app.parent / 'previous-desktop-shortcut.lnk').read_bytes() == first_backup


def test_foreign_motion_tracking_shortcut_is_never_replaced(tmp_path):
    app = tmp_path / 'App'; app.mkdir()
    desktop = tmp_path / 'desktop'; desktop.mkdir()
    link = desktop / 'Motion Tracking.lnk'
    make_link(tmp_path, link, tmp_path / 'OtherProgram.exe')
    before = link.read_bytes()
    with pytest.raises(RuntimeError):
        switch_shortcut(app, desktop=desktop)
    assert link.read_bytes() == before


def test_foreign_legacy_shortcut_is_preserved(tmp_path):
    app = tmp_path / 'App'; app.mkdir()
    desktop = tmp_path / 'desktop'; desktop.mkdir()
    legacy = desktop / 'Atracsys Tracking.lnk'
    make_link(tmp_path, legacy, tmp_path / 'OtherProgram.exe')
    before = legacy.read_bytes()
    switch_shortcut(app, desktop=desktop)
    assert legacy.read_bytes() == before
    assert (desktop / 'Motion Tracking.lnk').exists()


def test_desktop_and_start_menu_shortcuts_follow_the_update(tmp_path):
    app = tmp_path / 'Neue Version Müller/App'; app.mkdir(parents=True)
    desktop = tmp_path / 'desktop'; desktop.mkdir()
    start_menu = tmp_path / 'Start Menu/Programs/Motion Tracking'; start_menu.mkdir(parents=True)
    old_target = tmp_path / 'old/App/AtracsysLiveTracker_Messskripte.exe'
    for folder in (desktop, start_menu):
        make_link(tmp_path, folder / 'Motion Tracking.lnk', old_target)

    for _ in range(2):
        switch_shortcut(app, desktop=desktop, start_menu=start_menu)
    assert shortcut_targets(desktop=desktop, start_menu=start_menu) == [app / 'AtracsysLiveTracker_Messskripte.exe'] * 2
    for folder in (desktop, start_menu):
        assert [p.name for p in folder.iterdir()] == ['Motion Tracking.lnk']
    assert [p.name for p in app.parent.glob('*.lnk')] == ['previous-desktop-shortcut.lnk']


def test_foreign_start_menu_shortcut_stays_untouched(tmp_path):
    app = tmp_path / 'App'; app.mkdir()
    desktop = tmp_path / 'desktop'; desktop.mkdir()
    start_menu = tmp_path / 'Start Menu'; start_menu.mkdir()
    foreign = start_menu / 'Motion Tracking.lnk'
    make_link(tmp_path, foreign, tmp_path / 'OtherProgram.exe')
    before = foreign.read_bytes()

    switch_shortcut(app, desktop=desktop, start_menu=start_menu)

    assert foreign.read_bytes() == before
    assert (desktop / 'Motion Tracking.lnk').is_file()


@contextmanager
def prevent_shortcut_replacement(path):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create_file = kernel.CreateFileW
    create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create_file.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = create_file(str(path), 0x80000000, 1, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


@pytest.mark.parametrize('locked_location', ['desktop', 'menu'])
def test_update_retry_keeps_the_predecessor_until_all_launchers_are_switched(tmp_path, locked_location):
    store = tmp_path / 'versions'
    old_app = store / ('a' * 12) / 'App'
    new_app = store / ('b' * 12) / 'App'
    for app, revision in ((old_app, 'a' * 40), (new_app, 'b' * 40)):
        (app / 'sync_extension').mkdir(parents=True)
        (app / 'sync_extension/build.json').write_text(json.dumps(
            {'project': 'MotionTracking', 'source_revision': revision}))
        (app / 'config.json').write_text('{}')
    (new_app / 'sync_extension/update.json').write_text(json.dumps({'previous_app': str(old_app)}))
    executable = 'AtracsysLiveTracker_Messskripte.exe'
    old_target, new_target = old_app / executable, new_app / executable
    old_target.touch()
    new_target.touch()
    links = dict(desktop=tmp_path / 'desktop', menu=tmp_path / 'menu')
    for folder in links.values():
        folder.mkdir()
        make_link(tmp_path, folder / 'Motion Tracking.lnk', old_target)
    folders = dict(desktop=links['desktop'], start_menu=links['menu'])
    with prevent_shortcut_replacement(links[locked_location] / 'Motion Tracking.lnk'):
        with pytest.raises(RuntimeError, match='Verknüpfung'):
            switch_shortcut(new_app, **folders)
        targets = shortcut_targets(**folders)
        assert targets == [old_target, new_target if locked_location == 'desktop' else old_target]
        assert retire_versions(new_app, running=[], shortcut_paths=targets) == []
        assert old_target.exists()

    switch_shortcut(new_app, **folders)
    targets = shortcut_targets(**folders)
    assert targets == [new_target, new_target]
    assert [p.name for p in new_app.parent.glob('*.lnk')] == ['previous-desktop-shortcut.lnk']
    assert len(retire_versions(new_app, running=[], shortcut_paths=targets)) == 1
    assert not old_app.exists()
