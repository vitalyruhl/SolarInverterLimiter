param([string] $ArduinoJsonInclude = '')
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
if (!$ArduinoJsonInclude) { $ArduinoJsonInclude = Join-Path $repo '.pio/libdeps/planner_shadow/ArduinoJson/src' }
if (!(Test-Path -LiteralPath (Join-Path $ArduinoJsonInclude 'ArduinoJson.h'))) {
    throw 'Pass -ArduinoJsonInclude with the ArduinoJson src directory.'
}
$ArduinoJsonInclude = (Resolve-Path -LiteralPath $ArduinoJsonInclude).Path
if (!(Get-Command cl.exe -ErrorAction SilentlyContinue)) {
    $locator = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
    $vs = & $locator -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if (!$vs) { throw 'MSVC C++ build tools not found.' }
    & (Join-Path $vs 'Common7/Tools/Launch-VsDevShell.ps1') -Arch amd64 -HostArch amd64 -SkipAutomaticLocation
}

# Reuse the production encoder fixture. Substitute only the clock in the control tick.
$source = [IO.File]::ReadAllText((Join-Path $repo 'src/main.cpp'))
function Get-AutonomySource([string] $pattern) {
    $results = [regex]::Matches($source, $pattern)
    if ($results.Count -ne 1) { throw "Expected one production match for $pattern" }
    return $results[0].Value
}
$tick = Get-AutonomySource '(?ms)^static void processRS485Tick\(\)\r?\n\{.*?^\}'
if ([regex]::Matches($tick, '\btime\(nullptr\)').Count -ne 1) { throw 'Expected one UTC read in the control tick.' }
$parts = @(
    Get-AutonomySource '(?m)^#define SIL_QUALIFIED_MPPT_MAX_CHARGE_A[^\r\n]+'
    Get-AutonomySource '(?ms)^struct JsonNumberText\r?\n\{.*?^\};'
    Get-AutonomySource '(?ms)^static String buildPlanningStatePayload\(\)\r?\n\{.*?^\}'
    Get-AutonomySource '(?s)static void resetPidController\(\)\r?\n\{.*?(?=//----------------------------------------)'
    Get-AutonomySource '(?ms)^static void issueInverterCommand\([^\r\n]+\r?\n\{.*?^\}'
    $tick.Replace('time(nullptr)', 'outageUtc')
)
$out = Join-Path $repo '.Temp/agent-outage'
New-Item -ItemType Directory -Force -Path $out | Out-Null
[IO.File]::WriteAllLines((Join-Path $out 'limiter_disabled_production.h'), [string[]] $parts)
$failed = @()
Push-Location -LiteralPath $out
try {
    foreach ($profile in @('production_encoder', 'planner_shadow')) {
        $flags = @()
        if ($profile -eq 'planner_shadow') { $flags = @('/DSIL_PLANNER_SHADOW=1', '/DSIL_MOCK_TRANSPORT=1') }
        & cl.exe /nologo /EHsc /std:c++20 /utf-8 /O2 /W3 /DCM_ENABLE_LOGGING=0 /DCM_ENABLE_VERBOSE_LOGGING=0 `
            /DARDUINOJSON_POOL_CAPACITY=128 @flags "/I$PSScriptRoot/rs485_stubs" "/I$repo/src" "/I$ArduinoJsonInclude" "/I$out" `
            "$repo/src/RS485Module/RS485Module.cpp" "$PSScriptRoot/autonomy_outage_test.cpp" "/Fe:$profile.exe"
        if ($LASTEXITCODE) { throw "Compilation failed for $profile" }
        & (Join-Path $out "$profile.exe")
        if ($LASTEXITCODE) { $failed += $profile }
    }
} finally {
    Pop-Location
}
if ($failed.Count) { throw "Outage regression failed for $($failed -join ', ')" }
