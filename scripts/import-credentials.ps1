# Windows 宿主机凭据采集 → 拷进容器卷
#
# 容器里没有豆包客户端，CDP 采集必须在宿主机跑。
#
# 用法：
#   .\scripts\import-credentials.ps1
#   .\scripts\import-credentials.ps1 -NoRestart
param(
    [switch]$NoRestart
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

Write-Host "==> 从本机豆包客户端采集凭据" -ForegroundColor Cyan
python -m doubao_gw.identity --save
if ($LASTEXITCODE -ne 0) { Write-Host "[!] 采集失败" -ForegroundColor Red; exit 1 }

Write-Host "==> 刷新工作模式模型目录" -ForegroundColor Cyan
@'
import sys
sys.path.insert(0, ".")
from doubao_gw.models import CATALOG
ok, msg = CATALOG.refresh()
print(("  OK  " if ok else "  WARN ") + msg)
'@ | Out-File -Encoding utf8 _refresh_models.py
python _refresh_models.py
Remove-Item _refresh_models.py -Force -ErrorAction SilentlyContinue

Write-Host "==> 校验产出" -ForegroundColor Cyan
foreach ($f in @("data/accounts.json", "data/identity.json", "data/models.json")) {
    if (Test-Path $f) {
        Write-Host "  ok   $f"
    } else {
        Write-Host "  warn 缺少 $f" -ForegroundColor Yellow
    }
}

if (-not $NoRestart) {
    $docker = Get-Command docker -ErrorAction SilentlyContinue
    if ($docker) {
        Write-Host "==> 重启容器加载新凭据" -ForegroundColor Cyan
        docker compose restart doubao-gw
        Start-Sleep -Seconds 3
        try {
            (Invoke-WebRequest "http://127.0.0.1:9090/health" -UseBasicParsing -TimeoutSec 8).Content
        } catch {
            Write-Host "  (健康检查失败，看 docker compose logs)" -ForegroundColor Yellow
        }
    } else {
        Write-Host "==> 未安装 docker，跳过重启" -ForegroundColor Yellow
    }
}

Write-Host "完成。" -ForegroundColor Green
