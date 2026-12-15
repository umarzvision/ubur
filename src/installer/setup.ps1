# uBur (formerly Viro) - Windows setup steps, called by uBur_Setup.exe (NSIS).
# Usage: setup.ps1 -Step <premiere|python|deps|ffmpeg|panel|check|uninstall> -AppDir <install dir>
# Exit code 0 = ok. Messages are in English on purpose (installer log shows them without encoding issues).
param([Parameter(Mandatory=$true)][string]$Step, [Parameter(Mandatory=$true)][string]$AppDir)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$Utf8 = New-Object System.Text.UTF8Encoding($false)
$StateFile = Join-Path $AppDir "install_state.json"
$CepDir = Join-Path $env:APPDATA "Adobe\CEP\extensions"
$PanelId = "com.asiaplus.viro"
$PyVer = "3.12.10"

function Say($m) { Write-Output $m }
function Get-State { if (Test-Path $StateFile) { return Get-Content $StateFile -Raw | ConvertFrom-Json } return [pscustomobject]@{} }
function Set-State($k, $v) {
    $s = Get-State
    $s | Add-Member -NotePropertyName $k -NotePropertyValue $v -Force
    [IO.File]::WriteAllText($StateFile, ($s | ConvertTo-Json), $Utf8)
}
function Test-Py($exe) {
    try {
        $v = & $exe -c "import sys;print('%d.%d' % sys.version_info[:2])" 2>$null
        return ($LASTEXITCODE -eq 0) -and ($v -match '^3\.(1[0-3])$')
    } catch { return $false }
}
function Find-Py {
    $c = @()
    try { $p = & py -3.12 -c "import sys;print(sys.executable)" 2>$null; if ($LASTEXITCODE -eq 0 -and $p) { $c += $p.Trim() } } catch {}
    $c += Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"
    $c += "C:\Program Files\Python312\python.exe"
    foreach ($x in @("3.13", "3.11", "3.10")) {
        try { $p = & py -$x -c "import sys;print(sys.executable)" 2>$null; if ($LASTEXITCODE -eq 0 -and $p) { $c += $p.Trim() } } catch {}
    }
    foreach ($e in $c) { if ($e -and (Test-Path $e) -and (Test-Py $e)) { return $e } }
    return $null
}

