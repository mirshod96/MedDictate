# Сборка MedDictate для Windows: приложение → самопроверка → современный установщик (анимированный,
# MedDictate-…-Setup.exe) → классический установщик Inno Setup для ИТ (…-Classic-Setup.exe).
#
#   powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1            # CPU / GPU с внешней CUDA
#   powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1 -WithCuda  # + встроенные cuBLAS/cuDNN
#
# Необязательно: $env:WIN_SIGN_CERT (путь к .pfx) и $env:WIN_SIGN_PASSWORD — подпись signtool.
param([switch]$WithCuda)
$ErrorActionPreference = "Stop"
# Python на Windows по умолчанию использует cp1252 — проект в UTF-8 (русский текст)
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Set-Location (Join-Path $PSScriptRoot "..")

$py = if ($env:PYTHON) { $env:PYTHON } else { "python" }
$version = (Select-String -Path "dictation\__init__.py" -Pattern '__version__ = "([^"]+)"').Matches[0].Groups[1].Value
Write-Host "== MedDictate $version"

& $py -m venv .venv-build
. .\.venv-build\Scripts\Activate.ps1
python -m pip install -q --upgrade pip wheel
pip install -q -r requirements.txt pyinstaller
if ($WithCuda) {
    pip install -q nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
    $env:MEDDICTATE_CUDA = "1"
}

python packaging\make_icons.py
python packaging\windows\make_version_info.py $version
pyinstaller --noconfirm --clean packaging\meddictate.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller завершился с ошибкой" }

Write-Host "== Самопроверка сборки"
$p = Start-Process -FilePath "dist\MedDictate\MedDictate.exe" -ArgumentList "--self-test","--out","dist\selftest-windows.json" -Wait -PassThru
if ($p.ExitCode -ne 0) { Get-Content dist\selftest-windows.json; throw "Самопроверка не пройдена" }
Write-Host "самопроверка OK"

function Sign($file) {
    if ($env:WIN_SIGN_CERT) {
        signtool sign /f $env:WIN_SIGN_CERT /p $env:WIN_SIGN_PASSWORD /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 $file
    }
}
Sign "dist\MedDictate\MedDictate.exe"

$suffix = if ($WithCuda) { "-cuda" } else { "" }

Write-Host "== Современный установщик"
python packaging\windows\make_payload.py dist\MedDictate build\payload --variant ($(if ($WithCuda) { "cuda" } else { "cpu" }))
if ($LASTEXITCODE -ne 0) { throw "Не удалось упаковать payload" }
$env:MEDDICTATE_SETUP_SUFFIX = $suffix
pyinstaller --noconfirm --clean packaging\windows\setup.spec
if ($LASTEXITCODE -ne 0) { throw "Сборка установщика завершилась с ошибкой" }
$setup = "dist\MedDictate-$version-Windows-x64$suffix-Setup.exe"
$p = Start-Process -FilePath $setup -ArgumentList "--self-test","--out","dist\selftest-setup.json" -Wait -PassThru
if ($p.ExitCode -ne 0) { Get-Content dist\selftest-setup.json; throw "Самопроверка установщика не пройдена" }
Sign $setup
Write-Host "установщик OK: $setup"

Write-Host "== Классический установщик (Inno Setup, для ИТ)"
$iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe", "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    Write-Warning "Inno Setup 6 не найден (winget install JRSoftware.InnoSetup) — классический установщик пропущен"
    Write-Host "✅ Готово: $setup"
    exit 0
}
& $iscc "/DAppVersion=$version" "/DSuffix=$suffix" packaging\windows\installer.iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup завершился с ошибкой" }
Sign "dist\MedDictate-$version-Windows-x64$suffix-Classic-Setup.exe"
Write-Host "✅ Готово: $setup (современный) и …-Classic-Setup.exe (для ИТ)"
