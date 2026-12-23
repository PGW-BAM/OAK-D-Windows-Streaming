@echo off
title OAK-D Showcase Display
cd /d "%~dp0"

if not exist frontend\dist\display.html (
    echo Building the page, only needed once...
    pushd frontend
    call npm install
    call npm run build
    popd
)

rem Try it without the rig:  start_display.bat --demo
.venv\Scripts\python.exe -m backend.showcase --kiosk %*
pause
