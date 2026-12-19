param(
  [string]$Python = "py",
  [string]$PyVer = "-3.15"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

& $Python $PyVer -m py_compile machine_node.py
if ($LASTEXITCODE -ne 0) { throw "py_compile failed" }

Get-Process TheMachine -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force .\build -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force .\dist\TheMachine -ErrorAction SilentlyContinue

& $Python $PyVer -m PyInstaller --noconfirm --clean --onedir --windowed --name TheMachine `
  --add-data "frontend;frontend" `
  machine_app.py
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed" }

foreach ($f in @('rules.json','admin_template.json')) {
  if (Test-Path $f) { Copy-Item $f "dist\TheMachine\$f" -Force }
}

$exe = "dist\TheMachine\TheMachine.exe"
if (!(Test-Path $exe)) { throw "build output missing" }
$info = Get-Item $exe
Write-Output "BUILD_OK $($info.FullName) $([math]::Round($info.Length/1MB,1))MB $($info.LastWriteTime)"
