# K1 test surucusunu kurar ve dogrular (non-PnP control device).
#
# ONKOSULLAR (kullanici adimlari):
#   1) test-signing acik  : bcdedit /set testsigning on   (yonetici, Secure Boot kapali olmali)
#   2) HVCI kapali        : Windows Guvenligi -> Cekirdek yalitimi -> Bellek butunlugu
#   3) yeniden baslatma
#
# Kullanim:  powershell -ExecutionPolicy Bypass -File k1\install.ps1 [-Uninstall]

param([switch]$Uninstall)
$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) { throw "Yonetici olarak calistir (UAC onayi gerekir)." }

$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$sys  = Join-Path $root "build\k1\x64\Debug\machine_k1.sys"

if ($Uninstall) {
    Write-Host "MachineK1 kaldiriliyor..."
    sc.exe stop MachineK1
    sc.exe delete MachineK1
    exit 0
}

if (-not (Test-Path $sys)) { throw "Derlenmis .sys yok - once k1\build.ps1 calistir." }

# test-signing kontrolu (degistirmez, sadece uyarir)
$bcd = (bcdedit /enum "{current}") 2>$null
$ts = $bcd | Select-String -Pattern "testsigning" | Select-Object -First 1
if (-not $ts -or $ts.ToString() -notmatch "(?i)\b(yes|evet)\b") {
    Write-Host "test-signing KAPALI. Once (yonetici): bcdedit /set testsigning on ; yeniden baslat." -ForegroundColor Yellow
    exit 1
}

# Test sertifikasi: yoksa olustur ve guvenilen depolara ekle
$cert = Get-ChildItem Cert:\LocalMachine\My | Where-Object { $_.Subject -eq 'CN=THE MACHINE TEST' } | Select-Object -First 1
if (-not $cert) {
    $cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject 'CN=THE MACHINE TEST' -CertStoreLocation Cert:\LocalMachine\My -KeyUsage DigitalSignature
    $cer = Join-Path $env:TEMP 'themachine_test.cer'
    Export-Certificate -Cert $cert -FilePath $cer -Force | Out-Null
    Import-Certificate -FilePath $cer -CertStoreLocation Cert:\LocalMachine\Root | Out-Null
    Import-Certificate -FilePath $cer -CertStoreLocation Cert:\LocalMachine\TrustedPublisher | Out-Null
}

$kits = "C:\Program Files (x86)\Windows Kits\10"
$signtool = Get-ChildItem "$kits\bin" -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -match '\\x64\\' } | Select-Object -First 1 -ExpandProperty FullName
if (-not $signtool) { throw "signtool.exe bulunamadi (Windows Kits\10\bin)." }

Write-Host "Imzalaniyor: $sys"
& $signtool sign /v /sm /s My /sha1 $cert.Thumbprint /fd SHA256 $sys
if ($LASTEXITCODE -ne 0) { throw "Imzalama basarisiz." }

Write-Host "Servis olusturuluyor ve baslatiliyor..."
sc.exe stop MachineK1 2>$null | Out-Null
sc.exe delete MachineK1 2>$null | Out-Null
sc.exe create MachineK1 type= kernel start= auto binPath= $sys | Out-Null
sc.exe start MachineK1

Write-Host "Dogrulama: k1_client ile aygit acilisi..."
$code = "import sys; sys.path.insert(0, r'$root'); from k1_client import K1Client; c = K1Client(); ok = c.open(); print('K1 AYGIT ACILDI' if ok else 'K1 ACILAMADI winerr=%s' % c.last_error); ok and print('stats:', c.get_stats()); sys.exit(0 if ok else 2)"
python -c $code
exit $LASTEXITCODE
