@echo off
setlocal
set "ROOT=%~dp0"
cd /d "%ROOT%"

echo === HyVis Windows Installer ===

rem 1. Check git (required for vibe git dependency in pyproject.toml)
where git >nul 2>&1
if errorlevel 1 (
    echo ERROR: 'git' is required to install HyVis dependencies, but was not found on PATH.
    echo Download Git for Windows: https://git-scm.com/downloads/win
    pause
    exit /b 1
)

rem 2. Locate Python >= 3.11 (preferring 3.12 - 3.14)
set "PY_CMD="
for %%V in (3.14 3.13 3.12) do (
    if not defined PY_CMD call :check_py312 py -%%V
)
if not defined PY_CMD call :check_py312 python
if not defined PY_CMD call :check_py312 py -3

if not defined PY_CMD (
    call :check_py311 py -3.11
    if not defined PY_CMD call :check_py311 python
)

if not defined PY_CMD (
    echo ERROR: Python 3.11+ was not found on PATH or via the Python Launcher ^(py^).
    echo Recommended: Install Python 3.12 - 3.14 from https://www.python.org/downloads/
    echo Make sure to check "Add python.exe to PATH" during Python setup.
    pause
    exit /b 1
)

for /f "delims=" %%I in ('%PY_CMD% -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')"') do set "PY_VER=%%I"
echo Found Python %PY_VER% ^(%PY_CMD%^)

%PY_CMD% -c "import sys; sys.exit(0 if sys.version_info < (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 (
    echo INFO: Python 3.12+ is recommended ^(Python 3.11 support may be dropped soon^).
    set /p "ANS=Continue with Python %PY_VER% anyway? [y/N]: "
    if /i not "%ANS%"=="y" if /i not "%ANS%"=="yes" (
        echo Aborted. Please install Python 3.12+ and re-run.
        pause
        exit /b 1
    )
)

rem 3. Create .venv if missing
set "VENV_PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo Creating virtual environment in .venv...
    %PY_CMD% -m venv "%ROOT%.venv"
    if errorlevel 1 (
        echo ERROR: Failed to create virtual environment in .venv.
        if exist "%ROOT%.venv" rd /s /q "%ROOT%.venv" 2>nul
        pause
        exit /b 1
    )
)

rem 4. Run interactive Python installer inside .venv
"%VENV_PY%" "%ROOT%install.py" %*
set "EXIT_CODE=%errorlevel%"

echo.
pause
exit /b %EXIT_CODE%

:check_py312
%* -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=%*"
exit /b 0

:check_py311
%* -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if not errorlevel 1 set "PY_CMD=%*"
exit /b 0