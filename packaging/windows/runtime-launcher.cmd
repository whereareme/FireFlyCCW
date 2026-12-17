@echo off
setlocal DisableDelayedExpansion
rem Shared Windows runtime launcher for FireFlyCCW installer and portable packages.
rem Uses bundled uv + standalone Python 3.12 when present and falls back across CN PyPI mirrors.
chcp 65001 >nul 2>&1

for %%I in ("%~dp0.") do set "APP_DIR=%%~fI"
for %%I in ("%~dp0..") do set "BUNDLE_ROOT=%%~fI"
cd /d "%BUNDLE_ROOT%"

if not defined FIREFLY_DIST_MODE set "FIREFLY_DIST_MODE=portable"
if /i "%FIREFLY_DIST_MODE%"=="portable" if not defined FIREFLY_DATA_DIR set "FIREFLY_DATA_DIR=%BUNDLE_ROOT%"

set "LOG_DIR=%APPDATA%\FireFlyCCW\.fireflycw\logs"
if defined FIREFLY_DATA_DIR set "LOG_DIR=%FIREFLY_DATA_DIR%\.fireflycw\logs"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1
set "LOG_FILE=%LOG_DIR%\launcher.log"
type nul > "%LOG_FILE%" 2>nul
if not errorlevel 1 goto :log_ready

set "LOG_DIR=%TEMP%\fireflyccw-logs"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%" >nul 2>&1
set "LOG_FILE=%LOG_DIR%\launcher.log"
type nul > "%LOG_FILE%" 2>nul

:log_ready
call :log "=== FireFlyCCW Windows Runtime Launcher ==="
call :log "Time: %DATE% %TIME%"
call :log_var "Mode: " FIREFLY_DIST_MODE
call :log_var "BundleRoot: " BUNDLE_ROOT
call :log_var "DataDirOverride: " FIREFLY_DATA_DIR
ver >> "%LOG_FILE%" 2>&1

set "REQ_FILE=%APP_DIR%\requirements.lock.txt"
if exist "%APP_DIR%\qt\exclude.txt" set "UV_EXCLUDE=%APP_DIR%\qt\exclude.txt"
set "STAMP_FILE=%APP_DIR%\package-stamp.txt"
set "PYVER_FILE=%APP_DIR%\.python-version"
set "BUNDLED_UV=%APP_DIR%\bin\uv.exe"
set "BUNDLED_PYTHON=%APP_DIR%\python\python.exe"
set "BUNDLED_PYTHON_STAMP=%APP_DIR%\python\.fireflyccw-env-stamp"
set "PENDING_WHEEL_FILE=%APP_DIR%\pending-wheel.txt"
set "WHEEL_FILE="
for %%F in ("%APP_DIR%\fireflyccw-*.whl") do set "WHEEL_FILE=%%~fF"

if not defined WHEEL_FILE goto :missing_payload
if not exist "%REQ_FILE%" goto :missing_payload
if not exist "%STAMP_FILE%" goto :missing_payload

set "PY_VERSION=3.12"
if exist "%PYVER_FILE%" set /p PY_VERSION=<"%PYVER_FILE%"

set "VENV_DIR=%BUNDLE_ROOT%\.venv"
set "VENV_PYTHON=%VENV_DIR%\Scripts\python.exe"
set "VENV_STAMP=%VENV_DIR%\.fireflyccw-env-stamp"
set "RUN_PYTHON=%VENV_PYTHON%"

if defined FIREFLY_FORCE_REPAIR goto :setup_env

if exist "%PENDING_WHEEL_FILE%" goto :apply_pending_wheel

:check_bundled_python
if not exist "%BUNDLED_PYTHON%" goto :check_venv
if not exist "%BUNDLED_PYTHON_STAMP%" goto :check_venv
fc /b "%BUNDLED_PYTHON_STAMP%" "%STAMP_FILE%" >nul 2>&1
if errorlevel 1 goto :check_venv
"%BUNDLED_PYTHON%" -c "import fireflyccw" >nul 2>&1
if errorlevel 1 goto :check_venv
set "RUN_PYTHON=%BUNDLED_PYTHON%"
call :log "[FireFlyCCW] Using preinstalled bundled Python environment."
goto :env_ready

