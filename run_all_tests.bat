@echo off
rem MixMentor regression runner: runs every tools\*_test.py and prints a summary.
rem Usage:  run_all_tests.bat           run all test scripts
rem         run_all_tests.bat dsp       run tools\*dsp*_test.py only (any part of the name works)
rem Logs:   %TEMP%\mixmentor_test_logs\<script>.log
rem Exit code = number of failed scripts (0 = all passed).
rem Keep this file ASCII only: cmd.exe reads .bat files in the ANSI code page (see CLAUDE.md pitfall 4).
setlocal EnableDelayedExpansion
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8

set "PATTERN=*_test.py"
if not "%~1"=="" set "PATTERN=*%~1*_test.py"
set "LOGDIR=%TEMP%\mixmentor_test_logs"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"
del /q "%LOGDIR%\*.log" 2>nul

set /a TOTAL=0
set /a FAILED=0
set "FAILLIST="
echo MixMentor tests  [%date% %time%]
echo Logs: %LOGDIR%
echo UI tests open real windows; keep the desktop unlocked while they run.
echo.

for %%F in ("tools\%PATTERN%") do (
    set /a TOTAL+=1
    echo [RUN ] %%~nxF
    python "%%F" > "%LOGDIR%\%%~nF.log" 2>&1
    if errorlevel 1 (
        set /a FAILED+=1
        set "FAILLIST=!FAILLIST! %%~nF"
        echo [FAIL] %%~nxF  ^(see %%~nF.log^)
    ) else (
        echo [PASS] %%~nxF
    )
)

echo.
if %TOTAL%==0 (
    echo No test scripts match tools\%PATTERN%
    set /a FAILED=1
    goto :done
)
set /a PASSED=TOTAL-FAILED
echo Passed %PASSED% / %TOTAL%
if %FAILED% gtr 0 echo Failed:%FAILLIST%
echo Finished [%date% %time%]

:done
rem Keep the window open when started by double-click (Explorer runs "cmd /c ...").
set "CMDLINE=!cmdcmdline!"
if /i not "!CMDLINE:/c =!"=="!CMDLINE!" pause
exit /b %FAILED%
