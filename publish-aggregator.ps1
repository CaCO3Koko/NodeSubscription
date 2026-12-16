param(
  [string]$SubName = 'Aggregator',
  [string]$VerifiedFile = '',
  [string]$Backend = '',
  [string]$Proxy = ''
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not $Backend) { $Backend = $env:NODE_SUBSCRIPTION_BACKEND_URL }
if (-not $Proxy) { $Proxy = $env:NODE_SUBSCRIPTION_PROXY }
$parsed = $null
if (-not [uri]::TryCreate($Backend, [UriKind]::Absolute, [ref]$parsed) -or $parsed.Scheme -ne 'https') {
    Write-Output 'FAILED: backend URL is missing or not HTTPS (set NODE_SUBSCRIPTION_BACKEND_URL)'
    exit 2
}
$Backend = $Backend.TrimEnd('/')

if (-not $VerifiedFile) {
    $latestPath = Join-Path $root 'output/latest.json'
    if (-not (Test-Path -LiteralPath $latestPath)) { Write-Output 'FAILED: no output/latest.json'; exit 2 }
    $latest = Get-Content -LiteralPath $latestPath -Raw | ConvertFrom-Json
    $VerifiedFile = $latest.verified_file
}
if (-not (Test-Path -LiteralPath $VerifiedFile)) { Write-Output 'FAILED: verified file missing'; exit 2 }

$content = Get-Content -LiteralPath $VerifiedFile -Raw -Encoding utf8
$proxyCount = ([regex]::Matches($content, '(?m)^\s*-\s+(name:|\{)')).Count
if ($proxyCount -lt 1) { Write-Output 'FAILED: no proxies in verified file'; exit 2 }

$payload = @{ content = $content; noCache = $true } | ConvertTo-Json -Depth 5 -Compress
$bytes = [System.Text.Encoding]::UTF8.GetBytes($payload)
$uri = "$Backend/api/sub/$([uri]::EscapeDataString($SubName))"
$extra = @{}
if ($Proxy) { $extra.Proxy = $Proxy }
try {
    $resp = Invoke-RestMethod -Method Patch -Uri $uri -Body $bytes -ContentType 'application/json; charset=utf-8' -TimeoutSec 60 @extra
} catch {
    Write-Output ('FAILED: patch request ' + $_.Exception.GetType().Name)
    exit 2
}
if ($resp.status -ne 'success') { Write-Output 'FAILED: patch status was not success'; exit 2 }
Write-Output "PATCH sent: $proxyCount proxies, $($content.Length) chars -> $SubName"

try {
    $back = Invoke-RestMethod -Method Get -Uri $uri -TimeoutSec 60 @extra
    $remote = $back.data.content
} catch {
    Write-Output ('FAILED: readback ' + $_.Exception.GetType().Name)
    exit 2
}
if (-not $remote) { Write-Output 'FAILED: remote content empty after patch'; exit 2 }
$remoteCount = ([regex]::Matches($remote, '(?m)^\s*-\s+(name:|\{)')).Count
Write-Output "remote now: $remoteCount proxies, $($remote.Length) chars"
if ($remoteCount -ne $proxyCount) { Write-Output 'FAILED: VERIFY FAILED proxy count mismatch'; exit 2 }
if ($remote.Trim() -ne $content.Trim()) {
    if (($remote -replace '\s+','') -ne ($content -replace '\s+','')) { Write-Output 'FAILED: VERIFY FAILED content differs'; exit 2 }
    Write-Output 'content equal (whitespace-normalized)'
} else {
    Write-Output 'content exact match: True'
}
Write-Output 'publish OK ->' $SubName
exit 0
