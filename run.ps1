param([switch]$Once, [switch]$Serve, [ValidateRange(0, 1000000)][int]$MaxCandidates = 0)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
Set-Location -LiteralPath $PSScriptRoot
$nodePython = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $nodePython)) {
    uv venv --python 3.12 .venv
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    uv pip install --python .venv -r requirements.lock.txt
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
$nodeArguments = @('run.py')
if ($Once) { $nodeArguments += '--once' }
if ($Serve) { $nodeArguments += '--serve' }
if ($MaxCandidates -gt 0) { $nodeArguments += @('--max-candidates', "$MaxCandidates") }
& $nodePython @nodeArguments
exit $LASTEXITCODE
