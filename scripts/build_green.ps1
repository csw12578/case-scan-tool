param(
    [string]$Python = "",
    [switch]$NoZip
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location -LiteralPath $Root

if (-not $Python) {
    $Python = $env:CASE_SCAN_BUILD_PYTHON
}
if (-not $Python) {
    # 本项目的构建依赖装在 DSH 的独立 Python 中；优先于系统 PATH 的占位程序。
    $fallback = Join-Path $env:USERPROFILE ".dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
    if (Test-Path -LiteralPath $fallback) { $Python = $fallback }
}
if (-not $Python) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $Python = $cmd.Source }
}
if (-not $Python -or -not (Test-Path -LiteralPath $Python)) {
    throw "找不到构建用的 Python 3.12。可用 -Python 指定，或设置 CASE_SCAN_BUILD_PYTHON。"
}

$env:PYTHONIOENCODING = "utf-8"
& $Python -c "import PyInstaller, pypdf, PIL, numpy; print('构建环境就绪')"
if ($LASTEXITCODE -ne 0) { throw "缺少 PyInstaller / pypdf / Pillow / numpy。" }

$AppName = "案卷扫描"
$Dist = Join-Path $Root "dist"
$Build = Join-Path $Root "build\pyinstaller"
$Spec = Join-Path $Root "build"
if (Test-Path -LiteralPath $Build) { Remove-Item -LiteralPath $Build -Recurse -Force }
if (Test-Path -LiteralPath $Spec) { Remove-Item -LiteralPath $Spec -Recurse -Force }
$OldApp = Join-Path $Dist $AppName
if (Test-Path -LiteralPath $OldApp) { Remove-Item -LiteralPath $OldApp -Recurse -Force }

$IconArgs = @()
$Icon = Join-Path $Root "src\case_scan\assets\app.ico"
if (Test-Path -LiteralPath $Icon) { $IconArgs += @("--icon", $Icon) }

$PyInstallerArgs = @(
    "-m", "PyInstaller",
    "--noconfirm", "--clean", "--windowed", "--onedir",
    "--name", $AppName,
    "--paths", (Join-Path $Root "src"),
    "--add-data", ((Join-Path $Root "src\case_scan\ocr_bridge.ps1") + ";case_scan"),
    "--add-data", ((Join-Path $Root "src\case_scan\assets") + ";case_scan\assets"),
    "--distpath", $Dist,
    "--workpath", $Build,
    "--specpath", $Spec
) + $IconArgs + @((Join-Path $Root "scripts\launcher.py"))

& $Python @PyInstallerArgs
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 构建失败。" }

$BuiltDir = Join-Path $Dist $AppName
$Exe = Join-Path $BuiltDir ($AppName + ".exe")
if (-not (Test-Path -LiteralPath $Exe)) { throw "构建结束但未找到 $Exe" }
Copy-Item -LiteralPath (Join-Path $Root "docs\使用说明.txt") -Destination (Join-Path $BuiltDir "先读我.txt") -Force
Copy-Item -LiteralPath (Join-Path $Root "docs\离线发布说明.txt") -Destination (Join-Path $BuiltDir "版本与离线说明.txt") -Force
New-Item -ItemType Directory -Force -Path (Join-Path $BuiltDir "许可") | Out-Null
& $Python (Join-Path $Root "scripts\collect_licenses.py") (Join-Path $BuiltDir "许可")
if ($LASTEXITCODE -ne 0) { throw "收集第三方许可说明失败。" }

$Total = (Get-ChildItem -LiteralPath $BuiltDir -Recurse -File | Measure-Object Length -Sum).Sum
Write-Output ("绿色版目录已生成：{0}，合计 {1:N1} MB" -f $BuiltDir, ($Total / 1MB))

if (-not $NoZip) {
    & $Python (Join-Path $Root "scripts\make_zip.py") $Dist $AppName
    if ($LASTEXITCODE -ne 0) { throw "压缩绿色包失败。" }
}
