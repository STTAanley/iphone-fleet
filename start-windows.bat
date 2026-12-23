@echo off
rem Double-click to start. Works on its own, or inside a copy of the repository.
rem   iPhone-Fleet.bat --demo 5   practises with 5 simulated phones
rem   iPhone-Fleet.bat update     gets the newest version
setlocal
title iPhone Fleet
if "%FLEET_SOURCE%"=="" set "FLEET_SOURCE=https://github.com/STTAanley/iphone-fleet/archive/refs/heads/main.zip"
set "UV_HTTP_RETRIES=15"
set "UV_HTTP_TIMEOUT=30"
set "UV_CONCURRENT_DOWNLOADS=8"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"

where uv >nul 2>nul
if errorlevel 1 (
  echo First start: installing what the program needs. This happens only once.
  echo Pierwsze uruchomienie: instaluje potrzebne skladniki. To dzieje sie tylko raz.
  powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
  where uv >nul 2>nul
  if errorlevel 1 goto failed
)

rem Windows needs Apple's USB driver to see an iPhone. Practising works without it.
sc query "Apple Mobile Device Service" >nul 2>nul
if errorlevel 1 (
  where winget >nul 2>nul
  if not errorlevel 1 (
    echo Installing Apple's USB driver. Windows may ask for permission.
    echo Instaluje sterownik USB od Apple. Windows moze zapytac o zgode.
    winget install --exact --id Apple.AppleMobileDeviceSupport --accept-package-agreements --accept-source-agreements
  )
)

if exist "%~dp0pyproject.toml" (
  cd /d "%~dp0"
  uv run iphone-fleet %*
  goto end
)

if /i "%~1"=="update" (
  uv tool install --force --refresh-package iphone-fleet "iphone-fleet @ %FLEET_SOURCE%"
  goto end
)
rem By its full path, because Windows would take this very file for the program
for /f "delims=" %%i in ('uv tool dir --bin') do set "FLEET=%%i\iphone-fleet.exe"
if not exist "%FLEET%" (
  echo Downloading iPhone Fleet, a few minutes at most.
  echo Pobieram iPhone Fleet, najwyzej kilka minut.
  uv tool install "iphone-fleet @ %FLEET_SOURCE%"
  if errorlevel 1 uv tool install "iphone-fleet @ %FLEET_SOURCE%"
  if errorlevel 1 goto failed
)
echo.
echo Starting. The panel opens in your browser. Keep this window, you may minimise it.
echo Uruchamiam. Panel otworzy sie w przegladarce. Nie zamykaj tego okna, mozesz je zminimalizowac.
"%FLEET%" %*
if errorlevel 1 goto end
exit /b

:failed
echo.
echo It did not work, most often because the internet connection broke off. Just start this file again.
echo Nie udalo sie, najczesciej przez przerwane polaczenie z internetem. Po prostu uruchom ten plik jeszcze raz.
:end
pause
