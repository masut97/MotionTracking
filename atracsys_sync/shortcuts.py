"""Atomic project-shortcut migration, independently testable without Qt/devices."""
import json
from pathlib import Path
import subprocess
import tempfile

SCRIPT = r'''param([string]$Target,[string]$Backup,[string]$Desktop,[string]$StartMenu,[switch]$ListTargets)
$ErrorActionPreference='Stop'
function Get-Sha256([string]$Path){
    $algorithm=[Security.Cryptography.SHA256]::Create()
    $stream=$null
    try{
        $stream=[IO.File]::OpenRead($Path)
        return [BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-','').ToLowerInvariant()
    }finally{
        if($null -ne $stream){$stream.Dispose()}
        $algorithm.Dispose()
    }
}
if(-not $Desktop){
    $Desktop=[Environment]::GetFolderPath('Desktop')
    if(-not $StartMenu){$StartMenu=Join-Path ([Environment]::GetFolderPath('Programs')) 'Motion Tracking'}
}
$link=Join-Path $Desktop 'Motion Tracking.lnk'
$legacy=Join-Path $Desktop 'Atracsys Tracking.lnk'
$menuLink=if($StartMenu){Join-Path $StartMenu 'Motion Tracking.lnk'}
$shell=New-Object -ComObject WScript.Shell
function Is-ProjectLink([string]$Path){
    return [IO.Path]::GetFileName($shell.CreateShortcut($Path).TargetPath) -eq 'AtracsysLiveTracker_Messskripte.exe'
}
if($ListTargets){
    [Console]::OutputEncoding=New-Object Text.UTF8Encoding($false)
    $targets=@(foreach($path in @($link,$legacy,$menuLink)){
        if($path -and (Test-Path -LiteralPath $path)){ $shell.CreateShortcut($path).TargetPath }
    })
    ConvertTo-Json -InputObject $targets -Compress
    exit 0
}
function Set-ProjectLink([string]$Path){
    $workingDirectory=Split-Path $Target
    if(Test-Path -LiteralPath $Path){
        $current=$shell.CreateShortcut($Path)
        if($current.TargetPath -eq $Target -and $current.WorkingDirectory -eq $workingDirectory -and $current.Arguments -eq '--mode hardware'){return}
    }
    $temporary=Join-Path (Split-Path $Path) ('MotionTracking-update-' + [Guid]::NewGuid().ToString() + '.lnk')
    $replaceBackup=$temporary+'.bak'
    try {
        $shortcut=$shell.CreateShortcut($temporary)
        $shortcut.TargetPath=$Target
        $shortcut.WorkingDirectory=$workingDirectory
        $shortcut.Arguments='--mode hardware'
        $shortcut.IconLocation=(Join-Path $workingDirectory 'assets\motion_tracking.ico')+',0'
        $shortcut.Save()
        if(Test-Path -LiteralPath $Path){[IO.File]::Replace($temporary,$Path,$replaceBackup)}
        else{[IO.File]::Move($temporary,$Path)}
    } finally {
        if(Test-Path -LiteralPath $temporary){Remove-Item -LiteralPath $temporary}
        if(Test-Path -LiteralPath $replaceBackup){Remove-Item -LiteralPath $replaceBackup}
    }
}
$source=$null
if(Test-Path -LiteralPath $link){
    if(-not (Is-ProjectLink $link)){throw 'Motion Tracking shortcut belongs to another application'}
    $source=$link
}elseif((Test-Path -LiteralPath $legacy) -and (Is-ProjectLink $legacy)){$source=$legacy}
if($menuLink -and (Test-Path -LiteralPath $menuLink) -and (Is-ProjectLink $menuLink)){
    Set-ProjectLink $menuLink
}
if($source -and ($source -ne $link -or $shell.CreateShortcut($source).TargetPath -ne $Target)){
    $sourceHash=Get-Sha256 $source
    if((Test-Path -LiteralPath $Backup) -and (Get-Sha256 $Backup) -ne $sourceHash){
        $Backup=$Backup+'.'+[Guid]::NewGuid().ToString()+'.lnk'
    }
    if(-not (Test-Path -LiteralPath $Backup)){Copy-Item -LiteralPath $source -Destination $Backup}
    if((Get-Sha256 $Backup) -ne $sourceHash){throw 'Shortcut backup verification failed'}
}
Set-ProjectLink $link
if($source -eq $legacy){Remove-Item -LiteralPath $legacy}
'''


def _run_shortcut_script(arguments, desktop, start_menu):
    with tempfile.TemporaryDirectory(prefix='motion-tracking-shortcut-') as temporary:
        script = Path(temporary) / 'shortcut.ps1'
        script.write_text(SCRIPT, encoding='utf-8-sig')
        command = ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                   '-File', str(script), *arguments]
        if desktop is not None:
            command.extend(['-Desktop', str(desktop)])
        if start_menu is not None:
            command.extend(['-StartMenu', str(start_menu)])
        return subprocess.run(command, capture_output=True, timeout=20,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def switch_shortcut(app, *, desktop=None, start_menu=None):
    app = Path(app).resolve()
    result = _run_shortcut_script(['-Target', str(app / 'AtracsysLiveTracker_Messskripte.exe'),
                                   '-Backup', str(app.parent / 'previous-desktop-shortcut.lnk')],
                                  desktop, start_menu)
    if result.returncode:
        raise RuntimeError(f'Neue Version ist geprüft, aber die Verknüpfung konnte nicht umgestellt werden: {app}')


def shortcut_targets(*, desktop=None, start_menu=None):
    """Resolve known project launchers before dropping an old installation."""
    result = _run_shortcut_script(['-ListTargets'], desktop, start_menu)
    if result.returncode:
        raise OSError('Cannot verify launcher targets before retiring old versions')
    return [Path(target).resolve() for target in json.loads(result.stdout) if target]
