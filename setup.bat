@echo off
setlocal
cd /d "%~dp0"
title Monitor MCP setup
echo.
echo === Monitor MCP setup ===
echo.

set "PY=py"
where py >nul 2>nul
if errorlevel 1 set "PY=python"
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo [FAIL] Python was not found.
  echo        Install it with:  winget install Python.Python.3.12
  echo        then close this window and run setup.bat again.
  goto :end
)

if not exist config.env (
  copy /y config.env.template config.env >nul
  echo [STOP] config.env did not exist, so it was created from the template.
  echo        Notepad opens now: fill in the server, company number, API user and password,
  echo        save, close Notepad, then run setup.bat again.
  start "" notepad config.env
  goto :end
)

findstr /c:"PASTE_PASSWORD_HERE" config.env >nul 2>nul
if not errorlevel 1 (
  echo [STOP] The API password is not in config.env yet.
  echo        Notepad opens now: replace PASTE_PASSWORD_HERE with the password,
  echo        save, close Notepad, then run setup.bat again.
  start "" notepad config.env
  goto :end
)

echo Step 1 of 3: installing the Python packages...
%PY% -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 (
  echo [FAIL] Installing the packages failed. See the message above.
  goto :end
)

echo.
echo Step 2 of 3: testing the connection to Monitor - the VPN must be connected...
%PY% check_connection.py
if errorlevel 1 goto :end

echo.
echo Step 3 of 3: connecting Monitor to Claude
%PY% install.py

:end
echo.
pause
