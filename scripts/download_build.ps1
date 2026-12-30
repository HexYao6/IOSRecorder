[CmdletBinding()]
param(
    [string]$RunId = "",
    [string]$OutDir = "",
    [int]$Limit = 5
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
if (-not $OutDir) { $OutDir = Join-Path $Root "artifacts" }

. (Join-Path $PSScriptRoot "toolpath.ps1")
$env:NO_PROXY = "127.0.0.1,localhost"

$gh = Find-Tool "gh" "gh\bin\gh.exe"
if (-not $gh) { $gh = "gh" }

function Fail([string]$msg) {
    Write-Output ("ERROR: " + $msg)
    exit 1
}

if (-not $RunId) {
    $runsJson = & $gh run list --workflow build.yml --limit $Limit --json databaseId,headSha,status,conclusion,createdAt
    if ($LASTEXITCODE -ne 0) { Fail "gh run list failed" }
    $runs = $runsJson | ConvertFrom-Json
    $ok = $runs | Where-Object { $_.status -eq "completed" -and $_.conclusion -eq "success" } | Select-Object -First 1
    if (-not $ok) { Fail "no successful build run found" }
    $RunId = [string]$ok.databaseId
    $expectedSha = [string]$ok.headSha
} else {
    $infoJson = & $gh run view $RunId --json databaseId,headSha,status,conclusion,createdAt
    if ($LASTEXITCODE -ne 0) { Fail "gh run view failed" }
    $info = $infoJson | ConvertFrom-Json
    if ($info.status -ne "completed" -or $info.conclusion -ne "success") {
        Fail ("run " + $RunId + " is not successful: " + $info.status + "/" + $info.conclusion)
    }
    $expectedSha = [string]$info.headSha
}

Write-Output ("Using run: " + $RunId + " (commit " + $expectedSha + ")")
$dest = Join-Path $OutDir $RunId
if (Test-Path $dest) { Remove-Item -Recurse -Force $dest -Confirm:$false }
New-Item -ItemType Directory -Force $dest | Out-Null

& $gh run download $RunId -D $dest
if ($LASTEXITCODE -ne 0) { Fail "gh run download failed" }

$shaFile = Get-ChildItem -Path $dest -Recurse -Filter "SHA256SUMS" | Select-Object -First 1
if (-not $shaFile) { Fail "SHA256SUMS missing" }
$shaLines = Get-Content $shaFile.FullName

function Test-DebHash([System.IO.FileInfo]$file) {
    if (-not $file) { Fail "deb missing" }
    if ($file.Length -le 0) { Fail ("deb file is empty: " + $file.FullName) }
    $expectedLine = $shaLines | Where-Object { $_ -match ("\s" + [regex]::Escape($file.Name) + "$") } | Select-Object -First 1
    if (-not $expectedLine) { Fail ("deb not listed in SHA256SUMS: " + $file.Name) }
    $expectedHash = (($expectedLine -split "\s+")[0]).ToLower()
    $actualHash = (Get-FileHash $file.FullName -Algorithm SHA256).Hash.ToLower()
    if ($expectedHash -ne $actualHash) { Fail ("SHA256 mismatch against SHA256SUMS: " + $file.Name) }
    return $actualHash
}

$mainDeb = Get-ChildItem -Path $dest -Recurse -Filter "IOSRecorder_*_iphoneos-arm64.deb" | Select-Object -First 1
if (-not $mainDeb) { Fail "no IOSRecorder main deb found in downloaded artifact" }
$testDeb = Get-ChildItem -Path $dest -Recurse -Filter "IOSRecorderTestApps_*_iphoneos-arm64.deb" | Select-Object -First 1
if (-not $testDeb) { Fail "no IOSRecorderTestApps deb found in downloaded artifact (phase 4 build required)" }

$mainHash = Test-DebHash $mainDeb
$testHash = Test-DebHash $testDeb

$infoFile = Get-ChildItem -Path $dest -Recurse -Filter "build-info.json" | Select-Object -First 1
if (-not $infoFile) { Fail "build-info.json missing" }
$binfo = Get-Content $infoFile.FullName -Raw | ConvertFrom-Json
if ($binfo.artifact_sha256 -ne $mainHash) { Fail "build-info artifact_sha256 mismatch" }
if ($binfo.commit -ne $expectedSha) { Fail "build-info commit does not match workflow run commit" }
if ($binfo.architecture -ne "iphoneos-arm64") { Fail "unexpected architecture in build-info" }
if (-not $binfo.test_apps) { Fail "build-info has no test_apps section" }
if ($binfo.test_apps.artifact_sha256 -ne $testHash) { Fail "build-info test_apps.artifact_sha256 mismatch" }
if ($binfo.test_apps.package -ne "com.hexy.iosrecorder.testapps") { Fail "unexpected test_apps package in build-info" }

Write-Output ("DEB: " + $mainDeb.FullName)
Write-Output ("Size: " + $mainDeb.Length + " bytes")
Write-Output ("SHA256: " + $mainHash)
Write-Output ("Version: " + $binfo.version)
Write-Output ("Commit: " + $binfo.commit)
Write-Output ("RunId: " + $binfo.run_id)
Write-Output ("TEST_APPS_DEB: " + $testDeb.FullName)
Write-Output ("TEST_APPS_SHA256: " + $testHash)
Write-Output ("TEST_APPS_VERSION: " + $binfo.test_apps.version)
