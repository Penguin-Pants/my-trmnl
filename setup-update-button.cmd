@echo off
rem Run this once on your PC. It puts an "Update TRMNL" button on your desktop.
rem The server address stays on this PC. It is not in the public repository.
setlocal
set "KEY=%USERPROFILE%\.ssh\trmnl_update"
set "SCRIPT=https://raw.githubusercontent.com/Penguin-Pants/my-trmnl/main/server/update.sh"

echo Type the login of your server, for example name@192.168.0.10
set /p "SERVER=Login: "
if not defined SERVER goto failed

if not exist "%USERPROFILE%\.ssh" mkdir "%USERPROFILE%\.ssh"
if not exist "%KEY%" ssh-keygen -q -t ed25519 -N "" -C trmnl-update -f "%KEY%"
if not exist "%KEY%.pub" goto failed

echo.
echo Next, type your server password. This is the last time.
type "%KEY%.pub" | ssh "%SERVER%" "curl -fsSL -o trmnl/update.sh %SCRIPT% && bash trmnl/update.sh --allow-key"
if errorlevel 1 goto failed

for /f "usebackq delims=" %%D in (`powershell -NoProfile -Command "[Environment]::GetFolderPath('Desktop')"`) do set "BUTTON=%%D\Update TRMNL.cmd"
> "%BUTTON%" echo @echo off
>> "%BUTTON%" echo ssh -T -i "%KEY%" -o IdentitiesOnly=yes -o BatchMode=yes "%SERVER%"
>> "%BUTTON%" echo if errorlevel 1 echo The update did not work. Read the messages above.
>> "%BUTTON%" echo pause
if not exist "%BUTTON%" goto failed

echo.
echo Ready. Double-click "Update TRMNL" on your desktop to update the server.
pause
exit /b 0

:failed
echo.
echo The setup did not finish. Read the messages above, then start it again.
pause
exit /b 1
