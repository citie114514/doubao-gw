#!/usr/bin/env bash
# 宿主机凭据采集 → 拷进容器卷
#
# 容器里没有豆包客户端，CDP 采集必须在宿主机跑。
# 本脚本把 data/ 下的凭据同步到 compose 挂载目录，然后重启容器。
#
# 用法：
#   ./scripts/import-credentials.sh              # 采集 + 同步 + 重启
#   ./scripts/import-credentials.sh --no-restart # 只采集同步
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

NO_RESTART=0
[[ "${1:-}" == "--no-restart" ]] && NO_RESTART=1

echo "==> 从本机豆包客户端采集凭据"
python -m doubao_gw.identity --save

echo "==> 刷新工作模式模型目录"
python - <<'PY'
import sys
sys.path.insert(0, ".")
from doubao_gw.models import CATALOG
ok, msg = CATALOG.refresh()
print(("  OK  " if ok else "  WARN ") + msg)
PY

echo "==> 校验产出"
for f in data/accounts.json data/identity.json data/models.json; do
  if [[ -f "$f" ]]; then
    echo "  ok   $f"
  else
    echo "  warn 缺少 $f"
  fi
done

if [[ "$NO_RESTART" -eq 0 ]] && command -v docker >/dev/null 2>&1; then
  echo "==> 重启容器加载新凭据"
  docker compose restart doubao-gw
  echo "==> 健康检查"
  sleep 3
  curl -fsS "http://127.0.0.1:${DOUBAO_PUBLISH_PORT:-9090}/health" || echo "  (健康检查失败，看 docker compose logs)"
else
  echo "==> 跳过重启（--no-restart 或未安装 docker）"
fi

echo "完成。"
