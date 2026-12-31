@echo off
setlocal
cd /d "%~dp0"

echo Starting one-time Trakt OAuth Device Login...
echo This unlocks your FULL watch history (all years, no 25-item cap).
echo.
python generate.py --login

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo Login or sync failed. Check the message above.
    pause
    exit /b %ERRORLEVEL%
)

echo.
echo Opening your full watchlist in the browser...
start "" "%~dp0docs\index.html"
pause
endlocal
