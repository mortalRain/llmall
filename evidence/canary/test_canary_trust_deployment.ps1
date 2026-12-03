[CmdletBinding()]
param([Parameter(Mandatory)][string] $ScratchDirectory)

$ErrorActionPreference = 'Stop'
$install = Join-Path $PSScriptRoot 'Install-CanaryTrust.ps1'
$uninstall = Join-Path $PSScriptRoot 'Uninstall-CanaryTrust.ps1'
if (Test-Path -LiteralPath $ScratchDirectory) { throw 'Use a new isolated scratch directory.' }
$workspace = [IO.Path]::GetFullPath($ScratchDirectory)
if ([IO.Path]::GetFileName($workspace) -cnotmatch '^wp40-c-test-[a-z0-9-]+$' -or
    $workspace.StartsWith('C:\Program Files', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Use a disposable absolute directory named wp40-c-test-<id> outside Program Files.'
}

function Assert-Rejected([scriptblock] $Operation, [string] $Code) {
    try { & $Operation; throw 'Expected refusal was not returned.' }
    catch { if ($_.Exception.Message -ne $Code) { throw } }
}

$preview = @(& $install -WhatIf:$false)
if ($LASTEXITCODE -ne 0 -or $preview[-1] -cne 'CANARY_INSTALL_WHATIF') { throw 'Install did not default to a read-only preview.' }
Write-Output 'PASS install default preview, including WhatIf false without Apply'
$preview = @(& $uninstall)
if ($LASTEXITCODE -ne 0 -or $preview[-1] -cne 'CANARY_UNINSTALL_WHATIF') { throw 'Uninstall did not default to a read-only preview.' }
Write-Output 'PASS uninstall default preview'

. (Join-Path $PSScriptRoot 'CanaryTrustDeployment.ps1')
Assert-CanaryPlainPath ([IO.Path]::GetDirectoryName($workspace))
$null = [IO.Directory]::CreateDirectory($workspace)

try {
    $candidate = '1' * 40
    $manifest = '2' * 64
    $receiptPath = Join-Path $workspace 'receipt.json'
    $receipt = [ordered]@{
        version = 1
        phase = 'AGENT-NEXT-40-TRUSTED-DEPLOYMENT-PREP-R1'
        decision = 'APPROVED_FOR_FIXED_TRUST_INSTALLATION'
        approvalId = 'SYNTHETIC-OFFLINE-ONLY'
        candidateHead = $candidate
        manifestSha256 = $manifest
        runtimeSource = 'CPYTHON_ORG_3.12.16_WIN_AMD64_EMBEDDED_AND_APPROVED_BINARY_WHEELS'
        cpythonArchiveSha256 = '3' * 64
        releaseFiles = [ordered]@{}
    }
    foreach ($file in Get-CanaryReleaseFiles) {
        $receipt.releaseFiles[$file] = if ($file -ceq 'runtime-source-manifest.json') { $manifest } else { '4' * 64 }
    }
    $json = $receipt | ConvertTo-Json -Compress -Depth 4
    [IO.File]::WriteAllText($receiptPath, $json, [Text.UTF8Encoding]::new($false))
    $hash = (Get-FileHash -LiteralPath $receiptPath -Algorithm SHA256).Hash.ToLowerInvariant()
    $actual = Read-CanaryDeploymentApproval -Path $receiptPath -Sha256 $hash
    if ($actual.candidateHead -cne $candidate -or $actual.manifestSha256 -cne $manifest) { throw 'Reviewed candidate binding was lost.' }
    Assert-Rejected { Read-CanaryDeploymentApproval -Path $receiptPath -Sha256 ('0' * 64) } 'CANARY_REVIEW_RECEIPT_DIGEST_MISMATCH'
    [IO.File]::WriteAllText($receiptPath, $json.Replace($manifest, ('5' * 64)), [Text.UTF8Encoding]::new($false))
    Assert-Rejected { Read-CanaryDeploymentApproval -Path $receiptPath -Sha256 $hash } 'CANARY_REVIEW_RECEIPT_DIGEST_MISMATCH'
    [IO.File]::WriteAllText($receiptPath, $json.Replace($receipt.runtimeSource, 'LOCAL_VENV'), [Text.UTF8Encoding]::new($false))
    $invalidHash = (Get-FileHash -LiteralPath $receiptPath -Algorithm SHA256).Hash.ToLowerInvariant()
    Assert-Rejected { Read-CanaryDeploymentApproval -Path $receiptPath -Sha256 $invalidHash } 'CANARY_REVIEW_RECEIPT_INVALID'
    $receipt.releaseFiles['runtime-source-manifest.json'] = '6' * 64
    [IO.File]::WriteAllText($receiptPath, ($receipt | ConvertTo-Json -Compress -Depth 4), [Text.UTF8Encoding]::new($false))
    $invalidHash = (Get-FileHash -LiteralPath $receiptPath -Algorithm SHA256).Hash.ToLowerInvariant()
    Assert-Rejected { Read-CanaryDeploymentApproval -Path $receiptPath -Sha256 $invalidHash } 'CANARY_REVIEW_RECEIPT_INVALID'
    Write-Output 'PASS receipt digest, runtime origin and manifest binding'

    $oldManifest = 'e3b1d3635ce5c1dc593fc61cb30b881f2a56a4559b1799471cf4fe00e319ca8c'
    $oldHead = '20f0df4db82a3b6315636ee39974d2deeefa2fa3'
    foreach ($oldJson in $json.Replace($manifest, $oldManifest), $json.Replace($candidate, $oldHead), $json.Insert(1, '"version":1,')) {
        [IO.File]::WriteAllText($receiptPath, $oldJson, [Text.UTF8Encoding]::new($false))
        $invalidHash = (Get-FileHash -LiteralPath $receiptPath -Algorithm SHA256).Hash.ToLowerInvariant()
        Assert-Rejected { Read-CanaryDeploymentApproval -Path $receiptPath -Sha256 $invalidHash } 'CANARY_REVIEW_RECEIPT_INVALID'
    }
    Write-Output 'PASS previous candidate, previous image manifest and duplicate fields refused'

    $descriptor = [Security.AccessControl.RawSecurityDescriptor]::new('O:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x1200a9;;;BU)')
    Assert-CanarySafeParentAcl $descriptor 0xD0156
    $unsafe = [Security.AccessControl.RawSecurityDescriptor]::new('O:BAD:P(A;;FA;;;BA)(A;;GW;;;BU)')
    Assert-Rejected { Assert-CanarySafeParentAcl $unsafe 0xD0156 } 'CANARY_PROGRAM_FILES_PARENT_ACL_UNSAFE'
    $unsafe = [Security.AccessControl.RawSecurityDescriptor]::new('O:BAD:P(A;;FA;;;BA)(A;;0x40;;;BU)')
    Assert-Rejected { Assert-CanarySafeParentAcl $unsafe 0xD0150 } 'CANARY_PROGRAM_FILES_PARENT_ACL_UNSAFE'
    Write-Output 'PASS synthetic parent ACL descriptors reject generic write and ancestor delete-child'

    $source = Join-Path $workspace 'payload.fixture'
    $destination = Join-Path $workspace 'must-not-be-created'
    [IO.File]::WriteAllText($source, 'unreviewed fixture')
    Assert-Rejected { Copy-CanaryApprovedFile $source $destination ('0' * 64) } 'CANARY_PAYLOAD_FILE_DIGEST_MISMATCH'
    if ([IO.File]::Exists($destination)) { throw 'Unreviewed bytes reached staging.' }
    Write-Output 'PASS unreviewed source bytes refused before opening destination'

    $imageManifest = Join-Path $workspace 'runtime-source-manifest.json'
    $manifestRecord = [ordered]@{
        baselineHead = '0efc67434dbeaff599f94424ba05440dd11840db'
        candidateHead = $candidate
        files = [ordered]@{ 'python/payload.fixture' = [ordered]@{ bytes = 18; sha256 = '7' * 64 } }
        version = 1
    }
    [IO.File]::WriteAllText($imageManifest, ($manifestRecord | ConvertTo-Json -Compress -Depth 5))
    $actual.manifestSha256 = (Get-FileHash -LiteralPath $imageManifest -Algorithm SHA256).Hash.ToLowerInvariant()
    $inventory = Read-CanaryApprovedPayloadFiles $workspace $actual
    if ($inventory['runtime/python/payload.fixture'] -cne ('7' * 64) -or $inventory.Count -ne 10) { throw 'Approved copy inventory lost an exact path or hash.' }
    $manifestRecord.files['python/../escape.fixture'] = [ordered]@{ bytes = 0; sha256 = '8' * 64 }
    [IO.File]::WriteAllText($imageManifest, ($manifestRecord | ConvertTo-Json -Compress -Depth 5))
    $actual.manifestSha256 = (Get-FileHash -LiteralPath $imageManifest -Algorithm SHA256).Hash.ToLowerInvariant()
    Assert-Rejected { Read-CanaryApprovedPayloadFiles $workspace $actual } 'CANARY_PAYLOAD_MANIFEST_INVALID'
    Write-Output 'PASS copy inventory anchored to reviewed relative paths and digests'

    $target = Join-Path $workspace 'llmall-canary'
    $staging = Join-Path $workspace ('llmall-canary.stage.' + [guid]::NewGuid().ToString('N'))
    foreach ($name in 'Verify-Runtime-Before-Launch.ps1', 'CanaryBootstrap.cs') {
        $actual.releaseFiles[$name] = (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $name) -Algorithm SHA256).Hash.ToLowerInvariant()
    }
    try { Invoke-CanaryDeploymentVerification $target $actual; throw 'Expected refusal for an alternative install location.' }
    catch {
        if ((Get-CanaryDeploymentError $_ 'BAD_TEST_FAILURE') -cne 'BOOTSTRAP_FIXED_ROOT_REQUIRED') { throw }
    }
    Write-Output 'PASS deployment verifier loads reviewed WP40-B snapshot and native root guard rejects isolated alternate root'

    $null = [IO.Directory]::CreateDirectory($target)
    [IO.File]::WriteAllText((Join-Path $target 'run-enrollment.json'), 'existing synthetic enrollment')
    $null = [IO.Directory]::CreateDirectory($staging)
    [IO.File]::WriteAllText((Join-Path $staging 'payload.fixture'), 'synthetic candidate')
    Assert-Rejected { Publish-CanaryStagingDirectory -Staging $staging -Target $target -Verify { throw 'Unexpected verification.' } } 'CANARY_TRUST_ROOT_ALREADY_EXISTS'
    if ([IO.File]::ReadAllText((Join-Path $target 'run-enrollment.json')) -cne 'existing synthetic enrollment') { throw 'An occupied target was changed.' }
    Assert-Rejected { Assert-CanaryNoEnrollment -Root $target } 'CANARY_ENROLLED_ROOT_PRESERVED'
    [IO.Directory]::Move($target, (Join-Path $workspace 'occupied-fixture'))
    Write-Output 'PASS existing trust root and enrollment stay untouched'

    Assert-Rejected { Publish-CanaryStagingDirectory -Staging $staging -Target $target -Verify { throw 'SYNTHETIC_POST_RENAME_FAILURE' } } 'SYNTHETIC_POST_RENAME_FAILURE'
    if ([IO.Directory]::Exists($target) -or -not [IO.File]::Exists((Join-Path $staging 'payload.fixture'))) { throw 'Publication was not rolled back.' }
    Publish-CanaryStagingDirectory -Staging $staging -Target $target -Verify {
        param($published)
        if ([IO.File]::ReadAllText((Join-Path $published 'payload.fixture')) -cne 'synthetic candidate') { throw 'Published payload mismatch.' }
    }
    if ([IO.Directory]::Exists($staging) -or -not [IO.Directory]::Exists($target)) { throw 'Publication did not complete.' }
    Write-Output 'PASS fresh publication and post-rename rollback in disposable workspace only'
} finally {
    [IO.Directory]::Delete($workspace, $true)
}
