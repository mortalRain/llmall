param(
    [Parameter(Mandatory)][string] $ComposeFile,
    [Parameter(Mandatory)][string] $Project,
    [Parameter(Mandatory)][string] $Evidence
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$cfg = Get-Content -LiteralPath $ComposeFile -Raw | ConvertFrom-Json
if ($Project -notmatch '^llmall-next56-[a-z0-9-]+$' -or !$cfg.networks.isolated.internal) {
    throw 'Expected a private NEXT56 Compose project'
}
$network = $Project + '_isolated'
if ((docker network inspect $network --format '{{.Internal}}') -ne 'true') {
    throw 'NEXT56 Docker network is not internal'
}
[void][System.IO.Directory]::CreateDirectory($Evidence)
$proposal = [guid]::NewGuid().ToString()
$worker = 'llmall-agent-next48-worker:next48-20261126-6fa8bc51'
$reference = 'com.llmall.shop.merchant.Next56TradeFixture'

function Campaign-Command([string] $action) {
    $arguments = @(
        'run', '--rm', '--network', $network, '-e', 'NEXT56_FIXTURE_DB_PASSWORD', '-e', 'TZ=Asia/Shanghai',
        '--mount', "type=bind,src=$root/llmall-shop-service/target/llmall-shop-service.jar,dst=/fixture.jar,readonly",
        '--mount', "type=bind,src=$root/llmall-shop-service/target/test-classes,dst=/fixture-test,readonly",
        'eclipse-temurin:11-jre', 'java', '-Dloader.path=/fixture-test', "-Dloader.main=$reference",
        '-cp', '/fixture.jar', 'org.springframework.boot.loader.PropertiesLauncher', $action, $proposal
    )
    docker @arguments
    if ($LASTEXITCODE -ne 0) { throw "Campaign fixture $action failed" }
}

$env:NEXT56_FIXTURE_DB_PASSWORD = $cfg.services.db.environment.MYSQL_ROOT_PASSWORD
try {
    $publication = Campaign-Command publish
    $receipt = $publication | ConvertFrom-Json
    if (!$receipt.idempotencyVerified) { throw 'Publication replay witness is missing' }
    $publication | Set-Content -LiteralPath (Join-Path $Evidence 'publication.json') -Encoding utf8
    $arguments = @('run', '--rm', '--network', $network, '--mount', "type=bind,src=$PSScriptRoot,dst=/fixture,readonly",
        '--entrypoint', '/opt/venv/bin/python', $worker, '-B', '/fixture/exercise_trade.py',
        '--voucher', $receipt.voucherId, '--shop', $receipt.shopId)
    $trade = docker @arguments
    if ($LASTEXITCODE -ne 0) { throw 'Trade HTTP smoke failed' }
    $trade | Set-Content -LiteralPath (Join-Path $Evidence 'trade.json') -Encoding utf8
    $observations = Campaign-Command observe
    $observations | Set-Content -LiteralPath (Join-Path $Evidence 'observations.json') -Encoding utf8
    $arguments = @('run', '--rm', '-i', '--network', 'none',
        '--mount', "type=bind,src=$root/llmall-ai-agent/merchant_slice,dst=/src,readonly", '--workdir', '/src',
        '--entrypoint', '/opt/venv/bin/python', $worker, '-B', '-c',
        'import json,sys; from campaign_evaluation import CampaignObservations,evaluate_campaign; print(json.dumps(evaluate_campaign(CampaignObservations.model_validate_json(sys.stdin.buffer.read())),ensure_ascii=False))')
    $report = $observations | docker @arguments
    if ($LASTEXITCODE -ne 0) { throw 'Campaign review failed' }
    $report | Set-Content -LiteralPath (Join-Path $Evidence 'campaign-review.json') -Encoding utf8
    $metrics = ($report | ConvertFrom-Json).metrics
    if ($metrics.claims -ne 2 -or $metrics.orders -ne 2 -or $metrics.payments -ne 2 -or
            $metrics.redemptions -ne 1 -or $metrics.refunds -ne 1 -or $metrics.restored -ne 1) {
        throw 'Store-scoped transaction facts do not reconcile'
    }
    $metrics | ConvertTo-Json -Compress
} finally {
    Remove-Item Env:NEXT56_FIXTURE_DB_PASSWORD -ErrorAction SilentlyContinue
}
