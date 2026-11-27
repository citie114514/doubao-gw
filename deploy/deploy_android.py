# -*- coding: utf-8 -*-
"""把 doubao-gw 部署到 Android chroot 容器（aarch64 / Ubuntu 24.04）。

流程（按 skill 的三段式）：
  Windows 本地 ──tar.gz──► adb push /data/local/tmp ──宿主 cp──► $R/tmp
    ──chroot 解包──► /home/citie/doubao-gw ──装服务脚本──► 接入 services.sh

用法：
  python deploy/deploy_android.py            # 完整部署
  python deploy/deploy_android.py --no-creds # 不传凭据（容器自持时用）
"""
import io
import os
import sys
import tarfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "probe"))
from android import R, ch, h, push, ensure  # noqa: E402

APP_DIR = "/home/citie/doubao-gw"
SVC_SCRIPT = "/home/citie/doubao-gw.sh"

# 打包排除：凭据、探针、测试产物、缓存
SKIP_DIRS = {"data", "probe", "tests", "__pycache__", ".git", ".github",
             "deploy", "docs"}
SKIP_SUFFIX = (".pyc", ".pyo", ".log")


def build_tarball(include_creds: bool) -> bytes:
    """打包源码。data/ 默认排除，凭据单独传。"""
    buf = io.BytesIO()
    total = 0
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for dirpath, dirnames, filenames in os.walk(ROOT):
            rel_dir = os.path.relpath(dirpath, ROOT).replace("\\", "/")
            if rel_dir == ".":
                rel_dir = ""
            # 目录过滤
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for fn in filenames:
                if fn.endswith(SKIP_SUFFIX):
                    continue
                full = os.path.join(dirpath, fn)
                rel = (rel_dir + "/" + fn) if rel_dir else fn
                # 只带必要文件
                if not (rel.startswith("doubao_gw/")
                        or rel in ("run.py", "pyproject.toml", "requirements.txt",
                                   "README.md")):
                    continue
                # CRLF 归一（容器内 sh/py 都怕 \r）
                if fn.endswith((".py", ".sh", ".txt", ".toml", ".md")):
                    data = open(full, "rb").read().replace(b"\r\n", b"\n")
                else:
                    data = open(full, "rb").read()
                info = tarfile.TarInfo(rel)
                info.size = len(data)
                info.mtime = int(time.time())
                info.mode = 0o755 if fn.endswith(".sh") else 0o644
                tar.addfile(info, io.BytesIO(data))
                total += len(data)
    raw = buf.getvalue()
    print(f"[+] 打包完成：源码 {total//1024} KB → 压缩 {len(raw)//1024} KB")
    return raw


def main() -> int:
    include_creds = "--no-creds" not in sys.argv

    if not ensure():
        print("[!] 设备不可达")
        return 1
    print("[+] 设备已连接")

    # ---- 1. 打包并推送 ----
    tgz = build_tarball(include_creds)
    stage = os.path.join(ROOT, "_deploy_doubao_gw.tar.gz")
    open(stage, "wb").write(tgz)
    if not push(stage, "doubao_gw.tar.gz"):
        print("[!] push 失败")
        return 1
    os.unlink(stage)
    print("[+] 已推送 /data/local/tmp/doubao_gw.tar.gz")

    # ---- 2. 搬进 rootfs（容器才看得到）----
    h(f"cp -f /data/local/tmp/doubao_gw.tar.gz {R}/tmp/doubao_gw.tar.gz")
    print("[+] 已搬入 rootfs /tmp/")

    # ---- 3. 容器内解包（保留 data/ 与旧版本备份）----
    script = f'''
set -e
APP={APP_DIR}
TS=$(date +%Y%m%d-%H%M%S)
mkdir -p "$APP"
# 备份旧代码（不含 data，data 是凭据要保留）
if [ -d "$APP/doubao_gw" ]; then
  tar czf "/home/citie/backups/doubao-gw-code-$TS.tar.gz" \\
      -C "$APP" doubao_gw run.py pyproject.toml requirements.txt 2>/dev/null || true
  echo "BACKUP=/home/citie/backups/doubao-gw-code-$TS.tar.gz"
fi
mkdir -p /home/citie/backups
# 解包覆盖（不删 data）
tar xzf /tmp/doubao_gw.tar.gz -C "$APP"
echo "--- 解包后结构 ---"
ls -1 "$APP"
echo "--- 语法校验 ---"
/usr/bin/python3 -m compileall -q "$APP/doubao_gw" && echo "COMPILE_OK"
/usr/bin/python3 -c "import sys; sys.path.insert(0,'$APP'); import doubao_gw; print('IMPORT_OK', doubao_gw.__version__)"
'''
    out = ch("bash -c " + shq_local(script), t=180)
    print(out)

    if "IMPORT_OK" not in out:
        print("[!] 容器内导入失败，中止")
        return 1

    # ---- 4. 传凭据（可选）----
    if include_creds:
        acc = os.path.join(ROOT, "data", "accounts.json")
        models = os.path.join(ROOT, "data", "models.json")
        if os.path.exists(acc):
            if push(acc, "doubao_accounts.json"):
                h(f"mkdir -p {R}{APP_DIR}/data")
                h(f"cp -f /data/local/tmp/doubao_accounts.json {R}{APP_DIR}/data/accounts.json")
                h(f"chmod 600 {R}{APP_DIR}/data/accounts.json")
                h("rm -f /data/local/tmp/doubao_accounts.json")
                print("[+] 凭据已导入 accounts.json (600)")
            else:
                print("[!] 凭据推送失败")
        else:
            print("[!] 本地无 data/accounts.json，跳过")
        if os.path.exists(models):
            if push(models, "doubao_models.json"):
                h(f"cp -f /data/local/tmp/doubao_models.json {R}{APP_DIR}/data/models.json")
                h("rm -f /data/local/tmp/doubao_models.json")
                print("[+] 模型缓存已导入 models.json")

    # ---- 5. 安装服务脚本 ----
    svc = os.path.join(HERE, "doubao-gw.sh")
    if not push(svc, "doubao-gw.sh"):
        print("[!] 服务脚本推送失败")
        return 1
    h(f"cp -f /data/local/tmp/doubao-gw.sh {R}{SVC_SCRIPT}")
    h(f"chmod 755 {R}{SVC_SCRIPT}")
    h(f"chown citie:citie {R}{SVC_SCRIPT}")
    h("rm -f /data/local/tmp/doubao-gw.sh")
    # 属主统一给 citie（服务以 citie 身份跑）
    h(f"chown -R citie:citie {R}{APP_DIR} 2>/dev/null || true")
    print(f"[+] 服务脚本已装 {SVC_SCRIPT}")

    # ---- 6. 语法校验服务脚本 ----
    v = ch(f"sh -n {SVC_SCRIPT} && echo SH_OK")
    print(v)
    if "SH_OK" not in v:
        print("[!] 服务脚本语法错误")
        return 1

    print("\n[+] 部署完成。下一步：")
    print(f"    sh {SVC_SCRIPT} start")
    print(f"    sh {SVC_SCRIPT} status")
    return 0


def shq_local(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


if __name__ == "__main__":
    sys.exit(main())
