$ErrorActionPreference = 'Stop'
$root = 'C:\Program Files\llmall-broker'
$entry = Join-Path $root 'Launch-Broker.ps1'
if ($PSCommandPath -ine $entry -or $args.Count -ne 0) {
    [Console]::Error.WriteLine('BROKER_FIXED_ENTRY_REQUIRED')
    exit 2
}
if (-not [OperatingSystem]::IsWindows() -or $PSVersionTable.PSVersion -lt [version]'7.4' -or
    [Runtime.InteropServices.RuntimeInformation]::ProcessArchitecture -ne [Runtime.InteropServices.Architecture]::X64) {
    [Console]::Error.WriteLine('BROKER_WINDOWS_X64_POWERSHELL_REQUIRED')
    exit 2
}
$source = $null
$lease = $null
$identity = $null
try {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $user = [Security.Principal.WindowsPrincipal]::new($identity)
    if ($identity.IsSystem -or $user.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'BROKER_DEDICATED_UNELEVATED_ACCOUNT_REQUIRED'
    }
    $source = [IO.File]::Open((Join-Path $root 'BrokerBootstrap.cs'), 'Open', 'Read', 'Read')
    if ($source.Length -lt 1 -or $source.Length -gt 262144) { throw 'BROKER_SOURCE_MISMATCH' }
    $bytes = [byte[]]::new($source.Length)
    $source.ReadExactly($bytes)
    $hash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant()
    if ($hash -cne '0669fefcb533317b35fc8dcf90f17df04808a77a625962d8c70d8ffb4c296cf0') {
        throw 'BROKER_SOURCE_MISMATCH'
    }
    $psModuleAutoLoadingPreference = 'None'
    Microsoft.PowerShell.Core\Import-Module -Name (Join-Path $PSHOME 'Modules/Microsoft.PowerShell.Utility/Microsoft.PowerShell.Utility.psd1')
    $code = [Text.UTF8Encoding]::new($false,$true).GetString($bytes)
    $type = Microsoft.PowerShell.Utility\Add-Type -TypeDefinition $code -PassThru |
        Where-Object FullName -CEQ 'Llmall.Broker.BrokerBootstrap'
    $lease = $type::OpenFixed()
    if ($lease.HelperSha256 -cne $hash) { throw 'BROKER_SOURCE_MISMATCH' }
    exit $lease.RunBroker()
} catch {
    # Retain a stable event only. Exceptions can contain provider or filesystem data.
    [Console]::Error.WriteLine('BROKER_START_REFUSED')
    exit 2
} finally {
    if ($lease) { $lease.Dispose() }
    if ($source) { $source.Dispose() }
    if ($identity) { $identity.Dispose() }
}
