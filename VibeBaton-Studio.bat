@echo off
setlocal
set "ROOT=%~dp0"
set "ENTRY=%ROOT%scripts\launch_studio.pyw"
if exist "%ROOT%.venv\Scripts\pythonw.exe" (
    start "" /D "%ROOT%" "%ROOT%.venv\Scripts\pythonw.exe" "%ENTRY%" --repo "%ROOT%." %*
    exit /b 0
)
where pythonw >nul 2>nul
if %ERRORLEVEL%==0 (
    start "" /D "%ROOT%" pythonw "%ENTRY%" --repo "%ROOT%." %*
    exit /b 0
)
powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "%ROOT%scripts\launch-studio.ps1" -Repo "%ROOT%." %*
