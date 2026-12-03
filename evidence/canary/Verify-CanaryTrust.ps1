<#
.SYNOPSIS
Read-only verification of the fixed Canary trust root.
.DESCRIPTION
Preflight inspects the fixed parent without accessing a runtime or receipt.
Full verification requires a separately authenticated deployment receipt.
The verifier never invokes Python or the installed launcher.
#>
[CmdletBinding()]
param(
    [string] $ReviewReceipt,
    [string] $ReviewReceiptSha256,
    [switch] $Preflight
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'CanaryTrustDeployment.ps1')

$result = [ordered]@{
    installationDirectory = $CanaryTrustRoot
    runtimeFileCount = $null
    candidateHead = $null
    manifestSha256 = $null
    aclStatus = 'NOT_VERIFIED'
    launcherSha256 = $null
    missingFiles = $null
    extraFiles = $null
    status = 'CANARY_VERIFICATION_REFUSED'
}

try {
    Assert-CanaryDeploymentParent
    if ($Preflight) {
        $result.aclStatus = 'FIXED_NTFS_PARENT_VERIFIED'
        $result.status = 'CANARY_PARENT_ONLY_VERIFIED'
    } else {
        if (-not (Get-CanaryDirectEntry $CanaryTrustParent 'llmall-canary')) {
            $result.runtimeFileCount = 0
            $result.aclStatus = 'FIXED_NTFS_PARENT_VERIFIED_TRUST_ROOT_ABSENT'
            $result.missingFiles = @(Get-CanaryReleaseFiles) + 'runtime/'
            $result.extraFiles = @()
            throw 'CANARY_FIXED_TRUST_ROOT_ABSENT'
        }
        $approval = Read-CanaryDeploymentApproval -Path $ReviewReceipt -Sha256 $ReviewReceiptSha256
        $result = Invoke-CanaryDeploymentVerification $CanaryTrustRoot $approval
    }
} catch {
    $result.status = Get-CanaryDeploymentError $_ 'CANARY_VERIFICATION_REFUSED'
    for ($exception = $_.Exception; $null -ne $exception; $exception = $exception.InnerException) {
        if ($exception.Data.Contains('MissingFiles')) { $result.missingFiles = @($exception.Data['MissingFiles']) }
        if ($exception.Data.Contains('ExtraFiles')) { $result.extraFiles = @($exception.Data['ExtraFiles']) }
    }
    $result | ConvertTo-Json -Depth 5
    exit 2
}
$result | ConvertTo-Json -Depth 5
exit 0
