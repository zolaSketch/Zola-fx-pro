# build_installer.ps1 — build Zack Pilot for Windows 11 (run from zack-pilot/).
# Steps: venv -> install -> tests -> PyInstaller sidecar -> place sidecar ->
# Tauri MSI/NSIS if Rust prerequisites exist, else a portable zip fallback.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

Write-Host "== Zack Pilot Windows build ==" -ForegroundColor Cyan

if (-not (Test-Path ".venv")) { python -m venv .venv }
& .\.venv\Scripts\python.exe -m pip install --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -e ".[vision,tray,uia,live,dev]"
& .\.venv\Scripts\python.exe -m pip install pyinstaller

Write-Host "Running tests..."
& .\.venv\Scripts\python.exe -m pytest tests -q
if ($LASTEXITCODE -ne 0) { throw "Tests failed — fix before packaging." }

Write-Host "Building sidecar with PyInstaller..."
& .\.venv\Scripts\pyinstaller.exe packaging\zack_pilot.spec --noconfirm
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

# Portable zip (always works, no Rust needed)
$zip = "dist\ZackPilot-portable.zip"
Compress-Archive -Path "dist\zack-pilot\*" -DestinationPath $zip -Force
Write-Host "Portable build: $zip  (unzip anywhere, run zack-pilot.exe serve)"

# Tauri MSI/NSIS when the Rust toolchain is present
if (Get-Command cargo -ErrorAction SilentlyContinue) {
    Write-Host "Rust found — building Tauri installer (MSI + NSIS)..."
    $triple = (& rustc -vV | Select-String "host:").Line.Split(":")[1].Trim()
    New-Item -ItemType Directory -Force -Path "rust-tauri\binaries" | Out-Null
    Copy-Item "dist\zack-pilot\zack-pilot.exe" "rust-tauri\binaries\zack-pilot-$triple.exe" -Force
    Push-Location rust-tauri
    if (Get-Command npm -ErrorAction SilentlyContinue) {
        npm install -g @tauri-apps/cli@^2
        npx tauri build
    } else {
        cargo tauri build
    }
    Pop-Location
    Write-Host "Installer in rust-tauri\target\release\bundle\"
} else {
    Write-Host "Rust not found — skipping MSI. Install Rust (https://rustup.rs) + Tauri prerequisites"
    Write-Host "(WebView2, VS C++ Build Tools) then re-run this script to also produce the MSI installer."
    Write-Host "See packaging\BUILD_WINDOWS.md"
}
Write-Host "Done."
