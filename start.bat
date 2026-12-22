@echo off
title RentLens - Rental Property Market Analyzer
cd /d "%~dp0"

if exist "%~dp0.venv\Scripts\python.exe" (
  echo Starting RentLens with HomeHarvest live data...
  "%~dp0.venv\Scripts\python.exe" server.py --open
  goto :done
)

if exist "%USERPROFILE%\.local\bin\python3.14.exe" (
  echo Starting RentLens...
  "%USERPROFILE%\.local\bin\python3.14.exe" server.py --open
  goto :done
)

where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import sys" >nul 2>nul
  if not errorlevel 1 (
    echo Starting RentLens...
    py -3 server.py --open
    goto :done
  )
)

where python >nul 2>nul
if not errorlevel 1 (
  python -c "import sys" >nul 2>nul
  if not errorlevel 1 (
    echo Starting RentLens...
    python server.py --open
    goto :done
  )
)

echo [ERROR] Could not find a working Python 3 installation.
echo.
pause
exit /b 1

:done
if errorlevel 1 (
  echo.
  echo [ERROR] Server stopped with exit code %errorlevel%.
)
echo.
pause
