[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$Command = "help",
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Rest
)

$ErrorActionPreference = "Stop"
$Scripts = $PSScriptRoot
$Root = Split-Path -Parent $Scripts
$Key = Join-Path $env:USERPROFILE ".ssh\iosrecorder_ed25519"
$KnownHosts = Join-Path $env:USERPROFILE ".ssh\known_hosts"
. (Join-Path $PSScriptRoot "toolpath.ps1")
$Gh = Find-Tool "gh" "gh\bin\gh.exe"
if (-not $Gh) { $Gh = "gh" }
$Iproxy = Find-Tool "iproxy" "iproxy\iproxy.exe"
if (-not $Iproxy) { $Iproxy = "iproxy" }
$env:NO_PROXY = "127.0.0.1,localhost"

function Run-Ssh([string]$cmd) {
    $out = & ssh -i $Key -p 2222 -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$KnownHosts root@127.0.0.1 $cmd
    $code = $LASTEXITCODE
    return @{ Code = $code; Out = (($out | Out-String).Trim()) }
}

function Cmd-Doctor {
    Write-Output "==== doctor"
    Write-Output ("OS: " + (Get-CimInstance Win32_OperatingSystem).Caption + " " + [Environment]::OSVersion.VersionString)
    foreach ($t in "git", "gh", "python", "ssh", "scp", "ssh-keygen", "curl") {
        $c = Get-Command $t -ErrorAction SilentlyContinue
        if ($t -eq "gh" -and $Gh) { Write-Output ("gh -> " + $Gh) }
        elseif ($c) { Write-Output ($t + " -> " + $c.Source) }
        else { Write-Output ($t + " -> MISSING") }
    }
    if ($Iproxy) { Write-Output ("iproxy -> " + $Iproxy) } else { Write-Output "iproxy -> MISSING" }
    Write-Output ("ssh key -> " + $(if (Test-Path $Key) { "present" } else { "MISSING" }))
    Write-Output ("known_hosts -> " + $(if (Test-Path $KnownHosts) { "present" } else { "MISSING" }))
    Write-Output ("proxy -> " + $(if ($env:HTTP_PROXY) { $env:HTTP_PROXY } else { "direct" }))
    & $Gh auth status
    if ($LASTEXITCODE -ne 0) { Write-Output "gh auth -> FAILED"; exit 1 }
    Write-Output "DOCTOR_OK"
}

function Cmd-Device {
    Write-Output "==== device"
    $procs = Get-Process iproxy -ErrorAction SilentlyContinue
    Write-Output ("iproxy processes: " + @($procs).Count)
    foreach ($p in 2222, 18080) {
        $r = Test-NetConnection 127.0.0.1 -Port $p -InformationLevel Quiet -WarningAction SilentlyContinue
        Write-Output ("port " + $p + " -> " + $r)
        if (-not $r) { Write-Output "DEVICE_FAIL port closed"; exit 1 }
    }
    $r = Run-Ssh "id; uname -m; sw_vers"
    Write-Output $r.Out
    if ($r.Code -ne 0) { Write-Output "DEVICE_FAIL ssh"; exit 1 }
    Write-Output "DEVICE_OK"
}

function Cmd-Build {
    Write-Output "==== build (workflow_dispatch on main)"
    & $Gh workflow run build.yml --ref main
    if ($LASTEXITCODE -ne 0) { Write-Output "BUILD_TRIGGER_FAILED"; exit 1 }
    Start-Sleep -Seconds 6
    $idJson = & $Gh run list --workflow build.yml --limit 1 --json databaseId
    $id = (($idJson | ConvertFrom-Json) | Select-Object -First 1).databaseId
    Write-Output ("watching run: " + $id)
    & $Gh run watch $id --exit-status --interval 10
    if ($LASTEXITCODE -ne 0) { Write-Output "BUILD_FAILED"; exit 1 }
    Write-Output ("BUILD_OK run=" + $id)
}

