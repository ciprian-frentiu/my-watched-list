param(
    [switch]$Demo
)

Set-Location -Path $PSScriptRoot

if ($Demo -or -not (Test-Path ".env")) {
    if (-not $Demo) {
        Write-Host "No .env file found. Running in --demo preview mode..." -ForegroundColor Yellow
        Write-Host "Copy .env.example to .env and add your Trakt username & Client ID for your real list." -ForegroundColor Yellow
    }
    python generate.py --demo
} else {
    Write-Host "Fetching your watched movies & TV shows from Trakt.tv..." -ForegroundColor Cyan
    python generate.py
}

if ($LASTEXITCODE -eq 0) {
    $htmlPath = Join-Path $PSScriptRoot "docs\index.html"
    Write-Host "Opening $htmlPath ..." -ForegroundColor Green
    Start-Process $htmlPath
} else {
    Write-Error "Generation failed. Check the error message above."
    exit $LASTEXITCODE
}
