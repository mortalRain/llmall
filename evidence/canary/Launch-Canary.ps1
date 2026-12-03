<#
.SYNOPSIS
Runs the isolated synthetic canary from its fixed partial deployment.
.DESCRIPTION
Invoke from a fresh, unelevated, trusted Windows x64 PowerShell 7.4+ process
with -NoProfile -NonInteractive. The process accepts no arguments.
#>

$ErrorActionPreference = 'Stop'
$root = 'C:\Program Files\llmall-canary'
$entry = 'C:\Program Files\llmall-canary\Launch-Canary.ps1'
if (-not [string]::Equals($PSCommandPath, $entry, [StringComparison]::OrdinalIgnoreCase)) {
    [Console]::Error.WriteLine('BOOTSTRAP_FIXED_ENTRY_REQUIRED')
    exit 2
}
if ($args.Count -ne 0) {
    [Console]::Error.WriteLine('LIVE_TRUST_REVIEW_PENDING')
    exit 2
}

$lease = $null
$verifier = $null
$status = 2
try {
    if ($PSVersionTable.PSEdition -ne 'Core' -or $PSVersionTable.PSVersion -lt [version]'7.4' -or
        -not [OperatingSystem]::IsWindows() -or -not [Environment]::Is64BitProcess) {
        throw 'BOOTSTRAP_REQUIRES_WINDOWS_X64_POWERSHELL_7_4'
    }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    try {
        $principal = [Security.Principal.WindowsPrincipal]::new($identity)
        if ($identity.IsSystem -or $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
            throw 'BOOTSTRAP_REQUIRES_UNELEVATED_USER'
        }
    } finally {
        $identity.Dispose()
    }

    $verifierPath = [IO.Path]::Combine($root, 'Verify-Runtime-Before-Launch.ps1')
    $verifier = [IO.File]::Open($verifierPath, 'Open', 'Read', 'Read')
    if ($verifier.Length -gt 262144) { throw 'BOOTSTRAP_VERIFIER_SOURCE_MISMATCH' }
    $bytes = [byte[]]::new($verifier.Length)
    $verifier.ReadExactly($bytes)
    $digest = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant()
    if ($digest -cne '487f6ff59193ae62e830cb378de109dde1006d3f5a9bb517dd6fc717fd0e84fd') { throw 'BOOTSTRAP_VERIFIER_SOURCE_MISMATCH' }
    $utf8 = [Text.UTF8Encoding]::new($false, $true)
    . ([scriptblock]::Create($utf8.GetString($bytes)))

    $lease = Open-CanaryRuntimeVerification -Root $root -BootstrapSourceDirectory $root
    if ($lease.VerifierSha256 -cne $digest -or $lease.HelperSha256 -cne '3b2e0cfa6b17d3f67a695afd99a569a04a0c3f83c143ae06f479c09e6d3cc15f') {
        throw 'BOOTSTRAP_LOADED_SOURCE_MISMATCH'
    }
    [Console]::WriteLine('LIVE_TRUST_REVIEW_PENDING')
    $status = $lease.RunOfflineCanary()
} catch {
    [Console]::Error.WriteLine($_.Exception.GetBaseException().Message)
} finally {
    if ($lease) { $lease.Dispose() }
    if ($verifier) { $verifier.Dispose() }
}
exit $status
