@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

call :find_git
if errorlevel 1 (
  echo [回滚] 没找到 DSH 自带的 Git。
  pause
  exit /b 1
)

echo ===== 可回滚的标签 =====
"%GIT_EXE%" tag --sort=-creatordate
if errorlevel 1 goto :failed
echo.
echo ===== 最近提交 =====
"%GIT_EXE%" log -n 8 --oneline --decorate
if errorlevel 1 goto :failed
echo.
echo 提醒：回滚会丢弃已跟踪文件的未提交修改；不会删除真实案卷、运行数据或忽略的文件。
set "TARGET="
set /p "TARGET=请输入要回滚到的标签或提交号（直接回车取消）："
if not defined TARGET goto :cancelled
"%GIT_EXE%" rev-parse --verify "!TARGET!^{commit}" >nul 2>&1
if errorlevel 1 (
  echo [回滚] 找不到这个标签或提交号。
  pause
  exit /b 1
)
echo.
echo 将回到：
"%GIT_EXE%" log -1 --oneline --decorate "!TARGET!"
set "SURE="
set /p "SURE=确认丢弃当前修改并回滚？输入大写 YES 确认，其他任意内容取消："
if not "!SURE!"=="YES" goto :cancelled

"%GIT_EXE%" reset --hard "!TARGET!"
if errorlevel 1 goto :failed
echo [回滚] 已完成，当前版本见上面的提交号。
pause
exit /b 0

:cancelled
echo 已取消，没有改动任何文件。
pause
exit /b 0

:failed
echo [回滚] Git 操作失败，请看上面的报错；未确认前不会执行重置。
pause
exit /b 1

:find_git
if defined CASE_SCAN_GIT if exist "%CASE_SCAN_GIT%" (
  set "GIT_EXE=%CASE_SCAN_GIT%"
  exit /b 0
)
set "GIT_EXE=%USERPROFILE%\.dsh\profiles\desktop\node_modules\dsh-ops\runtime\win32-x64\niubash\winuxcmd\opt\niugit\mingw64\bin\git.exe"
if exist "%GIT_EXE%" exit /b 0
for /f "delims=" %%G in ('where git 2^>nul') do if not defined GIT_FALLBACK set "GIT_FALLBACK=%%G"
if defined GIT_FALLBACK (
  set "GIT_EXE=%GIT_FALLBACK%"
  exit /b 0
)
exit /b 1
