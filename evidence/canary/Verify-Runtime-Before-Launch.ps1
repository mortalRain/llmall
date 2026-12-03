<#
.SYNOPSIS
Opens a read-only verification lease over the fixed or reviewed staging runtime.
.DESCRIPTION
Dot-source this implementation from an independently reviewed copy. Keep the
lease open for the entire operation that depends on its verified file paths.
#>

$canaryBootstrapSourceRoot = $PSScriptRoot

function Get-CanaryBootstrapType {
    [CmdletBinding()]
    param([string] $BootstrapSourceDirectory = $canaryBootstrapSourceRoot)

    if (-not [OperatingSystem]::IsWindows() -or $PSVersionTable.PSEdition -ne 'Core' -or
        $PSVersionTable.PSVersion -lt [version]'7.4' -or
        [Runtime.InteropServices.RuntimeInformation]::OSArchitecture -ne [Runtime.InteropServices.Architecture]::X64 -or
        [Runtime.InteropServices.RuntimeInformation]::ProcessArchitecture -ne [Runtime.InteropServices.Architecture]::X64) {
        throw 'BOOTSTRAP_REQUIRES_WINDOWS_X64_POWERSHELL_7_4'
    }
    if (-not $BootstrapSourceDirectory -or -not [IO.Path]::IsPathFullyQualified($BootstrapSourceDirectory)) {
        throw 'BOOTSTRAP_REVIEWED_SOURCE_DIRECTORY_REQUIRED'
    }
    $nativeSourcePath = [IO.Path]::Combine($BootstrapSourceDirectory, 'CanaryBootstrap.cs')
    $nativeSource = [IO.File]::Open($nativeSourcePath, 'Open', 'Read', 'Read')
    try {
        if ($nativeSource.Length -gt 262144) { throw 'BOOTSTRAP_HELPER_SOURCE_MISMATCH' }
        $bytes = [byte[]]::new($nativeSource.Length)
        $nativeSource.ReadExactly($bytes)
        $digest = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant()
        if ($digest -cne '3b2e0cfa6b17d3f67a695afd99a569a04a0c3f83c143ae06f479c09e6d3cc15f') { throw 'BOOTSTRAP_HELPER_SOURCE_MISMATCH' }
        $utf8 = [Text.UTF8Encoding]::new($false, $true)
        # PowerShell 7 compiles the checked byte snapshot in process.
        $PSModuleAutoLoadingPreference = 'None'
        $utility = [IO.Path]::Combine($PSHOME, 'Modules', 'Microsoft.PowerShell.Utility', 'Microsoft.PowerShell.Utility.psd1')
        Microsoft.PowerShell.Core\Import-Module -Name $utility -ErrorAction Stop
        $types = Microsoft.PowerShell.Utility\Add-Type -TypeDefinition $utf8.GetString($bytes) -PassThru -ErrorAction Stop
        foreach ($type in $types) {
            if ($type.FullName -ceq 'Llmall.Canary.RuntimeBootstrap') { return $type }
        }
        throw 'BOOTSTRAP_HELPER_TYPE_UNAVAILABLE'
    } finally {
        $nativeSource.Dispose()
    }
}

function Open-CanaryRuntimeVerification {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)] [string] $Root,
        [string] $ExpectedCandidateHead,
        [string] $ExpectedManifestSha256,
        [string] $BootstrapSourceDirectory = $canaryBootstrapSourceRoot
    )

    $bootstrap = Get-CanaryBootstrapType -BootstrapSourceDirectory $BootstrapSourceDirectory
    return $bootstrap::Open($Root, $ExpectedCandidateHead, $ExpectedManifestSha256)
}

function Assert-CanaryProgramFilesParent {
    [CmdletBinding()]
    param([string] $BootstrapSourceDirectory = $canaryBootstrapSourceRoot)

    $bootstrap = Get-CanaryBootstrapType -BootstrapSourceDirectory $BootstrapSourceDirectory
    $bootstrap::AssertProgramFilesParent()
}
