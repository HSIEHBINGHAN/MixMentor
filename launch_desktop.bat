@echo off
rem 這個檔案放在桌面（純英文路徑），啟動時自動搜尋 D 槽下的 MixMentor 專案資料夾，
rem 不把中文路徑直接寫死在捷徑或這個檔案裡，避免編碼問題。
for /d %%D in ("D:\clude*") do (
    if exist "%%D\MixMentor\main.py" (
        cd /d "%%D\MixMentor"
        goto :found
    )
)
echo Could not find the MixMentor project folder under D:\
pause
exit /b 1

:found
echo Starting MixMentor...
python main.py
if errorlevel 1 (
    echo.
    echo ===============================
    echo An error occurred. Please screenshot this window and send it to me.
    echo ===============================
    pause
)
