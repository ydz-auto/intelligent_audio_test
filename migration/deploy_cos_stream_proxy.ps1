# 部署云端音频只读流代理（浏览器 <- 云 <- COS 内网，支持 Range/206）。
#
# 用法：pwsh -File migration/deploy_cos_stream_proxy.ps1
# 依赖：migration/cloud.env（含 OSS 凭据）、ssh/scp 免密登录云端。
param(
    [string]$Target = 'ubuntu@106.54.49.79'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$proxy = Join-Path $PSScriptRoot 'cos_stream_proxy.py'
$installer = Join-Path $PSScriptRoot 'install_cos_stream_proxy.sh'
$cloudEnv = Join-Path $PSScriptRoot 'cloud.env'

foreach ($f in @($proxy, $installer, $cloudEnv)) {
    if (-not (Test-Path $f)) { throw "missing file: $f" }
}

# 上传代理脚本、安装脚本与云端变量文件（安装脚本随后删除远端 env 副本）
scp $proxy $installer $cloudEnv "${Target}:/tmp/"

ssh -o ConnectTimeout=10 $Target 'timeout --kill-after=10s 180 sudo bash /tmp/install_cos_stream_proxy.sh'
if ($LASTEXITCODE -ne 0) { throw "install failed with exit code $LASTEXITCODE" }

Write-Host 'deployed: iat-cos-stream-proxy -> 127.0.0.1:18990, caddy /media route ready'
