<#
.SYNOPSIS
    Helper script for AI Trading Terminal (Paper / Shadow Only).
.DESCRIPTION
    Supports environment setup (including -TrustStore for Windows/Avast HTTPS scanning),
    running pytest, and launching the FastAPI backend or Streamlit dashboard.
    Live trading remains hard-locked (LIVE_TRADING_ENABLED = False).
.EXAMPLE
    .\scripts\run_terminal.ps1 -Action setup -TrustStore
    .\scripts\run_terminal.ps1 -Action test
    .\scripts\run_terminal.ps1 -Action api
    .\scripts\run_terminal.ps1 -Action ui
#>
param(
    [ValidateSet("setup", "test", "api", "ui")]
    [string]$Action = "test",
    [switch]$TrustStore
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$VenvPip = Join-Path $RepoRoot ".venv\Scripts\pip.exe"

switch ($Action) {
    "setup" {
        if (-not (Test-Path $VenvPython)) {
            Write-Host "Creating virtual environment in .venv..."
            python -m venv .venv
        }
        if (-not (Test-Path ".env")) {
            Copy-Item ".env.example" ".env"
            Write-Host "Created .env from .env.example (edit locally; never commit .env)."
        }
        if ($TrustStore) {
            Write-Host "Installing requirements using native Windows certificate store (--use-feature=truststore)..."
            & $VenvPip install --use-feature=truststore -r requirements.txt
        } else {
            Write-Host "Installing requirements..."
            & $VenvPip install -r requirements.txt
        }
    }
    "test" {
        if (-not (Test-Path $VenvPython)) {
            throw ".venv not found. Run: .\scripts\run_terminal.ps1 -Action setup -TrustStore"
        }
        Write-Host "Running pytest suite..."
        & $VenvPython -m pytest -v
    }
    "api" {
        if (-not (Test-Path $VenvPython)) {
            throw ".venv not found. Run: .\scripts\run_terminal.ps1 -Action setup -TrustStore"
        }
        Write-Host "Starting FastAPI backend at http://127.0.0.1:8000 (docs: /docs)..."
        & $VenvPython -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
    }
    "ui" {
        if (-not (Test-Path $VenvPython)) {
            throw ".venv not found. Run: .\scripts\run_terminal.ps1 -Action setup -TrustStore"
        }
        Write-Host "Starting Streamlit dashboard at http://127.0.0.1:8501..."
        & $VenvPython -m streamlit run dashboard/Home.py --server.port 8501 --server.address 127.0.0.1
    }
}
