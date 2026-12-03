<#
.SYNOPSIS
Previews a fresh installation at the fixed Windows Canary trust root.
.DESCRIPTION
Installation requires a later, independently verified deployment receipt, a
matching payload, an already-elevated token and explicit Apply. See the
installation plan for the separate approval and trusted tool source.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [switch] $Apply,
    [string] $PayloadDirectory,
    [string] $ReviewReceipt,
    [string] $ReviewReceiptSha256
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'CanaryTrustDeployment.ps1')

if (-not $Apply -or $WhatIfPreference) {
    $WhatIfPreference = $true
    $null = $PSCmdlet.ShouldProcess($CanaryTrustRoot, 'Preview fresh installation of reviewed Canary trust files')
    Write-Output 'CANARY_INSTALL_WHATIF'
    exit 0
}

$staging = $null
$ownsStage = $false
try {
    Assert-CanaryAdministrator
    $approval = Read-CanaryDeploymentApproval -Path $ReviewReceipt -Sha256 $ReviewReceiptSha256
    Assert-CanaryDeploymentParent
    if (Get-CanaryDirectEntry $CanaryTrustParent 'llmall-canary') { throw 'CANARY_TRUST_ROOT_ALREADY_EXISTS' }

    $payload = Get-CanaryAbsolutePath $PayloadDirectory
    Assert-CanaryPlainPath $payload
    Assert-CanaryFreshPayloadLayout $payload
    Assert-CanaryReleaseDigests $payload $approval
    $approvedFiles = Read-CanaryApprovedPayloadFiles $payload $approval
    if (-not $PSCmdlet.ShouldProcess($CanaryTrustRoot, 'Install the independently reviewed Canary trust root')) { exit 0 }

    $staging = Get-CanaryOwnedSibling $CanaryTrustParent
    New-CanarySealedDirectory $staging
    $ownsStage = $true
    Copy-CanaryReviewPayload $payload $staging $approvedFiles
    Assert-CanaryFreshPayloadLayout $staging
    $null = Invoke-CanaryDeploymentVerification $staging $approval

    $result = Publish-CanaryStagingDirectory -Staging $staging -Target $CanaryTrustRoot -Verify {
        param($published)
        Assert-CanaryFreshPayloadLayout $published
        Invoke-CanaryDeploymentVerification $published $approval
    }
    $result | ConvertTo-Json -Depth 5
} catch {
    Write-Output (Get-CanaryDeploymentError $_ 'CANARY_INSTALL_REFUSED')
    exit 2
} finally {
    if ($ownsStage) {
        try { Remove-CanaryOwnedSibling $staging $CanaryTrustParent }
        catch { Write-Warning "CANARY_STAGING_CLEANUP_FAILED_MANUAL_RECOVERY_REQUIRED $staging" }
    }
}
exit 0
