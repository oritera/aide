param(
    [string]$PythonVersion = "3.11",
    [string]$VenvPath = ".venv",
    [string]$MtpSpec = "meta-tooling-protocol[mcp] @ git+https://github.com/oritera/meta-tooling-protocol.git",
    [switch]$WithExperimental,
    [switch]$WithIoa,
    [string]$IoaSpec = "github.com/chainreactors/ioa/cmd/ioa@main"
)

$ErrorActionPreference = "Stop"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv is required: https://docs.astral.sh/uv/"
}

Push-Location $PSScriptRoot
try {
    uv venv $VenvPath --python $PythonVersion --seed
    $python = Join-Path $VenvPath "Scripts\python.exe"

    uv pip install --python $python $MtpSpec
    uv pip install --python $python -e .
    if ($WithExperimental) { uv pip install --python $python -e ./src/intent_lang }

    if ($WithIoa) {
        if (-not (Get-Command go -ErrorAction SilentlyContinue)) { throw "Go is required for -WithIoa." }
        $prev = $env:GOBIN
        try {
            $env:GOBIN = (Resolve-Path (Join-Path $VenvPath "Scripts")).Path
            go install $IoaSpec
        } finally { $env:GOBIN = $prev }
    }

    Write-Host "`nDone. Run: $VenvPath\Scripts\aide --help"
} finally {
    Pop-Location
}
