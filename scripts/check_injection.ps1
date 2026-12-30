[CmdletBinding()]
param(
    [switch]$Respring,
    [switch]$RequireTestApps,
    [int]$WaitSeconds = 12
)

$ErrorActionPreference = "Stop"
$Key = Join-Path $env:USERPROFILE ".ssh\iosrecorder_ed25519"
$KnownHosts = Join-Path $env:USERPROFILE ".ssh\known_hosts"
$Port = 2222
$Target = "root@127.0.0.1"
$Pkg = "com.hexy.iosrecorder"
$TestPkg = "com.hexy.iosrecorder.testapps"
$MarkerDir = "/var/mobile/Library/IOSRecorder"
$HealthUrl = "http://127.0.0.1:18080/health"

function Run-Ssh([string]$cmd) {
    $out = & ssh -i $Key -p $Port -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$KnownHosts $Target $cmd
    $code = $LASTEXITCODE
    return @{ Code = $code; Out = (($out | Out-String).Trim()) }
}

function Get-HttpBody([string]$url) {
    try {
        $req = [System.Net.HttpWebRequest]::Create($url)
        $req.Proxy = $null
        $req.Timeout = 5000
        $resp = $req.GetResponse()
        $reader = New-Object System.IO.StreamReader($resp.GetResponseStream())
        $body = $reader.ReadToEnd()
        $reader.Close()
        $resp.Close()
        return $body
    } catch {
        return ""
    }
}

function Section([string]$title) {
    Write-Output ("==== " + $title)
}

Section "1. dpkg status"
$st = Run-Ssh ("dpkg -s " + $Pkg + " | grep -E '^(Package|Status|Version|Architecture):'")
Write-Output $st.Out
$installed = ($st.Code -eq 0 -and $st.Out -match "Status: install ok installed")

Section "2. tweak files in rootless path"
$ls = Run-Ssh "ls -l /var/jb/usr/lib/TweakInject/IOSRecorder.dylib /var/jb/usr/lib/TweakInject/IOSRecorder.plist"
Write-Output $ls.Out
$filesOk = ($ls.Code -eq 0)

Section "3. injection filter"
$pl = Run-Ssh "cat /var/jb/usr/lib/TweakInject/IOSRecorder.plist"
Write-Output $pl.Out
$filterOk = ($pl.Out -match "com\.hexy\.recorder\.testapp\.a" -and $pl.Out -match "com\.hexy\.recorder\.testapp\.b")

Section "4. SpringBoard process"
$ps = Run-Ssh "ps ax -o user,pid,comm | grep -i springboard | grep -v grep"
Write-Output $ps.Out

if ($Respring) {
    Section "5. respring via sbreload"
    $rs = Run-Ssh "sbreload"
    Write-Output ("sbreload exit=" + $rs.Code + " " + $rs.Out)
    Start-Sleep -Seconds $WaitSeconds
}

Section "6. runtime markers (written by tweak on init)"
$mk = Run-Ssh ("ls -la " + $MarkerDir + " 2>&1")
Write-Output $mk.Out
$initJson = Run-Ssh ("cat " + $MarkerDir + "/last_init.json 2>&1")
Write-Output $initJson.Out
$initLog = Run-Ssh ("tail -n 20 " + $MarkerDir + "/init.log 2>&1")
Write-Output $initLog.Out

$injected = $false
if ($initJson.Code -eq 0 -and $initJson.Out -match '"bundle_id"\s*:\s*"com\.apple\.springboard"') {
    $injected = $true
}

Section "7. HTTP service"
$healthBody = Get-HttpBody $HealthUrl
Write-Output $healthBody
$httpOk = ($healthBody -match '"status"\s*:\s*"ok"' -and $healthBody -match '"service"\s*:\s*"IOSRecorder"')

Section "8. test apps"
$tst = Run-Ssh ("dpkg -s " + $TestPkg + " | grep -E '^(Package|Status|Version):'")
Write-Output $tst.Out
$testInstalled = ($tst.Code -eq 0 -and $tst.Out -match "Status: install ok installed")

$tfiles = Run-Ssh "ls -l /var/jb/Applications/RecorderTestA.app/RecorderTestA /var/jb/Applications/RecorderTestB.app/RecorderTestB"
Write-Output $tfiles.Out
$testFilesOk = ($tfiles.Code -eq 0)

$testInit = Run-Ssh ("grep -E 'bundle=com\.hexy\.recorder\.testapp\.' " + $MarkerDir + "/init.log 2>/dev/null | tail -n 6")
Write-Output ("init.log test app entries:")
Write-Output $testInit.Out
$injectedA = ($testInit.Out -match "bundle=com\.hexy\.recorder\.testapp\.a")
$injectedB = ($testInit.Out -match "bundle=com\.hexy\.recorder\.testapp\.b")

$testCapture = Run-Ssh ("grep -E 'touch capture installed bundle=com\.hexy\.recorder\.testapp\.' " + $MarkerDir + "/service.log 2>/dev/null | tail -n 4")
Write-Output ("service.log test app capture entries:")
Write-Output $testCapture.Out
$captureA = ($testCapture.Out -match "bundle=com\.hexy\.recorder\.testapp\.a")
$captureB = ($testCapture.Out -match "bundle=com\.hexy\.recorder\.testapp\.b")

Write-Output "==== summary"
Write-Output ("Installed: " + $(if ($installed) { "YES" } else { "NO" }))
Write-Output ("FilesPresent: " + $(if ($filesOk) { "YES" } else { "NO" }))
Write-Output ("FilterHasTestApps: " + $(if ($filterOk) { "YES" } else { "NO" }))
Write-Output ("TestAppsInstalled: " + $(if ($testInstalled -and $testFilesOk) { "YES" } else { "NO" }))
Write-Output ("InjectionPassed(SpringBoard): " + $(if ($injected) { "YES" } else { "NO" }))
Write-Output ("InjectionPassed(TestAppA): " + $(if ($injectedA -and $captureA) { "YES" } else { "NO" }))
Write-Output ("InjectionPassed(TestAppB): " + $(if ($injectedB -and $captureB) { "YES" } else { "NO" }))
Write-Output ("HTTPService: " + $(if ($httpOk) { "YES" } else { "NO" }))

$ok = $injected -and $httpOk
if ($RequireTestApps) {
    $ok = $ok -and $testInstalled -and $testFilesOk -and $injectedA -and $injectedB
}
if ($ok) { exit 0 } else { exit 1 }
