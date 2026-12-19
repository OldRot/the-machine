# K1 test surucusunu kurar ve dogrular.
#
# ONKOSULLAR (kullanici adimlari - bu script DEGISTIRMEZ):
#   1) test-signing acik  : bcdedit /set testsigning on   (yonetici)
#   2) Secure Boot/HVCI test surucusunu engelliyorsa kapatma karari kullanicinin
#   3) yeniden baslatma
#
# Kullanim:  powershell -ExecutionPolicy Bypass -File k1\install.ps1 [-Uninstall]
param([switch]$Uninstall)
$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) { throw "Yonetici olarak calistir (UAC onayi gerekir)." }

$kits = "C:\Program Files (x86)\Windows Kits\10"
$devcon = Get-ChildItem "$kits\Tools" -Recurse -Filter devcon.exe -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -match '\\x64\\' } | Select-Object -First 1 -ExpandProperty FullName
if (-not $devcon) { throw "devcon.exe bulunamadi (Windows Kits\10\Tools\...\x64)." }

if ($Uninstall) {
    Write-Host "K1 aygiti kaldiriliyor (root\machine_k1)..."
    & $devcon remove root\machine_k1
    Write-Host "Surucu paketi deposunda kalabilir: pnputil /enum-drivers | machine_k1.inf -> pnputil /delete-driver oemXX.inf /uninstall"
    exit 0
}

# test-signing kontrolu (degistirmez, sadece uyarir)
$bcd = (bcdedit /enum "{current}") 2>$null
$ts = $bcd | Select-String -Pattern "testsigning" | Select-Object -First 1
if (-not $ts -or $ts.ToString() -notmatch "(?i)\b(yes|evet)\b") {
    Write-Host "test-signing KAPALI. Once (yonetici):" -ForegroundColor Yellow
    Write-Host "  bcdedit /set testsigning on"
    Write-Host "  (Secure Boot acikken gerekirse kapatma karari sana ait) ve yeniden baslat."
    exit 1
}

$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$inf = Join-Path $root "build\k1\x64\Debug\machine_k1.inf"
if (-not (Test-Path $inf)) { throw "Derlenmis INF yok - once k1\build.ps1 calistir." }

Write-Host "K1 aygiti olusturuluyor ve surucu kuruluyor (devcon install)..."
& $devcon install $inf root\machine_k1
if ($LASTEXITCODE -ne 0) { throw "devcon basarisiz (exit $LASTEXITCODE) - imzasiz surucu test-signing olmadan yuklenmez." }

Write-Host "Dogrulama: k1_client ile aygit acilisi..."
$code = "import sys; sys.path.insert(0, r'$root'); from k1_client import K1Client; c = K1Client(); ok = c.open(); print('K1 AYGit ACILDI' if ok else 'K1 ACILAMADI winerr=%s' % c.last_error); ok and print('stats:', c.get_stats()); sys.exit(0 if ok else 2)"
python -c $code
exit $LASTEXITCODE
