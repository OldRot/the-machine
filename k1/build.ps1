# machine_k1 build scripti - Visual Studio 2022 + WDK 10.0.26100 gerekir.
# Kullanim:  powershell -ExecutionPolicy Bypass -File k1\build.ps1 [-Configuration Debug] [-Platform x64]
param(
    [string]$Configuration = "Debug",
    [string]$Platform = "x64"
)
$ErrorActionPreference = "Stop"

$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
if (-not (Test-Path $vswhere)) { throw "vswhere bulunamadi - Visual Studio 2022 kurulu mu?" }
# WDK platform toolset'ini iceren VS kurulumunu sec (birden fazla VS olabilir).
$installs = & $vswhere -all -products * -property installationPath
$msbuild = $null
foreach ($vs in $installs) {
    $m = Join-Path $vs "MSBuild\Current\Bin\MSBuild.exe"
    $toolset = Get-ChildItem (Join-Path $vs "MSBuild\Microsoft\VC") -Directory -ErrorAction SilentlyContinue |
        ForEach-Object { Join-Path $_.FullName "Platforms\$Platform\PlatformToolsets\WindowsKernelModeDriver10.0" } |
        Where-Object { Test-Path $_ } | Select-Object -First 1
    if ((Test-Path $m) -and $toolset) { $msbuild = $m; break }
}
if (-not $msbuild) { throw "WindowsKernelModeDriver10.0 toolset'i olan bir Visual Studio bulunamadi (VS 'Windows Driver Kit' bileseni gerekli)" }

$kits = "C:\Program Files (x86)\Windows Kits\10"
if (-not (Test-Path (Join-Path $kits "Include\10.0.26100.0\km\ntddk.h"))) {
    throw "WDK kernel header'lari yok (Windows Kits\10\Include\10.0.26100.0\km) - WDK kurulu mu?"
}

$proj = Join-Path $PSScriptRoot "driver\machine_k1.vcxproj"
Write-Host "msbuild: $msbuild"
Write-Host "proje  : $proj"
& $msbuild $proj "/p:Configuration=$Configuration" "/p:Platform=$Platform" /m /v:minimal /nologo
exit $LASTEXITCODE
