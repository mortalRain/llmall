<#
.SYNOPSIS
Previews withdrawal of a reviewed, unenrolled Canary trust installation.
.DESCRIPTION
The later explicit removal uses the installation receipt to identify a fresh
installation and refuses a root with either enrollment marker. The private
user state lies outside this operation's scope.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [switch] $Apply,
    [string] $ReviewReceipt,
    [string] $ReviewReceiptSha256
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'CanaryTrustDeployment.ps1')

if (-not $Apply -or $WhatIfPreference) {
    $WhatIfPreference = $true
    $null = $PSCmdlet.ShouldProcess($CanaryTrustRoot, 'Preview removal of a verified unenrolled trust root')
    Write-Output 'CANARY_UNINSTALL_WHATIF'
    exit 0
}

$withdrawn = $null
try {
    Assert-CanaryAdministrator
    $approval = Read-CanaryDeploymentApproval -Path $ReviewReceipt -Sha256 $ReviewReceiptSha256
    Assert-CanaryDeploymentParent
    Assert-CanaryPlainPath $CanaryTrustRoot
    Assert-CanaryNoEnrollment $CanaryTrustRoot
    $null = Invoke-CanaryDeploymentVerification $CanaryTrustRoot $approval
    if (-not $PSCmdlet.ShouldProcess($CanaryTrustRoot, 'Remove the verified unenrolled Canary trust root')) { exit 0 }

    $withdrawn = Get-CanaryOwnedSibling $CanaryTrustParent
    Assert-CanaryOwnedSibling $withdrawn $CanaryTrustParent
    Assert-CanaryNoEnrollment $CanaryTrustRoot
    [IO.Directory]::Move($CanaryTrustRoot, $withdrawn)
    try {
        Assert-CanaryNoEnrollment $withdrawn
        $null = Invoke-CanaryDeploymentVerification $withdrawn $approval
    } catch {
        try { [IO.Directory]::Move($withdrawn, $CanaryTrustRoot) }
        catch { throw 'CANARY_UNINSTALL_RESTORE_FAILED_MANUAL_RECOVERY_REQUIRED' }
        throw
    }
    try { Remove-CanaryOwnedSibling $withdrawn $CanaryTrustParent }
    catch { throw 'CANARY_UNINSTALL_CLEANUP_FAILED_MANUAL_RECOVERY_REQUIRED' }
    Write-Output 'CANARY_UNENROLLED_TRUST_REMOVED'
} catch {
    Write-Output (Get-CanaryDeploymentError $_ 'CANARY_UNINSTALL_REFUSED')
    if ($withdrawn -and [IO.Directory]::Exists($withdrawn)) { Write-Warning "CANARY_WITHDRAWN_DIRECTORY $withdrawn" }
    exit 2
}
exit 0