:apply_pending_wheel
set "PENDING_WHEEL_NAME="
set /p PENDING_WHEEL_NAME=<"%PENDING_WHEEL_FILE%"
if not defined PENDING_WHEEL_NAME goto :pending_wheel_invalid
if "%PENDING_WHEEL_NAME:\=%" neq "%PENDING_WHEEL_NAME%" goto :pending_wheel_invalid
if "%PENDING_WHEEL_NAME:/=%" neq "%PENDING_WHEEL_NAME%" goto :pending_wheel_invalid
if "%PENDING_WHEEL_NAME:..=%" neq "%PENDING_WHEEL_NAME%" goto :pending_wheel_invalid
if not exist "%APP_DIR%\%PENDING_WHEEL_NAME%" goto :pending_wheel_invalid

if exist "%BUNDLED_PYTHON%" goto :pending_bundled_python
if exist "%VENV_PYTHON%" goto :pending_venv_python
del /f /q "%PENDING_WHEEL_FILE%" >nul 2>&1
goto :setup_env

:pending_bundled_python
if not exist "%BUNDLED_PYTHON_STAMP%" goto :pending_venv_python
set "TARGET_PY=%BUNDLED_PYTHON%"
set "TARGET_STAMP=%BUNDLED_PYTHON_STAMP%"
goto :pending_apply

:pending_venv_python
if not exist "%VENV_PYTHON%" goto :pending_no_target
set "TARGET_PY=%VENV_PYTHON%"
set "TARGET_STAMP=%VENV_STAMP%"
goto :pending_apply

:pending_no_target
del /f /q "%PENDING_WHEEL_FILE%" >nul 2>&1
goto :setup_env

:pending_apply
call :find_uv
if not defined UV_BIN goto :pending_apply_failed
set "PENDING_CACHE=%APP_DIR%\.uv-pending-cache"
call "%UV_BIN%" pip install --python "%TARGET_PY%" --break-system-packages --offline --link-mode=copy --cache-dir "%PENDING_CACHE%" --no-deps --reinstall "%APP_DIR%\%PENDING_WHEEL_NAME%" >> "%LOG_FILE%" 2>&1
set "PENDING_RC=%ERRORLEVEL%"
if exist "%PENDING_CACHE%" rmdir /s /q "%PENDING_CACHE%" >nul 2>&1
if not "%PENDING_RC%"=="0" goto :pending_apply_failed
copy /y "%STAMP_FILE%" "%TARGET_STAMP%" >nul 2>&1
del /f /q "%PENDING_WHEEL_FILE%" >nul 2>&1
set "RUN_PYTHON=%TARGET_PY%"
call :log "[FireFlyCCW] Applied pending offline wheel update successfully."
goto :env_ready

:pending_apply_failed
call :log "[FireFlyCCW] Pending offline wheel apply failed; falling back to environment check."
del /f /q "%PENDING_WHEEL_FILE%" >nul 2>&1
goto :check_bundled_python

:pending_wheel_invalid
del /f /q "%PENDING_WHEEL_FILE%" >nul 2>&1
goto :check_bundled_python

:check_venv
if not exist "%VENV_PYTHON%" goto :setup_env
if not exist "%VENV_STAMP%" goto :setup_env
fc /b "%VENV_STAMP%" "%STAMP_FILE%" >nul 2>&1
if errorlevel 1 goto :setup_env
"%VENV_PYTHON%" -c "import sys" >nul 2>&1
if not errorlevel 1 goto :env_ready
call :log "[FireFlyCCW] Existing .venv is broken or moved; refreshing environment."

:setup_env
echo [FireFlyCCW] [1/3] Preparing uv...
call :say_var "[FireFlyCCW] Launcher log: " LOG_FILE
call :find_uv
if defined UV_BIN goto :uv_ready
if defined FIREFLY_NO_AUTO_INSTALL goto :missing_uv

