$CanaryTrustRoot = 'C:\Program Files\llmall-canary'
$CanaryTrustParent = 'C:\Program Files'
$CanaryBaselineHead = '0efc67434dbeaff599f94424ba05440dd11840db'
$CanaryPreviousHead = '20f0df4db82a3b6315636ee39974d2deeefa2fa3'
$CanaryPreviousManifest = 'e3b1d3635ce5c1dc593fc61cb30b881f2a56a4559b1799471cf4fe00e319ca8c'
$CanaryTrustWriters = @('S-1-5-18', 'S-1-5-32-544', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
$CanaryDirectorySddl = 'O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)'
$CanaryFileSddl = 'O:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x1200a9;;;BU)'

function Get-CanaryReleaseFiles {
    'Approve-CanaryRun.ps1'
    'CanaryBootstrap.cs'
    'Initialize-CanaryUser.ps1'
    'Launch-Canary.ps1'
    'Verify-Runtime-Before-Launch.ps1'
    'canary_user_tool.py'
    'provider-policy.json'
    'runtime-identity-pin.json'
    'runtime-source-manifest.json'
}

function Get-CanaryAbsolutePath([string] $Path) {
    if ($Path -notmatch '^[A-Za-z]:[\\/]' -or $Path.Substring(2).Contains(':') -or
        $Path -match '(?:^|[\\/])\.{1,2}(?:[\\/]|$)') { throw 'CANARY_LOCAL_ABSOLUTE_PATH_REQUIRED' }
    return [IO.Path]::GetFullPath($Path)
}

function Assert-CanaryPlainPath([string] $Path) {
    $current = Get-CanaryAbsolutePath $Path
    do {
        if ([IO.File]::GetAttributes($current) -band [IO.FileAttributes]::ReparsePoint) {
            throw 'CANARY_REPARSE_POINT_REFUSED'
        }
        $current = [IO.Path]::GetDirectoryName($current)
    } while ($current)
}

function Get-CanarySha256([byte[]] $Bytes) {
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($algorithm.ComputeHash($Bytes)).Replace('-', '').ToLowerInvariant() }
    finally { $algorithm.Dispose() }
}

function Read-CanaryBoundedFile([string] $Path, [int] $ByteLimit, [string] $InvalidCode) {
    $Path = Get-CanaryAbsolutePath $Path
    Assert-CanaryPlainPath $Path
    $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    try {
        if ($stream.Length -lt 1 -or $stream.Length -gt $ByteLimit) { throw $InvalidCode }
        $reader = [IO.BinaryReader]::new($stream)
        try { return ,($reader.ReadBytes([int]$stream.Length)) } finally { $reader.Dispose() }
    } finally { $stream.Dispose() }
}

function Read-CanaryDeploymentApproval([string] $Path, [string] $Sha256) {
    if (-not $Path -or $Sha256 -cnotmatch '^[0-9a-f]{64}$') { throw 'CANARY_INDEPENDENT_REVIEW_RECEIPT_REQUIRED' }
    $raw = Read-CanaryBoundedFile $Path 65536 'CANARY_REVIEW_RECEIPT_INVALID'
    if ((Get-CanarySha256 $raw) -cne $Sha256) { throw 'CANARY_REVIEW_RECEIPT_DIGEST_MISMATCH' }

    try {
        $json = [Text.UTF8Encoding]::new($false, $true).GetString($raw)
        $record = ConvertFrom-Json -InputObject $json -ErrorAction Stop
        if ($null -eq $record -or $record -is [array] -or
            $record.version -ne 1 -or $record.phase -cne 'AGENT-NEXT-40-TRUSTED-DEPLOYMENT-PREP-R1' -or
            $record.decision -cne 'APPROVED_FOR_FIXED_TRUST_INSTALLATION' -or
            $record.approvalId -cnotmatch '^[A-Za-z0-9][A-Za-z0-9._-]{15,127}$' -or
            $record.candidateHead -cnotmatch '^[0-9a-f]{40}$' -or $record.candidateHead -cin @($CanaryBaselineHead, $CanaryPreviousHead) -or
            $record.manifestSha256 -cnotmatch '^[0-9a-f]{64}$' -or $record.manifestSha256 -ceq $CanaryPreviousManifest -or
            $record.runtimeSource -cne 'CPYTHON_ORG_3.12.16_WIN_AMD64_EMBEDDED_AND_APPROVED_BINARY_WHEELS' -or
            $record.cpythonArchiveSha256 -cnotmatch '^[0-9a-f]{64}$' -or
            $record.releaseFiles.'runtime-source-manifest.json' -cne $record.manifestSha256) {
            throw 'Invalid receipt fields.'
        }
        $checked = [ordered]@{
            version = 1
            phase = [string] $record.phase
            decision = [string] $record.decision
            approvalId = [string] $record.approvalId
            candidateHead = [string] $record.candidateHead
            manifestSha256 = [string] $record.manifestSha256
            runtimeSource = [string] $record.runtimeSource
            cpythonArchiveSha256 = [string] $record.cpythonArchiveSha256
            releaseFiles = [ordered]@{}
        }
        foreach ($name in Get-CanaryReleaseFiles) {
            if ($record.releaseFiles.$name -cnotmatch '^[0-9a-f]{64}$') { throw 'Invalid release hash.' }
            $checked.releaseFiles[$name] = [string] $record.releaseFiles.$name
        }
        if (($checked | ConvertTo-Json -Compress -Depth 4) -cne $json) { throw 'Invalid receipt representation.' }
        return $checked
    } catch { throw 'CANARY_REVIEW_RECEIPT_INVALID' }
}

