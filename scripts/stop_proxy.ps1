[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$procs = @(Get-Process iproxy -ErrorAction SilentlyContinue)
if ($procs.Count -eq 0) {
    Write-Output "no iproxy process running"
    Write-Output "PROXY_STOPPED"
    exit 0
}
foreach ($p in $procs) {
    Write-Output ("stopping iproxy pid=" + $p.Id)
    Stop-Process -Id $p.Id -Force -Confirm:$false
}
Start-Sleep -Seconds 1
$left = @(Get-Process iproxy -ErrorAction SilentlyContinue)
Write-Output ("remaining iproxy processes: " + $left.Count)
Write-Output "PROXY_STOPPED"
