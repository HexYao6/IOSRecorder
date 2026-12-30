# Shared helpers: locate local tools without hard-coding machine paths.
# Optional overrides live in scripts/local.env.ps1 (gitignored), e.g.
#   $env:IOSRECORDER_TOOLS = "<dir with gh/ and iproxy/>"
#   $env:HTTP_PROXY = "http://127.0.0.1:<port>"
$localEnv = Join-Path $PSScriptRoot "local.env.ps1"
if (Test-Path $localEnv) { . $localEnv }

function Get-ToolsRoot {
    if ($env:IOSRECORDER_TOOLS -and (Test-Path $env:IOSRECORDER_TOOLS)) { return $env:IOSRECORDER_TOOLS }
    foreach ($d in (Get-PSDrive -PSProvider FileSystem)) {
        if (-not $d.Root) { continue }
        $cand = Join-Path $d.Root "tools"
        if (Test-Path $cand) { return $cand }
    }
    return $null
}

function Find-Tool([string]$name, [string]$rel) {
    if ($env:IOSRECORDER_TOOLS) {
        $p = Join-Path $env:IOSRECORDER_TOOLS $rel
        if (Test-Path $p) { return $p }
    }
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $root = Get-ToolsRoot
    if ($root) {
        $p = Join-Path $root $rel
        if (Test-Path $p) { return $p }
    }
    return $null
}