function Assert-CanaryAdministrator {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or -not [Environment]::Is64BitProcess) {
        throw 'CANARY_WINDOWS_X64_REQUIRED'
    }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    try {
        $principal = [Security.Principal.WindowsPrincipal]::new($identity)
        if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
            throw 'CANARY_ELEVATED_ADMINISTRATOR_REQUIRED'
        }
    } finally { $identity.Dispose() }
}

function Assert-CanarySafeParentAcl([Security.AccessControl.RawSecurityDescriptor] $Descriptor, [int] $MutationMask) {
    if ($Descriptor.Owner.Value -cnotin $CanaryTrustWriters -or $null -eq $Descriptor.DiscretionaryAcl) {
        throw 'CANARY_PROGRAM_FILES_PARENT_ACL_UNSAFE'
    }
    foreach ($ace in $Descriptor.DiscretionaryAcl) {
        if ($ace.AceFlags -band [Security.AccessControl.AceFlags]::InheritOnly) { continue }
        if ($ace.AceType -eq [Security.AccessControl.AceType]::AccessDenied) { continue }
        if ($ace.AceType -ne [Security.AccessControl.AceType]::AccessAllowed) { throw 'CANARY_PROGRAM_FILES_PARENT_ACL_UNSAFE' }
        $mask = $ace.AccessMask
        if ($mask -band 0x40000000) { $mask = $mask -bor 0x120116 }
        if ($mask -band 0x10000000) { $mask = $mask -bor 0x1F01FF }
        if ($ace.SecurityIdentifier.Value -cnotin ($CanaryTrustWriters + 'S-1-3-4') -and ($mask -band $MutationMask)) {
            throw 'CANARY_PROGRAM_FILES_PARENT_ACL_UNSAFE'
        }
    }
}

function Assert-CanaryDeploymentParent {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or $PSVersionTable.PSVersion -lt [version]'7.4' -or
        [Runtime.InteropServices.RuntimeInformation]::OSArchitecture -ne [Runtime.InteropServices.Architecture]::X64 -or
        [Runtime.InteropServices.RuntimeInformation]::ProcessArchitecture -ne [Runtime.InteropServices.Architecture]::X64) {
        throw 'CANARY_WINDOWS_POWERSHELL_7_4_X64_REQUIRED'
    }
    $parent = [IO.Path]::GetPathRoot($CanaryTrustParent)
    $drive = [IO.DriveInfo]::new($parent)
    if (-not $drive.IsReady -or $drive.DriveType -ne [IO.DriveType]::Fixed -or $drive.DriveFormat -cne 'NTFS') {
        throw 'CANARY_FIXED_NTFS_VOLUME_REQUIRED'
    }
    Assert-CanaryPlainPath $CanaryTrustParent
    $ancestorAcl = (Get-Acl -LiteralPath $parent).GetSecurityDescriptorBinaryForm()
    Assert-CanarySafeParentAcl ([Security.AccessControl.RawSecurityDescriptor]::new($ancestorAcl, 0)) 0xD0150
    $parentAcl = (Get-Acl -LiteralPath $CanaryTrustParent).GetSecurityDescriptorBinaryForm()
    Assert-CanarySafeParentAcl ([Security.AccessControl.RawSecurityDescriptor]::new($parentAcl, 0)) 0xD0156
}