function Cmd-Test {
    Write-Output "==== phase 4 automated device tests"
    foreach ($port in 2222, 18080) {
        if (-not (Test-NetConnection 127.0.0.1 -Port $port -InformationLevel Quiet -WarningAction SilentlyContinue)) {
            Write-Output ("TEST_FAILED iproxy port " + $port + " closed; run: .\scripts\dev.ps1 proxy")
            exit 1
        }
    }
    $tests = "test_device_connection.py", "test_installation.py", "test_injection.py", "test_http_suite.py"
    foreach ($t in $tests) {
        python (Join-Path $Root ("tests\" + $t))
        if ($LASTEXITCODE -ne 0) {
            Write-Output ("TEST_FAILED " + $t)
            & (Join-Path $Scripts "collect_device_logs.ps1") | Out-Null
            exit 1
        }
    }
    & (Join-Path $Scripts "collect_device_logs.ps1")
    python (Join-Path $Root "tests\report_summary.py")
    if ($LASTEXITCODE -ne 0) { Write-Output "TEST_FAILED report verdict FAIL"; exit 1 }
    Write-Output "PHASE4_TEST_AUTOMATED_OK"
    Write-Output "Interactive real-touch tests (run while operating the phone):"
    Write-Output "  python tests\test_click.py start|finish        (or test_swipe.py, test_long_press.py)"
    Write-Output "  python tests\test_cross_app.py start|switch|finish"
    Write-Output "  python tests\test_abnormal_exit.py start|relaunch|finish"
    Write-Output "  python tests\test_long_recording.py start|finish"
}

function Cmd-Release {
    $dryRun = ($Rest -contains "-DryRun")
    Write-Output "==== release gate"
    $verLine = Select-String -Path (Join-Path $Root "control") -Pattern '^Version:\s*(.+)$' | Select-Object -First 1
    if (-not $verLine) { Write-Output "RELEASE_BLOCKED cannot read control Version"; exit 1 }
    $ver = $verLine.Matches[0].Groups[1].Value.Trim()
    $reportRel = "release/$ver/device-test-report.json"
    $reportPath = Join-Path $Root $reportRel
    if (-not (Test-Path $reportPath)) { Write-Output ("RELEASE_BLOCKED device test report missing: " + $reportRel); exit 1 }
    $report = Get-Content $reportPath -Raw | ConvertFrom-Json
    if ($report.verdict -ne "PASS") { Write-Output ("RELEASE_BLOCKED report verdict=" + $report.verdict); exit 1 }
    $runId = [string]$report.plugin.build_run_id
    $commit = [string]$report.plugin.build_commit
    $artDir = Join-Path $Root ("artifacts\" + $runId)
    if (-not (Test-Path $artDir)) {
        & (Join-Path $Scripts "download_build.ps1") -RunId $runId
        if ($LASTEXITCODE -ne 0) { Write-Output "RELEASE_BLOCKED cannot fetch build artifact"; exit 1 }
    }
    python (Join-Path $Root "scripts\verify_release.py") --version $ver --run-id $runId --build-commit $commit --artifact-dir $artDir --repo-root $Root --report $reportRel
    if ($LASTEXITCODE -ne 0) { Write-Output "RELEASE_BLOCKED release inputs verification failed"; exit 1 }
    if ($dryRun) {
        Write-Output ("RELEASE_GATE_OK (dry run) version=" + $ver + " run=" + $runId + " commit=" + $commit)
        return
    }
    & $Gh workflow run release.yml --ref main -f ("version=" + $ver) -f ("build_run_id=" + $runId)
    if ($LASTEXITCODE -ne 0) { Write-Output "RELEASE_BLOCKED failed to trigger release workflow"; exit 1 }
    Start-Sleep -Seconds 6
    $runJson = & $Gh run list --workflow release.yml --limit 1 --json databaseId,headSha,status,conclusion
    $run = ($runJson | ConvertFrom-Json) | Select-Object -First 1
    if (-not $run) { Write-Output "RELEASE_BLOCKED cannot find release run"; exit 1 }
    Write-Output ("watching release run: " + $run.databaseId)
    & $Gh run watch $run.databaseId --exit-status --interval 8
    if ($LASTEXITCODE -ne 0) { Write-Output "RELEASE_FAILED"; exit 1 }
    Write-Output ("RELEASE_OK version=" + $ver + " run=" + $run.databaseId)
}

$cmd = $Command.ToLower()
switch ($cmd) {
    "doctor" { Cmd-Doctor }
    "device" { Cmd-Device }
    "build" { Cmd-Build }
    "download" { & (Join-Path $Scripts "download_build.ps1") @Rest }
    "install" {
        & (Join-Path $Scripts "install_device.ps1") @Rest
        if ($LASTEXITCODE -ne 0) { Write-Output "INSTALL_FAILED"; exit 1 }
        & (Join-Path $Scripts "check_injection.ps1") -Respring
    }
    "injection" { & (Join-Path $Scripts "check_injection.ps1") @Rest }
    "open-a" { & ssh -i $Key -p 2222 -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$KnownHosts root@127.0.0.1 "uiopen --bundleid com.hexy.recorder.testapp.a"; if ($LASTEXITCODE -eq 0) { Write-Output "OPEN_A_OK" } else { Write-Output "OPEN_A_FAILED"; exit 1 } }
    "open-b" { & ssh -i $Key -p 2222 -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$KnownHosts root@127.0.0.1 "uiopen --bundleid com.hexy.recorder.testapp.b"; if ($LASTEXITCODE -eq 0) { Write-Output "OPEN_B_OK" } else { Write-Output "OPEN_B_FAILED"; exit 1 } }
    "part4" {
        & (Join-Path $Scripts "check_injection.ps1") -RequireTestApps
        if ($LASTEXITCODE -ne 0) { Write-Output "PHASE4_PREFLIGHT_FAILED"; exit 1 }
        Write-Output "PHASE4_PREFLIGHT_OK"
    }
    "proxy" { & (Join-Path $Scripts "start_proxy.ps1") @Rest }
    "stopproxy" { & (Join-Path $Scripts "stop_proxy.ps1") @Rest }
    "logs" { & (Join-Path $Scripts "collect_device_logs.ps1") @Rest }
    "httptest" {
        python (Join-Path $Scripts "test_http.py")
        if ($LASTEXITCODE -ne 0) { Write-Output "HTTP_TEST_FAILED"; exit 1 }
        Write-Output "HTTP_TEST_OK"
    }
    "test" { Cmd-Test }
    "ui" { & (Join-Path $Scripts "start_ui.ps1") @Rest }
    "release" { Cmd-Release }
    "report" { python (Join-Path $Root "tests\report_summary.py") }
    default {
        Write-Output "Usage: .\scripts\dev.ps1 <doctor|device|proxy|stopproxy|build|download|install|injection|part4|open-a|open-b|httptest|logs|test|ui|report|release [-DryRun]>"
    }
}