echo [FireFlyCCW] [1/3] uv not found. Downloading and installing uv automatically...
echo [FireFlyCCW] This requires internet access on first launch.
call :log "[FireFlyCCW] uv not found; installing via https://astral.sh/uv/install.ps1"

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

:uv_ready
call :log_var "Using uv: " UV_BIN
call "%UV_BIN%" --version >> "%LOG_FILE%" 2>&1

if not defined UV_HTTP_TIMEOUT set "UV_HTTP_TIMEOUT=60"
echo [FireFlyCCW] [2/3] Preparing Python %PY_VERSION% and downloading dependencies...
echo [FireFlyCCW] First launch may take a moment; please keep this window open.

set "VENV_FLAG=--allow-existing"
if defined FIREFLY_FORCE_REPAIR set "VENV_FLAG=--clear"

if exist "%BUNDLED_PYTHON%" goto :venv_with_bundled_python
if not defined UV_PYTHON_DOWNLOADS set "UV_PYTHON_DOWNLOADS=automatic"
call :log "[FireFlyCCW] Creating/updating virtual environment via uv-managed Python"
call "%UV_BIN%" venv --python "%PY_VERSION%" %VENV_FLAG% "%VENV_DIR%" >> "%LOG_FILE%" 2>&1
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" goto :venv_ok
call :log "[FireFlyCCW] Failed to prepare Python %PY_VERSION% virtual environment (exit code %EXIT_CODE%)."
call :log "Check your internet/proxy connection (HTTPS_PROXY) and retry."
goto :finish

:venv_with_bundled_python
call :log_var "[FireFlyCCW] Using bundled standalone Python: " BUNDLED_PYTHON
call "%UV_BIN%" venv --python "%BUNDLED_PYTHON%" --no-python-downloads %VENV_FLAG% "%VENV_DIR%" >> "%LOG_FILE%" 2>&1
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" goto :venv_ok
call :log "[FireFlyCCW] Failed to create virtual environment from bundled Python (exit code %EXIT_CODE%)."
goto :finish

:venv_ok
if defined UV_DEFAULT_INDEX goto :install_deps_custom
if defined UV_INDEX_URL goto :install_deps_custom
if defined PIP_INDEX_URL goto :install_deps_pip_env

set "_MIRRORS=https://pypi.tuna.tsinghua.edu.cn/simple https://mirrors.aliyun.com/pypi/simple/ https://mirrors.cloud.tencent.com/pypi/simple https://pypi.org/simple"
if defined FIREFLY_PYPI_MIRRORS set "_MIRRORS=%FIREFLY_PYPI_MIRRORS%"
set "EXIT_CODE=1"
for %%M in (%_MIRRORS%) do (
    call :try_pip_mirror "%%~M"
    if not errorlevel 1 goto :deps_ok
)
call :log "[FireFlyCCW] Failed to download dependencies from all configured PyPI mirrors."
call :log "Check your internet connection, or set UV_DEFAULT_INDEX / HTTPS_PROXY and retry."
goto :finish

:install_deps_custom
call :log "[FireFlyCCW] Installing locked runtime dependencies using user-configured UV index"
call "%UV_BIN%" pip install --python "%VENV_PYTHON%" --requirement "%REQ_FILE%" >> "%LOG_FILE%" 2>&1
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" goto :deps_ok
call :log "[FireFlyCCW] Failed to download or install dependencies (exit code %EXIT_CODE%)."
call :log "Check your UV_DEFAULT_INDEX / UV_INDEX_URL / HTTPS_PROXY settings."
goto :finish

:install_deps_pip_env
call :log_var "[FireFlyCCW] Installing locked runtime dependencies using PIP_INDEX_URL: " PIP_INDEX_URL
call "%UV_BIN%" pip install --python "%VENV_PYTHON%" --requirement "%REQ_FILE%" --default-index "%PIP_INDEX_URL%" >> "%LOG_FILE%" 2>&1
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" goto :deps_ok
call :log "[FireFlyCCW] Failed to download or install dependencies from PIP_INDEX_URL (exit code %EXIT_CODE%)."
goto :finish

