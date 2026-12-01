# -*- coding: utf-8 -*-
"""从豆包桌面客户端磁盘上直接读取登录 Cookie（DPAPI 离线解密）。

## 为什么需要它

CDP 采集要求客户端开着调试口，等于「依赖客户端常驻」。
参照 Nu0vo1212/doubao2api 的思路：客户端把登录态写在它自己的 Chromium
配置目录里，用**当前用户的 DPAPI** 加密（v10 前缀），只要读过一次就能离线复用。

实测（2026-12-01，Doubao 2.38.8 / Chromium 147）：
  * `%LOCALAPPDATA%\\Doubao\\User Data\\Default\\Network\\Cookies` 里
    33 条 doubao 域 Cookie **全部是 v10（DPAPI）**，不是 Chrome 127+ 的
    v20 App-Bound，因此无需提权即可解密。
  * 明文布局 = `SHA256(host_key)` 的 32 字节 + 真实值（Chromium 的 host 绑定）。
    少了这一步会得到一串非 UTF-8 字节，看着像「解密失败」。
  * 少数 Cookie 是二进制值（非 UTF-8），直接跳过——它们不参与鉴权。

## 用法

    from doubao_gw.cookie_store import collect
    ident = collect()            # 自动找目录、解密、拼 Identity
    if ident: ...                # 拿到就能直接打 /chat/completion

device_id / web_id 不是 Cookie，仍在客户端的 Local Storage 里（LevelDB），
这里沿用凭据文件里已有的那份（同一台机器的客户端，天然同源）。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .protocol import Identity

# 常见的客户端 User Data 根目录（Electron 应用都会有一个）
CANDIDATES = [
    r"%LOCALAPPDATA%\Doubao\User Data",
    r"%APPDATA%\Doubao\User Data",
    r"%LOCALAPPDATA%\doubao\User Data",
    r"%LOCALAPPDATA%\Doubao\User Data 2",
]


def _expand(p: str) -> Path:
    return Path(os.path.expandvars(p))


def find_user_data() -> Path | None:
    for c in CANDIDATES:
        p = _expand(c)
        if (p / "Local State").exists():
            return p
    return None


def _aes_key(user_data: Path) -> bytes:
    """从 Local State 取 os_crypt.encrypted_key，DPAPI 解出 AES-256 密钥。"""
    import win32crypt

    raw = json.loads((user_data / "Local State").read_text(encoding="utf-8"))
    blob = base64.b64decode(raw["os_crypt"]["encrypted_key"])
    if not blob.startswith(b"DPAPI"):
        raise RuntimeError(
            "encrypted_key 不是 DPAPI 前缀（多半是 App-Bound Encryption，"
            "需要提权；当前客户端的格式不在本模块支持范围）"
        )
    return win32crypt.CryptUnprotectData(blob[5:], None, None, None, 0)[1]


def _copy_db(src: Path) -> Path:
    """客户端运行时 Cookies 被独占，拷一份到临时目录再读。"""
    tmp = Path(tempfile.gettempdir()) / f"doubao_cookies_{os.getpid()}.db"
    shutil.copyfile(src, tmp)
    for extra in ("-wal", "-journal"):
        side = Path(str(src) + extra)
        if side.exists():
            try:
                shutil.copyfile(side, Path(str(tmp) + extra))
            except Exception:
                pass
    return tmp


def read_cookies(user_data: Path | None = None, host_like: str = "%doubao%") -> dict[str, str]:
    """解密并返回 {name: value}；二进制值与非 v10 项跳过。"""
    ud = user_data or find_user_data()
    if ud is None:
        raise RuntimeError("找不到豆包客户端的 User Data 目录")
    key = _aes_key(ud)

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    db = _copy_db(ud / "Default" / "Network" / "Cookies")
    try:
        rows = sqlite3.connect(str(db)).execute(
            "select host_key, name, encrypted_value, value from cookies "
            "where host_key like ?", (host_like,)
        ).fetchall()
    finally:
        for suffix in ("", "-wal", "-journal"):
            try:
                Path(str(db) + suffix).unlink()
            except Exception:
                pass

    out: dict[str, str] = {}
    for host_key, name, enc, plain in rows:
        if not enc:
            if plain:
                out[name] = plain
            continue
        if enc[:3] not in (b"v10", b"v11"):
            continue  # v20 = App-Bound，跳过
        try:
            raw = AESGCM(key).decrypt(enc[3:15], enc[15:], None)
        except Exception:
            continue
        # Chromium host 绑定：明文前 32 字节是 SHA256(host_key)
        tag = hashlib.sha256(host_key.encode()).digest()
        if raw[:32] == tag:
            raw = raw[32:]
        try:
            out[name] = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue  # 二进制 Cookie，不参与鉴权
    return out


def collect(account_hint: dict | None = None) -> Identity | None:
    """读到 Cookie 就拼出 Identity。

    device_id / web_id 不是 Cookie，leveldb 解析成本高；沿用凭据里已有的
    （同一台机器的客户端，天然同源）。没有凭据时返回只有 Cookie 的 Identity。
    """
    cookies = read_cookies()
    if not cookies:
        return None
    device_id = ""
    web_id = ""
    if account_hint:
        device_id = str(account_hint.get("device_id") or "")
        web_id = str(account_hint.get("web_id") or "")
    if not device_id:
        try:
            from .pool import ACCOUNTS_FILE
            if ACCOUNTS_FILE.exists():
                data = json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8"))
                first = (data.get("accounts") or [{}])[0]
                device_id = str(first.get("device_id") or "")
                web_id = str(first.get("web_id") or "")
        except Exception:
            pass
    return Identity(cookies=cookies, device_id=device_id, web_id=web_id)


def main() -> int:
    import sys
    try:
        ud = find_user_data()
        print(f"User Data: {ud}")
        ck = read_cookies(ud)
        print(f"解密到 {len(ck)} 条可用 Cookie")
        for key in ("sessionid", "sessionid_ss", "sid_tt"):
            print(f"  {key}: {'有' if key in ck else '缺'}")
        return 0 if "sessionid" in ck or "sessionid_ss" in ck else 1
    except Exception as e:
        print(f"[!] {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
