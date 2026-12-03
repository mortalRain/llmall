[CmdletBinding()]
param([Parameter(Mandatory)][string] $Bootstrapper)
$ErrorActionPreference = 'Stop'
$expectedHash = '310c13b8238876afb4e823a91112230ee2d2c5a45c431d4062af7aadedff9c4c'
$file = Get-Item -LiteralPath $Bootstrapper
if ($file -isnot [IO.FileInfo] -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    Write-Output 'BOOTSTRAPPER_NOT_REGULAR_FILE'
    exit 2
}
try {
    # Hold the same approved path against writes/deletion across the Windows checks.
    $hold = [IO.File]::Open($file.FullName, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    try {
        $sha = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($hold)).ToLowerInvariant()
        if ($sha -cne $expectedHash) { throw 'BOOTSTRAPPER_SHA256_MISMATCH' }
        $version = [Diagnostics.FileVersionInfo]::GetVersionInfo($file.FullName)
        $signature = Get-AuthenticodeSignature -LiteralPath $file.FullName
        if ($signature.Status -ne 'Valid' -or
            $signature.SignerCertificate.Subject -cne 'CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US') {
            throw 'BOOTSTRAPPER_PUBLISHER_OR_SIGNATURE_MISMATCH'
        }
        if ($version.ProductVersion -cne '17.14.45' -or $version.FileVersion -cne '17.14.37906.3') {
            throw 'BOOTSTRAPPER_FIXED_VERSION_MISMATCH'
        }
        [ordered]@{
            status='PASS'; sha256=$sha; bytes=$hold.Length
            productVersion=$version.ProductVersion; fileVersion=$version.FileVersion
            signature=$signature.Status.ToString(); signer=$signature.SignerCertificate.Subject
            thumbprint=$signature.SignerCertificate.Thumbprint
            executed=$false
        } | ConvertTo-Json
    } finally { $hold.Dispose() }
} catch {
    Write-Output $_.Exception.Message
    exit 2
}
exit 0
