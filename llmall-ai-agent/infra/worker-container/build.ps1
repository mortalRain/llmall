[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^next48-[0-9]{8}-[0-9a-f]{8}$')][string]$RunId,
    [Parameter(Mandatory)][string]$ImageIdFile
)
$ErrorActionPreference = 'Stop'
$cli = 'D:/Docker/resources/bin/docker.exe'
$cliPin = '6c699720bb9523dedb9eb5d22a49951ea9210dbdb1314a3554029eee9be76896'
$endpoint = 'npipe:////./pipe/dockerDesktopLinuxEngine'
$engine = '64e12014-ba14-475a-b69c-35812e2579a1'
$fixed = @('--host', $endpoint)
if ((Get-FileHash -LiteralPath $cli -Algorithm SHA256).Hash -ine $cliPin) { throw 'Docker CLI changed' }
$facts = & $cli @fixed info --format '{{.ID}}|{{.OSType}}|{{.Architecture}}'
if ($LASTEXITCODE -ne 0 -or $facts -cne "$engine|linux|x86_64") { throw 'Docker Engine changed' }
if (Test-Path -LiteralPath $ImageIdFile) { throw 'Image identity file already exists' }
$tag = "llmall-agent-next48-worker:$RunId"
$existing = & $cli @fixed image ls --filter "reference=$tag" --quiet
if ($LASTEXITCODE -ne 0 -or $existing) { throw 'Run image already exists or lookup failed' }
$agent = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
& $cli @fixed build --platform linux/amd64 --pull=false --progress plain --iidfile $ImageIdFile --tag $tag @(
    '--label','project=llmall-agent','--label','stage=next48','--label','environment=synthetic','--label',"run-id=$RunId"
) --file (Join-Path $PSScriptRoot 'Dockerfile') $agent
if ($LASTEXITCODE -ne 0) { throw 'Docker Worker build failed' }
$image = (Get-Content -LiteralPath $ImageIdFile -Raw).Trim()
if ($image -cnotmatch '^sha256:[a-f0-9]{64}$') { throw 'Worker image identity invalid' }
$image
