[CmdletBinding()]
param(
    [int]$Port = 8765,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$server = Join-Path $Root "app\server.py"
if (-not (Test-Path $server)) {
    Write-Output ("ERROR: server not found: " + $server)
    exit 1
}
$pyArgs = @($server, "--port", "$Port")
if ($NoBrowser) { $pyArgs += "--no-browser" }
Write-Output ("Starting IOSRecorder console at http://127.0.0.1:" + $Port + "/ ...")
& python @pyArgs
exit $LASTEXITCODE
