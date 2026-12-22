$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Test-Path '.venv\Scripts\python.exe')) { python -m venv .venv; if ($LASTEXITCODE -ne 0) { throw 'Instale Python 3.11 ou superior.' } }
$py = '.venv\Scripts\python.exe'
& $py -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Falha ao instalar dependências.' }
if (-not $env:STOKLY_RESET_TOKEN_IN_RESPONSE) { $env:STOKLY_RESET_TOKEN_IN_RESPONSE = '1' }
$dbPath = if ($env:STOKLY_DB) { $env:STOKLY_DB } else { 'data\stokly.sqlite3' }
if (-not (Test-Path $dbPath)) {
    if (-not $env:STOKLY_ADMIN_EMAIL) { $env:STOKLY_ADMIN_EMAIL = Read-Host 'E-mail do super administrador (primeira instalação)' }
    if (-not $env:STOKLY_ADMIN_PASSWORD) {
        $secure = Read-Host 'Palavra-passe do super administrador (mínimo 10 caracteres; só usada na primeira instalação)' -AsSecureString
        $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
        try { $env:STOKLY_ADMIN_PASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
    }
}
Write-Host 'Abra http://127.0.0.1:8000 no navegador.'
try { & $py -m uvicorn app:app --host 127.0.0.1 --port 8000 } finally { Remove-Item Env:STOKLY_ADMIN_PASSWORD -ErrorAction SilentlyContinue }
