#Requires -Version 7.0
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$root = 'C:\Program Files\llmall-canary'

if ($PSScriptRoot -cne $root -or $PSBoundParameters.Count -ne 0) {
    [Console]::Error.WriteLine('USER_TOOL_FIXED_INSTALL_REQUIRED')
    exit 2
}

$lease = $null
$exitCode = 2
try {
    . (Join-Path $root 'Verify-Runtime-Before-Launch.ps1')
    $lease = Open-CanaryRuntimeVerification -Root $root
    & (Join-Path $root 'runtime\python\python.exe') -I -B -S (Join-Path $root 'canary_user_tool.py') `
        initialize $lease.CandidateHead $lease.ManifestSha256
    $exitCode = $LASTEXITCODE
} catch {
    [Console]::Error.WriteLine('USER_TOOL_RUNTIME_VERIFY_FAILED')
} finally {
    if ($null -ne $lease) { $lease.Dispose() }
}
exit $exitCode
