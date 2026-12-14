<#
.SYNOPSIS
Construieste pachetul de instalare pentru Windows: RRM-<versiune>-windows.zip (KAN-233).

.DESCRIPTION
Pachetul contine tot ce trebuie pentru rulare, fara alte instalari la beneficiar:
  python\     Python embeddable (semnat de Python Software Foundation) cu dependentele backend-ului
  backend\    codul backend-ului, migrarile si scripturile bazei de date
  frontend\   frontend-ul compilat (npm run build), servit de backend
  pgsql\      PostgreSQL portabil (binarele EDB, semnate)
  launcher\   launcher.py, pornit de "Start RRM.bat"

Programele descarcate (Python, PostgreSQL) se pastreaza in packaging\.cache, iar pachetul se
scrie in packaging\out. Ambele foldere sunt ignorate de Git.

Necesita: uv, Node.js 22+ si npm, Git. Ruleaza pe Windows (PowerShell 5.1 sau 7).

.EXAMPLE
.\packaging\build.ps1 -FrontendDir ..\rrm-frontend
#>
param(
    # Folderul unui checkout rrm-frontend, pe commit-ul care se livreaza.
    [Parameter(Mandatory = $true)] [string] $FrontendDir,
    [string] $Version = '1.0',
    [string] $PythonVersion = '3.14.10',
    # Versiunea binarelor EDB: https://www.enterprisedb.com/download-postgresql-binaries
    [string] $PostgresVersion = '18.4-1',
    # Binarele EDB nu sunt semnate digital, deci arhiva se verifica dupa hash-ul SHA-256
    # inregistrat la prima descarcare a versiunii de mai sus. La o versiune noua se actualizeaza
    # ambele valori: (Get-FileHash <arhiva> -Algorithm SHA256).Hash
    [string] $PostgresSha256 = '7EFFE34C0BF89027B3F171447D351CBC460F4566C8D0F643DAEC67F140787858',
    [string] $OutDir,
    [string] $CacheDir,
    # Foloseste dist\ deja construit in FrontendDir, fara npm ci si npm run build.
    [switch] $SkipFrontendBuild
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # Invoke-WebRequest e mult mai rapid fara bara de progres

# In PowerShell 5.1, $PSScriptRoot este gol in valorile implicite ale parametrilor.
if (-not $OutDir) { $OutDir = Join-Path $PSScriptRoot 'out' }
if (-not $CacheDir) { $CacheDir = Join-Path $PSScriptRoot '.cache' }
$BackendDir = Split-Path $PSScriptRoot -Parent
$FrontendDir = (Resolve-Path $FrontendDir).Path
$Name = "RRM-$Version-windows"
$Package = Join-Path $OutDir $Name
$Tar = Join-Path $env:SystemRoot 'System32\tar.exe'  # bsdtar din Windows, citeste si scrie zip

function Invoke-Native {
    # Ruleaza o comanda externa si se opreste la un cod de iesire diferit de 0.
    param([Parameter(Mandatory = $true)] [scriptblock] $Command)
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "Comanda a esuat (cod $LASTEXITCODE): $Command" }
}

function Get-CachedDownload {
    # Descarca fisierul o singura data in packaging\.cache.
    param([string] $Url, [string] $FileName)
    $target = Join-Path $CacheDir $FileName
    if (-not (Test-Path $target)) {
        Write-Host "Descarc $Url"
        Invoke-WebRequest -Uri $Url -OutFile "$target.part" -UseBasicParsing
        Move-Item "$target.part" $target
    }
    return $target
}

function Assert-Signed {
    # Verifica semnatura Authenticode, ca pachetul sa nu contina binare modificate.
    param([string] $Path, [string] $Publisher)
    $signature = Get-AuthenticodeSignature $Path
    $subject = if ($signature.SignerCertificate) { $signature.SignerCertificate.Subject } else { '' }
    if ($signature.Status -ne 'Valid' -or $subject -notlike "*$Publisher*") {
        throw "Semnatura lui $Path nu este valida: $($signature.Status), '$subject'."
    }
    Write-Host "  semnat: $(Split-Path $Path -Leaf) ($Publisher)"
}

Write-Host "== Pachetul $Name"
New-Item -ItemType Directory -Force $OutDir, $CacheDir | Out-Null
if (Test-Path $Package) { Remove-Item -Recurse -Force $Package }
New-Item -ItemType Directory $Package | Out-Null

Write-Host '== Python embeddable'
$pythonZip = Get-CachedDownload `
    "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip" `
    "python-$PythonVersion-embed-amd64.zip"
$python = Join-Path $Package 'python'
New-Item -ItemType Directory $python | Out-Null
Invoke-Native { & $Tar -xf $pythonZip -C $python }
Assert-Signed (Join-Path $python 'python.exe') 'Python Software Foundation'

# Fisierul ._pth stabileste sys.path in Python embeddable: biblioteca standard, dependentele
# si codul backend-ului (pentru `import app` si `python -m alembic`).
$pthFile = Get-ChildItem $python -Filter 'python3*._pth' | Select-Object -First 1
$stdlibZip = (Get-ChildItem $python -Filter 'python3*.zip' | Select-Object -First 1).Name
Set-Content -Path $pthFile.FullName -Encoding ascii -Value @(
    $stdlibZip, '.', 'Lib\site-packages', '..\backend', 'import site'
)

