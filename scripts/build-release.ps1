param(
  [string]$Python = "python"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

& $Python -m py_compile machine_node.py
if ($LASTEXITCODE -ne 0) { throw "py_compile failed" }

Get-Process TheMachine -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force .\build\TheMachine -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force .\dist\TheMachine -ErrorAction SilentlyContinue

& $Python -m PyInstaller --noconfirm --clean TheMachine.spec
if ($LASTEXITCODE -ne 0) { throw "pyinstaller failed" }

foreach ($f in @('rules.json','commands.json','chat_config.local.json','personality.seed.json')) {
  if (Test-Path $f) { Copy-Item $f "dist\TheMachine\$f" -Force }
}
if (Test-Path 'docs\turkce-sozluk.md') {
  New-Item -ItemType Directory -Force "dist\TheMachine\docs" | Out-Null
  Copy-Item 'docs\turkce-sozluk.md' "dist\TheMachine\docs\turkce-sozluk.md" -Force
}

$exe = "dist\TheMachine\TheMachine.exe"
if (!(Test-Path $exe)) { throw "build output missing" }
$info = Get-Item $exe
Write-Output "BUILD_OK $($info.FullName) $([math]::Round($info.Length/1MB,1))MB $($info.LastWriteTime)"
