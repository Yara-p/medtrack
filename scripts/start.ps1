# 医迹正式启动（第 11 步）：HTTPS、不带 --reload。
# 用法（新开的 PowerShell 也行）：
#   cd path\to\medtrack
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1
# 参数：-Port 8443（默认）；-Http 不用证书，按旧方式走 http（端口默认 8000）
#       -Public 外网访问：只监听本机 127.0.0.1:8000，由 Tailscale Funnel 加 HTTPS 转发到公网
#               （先运行一次 tailscale funnel --bg 8000；注册要填 .env 里的 INVITE_CODE）
param([int]$Port = 0, [switch]$Http, [switch]$Public)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root ".venv\Scripts\python.exe"   # 绝不用 Conda 的 Python
if (-not (Test-Path $py)) { Write-Host "找不到 .venv\Scripts\python.exe，请先建立虚拟环境" -ForegroundColor Red; exit 1 }

$env:PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK = "True"   # 不联网检查模型
$env:BENCH_MODE = "0"   # 正式启动永远不开测试环境（/bench）
$env:PUBLIC_MODE = "0"
$uvArgs = @("-m", "uvicorn", "app.main:app", "--host", "0.0.0.0")

if ($Public) {
    if ($Port -eq 0) { $Port = 8000 }
    $env:PUBLIC_MODE = "1"
    $env:COOKIE_SECURE = "1"   # 访客看到的是 Funnel 的 https 地址
    # 只听本机：外人只能经过 Funnel 进来；信任本机转发来的真实访客 IP（登录限速按它算）
    $uvArgs = @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1")
} elseif ($Http) {
    if ($Port -eq 0) { $Port = 8000 }
    $env:COOKIE_SECURE = "0"
    $url = "http"
} else {
    if ($Port -eq 0) { $Port = 8443 }
    $cert = Join-Path $root "certs\cert.pem"
    $key = Join-Path $root "certs\key.pem"
    if (-not ((Test-Path $cert) -and (Test-Path $key))) {
        Write-Host "还没有证书。先运行：powershell -ExecutionPolicy Bypass -File scripts\make_cert.ps1" -ForegroundColor Red
        exit 1
    }
    $env:COOKIE_SECURE = "1"
    $uvArgs += @("--ssl-keyfile", $key, "--ssl-certfile", $cert)
    $url = "https"
}
$uvArgs += @("--port", "$Port")

$ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixOrigin -ne "WellKnown" } |
    Select-Object -ExpandProperty IPAddress
if ($Public) {
    $ts = Get-Command tailscale -ErrorAction SilentlyContinue
    if ($ts) {
        $dns = ((& tailscale status --json | ConvertFrom-Json).Self.DNSName).TrimEnd(".")
        Write-Host "外网地址：https://$dns" -ForegroundColor Green
    } else {
        Write-Host "没找到 tailscale 命令，请先安装 Tailscale" -ForegroundColor Yellow
    }
    Write-Host "还没开转发的话，另开一个 PowerShell 运行：tailscale funnel --bg $Port"
} else {
    Write-Host "电脑上打开：${url}://localhost:$Port" -ForegroundColor Green
    foreach ($ip in $ips) { Write-Host "手机上打开：${url}://${ip}:$Port" -ForegroundColor Green }
}
Write-Host "按 Ctrl+C 停止。"
& $py @uvArgs
