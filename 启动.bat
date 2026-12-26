@echo off
rem ==========================================================
rem  Launch the recorder app (found by wildcard, no Chinese literals).
rem
rem  This file lives in the project root so the WorkBuddy launcher
rem  picks the project up (it scans every project root for this file).
rem  It just forwards to the real starter (the other .bat here).
rem
rem  NOTE: cmd.exe reads .bat files using the system OEM code page.
rem  A Chinese filename in the body can get mangled (hit before on
rem  another project). So we locate the target by wildcard
rem  and never hardcode the Chinese name.
rem ==========================================================
setlocal
cd /d "%~dp0"

set "REAL="
for %%F in ("%~dp0*.bat") do (
  if /i not "%%~nxF"=="%~nx0" set "REAL=%%F"
)

if not defined REAL (
  echo.
  echo  [X] Cannot find the real starter .bat in:
  echo      %~dp0
  echo      Expected the app starter .bat next to this file.
  echo.
  pause
  exit /b 1
)

echo  Launching: %REAL%
start "" "%REAL%"
exit /b 0
