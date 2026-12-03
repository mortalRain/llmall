$ErrorActionPreference = 'Stop'
$root = 'C:\Program Files\llmall-worker'
if ($PSCommandPath -ine (Join-Path $root 'Launch-Worker.ps1') -or $args.Count -ne 0) {
    [Console]::Error.WriteLine('WORKER_FIXED_ENTRY_REQUIRED')
    exit 2
}
if (-not [OperatingSystem]::IsWindows() -or $PSVersionTable.PSVersion -lt [version]'7.4' -or
    [Runtime.InteropServices.RuntimeInformation]::ProcessArchitecture -ne [Runtime.InteropServices.Architecture]::X64) {
    [Console]::Error.WriteLine('WORKER_WINDOWS_X64_POWERSHELL_REQUIRED')
    exit 2
}
$source = $null
$lease = $null
$id = $null
try {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($id)
    if ($id.IsSystem -or $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'WORKER_DEDICATED_UNELEVATED_ACCOUNT_REQUIRED'
    }
    $source = [IO.File]::Open((Join-Path $root 'WorkerBootstrap.cs'),'Open','Read','Read')
    if ($source.Length -lt 1 -or $source.Length -gt 262144) { throw 'WORKER_SOURCE_MISMATCH' }
    $raw = [byte[]]::new($source.Length)
    $source.ReadExactly($raw)
    $hash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($raw)).ToLowerInvariant()
    if ($hash -cne '83174e0e4b8f13837621bdadd8e13847e9e36e61fa9a2fa46a633dfe2b0b80d7') { throw 'WORKER_SOURCE_MISMATCH' }
    $PSModuleAutoLoadingPreference = 'None'
    Microsoft.PowerShell.Core\Import-Module -Name (Join-Path $PSHOME 'Modules/Microsoft.PowerShell.Utility/Microsoft.PowerShell.Utility.psd1')
    $type = Microsoft.PowerShell.Utility\Add-Type -TypeDefinition ([Text.UTF8Encoding]::new($false,$true).GetString($raw)) -PassThru |
        Where-Object FullName -CEQ 'Llmall.Worker.WorkerBootstrap'
    $lease = $type::OpenFixed()
    if ($lease.HelperSha256 -cne $hash) { throw 'WORKER_SOURCE_MISMATCH' }
    exit $lease.RunWorker()
} catch {
    [Console]::Error.WriteLine('WORKER_START_REFUSED')
    exit 2
} finally {
    if ($lease) { $lease.Dispose() }
    if ($source) { $source.Dispose() }
    if ($id) { $id.Dispose() }
}
