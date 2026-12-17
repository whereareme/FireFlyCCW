@echo off
setlocal DisableDelayedExpansion
rem Primary FireFlyCCW desktop launcher: auto-installs uv/Python/dependencies and launches Live2D + conversation window.
chcp 65001 >nul 2>&1
cd /d "%~dp0"

set "LOG_DIR=%~dp0.fireflycw\logs"
if defined FIREFLY_DATA_DIR set "LOG_DIR=%FIREFLY_DATA_DIR%\logs"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1
set "LOG_FILE=%LOG_DIR%\launcher.log"
type nul > "%LOG_FILE%" 2>nul
if not errorlevel 1 goto :log_ready

set "LOG_DIR=%TEMP%\fireflyccw-logs"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1
set "LOG_FILE=%LOG_DIR%\launcher.log"
type nul > "%LOG_FILE%" 2>nul

:log_ready
call :log "=== FireFlyCCW Desktop Launcher ==="
call :log "Time: %DATE% %TIME%"
call :log_var "Directory: " CD
ver >> "%LOG_FILE%" 2>&1

if not exist "pyproject.toml" goto :missing_project
if not exist "uv.lock" goto :missing_lock

echo [FireFlyCCW] [1/3] Checking uv...
call :find_uv
if defined UV_BIN goto :uv_ready
if defined FIREFLY_NO_AUTO_INSTALL goto :missing_uv

echo [FireFlyCCW] [1/3] uv not found. Downloading and installing uv automatically...
echo [FireFlyCCW] This requires internet access on first launch.
call :log "[FireFlyCCW] uv not found; attempting automatic installation via https://astral.sh/uv/install.ps1"

set "PS_BIN="
where powershell >nul 2>&1
if not errorlevel 1 set "PS_BIN=powershell"
if not defined PS_BIN if exist "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" set "PS_BIN=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not defined PS_BIN goto :missing_powershell

"%PS_BIN%" -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex" >> "%LOG_FILE%" 2>&1
set "UV_INSTALL_RC=%ERRORLEVEL%"
call :log "[FireFlyCCW] uv installer exited with code %UV_INSTALL_RC%."
call :find_uv
if defined UV_BIN goto :uv_ready
goto :uv_install_failed

:missing_project
call :log "[FireFlyCCW] pyproject.toml was not found in the launcher directory."
call :log "Please extract the entire archive to a normal folder before running start-fireflyccw.cmd."
set "EXIT_CODE=1"
goto :finish

:missing_lock
call :log "[FireFlyCCW] uv.lock was not found in the launcher directory."
call :log "Please extract the entire archive to a normal folder before running start-fireflyccw.cmd."
set "EXIT_CODE=1"
goto :finish

:missing_uv
call :log "[FireFlyCCW] uv was not found in PATH or common user install locations (auto-install disabled)."
call :log "Install uv from https://docs.astral.sh/uv/ and then reopen this launcher."
set "EXIT_CODE=1"
goto :finish

:missing_powershell
call :log "[FireFlyCCW] PowerShell was not found, so uv could not be installed automatically."
call :log "Install uv manually from https://docs.astral.sh/uv/ and then reopen this launcher."
set "EXIT_CODE=1"
goto :finish

:uv_install_failed
call :log "[FireFlyCCW] Automatic uv installation failed."
call :log "Check your internet/proxy connection, or install uv manually from https://docs.astral.sh/uv/."
set "EXIT_CODE=1"
goto :finish

:uv_ready
call :log_var "Using uv: " UV_BIN
call "%UV_BIN%" --version >> "%LOG_FILE%" 2>&1

if not defined UV_PYTHON_DOWNLOADS set "UV_PYTHON_DOWNLOADS=automatic"
echo [FireFlyCCW] [2/3] Syncing Python 3.12 and dependencies (first launch may take a few minutes)...
call :say_var "[FireFlyCCW] Launcher log: " LOG_FILE
call :log "[FireFlyCCW] Running uv sync --locked --inexact"
call "%UV_BIN%" sync --locked --inexact >> "%LOG_FILE%" 2>&1
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" goto :sync_ok
call :log "[FireFlyCCW] Failed to sync Python 3.12 or locked dependencies (exit code %EXIT_CODE%)."
call :log "Check your internet/proxy connection, or configure HTTPS_PROXY / UV_DEFAULT_INDEX."
goto :finish

:sync_ok

echo [FireFlyCCW] [3/3] Starting FireFlyCCW desktop...
call :log "[FireFlyCCW] Running python -m fireflyccw.cli desktop"
call "%UV_BIN%" run --locked --no-sync python -m fireflyccw.cli desktop %* >> "%LOG_FILE%" 2>&1
set "EXIT_CODE=%ERRORLEVEL%"
call :log "[FireFlyCCW] Process exited with code %EXIT_CODE%."

:finish
if "%EXIT_CODE%"=="0" exit /b 0
echo.
echo [FireFlyCCW] Desktop launcher failed with exit code %EXIT_CODE%.
call :say_var "[FireFlyCCW] Full log saved to: " LOG_FILE
echo --- Launcher Log ---
if exist "%LOG_FILE%" type "%LOG_FILE%"
echo --------------------
call :maybe_pause
exit /b %EXIT_CODE%

:find_uv
set "UV_BIN="
where uv >nul 2>&1
if not errorlevel 1 set "UV_BIN=uv"
if defined UV_BIN exit /b 0
if exist "%USERPROFILE%\.local\bin\uv.exe" goto :found_local_uv
if exist "%USERPROFILE%\.cargo\bin\uv.exe" goto :found_cargo_uv
if exist "%LOCALAPPDATA%\Programs\uv\uv.exe" goto :found_appdata_uv
exit /b 1

:found_local_uv
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
set "UV_BIN=%USERPROFILE%\.local\bin\uv.exe"
exit /b 0

:found_cargo_uv
set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
set "UV_BIN=%USERPROFILE%\.cargo\bin\uv.exe"
exit /b 0

:found_appdata_uv
set "PATH=%LOCALAPPDATA%\Programs\uv;%PATH%"
set "UV_BIN=%LOCALAPPDATA%\Programs\uv\uv.exe"
exit /b 0

:log
setlocal DisableDelayedExpansion
set "_LINE=%~1"
setlocal EnableDelayedExpansion
>> "!LOG_FILE!" echo(!_LINE!
endlocal
endlocal
exit /b 0

:log_var
setlocal DisableDelayedExpansion
set "_PREFIX=%~1"
set "_VAR=%~2"
setlocal EnableDelayedExpansion
for %%V in ("!_VAR!") do >> "!LOG_FILE!" echo(!_PREFIX!!%%~V!
endlocal
endlocal
exit /b 0

:say_var
setlocal DisableDelayedExpansion
set "_PREFIX=%~1"
set "_VAR=%~2"
setlocal EnableDelayedExpansion
for %%V in ("!_VAR!") do echo(!_PREFIX!!%%~V!
endlocal
endlocal
exit /b 0

:maybe_pause
if defined CI exit /b 0
if defined FIREFLY_NO_PAUSE exit /b 0
setlocal EnableDelayedExpansion
set "_CMD=!CMDCMDLINE!"
set "_CMD=!_CMD:"=!"
if /i not "!_CMD:/c=!"=="!_CMD!" (
    endlocal
    pause
    exit /b 0
)
endlocal
exit /b 0
