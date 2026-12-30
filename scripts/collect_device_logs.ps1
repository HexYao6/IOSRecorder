[CmdletBinding()]
param(
    [int]$SyslogSeconds = 8
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Key = Join-Path $env:USERPROFILE ".ssh\iosrecorder_ed25519"
$KnownHosts = Join-Path $env:USERPROFILE ".ssh\known_hosts"
$Port = 2222
$Target = "root@127.0.0.1"
$Pkg = "com.hexy.iosrecorder"

$ts = Get-Date -Format "yyyyMMdd-HHmmss"
$outDir = Join-Path $Root ("logs\device\" + $ts)
New-Item -ItemType Directory -Force $outDir | Out-Null

function Save-Ssh([string]$name, [string]$cmd) {
    $path = Join-Path $outDir $name
    $out = & ssh -i $Key -p $Port -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$KnownHosts $Target $cmd
    $text = ($out | Out-String)
    $filtered = ($text -split "`r?`n") | ForEach-Object {
        if ($_ -match "(?i)(password|passwd|token|secret|authorization|API_KEY)") { "[REDACTED]" } else { $_ }
    }
    Set-Content -Path $path -Value $filtered -Encoding UTF8
    Write-Output ("saved: " + $path)
}

Save-Ssh "dpkg_status.txt" ("dpkg -s " + $Pkg)
Save-Ssh "tweak_dir.txt" "ls -la /var/jb/usr/lib/TweakInject/ | grep -i iosrecorder"
Save-Ssh "marker_ls.txt" "ls -la /var/mobile/Library/IOSRecorder 2>&1"
Save-Ssh "last_init.json" "cat /var/mobile/Library/IOSRecorder/last_init.json 2>&1"
Save-Ssh "init.log" "cat /var/mobile/Library/IOSRecorder/init.log 2>&1"
Save-Ssh "service.log" "cat /var/mobile/Library/IOSRecorder/service.log 2>&1 | tail -n 200"
Save-Ssh "springboard_process.txt" "ps ax -o user,pid,comm | grep -iE 'SpringBoard|Preferences|RecorderTest' | grep -v grep"
Save-Ssh "crash_reporter_recent.txt" "ls -lt /var/mobile/Library/Logs/CrashReporter 2>&1 | head -n 25"
Save-Ssh "testapp.log" 'if [ -f /var/mobile/Library/IOSRecorder/testapp.log ]; then cat /var/mobile/Library/IOSRecorder/testapp.log; else find /var/mobile/Containers/Data/Application -maxdepth 4 -name testapp.log -exec cat {} + 2>/dev/null; fi'
Save-Ssh "init.log.tail" "grep -E 'bundle=com\\.hexy\\.recorder\\.testapp\\.' /var/mobile/Library/IOSRecorder/init.log 2>/dev/null | tail -n 12"

# idevicesyslog -m filters on device and can miss NSLog lines emitted before the filter
# attaches; capture raw syslog for a few seconds and filter locally instead.
. (Join-Path $PSScriptRoot "toolpath.ps1")
$idev = Find-Tool "idevicesyslog" "iproxy\idevicesyslog.exe"
if ($idev -and (Test-Path $idev)) {
    $rawPath = Join-Path $outDir "syslog_raw.txt"
    $syslogPath = Join-Path $outDir "syslog_IOSRecorder.txt"
    $p = Start-Process -FilePath $idev -ArgumentList "--no-colors" -NoNewWindow -PassThru -RedirectStandardOutput $rawPath -RedirectStandardError (Join-Path $outDir "syslog.err.txt")
    Start-Sleep -Seconds $SyslogSeconds
    if (-not $p.HasExited) { $p.Kill() }
    if (Test-Path $rawPath) {
        $all = @(Get-Content $rawPath -ErrorAction SilentlyContinue)
        $matched = @($all | Where-Object { $_ -match 'IOSRecorder|com\.hexy\.iosrecorder' })
        Set-Content -Path $syslogPath -Value $matched -Encoding UTF8
        Write-Output ("syslog lines captured: " + $all.Count + ", IOSRecorder lines: " + $matched.Count)
    }
} else {
    Write-Output ("idevicesyslog not found, skipped: " + $idev)
}

Write-Output ("LOG_DIR " + $outDir)
