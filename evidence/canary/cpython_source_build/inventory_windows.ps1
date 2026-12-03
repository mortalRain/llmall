param([Parameter(Mandatory)][string] $Output)
$ErrorActionPreference = 'Stop'

function Read-Tool([string]$Name, [string]$Path, [string]$Source) {
    if (-not $Path -or -not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return [ordered]@{name=$Name; status='MISSING'; path=$null; version=$null; sha256=$null; signature=$null; source=$null}
    }
    $file = Get-Item -LiteralPath $Path
    $signature = Get-AuthenticodeSignature -LiteralPath $Path
    return [ordered]@{
        name=$Name; status='PRESENT'; path=$file.FullName; directory=$file.DirectoryName
        version=$file.VersionInfo.ProductVersion; fileVersion=$file.VersionInfo.FileVersion
        sha256=(Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
        signature=$signature.Status.ToString(); signer=$signature.SignerCertificate.Subject; source=$Source
    }
}

$vs64 = 'C:\Program Files\Microsoft Visual Studio'
$vs32 = 'C:\Program Files (x86)\Microsoft Visual Studio'
$vswhere = "$vs32\Installer\vswhere.exe"
$vsState = 'C:\ProgramData\Microsoft\VisualStudio\Packages\_Instances'
$kitRoots = @('C:\Program Files (x86)\Windows Kits\10','C:\Program Files\Windows Kits\10')
$registered = @(
    'HKLM:\SOFTWARE\Microsoft\VisualStudio\SxS\VS7',
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\VisualStudio\SxS\VS7',
    'HKLM:\SOFTWARE\Microsoft\Windows Kits\Installed Roots',
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows Kits\Installed Roots',
    'HKLM:\SOFTWARE\Microsoft\Microsoft SDKs\Windows\v10.0',
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Microsoft SDKs\Windows\v10.0'
)
$instances = @()
if (Test-Path -LiteralPath $vswhere) {
    $instances = @(& $vswhere -products '*' -all -prerelease -format json | ConvertFrom-Json)
}
$dirs = foreach ($root in @($vs64,$vs32,$vsState) + $kitRoots) {
    $exists = Test-Path -LiteralPath $root -PathType Container
    [ordered]@{path=$root; exists=$exists; children=if ($exists) {@(Get-ChildItem -LiteralPath $root -Name -Force)} else {@()}}
}
$inventory = foreach ($tool in 'cl.exe','link.exe','msbuild.exe','nuget.exe','git.exe','pwsh.exe','dotnet.exe') {
    $resolved = Get-Command -Name $tool -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    Read-Tool $tool $resolved.Source 'Local executable discovery, installer origin inferred only when known'
}
$inventory += Read-Tool 'vswhere.exe' $vswhere 'Visual Studio Installer default location'
$inventory += Read-Tool 'gpg.exe' 'D:\Git\git\Git\usr\bin\gpg.exe' 'Existing Git for Windows distribution'
$version = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
$me = [Security.Principal.WindowsIdentity]::GetCurrent()
try {
    $admin = ([Security.Principal.WindowsPrincipal]::new($me)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
} finally { $me.Dispose() }
[ordered]@{
    osVersion=[Environment]::OSVersion.Version.ToString(); release=$version.DisplayVersion
    revision=$version.UBR; architecture=[Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
    powershell=$PSVersionTable.PSVersion.ToString(); elevatedAdministrator=$admin
    fixedTrustRootExists=(Test-Path -LiteralPath 'C:\Program Files\llmall-canary')
    cFreeBytes=[IO.DriveInfo]::new('C').AvailableFreeSpace
    locations=@($dirs); registryProbes=@($registered | ForEach-Object { [ordered]@{path=$_;exists=Test-Path -LiteralPath $_} })
    visualStudioInstances=@($instances); tools=@($inventory)
    lockStatus='NOT_LOCKED'; didInstallOrUpgrade=$false
} | ConvertTo-Json -Depth 9 | Set-Content -LiteralPath $Output -Encoding utf8
