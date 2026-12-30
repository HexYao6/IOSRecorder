[CmdletBinding()]
param(
    [string]$Deb = ""
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Key = Join-Path $env:USERPROFILE ".ssh\iosrecorder_ed25519"
$KnownHosts = Join-Path $env:USERPROFILE ".ssh\known_hosts"
$Port = 2222
$Target = "root@127.0.0.1"
$RemoteDir = "/var/mobile/IOSRecorder"
$Pkg = "com.hexy.iosrecorder"
$TestPkg = "com.hexy.iosrecorder.testapps"

$ts = Get-Date -Format "yyyyMMdd-HHmmss"
$logDir = Join-Path $Root "logs\install"
New-Item -ItemType Directory -Force $logDir | Out-Null
$logFile = Join-Path $logDir ("install-" + $ts + ".log")

function Log([string]$msg) {
    Write-Output $msg
    Add-Content -Path $logFile -Value $msg -Encoding UTF8
}

function Fail([string]$msg) {
    Log ("ERROR: " + $msg)
    exit 1
}

function Run-Ssh([string]$cmd) {
    $out = & ssh -i $Key -p $Port -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$KnownHosts $Target $cmd
    $code = $LASTEXITCODE
    return @{ Code = $code; Out = (($out | Out-String).Trim()) }
}

function Get-ShaLine([string]$name) {
    $line = Get-Content $shaFile | Where-Object { $_ -match ("\s" + [regex]::Escape($name) + "$") } | Select-Object -First 1
    return $line
}

if (-not (Test-Path $Key)) { Fail ("SSH key missing: " + $Key) }
if (-not (Test-Path $KnownHosts)) { Fail ("known_hosts missing: " + $KnownHosts) }

if (-not $Deb) {
    $cand = Get-ChildItem -Path (Join-Path $Root "artifacts") -Recurse -Filter "IOSRecorder_*.deb" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $cand) { Fail "no downloaded deb under artifacts/ (run download first)" }
    $Deb = $cand.FullName
}
if (-not (Test-Path $Deb)) { Fail ("deb not found: " + $Deb) }
$debItem = Get-Item $Deb
if ($debItem.Length -le 0) { Fail "deb file is empty" }

$shaFile = Join-Path $debItem.DirectoryName "SHA256SUMS"
if (-not (Test-Path $shaFile)) { Fail ("SHA256SUMS missing next to deb: " + $shaFile) }
$expectedLine = Get-ShaLine $debItem.Name
if (-not $expectedLine) { Fail "deb not listed in SHA256SUMS" }
$localHash = (Get-FileHash $debItem.FullName -Algorithm SHA256).Hash.ToLower()
if ((($expectedLine -split "\s+")[0].ToLower()) -ne $localHash) { Fail "local SHA256 mismatch against SHA256SUMS" }
Log ("Local DEB: " + $debItem.FullName + " (" + $debItem.Length + " bytes)")
Log ("Local SHA256: " + $localHash)

$testDebCand = Get-ChildItem -Path $debItem.DirectoryName -Filter "IOSRecorderTestApps_*.deb" | Select-Object -First 1
if (-not $testDebCand) { Fail ("IOSRecorderTestApps deb missing next to main deb: " + $debItem.DirectoryName) }
$testDeb = $testDebCand
$expectedTestLine = Get-ShaLine $testDeb.Name
if (-not $expectedTestLine) { Fail "test apps deb not listed in SHA256SUMS" }
$localTestHash = (Get-FileHash $testDeb.FullName -Algorithm SHA256).Hash.ToLower()
if ((($expectedTestLine -split "\s+")[0].ToLower()) -ne $localTestHash) { Fail "local test apps SHA256 mismatch against SHA256SUMS" }
Log ("Local test apps DEB: " + $testDeb.FullName + " (" + $testDeb.Length + " bytes)")
Log ("Local test apps SHA256: " + $localTestHash)

$tcp = Test-NetConnection 127.0.0.1 -Port $Port -InformationLevel Quiet -WarningAction SilentlyContinue
if (-not $tcp) { Fail "127.0.0.1:2222 unreachable (iproxy not running)" }

$idRes = Run-Ssh "id"
if ($idRes.Code -ne 0 -or $idRes.Out -notmatch "uid=0") { Fail ("SSH key login as root failed: " + $idRes.Out) }
Log ("SSH: " + $idRes.Out)

$mk = Run-Ssh ("mkdir -p " + $RemoteDir)
if ($mk.Code -ne 0) { Fail ("mkdir remote failed: " + $mk.Out) }

function Install-RemoteDeb([System.IO.FileInfo]$item, [string]$localSha, [string]$package) {
    $remote = $RemoteDir + "/" + $item.Name
    & scp -i $Key -P $Port -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$KnownHosts $item.FullName ($Target + ":" + $remote)
    if ($LASTEXITCODE -ne 0) { Fail ("scp upload failed: " + $item.Name) }
    Log ("Uploaded to: " + $remote)

    $hashRes = Run-Ssh ("sha256sum " + $remote)
    if ($hashRes.Code -ne 0) { Fail ("remote sha256sum failed: " + $hashRes.Out) }
    $remoteHash = ($hashRes.Out -split "\s+")[0].ToLower()
    Log ("Remote SHA256: " + $remoteHash)
    if ($remoteHash -ne $localSha) { Fail ("remote SHA256 mismatch after upload: " + $item.Name) }

    $inst = Run-Ssh ("dpkg -i " + $remote + " 2>&1")
    Log ("--- dpkg -i " + $item.Name + " ---")
    Log $inst.Out
    if ($inst.Code -ne 0) { Fail ("dpkg -i failed with exit code " + $inst.Code + " for " + $item.Name) }

    $status = Run-Ssh ("dpkg -s " + $package)
    Log ("--- dpkg -s " + $package + " ---")
    Log $status.Out
    if ($status.Code -ne 0 -or $status.Out -notmatch "install ok installed") { Fail ("package status is not installed: " + $package) }
}

Install-RemoteDeb $debItem $localHash $Pkg

$files = Run-Ssh ("ls -l /var/jb/usr/lib/TweakInject/IOSRecorder.dylib /var/jb/usr/lib/TweakInject/IOSRecorder.plist")
Log ("--- installed tweak files ---")
Log $files.Out
if ($files.Code -ne 0) { Fail "installed tweak files missing" }

Install-RemoteDeb $testDeb $localTestHash $TestPkg

$appFiles = Run-Ssh "ls -l /var/jb/Applications/RecorderTestA.app/RecorderTestA /var/jb/Applications/RecorderTestA.app/Info.plist /var/jb/Applications/RecorderTestB.app/RecorderTestB /var/jb/Applications/RecorderTestB.app/Info.plist"
Log ("--- installed test app files ---")
Log $appFiles.Out
if ($appFiles.Code -ne 0) { Fail "installed test app files missing" }

$register = Run-Ssh "uicache -p /var/jb/Applications/RecorderTestA.app && uicache -p /var/jb/Applications/RecorderTestB.app; echo UICACHE_EXIT=$?"
Log ("--- uicache register ---")
Log $register.Out
if ($register.Code -ne 0) { Fail ("uicache registration failed: " + $register.Out) }

$listed = Run-Ssh "uicache -l 2>/dev/null | grep -E 'com\.hexy\.recorder\.testapp\.(a|b)'"
Log ("--- uicache registered apps ---")
Log $listed.Out

Log ("INSTALL_OK " + $Pkg + " " + $TestPkg)
