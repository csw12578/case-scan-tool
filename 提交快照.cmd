@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

call :find_git
if errorlevel 1 (
  echo [提交快照] 没找到 DSH 自带的 Git，无法提交。
  pause
  exit /b 1
)

if exist "tests\run-tests.cmd" (
  echo [提交快照] 先跑测试……
  call "tests\run-tests.cmd"
  if errorlevel 1 (
    echo [提交快照] 测试失败，已取消提交。
    pause
    exit /b 1
  )
) else (
  echo [提交快照] 尚无 tests\run-tests.cmd，仅允许资料基线提交。
)

"%GIT_EXE%" add -A
if errorlevel 1 goto :failed
"%GIT_EXE%" diff --cached --quiet
if not errorlevel 1 (
  echo [提交快照] 没有新的改动，无需提交。
  pause
  exit /b 0
)

echo [提交快照] 将提交的文件：
"%GIT_EXE%" diff --cached --name-status
echo.
set "SNAP_MSG=%~1"
if "%SNAP_MSG%"=="" set /p "SNAP_MSG=请输入这次快照的说明（直接回车取消）："
if "%SNAP_MSG%"=="" (
  "%GIT_EXE%" reset >nul
  echo 已取消，未提交。
  pause
  exit /b 0
)

"%GIT_EXE%" commit -m "%SNAP_MSG%"
if errorlevel 1 goto :failed
"%GIT_EXE%" tag -f latest-good
if errorlevel 1 goto :failed
echo [提交快照] 已保存，latest-good 指向本次提交。
pause
exit /b 0

:failed
echo [提交快照] Git 操作失败，请看上面的报错。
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
