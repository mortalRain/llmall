param([Parameter(Mandatory)] [string] $Scratch)
$ErrorActionPreference = 'Stop'
$source = [IO.Path]::GetFullPath([IO.Path]::Combine($PSScriptRoot, '..'))
$script:passed = 0
function Assert-Pass([string] $Name, [scriptblock] $Check) {
    & $Check
    $script:passed++
    [Console]::WriteLine("PASS $Name")
}
function Assert-Refusal([string] $Code, [scriptblock] $Check) {
    try {
        $unexpected = & $Check
        if ($unexpected -is [IDisposable]) { $unexpected.Dispose() }
    } catch {
        $cause = $_.Exception.GetBaseException()
        if ($cause.Message -eq $Code -or $cause.Message.StartsWith($Code + ':', [StringComparison]::Ordinal)) { return }
        throw "Expected $Code, received $($cause.Message)"
    }
    throw "Expected $Code, verification accepted the fixture"
}
if (-not [IO.File]::Exists([IO.Path]::Combine($source, 'Verify-Runtime-Before-Launch.ps1'))) {
    throw 'Expected a native pre-launch verifier, but the source entry is absent'
}
. ([IO.Path]::Combine($source, 'Verify-Runtime-Before-Launch.ps1'))
$type = Get-CanaryBootstrapType
$verify = $type.GetMethod('Verify', [Reflection.BindingFlags]'Static,NonPublic')
$user = [Security.Principal.WindowsIdentity]::GetCurrent()
try { $currentSid = $user.User.Value } finally { $user.Dispose() }
$owners = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
[void]$owners.Add($currentSid)
$root = [IO.Path]::Combine([IO.Path]::GetFullPath($Scratch), 'synthetic')
$runtime = [IO.Path]::Combine($root, 'runtime')
if ([IO.Directory]::Exists($root)) { throw 'Use new test scratch' }
[void][IO.Directory]::CreateDirectory($root)
$security = [Security.AccessControl.DirectorySecurity]::new()
$access = [Security.AccessControl.AccessControlSections]::Access
$security.SetSecurityDescriptorSddlForm("D:P(A;OICI;FA;;;${currentSid})", $access)
[IO.FileSystemAclExtensions]::SetAccessControl([IO.DirectoryInfo]::new($root), $security)
[void][IO.Directory]::CreateDirectory($runtime)
$paths = @(
    'app/decisions/LIVE-REQUEST-HASHES.json',
    'app/evidence/canary/REQUEST-01-PLAN.json',
    'app/evidence/canary/REQUEST-02-FINDINGS.json',
    'app/evidence/canary/SYNTHETIC-STORES.json',
    'app/evidence/canary/replay_boundary.py',
    'app/evidence/canary/run_live_canary.py',
    'app/evidence/canary/runtime_identity.py',
    'app/evidence/canary/user_key_store.py',
    'app/evidence/canary/windows_boundary.py',
    'app/llmall-ai-agent/merchant_slice/__init__.py',
    'app/llmall-ai-agent/merchant_slice/model_provider.py',
    'app/llmall-ai-agent/merchant_slice/question_scope.py',
    'app/llmall-ai-agent/merchant_slice/reasoning.py',
    'app/llmall-ai-agent/merchant_slice/requirements.txt',
    'app/llmall-ai-agent/merchant_slice/worker.py',
    'python/DLLs/_ctypes.pyd',
    'python/DLLs/_hashlib.pyd',
    'python/Lib/encodings/__init__.py',
    'python/Lib/os.py',
    'python/deps/httpx/__init__.py',
    'python/deps/langgraph/graph/__init__.py',
    'python/deps/langsmith/__init__.py',
    'python/deps/pydantic/__init__.py',
    'python/python.exe',
    'python/python3.dll',
    'python/python312._pth',
    'python/python312.dll',
    'python/vcruntime140.dll',
    'python/vcruntime140_1.dll'
)
[Array]::Sort($paths, [StringComparer]::Ordinal)
$head = '1' * 40
$utf8 = [Text.UTF8Encoding]::new($false)
function Get-Hash([byte[]] $Bytes) {
    return [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($Bytes)).ToLowerInvariant()
}
function Get-FixturePath([string] $Relative) { return [IO.Path]::Combine($runtime, $Relative.Replace('/', '\')) }
$records = foreach ($relative in $paths) {
    $path = Get-FixturePath $relative
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
    $content = 'synthetic file only'
    if ($relative -ceq 'python/python312._pth') {
        $content = "Lib`nDLLs`ndeps`n"
    }
    $bytes = $utf8.GetBytes($content)
    [IO.File]::WriteAllBytes($path, $bytes)
    '"{0}":{{"bytes":{1},"sha256":"{2}"}}' -f $relative,$bytes.Length,(Get-Hash $bytes)
}
$manifestText = '{{"baselineHead":"0efc67434dbeaff599f94424ba05440dd11840db","candidateHead":"{0}","files":{{{1}}},"version":1}}' -f $head,($records -join ',')
$manifestHash = Get-Hash ($utf8.GetBytes($manifestText))
$manifestPath = [IO.Path]::Combine($root, 'runtime-source-manifest.json')
$pinPath = [IO.Path]::Combine($root, 'runtime-identity-pin.json')
$pinText = '{{"candidateHead":"{0}","manifestSha256":"{1}"}}' -f $head,$manifestHash
[IO.File]::WriteAllText($manifestPath, $manifestText, $utf8)
[IO.File]::WriteAllText($pinPath, $pinText, $utf8)
foreach ($support in @('Launch-Canary.ps1','Verify-Runtime-Before-Launch.ps1','CanaryBootstrap.cs','provider-policy.json')) {
    [IO.File]::WriteAllText([IO.Path]::Combine($root, $support), 'synthetic metadata only', $utf8)
}
function Open-Fixture([string] $ExpectedHead = $head, [string] $ExpectedHash = $manifestHash) {
    return $verify.Invoke($null, [object[]]@($root, $ExpectedHead, $ExpectedHash, $owners, $true))
}
Assert-Pass 'exact-image-and-held-write-handle' {
    $lease = Open-Fixture
    try {
        if ($lease.FileCount -ne 29 -or $lease.CandidateHead -cne $head -or $lease.ManifestSha256 -cne $manifestHash -or
            $lease.AclStatus -ne 'VERIFIED' -or $lease.MissingFiles.Count -ne 0 -or $lease.ExtraFiles.Count -ne 0) { throw 'Unexpected verification result' }
        try {
            [IO.File]::Open((Get-FixturePath 'python/python.exe'), 'Open', 'Write', 'ReadWrite').Dispose()
            throw 'A verified file became writable while lease was held'
        } catch [IO.IOException] {
            if (-not $_.Exception.GetBaseException().Message) { throw }
        }
        try {
            [IO.File]::Move((Get-FixturePath 'python/python.exe'), (Get-FixturePath 'python/python.renamed'))
            throw 'A verified file could be renamed while lease was held'
        } catch [IO.IOException] {
            if (-not $_.Exception.GetBaseException().Message) { throw }
        }
        $lease.Revalidate()
    } finally { $lease.Dispose() }
}
Assert-Pass 'staging-identity-mismatch' { Assert-Refusal REVIEW_IDENTITY_MISMATCH { Open-Fixture ('2' * 40) } }
Assert-Pass 'public-verifier-refuses-alternate-root' {
    Assert-Refusal BOOTSTRAP_FIXED_ROOT_REQUIRED { Open-CanaryRuntimeVerification -Root $root }
}
Assert-Pass 'manifest-bytes-mismatch' {
    try {
        [IO.File]::WriteAllText($manifestPath, "$manifestText ", $utf8)
        Assert-Refusal RUNTIME_MANIFEST_HASH_MISMATCH { Open-Fixture }
    } finally { [IO.File]::WriteAllText($manifestPath, $manifestText, $utf8) }
}
Assert-Pass 'duplicate-pin-field' {
    try {
        [IO.File]::WriteAllText($pinPath, $pinText.Insert(1, ('"candidateHead":"{0}",' -f $head)), $utf8)
        Assert-Refusal RUNTIME_PIN_INVALID { Open-Fixture }
    } finally { [IO.File]::WriteAllText($pinPath, $pinText, $utf8) }
}
$python = Get-FixturePath 'python/python.exe'
$original = [IO.File]::ReadAllBytes($python)
Assert-Pass 'same-size-tampered-file' {
    try {
        $edited = [byte[]]$original.Clone()
        $edited[0] = 88
        [IO.File]::WriteAllBytes($python, $edited)
        Assert-Refusal RUNTIME_FILE_HASH_MISMATCH { Open-Fixture }
    } finally { [IO.File]::WriteAllBytes($python, $original) }
}
Assert-Pass 'missing-runtime-file' {
    try {
        [IO.File]::Delete($python)
        Assert-Refusal RUNTIME_INVENTORY_MISMATCH { Open-Fixture }
    } finally { [IO.File]::WriteAllBytes($python, $original) }
}
Assert-Pass 'extra-runtime-file' {
    $unexpected = Get-FixturePath 'python/unlisted.dll'
    try {
        [IO.File]::WriteAllText($unexpected, 'extra', $utf8)
        Assert-Refusal RUNTIME_INVENTORY_MISMATCH { Open-Fixture }
    } finally { [IO.File]::Delete($unexpected) }
}
Assert-Pass 'extra-empty-directory' {
    $unexpected = Get-FixturePath 'python/extra'
    try {
        [void][IO.Directory]::CreateDirectory($unexpected)
        Assert-Refusal RUNTIME_INVENTORY_MISMATCH { Open-Fixture }
    } finally { [IO.Directory]::Delete($unexpected) }
}
Assert-Pass 'inventory-change-after-verification' {
    $lease = Open-Fixture
    $unexpected = Get-FixturePath 'python/unlisted.dll'
    try {
        # The fixture owner models a privileged actor that can create children.
        [IO.File]::WriteAllText($unexpected, 'extra', $utf8)
        Assert-Refusal BOOTSTRAP_INVENTORY_CHANGED { $lease.Revalidate() }
    } finally {
        $lease.Dispose()
        [IO.File]::Delete($unexpected)
    }
}
Assert-Pass 'untrusted-write-ace' {
    $item = [IO.FileInfo]::new($python)
    $acl = [IO.FileSystemAclExtensions]::GetAccessControl($item)
    $prior = $acl.GetSecurityDescriptorSddlForm($access)
    $ace = [Security.AccessControl.FileSystemAccessRule]::new(
        [Security.Principal.SecurityIdentifier]::new('S-1-1-0'),
        [Security.AccessControl.FileSystemRights]::WriteData, [Security.AccessControl.AccessControlType]::Allow)
    try {
        $lease = Open-Fixture
        $acl.AddAccessRule($ace)
        [IO.FileSystemAclExtensions]::SetAccessControl($item, $acl)
        Assert-Refusal BOOTSTRAP_ACL_UNSAFE { Open-Fixture }
        Assert-Refusal BOOTSTRAP_ACL_UNSAFE { $lease.Revalidate() }
    } finally {
        if ($lease) { $lease.Dispose() }
        $acl.SetSecurityDescriptorSddlForm($prior, $access)
        [IO.FileSystemAclExtensions]::SetAccessControl($item, $acl)
    }
}
Assert-Pass 'hard-linked-runtime-file' {
    $second = [IO.Path]::Combine($Scratch, 'extra-hardlink.dll')
    try {
        New-Item -Path $second -ItemType HardLink -Value $python | Out-Null
        Assert-Refusal BOOTSTRAP_HARD_LINK { Open-Fixture }
    } finally { if ([IO.File]::Exists($second)) { [IO.File]::Delete($second) } }
}
Assert-Pass 'junction-runtime-directory' {
    $directory = Get-FixturePath 'python/Lib'
    $other = [IO.Path]::Combine($Scratch, 'library-target')
    [IO.Directory]::Move($directory, $other)
    try {
        New-Item -Path $directory -ItemType Junction -Value $other | Out-Null
        Assert-Refusal BOOTSTRAP_REPARSE_POINT { Open-Fixture }
    } finally {
        if ([IO.Directory]::Exists($directory)) { [IO.Directory]::Delete($directory) }
        [IO.Directory]::Move($other, $directory)
    }
}
Assert-Pass 'working-tree-launch-refused-before-python' {
    $launcher = [IO.Path]::Combine($source,'Launch-Canary.ps1')
    $output = & ([Diagnostics.Process]::GetCurrentProcess().MainModule.FileName) -NoProfile -NonInteractive -File $launcher 2>&1
    if ($LASTEXITCODE -ne 2 -or "$output" -cne 'BOOTSTRAP_FIXED_ENTRY_REQUIRED') { throw "Unexpected launcher result: $output" }
}
[Console]::WriteLine("RESULT $script:passed passed; Python processes launched=0")