Write-Host '== Dependentele backend-ului'
$requirements = Join-Path $CacheDir 'requirements.txt'
$pythonMinor = ($PythonVersion -split '\.')[0..1] -join '.'
Push-Location $BackendDir
try {
    # Versiunile exacte din uv.lock, cu hash-uri, fara uneltele de dezvoltare.
    Invoke-Native { uv export --frozen --no-dev --no-emit-project --output-file $requirements --quiet }
    Invoke-Native {
        uv pip install --quiet --no-deps --only-binary ':all:' `
            --python-platform x86_64-pc-windows-msvc --python-version $pythonMinor `
            --target (Join-Path $python 'Lib\site-packages') --requirements $requirements
    }
} finally { Pop-Location }

Write-Host '== Backend'
$backend = Join-Path $Package 'backend'
New-Item -ItemType Directory $backend, (Join-Path $backend 'db') | Out-Null
Copy-Item -Recurse (Join-Path $BackendDir 'app'), (Join-Path $BackendDir 'migrations') $backend
Copy-Item (Join-Path $BackendDir 'alembic.ini') $backend
foreach ($script in 'schema.sql', 'seed.sql', 'production.sql') {
    Copy-Item (Join-Path $BackendDir "db\$script") (Join-Path $backend 'db')
}
Get-ChildItem $backend -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
# Compilarea in avans scurteaza prima pornire.
Invoke-Native { & (Join-Path $python 'python.exe') -m compileall -q $backend }

Write-Host '== Frontend'
Push-Location $FrontendDir
try {
    if (-not $SkipFrontendBuild) {
        Invoke-Native { npm ci --no-audit --no-fund }
        Invoke-Native { npm run build }
    }
    $frontendCommit = (git rev-parse --short HEAD)
} finally { Pop-Location }
$dist = Join-Path $FrontendDir 'dist'
if (-not (Test-Path (Join-Path $dist 'index.html'))) { throw "Lipseste $dist\index.html." }
Copy-Item -Recurse $dist (Join-Path $Package 'frontend')

Write-Host '== PostgreSQL'
$postgresZip = Get-CachedDownload `
    "https://get.enterprisedb.com/postgresql/postgresql-$PostgresVersion-windows-x64-binaries.zip" `
    "postgresql-$PostgresVersion-windows-x64-binaries.zip"
$postgresHash = (Get-FileHash $postgresZip -Algorithm SHA256).Hash
if ($postgresHash -ne $PostgresSha256) {
    throw "Hash-ul arhivei PostgreSQL ($postgresHash) difera de cel asteptat ($PostgresSha256)."
}
# Doar serverul si uneltele din linia de comanda: fara pgAdmin, StackBuilder, documentatie,
# fisiere de dezvoltare (include, *.lib) si simboluri de depanare.
Invoke-Native { & $Tar -xf $postgresZip -C $Package 'pgsql/bin' 'pgsql/lib' 'pgsql/share' }
Get-ChildItem (Join-Path $Package 'pgsql') -Recurse -Include '*.lib', '*.pdb' | Remove-Item -Force
Remove-Item -Force (Join-Path $Package 'pgsql\bin\stackbuilder.exe') -ErrorAction SilentlyContinue
# Binarele EDB au nevoie de Visual C++ Redistributable, pe care un Windows nou nu il are.
# Microsoft permite distribuirea DLL-urilor runtime langa aplicatie (app-local), deci se copiaza
# din Windows-ul pe care se construieste pachetul, dupa verificarea semnaturii Microsoft.
foreach ($dll in 'vcruntime140.dll', 'vcruntime140_1.dll', 'msvcp140.dll') {
    $source = Join-Path $env:SystemRoot "System32\$dll"
    Assert-Signed $source 'Microsoft'
    Copy-Item $source (Join-Path $Package 'pgsql\bin')
}

Write-Host '== Launcher'
$launcher = Join-Path $Package 'launcher'
New-Item -ItemType Directory $launcher | Out-Null
Copy-Item (Join-Path $PSScriptRoot 'launcher.py') $launcher
Copy-Item (Join-Path $PSScriptRoot 'windows\*.bat') $Package
$readme = Get-Content (Join-Path $PSScriptRoot 'windows\CITESTE-MA.txt') -Raw -Encoding UTF8
Set-Content (Join-Path $Package 'CITESTE-MA.txt') ($readme -replace '\{VERSION\}', $Version) `
    -Encoding UTF8 -NoNewline

$backendCommit = (git -C $BackendDir rev-parse --short HEAD)
Set-Content (Join-Path $Package 'VERSION.txt') -Encoding ascii -Value @(
    "Research Resource Manager $Version",
    "rrm-backend  $backendCommit",
    "rrm-frontend $frontendCommit",
    "Python       $PythonVersion",
    "PostgreSQL   $PostgresVersion",
    "Construit    $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
)

Write-Host '== Arhiva'
$zip = Join-Path $OutDir "$Name.zip"
if (Test-Path $zip) { Remove-Item -Force $zip }
Invoke-Native { & $Tar -a -cf $zip -C $OutDir $Name }
$sizeMb = [math]::Round((Get-Item $zip).Length / 1MB)
Write-Host "Gata: $zip ($sizeMb MB)"
