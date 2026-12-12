$root = Split-Path -Parent $PSScriptRoot
Set-Location "$root\backend"; .\.venv\Scripts\python.exe -m pytest -q
Set-Location "$root\frontend"; npx tsc -b; npm test