try {
switch ($Step) {

"premiere" {
    # exit 2 if Premiere is running (installer asks the user to close it)
    if (Get-Process -Name "Adobe Premiere Pro" -ErrorAction SilentlyContinue) { exit 2 }
    exit 0
}

"python" {
    $py = Find-Py
    if (-not $py) {
        Say "Python 3.12 not found - downloading Python $PyVer from python.org..."
        $tmp = Join-Path $env:TEMP "python-$PyVer-amd64.exe"
        Invoke-WebRequest "https://www.python.org/ftp/python/$PyVer/python-$PyVer-amd64.exe" -OutFile $tmp -UseBasicParsing
        Say "Installing Python $PyVer (for current user)..."
        $p = Start-Process $tmp -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_test=0 Shortcuts=0" -Wait -PassThru
        Remove-Item $tmp -ErrorAction SilentlyContinue
        $py = Find-Py
        if (-not $py) { Say "ERROR: Python install failed (code $($p.ExitCode))"; exit 1 }
    }
    Say "Python: $py"
    Set-State "python" $py
    exit 0
}

"deps" {
    $ErrorActionPreference = "Continue"   # pip writes warnings to stderr - not an error
    $py = (Get-State).python
    if (-not $py) { Say "ERROR: python not set"; exit 1 }
    Say "pip: upgrading..."
    & $py -m pip install -q --disable-pip-version-check --upgrade pip 2>&1 | Out-String | Write-Output
    Say "pip: numpy..."
    & $py -m pip install -q --disable-pip-version-check -r (Join-Path $AppDir "requirements.txt") 2>&1 | Out-String | Write-Output
    if ($LASTEXITCODE -ne 0) { Say "ERROR: base libraries failed"; exit 1 }
    Say "pip: mediapipe (faces)..."
    & $py -m pip install -q --disable-pip-version-check -r (Join-Path $AppDir "requirements_smart.txt") 2>&1 | Out-String | Write-Output
    if ($LASTEXITCODE -ne 0) { Say "WARNING: mediapipe failed - uBur will work without face analysis"; exit 3 }
    exit 0
}

"ffmpeg" {
    $bin = Join-Path $AppDir "ffmpeg\bin"
    New-Item -ItemType Directory -Force -Path $bin | Out-Null
    if ((Test-Path (Join-Path $bin "ffmpeg.exe")) -and (Test-Path (Join-Path $bin "ffprobe.exe"))) { Say "ffmpeg: already in place"; exit 0 }
    # 1) already installed in the system? copy next to Viro (Premiere may not see PATH changes)
    $f = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
    $p = Get-Command ffprobe.exe -ErrorAction SilentlyContinue
    if ($f -and $p) {
        Copy-Item $f.Source $bin -Force; Copy-Item $p.Source $bin -Force
        Say "ffmpeg: copied from $($f.Source)"; exit 0
    }
    # 2) download essentials build
    Say "ffmpeg: downloading (~100 MB)..."
    $zip = Join-Path $env:TEMP "viro_ffmpeg.zip"; $ex = Join-Path $env:TEMP "viro_ffmpeg"
    Invoke-WebRequest "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" -OutFile $zip -UseBasicParsing
    if (Test-Path $ex) { Remove-Item $ex -Recurse -Force }
    Expand-Archive -LiteralPath $zip -DestinationPath $ex -Force
    Get-ChildItem $ex -Recurse -Include ffmpeg.exe, ffprobe.exe | ForEach-Object { Copy-Item $_.FullName $bin -Force }
    Remove-Item $zip, $ex -Recurse -Force -ErrorAction SilentlyContinue
    if (-not (Test-Path (Join-Path $bin "ffprobe.exe"))) { Say "ERROR: ffmpeg not installed"; exit 1 }
    Say "ffmpeg: ok"; exit 0
}

"panel" {
    $py = (Get-State).python
    New-Item -ItemType Directory -Force -Path $CepDir | Out-Null
    $dst = Join-Path $CepDir $PanelId
    # keys from the old install (old panel config points to the old program folder)
    $oldCfg = Join-Path $dst "config.json"
    if (Test-Path $oldCfg) {
        try {
            $old = (Get-Content $oldCfg -Raw -Encoding UTF8 | ConvertFrom-Json).toolDir
            $ok = Join-Path $old "keys.json"; $nk = Join-Path $AppDir "keys.json"
            if ($old -and (Test-Path $ok) -and -not (Test-Path $nk)) { Copy-Item $ok $nk; Say "API keys moved from $old" }
        } catch {}
    }
    foreach ($o in @("com.asiaplus.autocut", $PanelId)) {
        $d = Join-Path $CepDir $o
        if (Test-Path $d) { Remove-Item $d -Recurse -Force }
    }
    Copy-Item (Join-Path $AppDir "premiere_panel\$PanelId") $dst -Recurse -Force
    $cfg = [ordered]@{ toolDir = $AppDir; python = $py }
    [IO.File]::WriteAllText((Join-Path $dst "config.json"), ($cfg | ConvertTo-Json), $Utf8)
    foreach ($v in 9..14) {
        $k = "HKCU:\Software\Adobe\CSXS.$v"
        New-Item -Path $k -Force | Out-Null
        Set-ItemProperty -Path $k -Name PlayerDebugMode -Value "1" -Type String
    }
    Say "Premiere panel installed: $dst"
    exit 0
}

"uninstall" {
    $d = Join-Path $CepDir $PanelId
    if (Test-Path $d) { Remove-Item $d -Recurse -Force }
    Say "Premiere panel removed"
    exit 0
}

"check" {
    # the engine checks itself: libraries, ffmpeg, faces, a small synthetic conversation
    $ErrorActionPreference = "Continue"
    $py = (Get-State).python
    $env:PYTHONUTF8 = "1"
    Push-Location $AppDir
    & $py -m ubur --check -o (Join-Path $AppDir "check.txt") 2>$null | Out-Null
    $code = $LASTEXITCODE
    Pop-Location
    Say "self-check finished with code $code, details: check.txt"
    exit $code
}

default { Say "unknown step $Step"; exit 1 }
}
} catch {
    Say ("ERROR: " + $_.Exception.Message)
    exit 1
}
