@echo off
setlocal
cd /d "%~dp0"

if not exist ".env" goto :demo

echo Running Trakt sync using .env configuration...
python generate.py
goto :after_run

:demo
echo No .env file found yet. Running in --demo preview mode...
echo Copy .env.example to .env and add your Trakt username and Client ID for your real list.
python generate.py --demo

:after_run
if %ERRORLEVEL% NEQ 0 (
    echo.
    echo Generation failed. See the error message above.
    pause
    exit /b %ERRORLEVEL%
)

echo.
echo Opening generated page in your browser...
start "" "%~dp0docs\index.html"
endlocal

