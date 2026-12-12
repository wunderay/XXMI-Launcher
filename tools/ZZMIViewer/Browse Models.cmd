@echo off
setlocal DisableDelayedExpansion
if not defined XXMI_ROOT if exist "%~dp0xxmi-root.local.txt" set /p "XXMI_ROOT="<"%~dp0xxmi-root.local.txt"
set "VENV=%~dp0runtime\Scripts\pythonw.exe"
if not exist "%VENV%" if defined XXMI_ROOT set "VENV=%XXMI_ROOT%\Tools\ZZMIViewer\runtime\Scripts\pythonw.exe"
if not exist "%VENV%" (
  echo The model viewer requires a local Python environment with its viewer dependencies.
  exit /b 1
)
set "LIBRARY=%~dp0..\..\!BUILD\ZZZ Viewer\library"
if exist "%LIBRARY%\library.json" if defined XXMI_ROOT if exist "%XXMI_ROOT%\ZZMI\Mods\" (
  "%VENV%" -B "%~dp0viewer_app.py" --stock-dir "%LIBRARY%" --assets-dir "%XXMI_ROOT%\ZZMI\Mods" %*
  exit /b
)
"%VENV%" -B "%~dp0viewer_app.py" %*
