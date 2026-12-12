# One-time setup: Python venv + backend deps, frontend deps.
$root = Split-Path -Parent $PSScriptRoot
Set-Location "$root\backend"
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Set-Location "$root\frontend"
npm install
Write-Host 'Done. Run scripts\dev.ps1'
