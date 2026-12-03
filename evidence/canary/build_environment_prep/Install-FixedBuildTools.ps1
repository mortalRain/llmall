[CmdletBinding(SupportsShouldProcess)]
param(
    [switch] $Apply,
    [ValidateSet('CURRENT_HOST','DEDICATED_BUILD_HOST')] [string] $Target = 'CURRENT_HOST'
)
$ErrorActionPreference = 'Stop'
if ($Apply) {
    # The R1 review package contains no approved, complete Microsoft offline layout.
    # Do not dispatch any child process while this gate remains sealed.
    Write-Output 'TOOLCHAIN_APPLY_BLOCKED_IN_PROVISIONING_PREP_R1'
    exit 2
}
$WhatIfPreference = $true
$null = $PSCmdlet.ShouldProcess($Target, 'Preview fixed Visual Studio Build Tools 17.14.45 provisioning')
[ordered]@{
    mode='WHAT_IF'
    target=$Target
    product='Microsoft.VisualStudio.Product.BuildTools'
    productVersion='17.14.45'
    build='17.14.37906.3'
    layout='D:\codex\toolchains\vs2022-17.14.45-layout'
    language='en-US'
    proposedComponents=@(
        'Microsoft.VisualStudio.Workload.VCTools',
        'Microsoft.Component.MSBuild',
        'Microsoft.VisualStudio.Component.VC.14.44.17.14.x86.x64',
        'Microsoft.VisualStudio.Component.Windows11SDK.22621'
    )
    installerExecuted=$false
    installAllowed=$false
    approvalState='WAITING_FOR_EXPLICIT_USER_TOOLCHAIN_INSTALL_APPROVAL'
} | ConvertTo-Json -Depth 3
exit 0
