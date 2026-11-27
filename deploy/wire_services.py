# -*- coding: utf-8 -*-
"""把 doubao-gw 接入 services.sh（开机自启 + 统一管理）。

按 skill 坑 43 的做法：精确锚点 + 数量校验 + 备份 + 语法校验 + grep 确认。
改动四处：SERVICES 列表 / get_script case / svc_line / get_short。
"""
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "probe"))
from android import R, ch, h, push, pull, ensure

SVC = "/home/citie/services.sh"


def pull_text(path: str) -> str:
    """从容器拉文本，必须做 CRLF 归一（skill 坑 47）。"""
    local = "_services.sh"
    import os
    if not pull(path, os.path.abspath(local)):
        raise RuntimeError("pull 失败")
    raw = open(local, "rb").read().decode("utf-8", "replace")
    os.unlink(local)
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    return raw.rstrip("\n") + "\n"


def apply_replace(txt: str, tag: str, old: str, new: str) -> str:
    c = txt.count(old)
    if c != 1:
        raise SystemExit(f"ANCHOR_FAIL[{tag}]: count={c}")
    print(f"  [ok] {tag}")
    return txt.replace(old, new, 1)


def main() -> int:
    if not ensure():
        print("[!] 设备不可达")
        return 1

    print("[*] 拉取 services.sh")
    txt = pull_text(SVC)
    print(f"    原始 {len(txt)} 字符")

    if "doubao-gw)" in txt or "doubao-gw " in txt:
        print("[!] 已包含 doubao-gw，跳过修改")
        return 0

    # ---- 1. SERVICES 列表：追加到末尾（自启，与 wb2api 同类）----
    old_list = ('SERVICES="qbittorrent frpc openspeedtest openlist openlist-guard '
                'dohdns cloudflared ssh tailscale cron panel jackett wb2api '
                'freellmapi xvfb qqnt snowluma t2i llm_gateway astrbot qqvnc '
                'ccswitch uuremote"')
    new_list = old_list[:-1] + ' doubao-gw"'
    txt = apply_replace(txt, "SERVICES", old_list, new_list)

    # ---- 2. get_script case：加分支（放在 wb2api 后面）----
    anchor_case = '        wb2api)       echo "$SCRIPT_DIR/wb2api.sh" ;;'
    new_case = anchor_case + '\n        doubao-gw|doubao) echo "$SCRIPT_DIR/doubao-gw.sh" ;;'
    txt = apply_replace(txt, "get_script", anchor_case, new_case)

    # ---- 3. svc_line：加说明行 ----
    # 先找 svc_line 里 wb2api 那一行作为锚点
    import re
    m = re.search(r'^(\s*)wb2api\)\s*name=.*$', txt, re.M)
    if not m:
        raise SystemExit("ANCHOR_FAIL[svc_line]: 找不到 wb2api 行")
    indent = m.group(1)
    add_line = (f'\n{indent}doubao-gw) name=\'doubao | doubao-gw\'; port=\':7865\'; '
                f'desc=\'豆包工作模式三协议网关 (OpenAI Chat/Responses + Anthropic)\' ;;')
    txt = txt[:m.end()] + add_line + txt[m.end():]
    print("  [ok] svc_line")

    # ---- 4. get_short：加短名 ----
    m2 = re.search(r'^(\s*)wb2api\)\s*echo\s+wb2api\s*;;', txt, re.M)
    if m2:
        indent2 = m2.group(1)
        add2 = f'\n{indent2}doubao-gw) echo doubao ;;'
        txt = txt[:m2.end()] + add2 + txt[m2.end():]
        print("  [ok] get_short")
    else:
        print("  [skip] get_short 无 wb2api 分支，短名可选")

    # ---- 5. 写回（先备份，再 cat 覆盖，避免 sed -i 在特殊 fs 上静默失效）----
    ts = ch("date +%Y%m%d-%H%M%S")
    h(f"mkdir -p {R}/home/citie/backups")
    h(f"cp -a {R}{SVC} {R}/home/citie/backups/services.sh.bak-{ts}")
    print(f"[+] 已备份 services.sh.bak-{ts}")

    local = "_services_new.sh"
    open(local, "wb").write(txt.encode("utf-8"))
    if not push(local, "services_new.sh"):
        print("[!] push 失败")
        return 1
    import os
    os.unlink(local)

    h(f"cat /data/local/tmp/services_new.sh > {R}{SVC}")
    h(f"chmod 755 {R}{SVC}")
    h(f"chown citie:citie {R}{SVC}")
    h("rm -f /data/local/tmp/services_new.sh")
    print("[+] 已写回 services.sh")

    # ---- 6. 校验 ----
    v = ch(f"sh -n {SVC} && echo SH_OK")
    print(v)
    if "SH_OK" not in v:
        print("[!] 语法错误，回滚")
        h(f"cp -a {R}/home/citie/backups/services.sh.bak-{ts} {R}{SVC}")
        return 1

    print("\n[*] grep 确认四处改动")
    print(ch(f"grep -n 'doubao-gw' {SVC}"))

    return 0


if __name__ == "__main__":
    sys.exit(main())
