# 用 mkcert 给这台电脑签发局域网 HTTPS 证书（第 11 步）。
# 先装好 mkcert 并信任它的根证书（只需一次，会改系统的证书信任，请自己运行）：
#   winget install FiloSottile.mkcert
#   mkcert -install
# 然后：
#   cd path\to\medtrack
#   powershell -ExecutionPolicy Bypass -File scripts\make_cert.ps1
# 电脑的 IP 变了就重新运行一次。生成的文件在 certs\（不进 git）。
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$mk = Get-Command mkcert -ErrorAction SilentlyContinue
if (-not $mk) { Write-Host "找不到 mkcert。请先运行 winget install FiloSottile.mkcert，然后重开 PowerShell" -ForegroundColor Red; exit 1 }

$ips = @(Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixOrigin -ne "WellKnown" } |
    Select-Object -ExpandProperty IPAddress)
$names = @("localhost", "127.0.0.1", "::1", $env:COMPUTERNAME, "$($env:COMPUTERNAME).local") + $ips

New-Item -ItemType Directory -Force (Join-Path $root "certs") | Out-Null
& mkcert -cert-file certs\cert.pem -key-file certs\key.pem @names
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# 根证书（公开部分，不含私钥）复制一份，方便发到手机上安装。rootCA-key.pem 绝不要拷出去。
$caroot = (& mkcert -CAROOT).Trim()
Copy-Item (Join-Path $caroot "rootCA.pem") certs\rootCA.pem -Force
Copy-Item (Join-Path $caroot "rootCA.pem") certs\rootCA.crt -Force   # 安卓有的版本只认 .crt
Write-Host ""
Write-Host "证书包含：$($names -join ', ')" -ForegroundColor Green
Write-Host "把 certs\rootCA.crt 发到手机上安装并信任（仅限自己管理的设备，切勿分享私钥）。"
