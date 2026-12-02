@echo off
REM Starts the Descenders File Switcher. Missing pip packages are installed automatically.
cd /d "%~dp0"
where py >nul 2>nul && (py -3 app.py & goto :end)
where python >nul 2>nul && (python app.py & goto :end)
echo Python 3.10+ was not found. Install it from https://www.python.org/downloads/ (tick "Add python.exe to PATH").
pause
:end