:deps_ok
call :log_var "[FireFlyCCW] Installing application wheel: " WHEEL_FILE
call "%UV_BIN%" pip install --python "%VENV_PYTHON%" --no-deps --force-reinstall "%WHEEL_FILE%" >> "%LOG_FILE%" 2>&1
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" goto :wheel_ok
call :log "[FireFlyCCW] Failed to install FireFlyCCW package wheel (exit code %EXIT_CODE%)."
goto :finish

:wheel_ok
copy /y "%STAMP_FILE%" "%VENV_STAMP%" >nul 2>&1
if defined FIREFLY_FORCE_REPAIR if exist "%BUNDLED_PYTHON_STAMP%" del /f /q "%BUNDLED_PYTHON_STAMP%" >nul 2>&1
set "RUN_PYTHON=%VENV_PYTHON%"
call :log "[FireFlyCCW] Environment setup completed successfully."

:env_ready
if defined FIREFLY_SETUP_ONLY goto :setup_only_done

echo [FireFlyCCW] [3/3] Starting FireFlyCCW desktop...
call :say_var "[FireFlyCCW] Launcher log: " LOG_FILE
call :log "[FireFlyCCW] Launching fireflyccw.cli desktop"
"%RUN_PYTHON%" -m fireflyccw.cli desktop %* >> "%LOG_FILE%" 2>&1
set "EXIT_CODE=%ERRORLEVEL%"
call :log "[FireFlyCCW] Process exited with code %EXIT_CODE%."
goto :finish

:setup_only_done
echo.
echo [FireFlyCCW] Environment is ready.
call :say_var "[FireFlyCCW] Launcher log: " LOG_FILE
call :maybe_pause
exit /b 0

:missing_payload
call :log "[FireFlyCCW] Application files in app\ are incomplete."
call :log "Please extract the entire archive to a normal folder, or reinstall FireFlyCCW."
set "EXIT_CODE=1"
goto :finish

:missing_uv
call :log "[FireFlyCCW] uv was not found in app\bin or PATH (auto-install disabled)."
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

:finish
if "%EXIT_CODE%"=="0" exit /b 0
echo.
echo [FireFlyCCW] Launch failed with exit code %EXIT_CODE%.
call :say_var "[FireFlyCCW] Full log saved to: " LOG_FILE
echo --- Launcher Log ---
if exist "%LOG_FILE%" type "%LOG_FILE%"
echo --------------------
call :maybe_pause
exit /b %EXIT_CODE%

:try_pip_mirror
set "_INDEX=%~1"
echo [FireFlyCCW] Downloading dependencies via %_INDEX%
call :log_var "[FireFlyCCW] Trying PyPI mirror: " _INDEX
call "%UV_BIN%" pip install --python "%VENV_PYTHON%" --requirement "%REQ_FILE%" --default-index "%_INDEX%" >> "%LOG_FILE%" 2>&1
set "EXIT_CODE=%ERRORLEVEL%"
if "%EXIT_CODE%"=="0" exit /b 0
call :log "[FireFlyCCW] Mirror failed with exit code %EXIT_CODE%; trying next mirror..."
exit /b %EXIT_CODE%

:find_uv
set "UV_BIN="
if exist "%BUNDLED_UV%" goto :found_bundled_uv
where uv >nul 2>&1
if not errorlevel 1 set "UV_BIN=uv"
if defined UV_BIN exit /b 0
if exist "%USERPROFILE%\.local\bin\uv.exe" goto :found_local_uv
if exist "%USERPROFILE%\.cargo\bin\uv.exe" goto :found_cargo_uv
if exist "%LOCALAPPDATA%\Programs\uv\uv.exe" goto :found_appdata_uv
exit /b 1

:found_bundled_uv
set "UV_BIN=%BUNDLED_UV%"
exit /b 0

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