function Get-CanaryDirectEntry([string] $Root, [string] $Name) {
    [IO.Directory]::EnumerateFileSystemEntries($Root) | Where-Object { [IO.Path]::GetFileName($_) -ieq $Name }
}

function Get-CanaryDeploymentError([Management.Automation.ErrorRecord] $Problem, [string] $DefaultStatus) {
    for ($exception = $Problem.Exception; $null -ne $exception; $exception = $exception.InnerException) {
        if ($exception.Message -cmatch '^[A-Z][A-Z0-9_]{3,95}$') { return $exception.Message }
        if ($exception -is [IO.InvalidDataException] -and $exception.Message -cmatch '^([A-Z][A-Z0-9_]{3,95}): ') { return $Matches[1] }
    }
    return $DefaultStatus
}

function Assert-CanaryFreshPayloadLayout([string] $Root) {
    $expected = @(Get-CanaryReleaseFiles) + 'runtime'
    $actual = @([IO.DirectoryInfo]::new($Root).EnumerateFileSystemInfos())
    if ($actual.Count -ne $expected.Count) { throw 'CANARY_DEPLOYMENT_PAYLOAD_LAYOUT_INVALID' }
    foreach ($entry in $actual) {
        if ($entry.Name -cnotin $expected -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            ($entry -is [IO.DirectoryInfo]) -ne ($entry.Name -ceq 'runtime')) {
            throw 'CANARY_DEPLOYMENT_PAYLOAD_LAYOUT_INVALID'
        }
    }
}

function Assert-CanaryNoEnrollment([string] $Root) {
    foreach ($name in 'approval-authority-pins.json', 'run-enrollment.json') {
        if (Get-CanaryDirectEntry $Root $name) { throw 'CANARY_ENROLLED_ROOT_PRESERVED' }
    }
}

function Get-CanaryOwnedSibling([string] $Parent) {
    return [IO.Path]::Combine($Parent, 'llmall-canary.stage.' + [Guid]::NewGuid().ToString('N'))
}

function Assert-CanaryOwnedSibling([string] $Path, [string] $Parent) {
    $Path = Get-CanaryAbsolutePath $Path
    if ([IO.Path]::GetDirectoryName($Path) -ine (Get-CanaryAbsolutePath $Parent) -or
        [IO.Path]::GetFileName($Path) -cnotmatch '^llmall-canary\.stage\.[0-9a-f]{32}$') {
        throw 'CANARY_STAGING_PATH_UNSAFE'
    }
}

function New-CanarySealedDirectory([string] $Path) {
    Assert-CanaryOwnedSibling $Path $CanaryTrustParent
    if (Get-CanaryDirectEntry $CanaryTrustParent ([IO.Path]::GetFileName($Path))) { throw 'CANARY_STAGING_COLLISION' }
    $security = [Security.AccessControl.DirectorySecurity]::new()
    $security.SetSecurityDescriptorSddlForm($CanaryDirectorySddl)
    $directory = [IO.DirectoryInfo]::new($Path)
    [IO.FileSystemAclExtensions]::Create($directory, $security)
}

function Assert-CanaryReleaseDigests([string] $Root, $Approval) {
    foreach ($name in Get-CanaryReleaseFiles) {
        $path = [IO.Path]::Combine($Root, $name)
        $item = Get-Item -Force -LiteralPath $path -ErrorAction SilentlyContinue
        if ($item -isnot [IO.FileInfo] -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() -cne $Approval.releaseFiles[$name]) {
            throw 'CANARY_RELEASE_FILE_DIGEST_MISMATCH'
        }
    }
}

