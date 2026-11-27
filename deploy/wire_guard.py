# -*- coding: utf-8 -*-
"""把 doubao-gw 加入 guard.sh 守护列表，并做真杀真拉验证。"""
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "probe"))
from android import R, ch, h, push, pull, ensure

GUARD = "/home/citie/guard.sh"


def pull_text(path: str) -> str:
    local = os.path.abspath("_guard.sh")
    if not pull(path, local):
        raise RuntimeError("pull 失败")
    raw = open(local, "rb").read().decode("utf-8", "replace")
    os.unlink(local)
    return raw.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n") + "\n"


def main() -> int:
    if not ensure():
        return 1
    txt = pull_text(GUARD)
    print(f"[*] guard.sh {len(txt)} 字符")

    old = ("for svc in qbittorrent openlist dohdns panel jackett cloudflared "
           "wb2api freellmapi t2i llm_gateway astrbot uuremote; do")
    new = old.replace("uuremote; do", "uuremote doubao-gw; do")
    if old not in txt:
        if "doubao-gw" in txt:
            print("[!] 已含 doubao-gw，跳过")
            return 0
        raise SystemExit("ANCHOR_FAIL: 找不到守护列表")
    txt = txt.replace(old, new, 1)
    print("  [ok] 守护列表")

    ts = ch("date +%Y%m%d-%H%M%S")
    h(f"cp -a {R}{GUARD} {R}/home/citie/backups/guard.sh.bak-{ts}")
    print(f"[+] 已备份 guard.sh.bak-{ts}")

    local = "_guard_new.sh"
    open(local, "wb").write(txt.encode("utf-8"))
    if not push(local, "guard_new.sh"):
        return 1
    os.unlink(local)
    h(f"cat /data/local/tmp/guard_new.sh > {R}{GUARD}")
    h(f"chmod 755 {R}{GUARD}")
    h(f"chown citie:citie {R}{GUARD}")
    h("rm -f /data/local/tmp/guard_new.sh")

    v = ch(f"sh -n {GUARD} && echo SH_OK")
    print(v)
    if "SH_OK" not in v:
        h(f"cp -a {R}/home/citie/backups/guard.sh.bak-{ts} {R}{GUARD}")
        print("[!] 回滚")
        return 1

    print(ch(f"grep -n 'for svc in' {GUARD}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
