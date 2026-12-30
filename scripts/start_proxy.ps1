[CmdletBinding()]
param(
    [int]$WaitSeconds = 3
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "toolpath.ps1")
$Iproxy = Find-Tool "iproxy" "iproxy\iproxy.exe"
if (-not $Iproxy) {
    Write-Output "ERROR: iproxy not found (set IOSRECORDER_TOOLS or add libimobiledevice tools to PATH)"
    exit 1
}

function Port-Open([int]$port) {
    return (Test-NetConnection 127.0.0.1 -Port $port -InformationLevel Quiet -WarningAction SilentlyContinue)
}

$mappings = @(
    @{ Local = 2222; Remote = 22 },
    @{ Local = 18080; Remote = 18080 },
    @{ Local = 18082; Remote = 18082 }
)

foreach ($m in $mappings) {
    if (Port-Open $m.Local) {
        Write-Output ("port " + $m.Local + " already open")
        continue
    }
    Start-Process -FilePath $Iproxy -ArgumentList ([string]$m.Local), ([string]$m.Remote) -WindowStyle Hidden | Out-Null
    Write-Output ("started: iproxy " + $m.Local + " " + $m.Remote)
}

Start-Sleep -Seconds $WaitSeconds
$ok = $true
foreach ($m in $mappings) {
    $open = Port-Open $m.Local
    Write-Output ("port " + $m.Local + " -> " + $open)
    if (-not $open) { $ok = $false }
}
if (-not $ok) { Write-Output "PROXY_FAIL"; exit 1 }
Write-Output "PROXY_OK"