function Read-CanaryApprovedPayloadFiles([string] $Root, $Approval) {
    $raw = Read-CanaryBoundedFile ([IO.Path]::Combine($Root, 'runtime-source-manifest.json')) 2000000 'CANARY_PAYLOAD_MANIFEST_INVALID'
    if ((Get-CanarySha256 $raw) -cne $Approval.manifestSha256) { throw 'CANARY_PAYLOAD_MANIFEST_DIGEST_MISMATCH' }
    $manifest = ConvertFrom-Json -InputObject ([Text.UTF8Encoding]::new($false, $true).GetString($raw))
    if ($manifest.candidateHead -cne $Approval.candidateHead -or $manifest.baselineHead -cne $CanaryBaselineHead -or
        $manifest.version -ne 1 -or $manifest.files -isnot [pscustomobject]) { throw 'CANARY_PAYLOAD_MANIFEST_INVALID' }

    $files = [Collections.Generic.Dictionary[string,string]]::new([StringComparer]::Ordinal)
    foreach ($name in Get-CanaryReleaseFiles) { $files.Add($name, $Approval.releaseFiles[$name]) }
    foreach ($entry in $manifest.files.PSObject.Properties) {
        if ($entry.Name -cnotmatch '^(?:app|python)/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*$' -or
            $entry.Name -match '(?:^|/)(?:\.{1,2}|(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\.[^/]*)?)(?:/|$)' -or
            $entry.Name -match '\.(?:/|$)' -or $entry.Value.sha256 -cnotmatch '^[0-9a-f]{64}$') {
            throw 'CANARY_PAYLOAD_MANIFEST_INVALID'
        }
        $files.Add('runtime/' + $entry.Name, $entry.Value.sha256)
    }
    $files
}

function Copy-CanaryApprovedFile([string] $Source, [string] $Destination, [string] $ExpectedSha256) {
    $original = [IO.File]::Open($Source, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    try {
        if ($original.Length -gt 67108864) { throw 'CANARY_PAYLOAD_FILE_TOO_LARGE' }
        $algorithm = [Security.Cryptography.SHA256]::Create()
        try { $sha256 = [BitConverter]::ToString($algorithm.ComputeHash($original)).Replace('-', '').ToLowerInvariant() }
        finally { $algorithm.Dispose() }
        if ($sha256 -cne $ExpectedSha256) { throw 'CANARY_PAYLOAD_FILE_DIGEST_MISMATCH' }

        # The verified unnamed stream stays open with sharing restricted to readers.
        $original.Position = 0
        $security = [Security.AccessControl.FileSecurity]::new()
        $security.SetSecurityDescriptorSddlForm($CanaryFileSddl)
        $copy = [IO.FileSystemAclExtensions]::Create([IO.FileInfo]::new($Destination), [IO.FileMode]::CreateNew,
            [Security.AccessControl.FileSystemRights]::Write, [IO.FileShare]::None, 65536, [IO.FileOptions]::None, $security)
        try { $original.CopyTo($copy) } finally { $copy.Dispose() }
    } finally { $original.Dispose() }
}

function Copy-CanaryApprovedDirectory([string] $From, [string] $To, $Files, $Directories, [string] $Prefix = '') {
    foreach ($source in [IO.DirectoryInfo]::new($From).EnumerateFileSystemInfos()) {
        if ($source.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'CANARY_REPARSE_POINT_REFUSED' }
        $destination = [IO.Path]::Combine($To, $source.Name)
        $relative = $Prefix + $source.Name
        if ($source -is [IO.DirectoryInfo]) {
            if (-not $Directories.Contains($relative)) { throw 'CANARY_UNREVIEWED_PAYLOAD_ENTRY' }
            $security = [Security.AccessControl.DirectorySecurity]::new()
            $security.SetSecurityDescriptorSddlForm($CanaryDirectorySddl)
            [IO.FileSystemAclExtensions]::Create([IO.DirectoryInfo]::new($destination), $security)
            Copy-CanaryApprovedDirectory $source.FullName $destination $Files $Directories ($relative + '/')
        } else {
            if (-not $Files.ContainsKey($relative)) { throw 'CANARY_UNREVIEWED_PAYLOAD_ENTRY' }
            Copy-CanaryApprovedFile $source.FullName $destination $Files[$relative]
        }
    }
}

function Copy-CanaryReviewPayload([string] $Source, [string] $Stage, $Files) {
    $directories = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    foreach ($file in $Files.Keys) {
        for ($slash = $file.LastIndexOf('/'); $slash -ge 0; $slash = $file.LastIndexOf('/', $slash - 1)) {
            $null = $directories.Add($file.Substring(0, $slash))
        }
    }
    Copy-CanaryApprovedDirectory $Source $Stage $Files $directories
}

function Remove-CanaryOwnedSibling([string] $Path, [string] $Parent) {
    Assert-CanaryOwnedSibling $Path $Parent
    if (-not (Get-CanaryDirectEntry $Parent ([IO.Path]::GetFileName($Path)))) { return }
    Assert-CanaryPlainPath $Path
    $pending = [Collections.Generic.Stack[IO.DirectoryInfo]]::new()
    $pending.Push([IO.DirectoryInfo]::new($Path))
    while ($pending.Count -gt 0) {
        foreach ($entry in $pending.Pop().EnumerateFileSystemInfos()) {
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'CANARY_STAGING_CLEANUP_REPARSE_REFUSED' }
            if ($entry -is [IO.DirectoryInfo]) { $pending.Push($entry) }
        }
    }
    [IO.Directory]::Delete($Path, $true)
}

