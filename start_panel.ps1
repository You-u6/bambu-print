# 拓竹局域网控制面板 - Windows 本地启动脚本
# 由 Windows一键启动.bat 调用。
# 本文件必须保存为 UTF-8 with BOM，否则 Windows PowerShell 5.1 会显示乱码。

$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
Set-Location -LiteralPath $PSScriptRoot

function Stop-WithMessage {
    param([string]$Message)
    Write-Host ""
    Write-Host $Message -ForegroundColor Red
    Write-Host ""
    Write-Host "按回车键关闭这个窗口……"
    [void](Read-Host)
    exit 1
}

Write-Host "============================================"
Write-Host "  拓竹局域网控制面板  Windows 本地测试"
Write-Host "============================================"
Write-Host ""

# 不依赖 PATH，主动查找 python.org 安装器安装的 Python。
$candidates = @(
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313-32\python.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312-32\python.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311-32\python.exe"),
    "C:\Python313\python.exe",
    "C:\Python312\python.exe",
    "C:\Python311\python.exe",
    (Join-Path $env:ProgramFiles "Python313\python.exe"),
    (Join-Path $env:ProgramFiles "Python312\python.exe"),
    (Join-Path $env:ProgramFiles "Python311\python.exe")
)

$python = $null
foreach ($candidate in $candidates) {
    if (Test-Path -LiteralPath $candidate) {
        $python = $candidate
        break
    }
}

$pythonArgs = @()
if (-not $python) {
    $launcher = Join-Path $env:LOCALAPPDATA "Programs\Python\Launcher\py.exe"
    if (Test-Path -LiteralPath $launcher) {
        $python = $launcher
        $pythonArgs = @("-3")
    }
}

if (-not $python) {
    Stop-WithMessage "没有找到可用的 Python。请安装 Python 3.12（建议 64 位，32 位也可以），安装时勾选 Add python.exe to PATH，然后重新双击启动文件。下载地址：https://www.python.org/downloads/windows/"
}

Write-Host "找到 Python：$python" -ForegroundColor DarkGray
& $python @pythonArgs -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)" 2>$null
if ($LASTEXITCODE -ne 0) {
    Stop-WithMessage "找到的 Python 版本低于 3.11，或者程序损坏。请安装 Python 3.12 后再试。"
}

$version = (& $python @pythonArgs --version 2>&1 | Out-String).Trim()
Write-Host "Python 版本：$version" -ForegroundColor DarkGray

# 配置文件
$configPath = Join-Path $PSScriptRoot "config\config.json"
$configExample = Join-Path $PSScriptRoot "config\config.example.json"
if (-not (Test-Path -LiteralPath $configPath)) {
    if (Test-Path -LiteralPath $configExample) {
        Copy-Item -LiteralPath $configExample -Destination $configPath
        Write-Host "已生成 config\config.json，请先用记事本填写打印机信息。" -ForegroundColor Yellow
    }
}

# 虚拟环境
$venvPath = Join-Path $PSScriptRoot ".venv"
$venvPython = Join-Path $venvPath "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Host "第一次运行，正在创建独立运行环境，请稍等 1-2 分钟……"
    & $python @pythonArgs -m venv $venvPath
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPython)) {
        Stop-WithMessage "创建 Python 运行环境失败。请检查 Python 安装，或重启电脑后再试。"
    }
}

$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
$requirements = Join-Path $PSScriptRoot "requirements.txt"

Write-Host "正在检查依赖（使用国内镜像）……"
Push-Location $PSScriptRoot
& $venvPython -m pip install --disable-pip-version-check -i https://pypi.tuna.tsinghua.edu.cn/simple --timeout 120 --retries 3 -r $requirements
$pipExit = $LASTEXITCODE
Pop-Location
if ($pipExit -ne 0) {
    Stop-WithMessage "依赖安装失败。请确认电脑能上网，然后重新双击启动文件。如果一直失败，把这一页截图发出来。"
}

Write-Host ""
Write-Host "启动成功后，用浏览器打开： http://127.0.0.1:8000" -ForegroundColor Green
Write-Host "手机测试地址： http://电脑局域网IP:8000"
Write-Host "这个窗口不要关，关掉就等于停止面板。"
Write-Host ""

# 延迟 3 秒再用默认浏览器打开；服务器会紧接着启动。
try {
    $browserCommand = 'Start-Sleep -Seconds 3; Start-Process "http://127.0.0.1:8000"'
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($browserCommand))
    Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", $encoded) -WindowStyle Hidden | Out-Null
} catch {
    Write-Host "浏览器没有自动打开，请手动访问上面的地址。" -ForegroundColor Yellow
}

& $venvPython -m uvicorn app.main:app --host 0.0.0.0 --port 8000
$serverExit = $LASTEXITCODE

Write-Host ""
Write-Host "面板已经停止，或者启动时出错了（退出码 $serverExit）。" -ForegroundColor Yellow
Write-Host "如果上面的提示看不懂，把这一页截图发出来即可。"
Write-Host "按回车键关闭这个窗口……"
[void](Read-Host)
exit $serverExit