function Publish-CanaryStagingDirectory([string] $Staging, [string] $Target, [scriptblock] $Verify) {
    $parent = [IO.Path]::GetDirectoryName($Target)
    Assert-CanaryOwnedSibling $Staging $parent
    if (Get-CanaryDirectEntry $parent ([IO.Path]::GetFileName($Target))) { throw 'CANARY_TRUST_ROOT_ALREADY_EXISTS' }
    [IO.Directory]::Move($Staging, $Target)
    try {
        & $Verify $Target
    } catch {
        try { [IO.Directory]::Move($Target, $Staging) }
        catch { throw 'CANARY_ROLLBACK_FAILED_MANUAL_RECOVERY_REQUIRED' }
        throw
    }
}

function Invoke-CanaryDeploymentVerification([string] $Root, $Approval) {
    $verifier = [IO.Path]::Combine($PSScriptRoot, 'Verify-Runtime-Before-Launch.ps1')
    $snapshot = Read-CanaryBoundedFile $verifier 262144 'CANARY_REVIEWED_VERIFIER_MISMATCH'
    if ((Get-CanarySha256 $snapshot) -cne $Approval.releaseFiles.'Verify-Runtime-Before-Launch.ps1') {
        throw 'CANARY_REVIEWED_VERIFIER_MISMATCH'
    }
    $bootstrapSourceDirectory = $PSScriptRoot
    $nativeSnapshot = Read-CanaryBoundedFile ([IO.Path]::Combine($bootstrapSourceDirectory, 'CanaryBootstrap.cs')) 262144 'CANARY_REVIEWED_VERIFIER_MISMATCH'
    if ((Get-CanarySha256 $nativeSnapshot) -cne $Approval.releaseFiles.'CanaryBootstrap.cs') { throw 'CANARY_REVIEWED_VERIFIER_MISMATCH' }
    . ([ScriptBlock]::Create([Text.UTF8Encoding]::new($false, $true).GetString($snapshot)))
    $lease = Open-CanaryRuntimeVerification -Root $Root -ExpectedCandidateHead $Approval.candidateHead `
        -ExpectedManifestSha256 $Approval.manifestSha256 -BootstrapSourceDirectory $bootstrapSourceDirectory
    try {
        $missing = @(Get-CanaryReleaseFiles | Where-Object { -not [IO.File]::Exists([IO.Path]::Combine($Root, $_)) })
        if ($missing.Count) {
            $problem = [IO.InvalidDataException]::new('CANARY_REVIEWED_CONTROL_FILE_MISSING')
            $problem.Data['MissingFiles'] = $missing
            $problem.Data['ExtraFiles'] = @()
            throw $problem
        }
        Assert-CanaryReleaseDigests $Root $Approval
        $lease.Revalidate()
        [ordered]@{
            installationDirectory = $Root
            runtimeFileCount = $lease.FileCount
            candidateHead = $lease.CandidateHead
            manifestSha256 = $lease.ManifestSha256
            aclStatus = $lease.AclStatus
            launcherSha256 = $lease.LauncherSha256
            missingFiles = @($lease.MissingFiles)
            extraFiles = @($lease.ExtraFiles)
            status = 'CANARY_FIXED_TRUST_VERIFIED'
        }
    } finally { $lease.Dispose() }
}
