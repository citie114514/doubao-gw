# -*- coding: utf-8 -*-
"""豆包 Cookies 解密：用 Win32 CreateFile(FILE_SHARE_ALL) 绕开 Chromium 独占锁，
把库读进内存 -> 落到临时文件 -> sqlite 解析 -> DPAPI+AESGCM 解密。原库不动。"""
import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import sqlite3
import sys
import tempfile

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

USER_DATA = os.path.expandvars(r"%LOCALAPPDATA%\Doubao\User Data")
SRC = os.path.join(USER_DATA, "Default", "Network", "Cookies")

GENERIC_READ = 0x80000000
OPEN_EXISTING = 3
FILE_SHARE_ALL = 0x1 | 0x2 | 0x4  # READ | WRITE | DELETE
FILE_ATTRIBUTE_NORMAL = 0x80


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data):
    buf = ctypes.create_string_buffer(data, len(data))
    return DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def dpapi_unprotect(data):
    ent, out = _blob(data), DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(ent), None, None, None, None, 0, ctypes.byref(out)
    ):
        raise OSError(ctypes.get_last_error(), "CryptUnprotectData failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def read_shared(path):
    """以全共享方式读整个文件（不锁、不占用）。"""
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = wt.HANDLE
    h = k32.CreateFileW(
        ctypes.c_wchar_p(path), GENERIC_READ, FILE_SHARE_ALL,
        None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None,
    )
    if h == wt.HANDLE(-1).value or h is None or h == -1:
        raise OSError(ctypes.get_last_error(), f"CreateFileW failed: {path}")
    chunks, size = [], 1 << 20
    buf = ctypes.create_string_buffer(size)
    read = wt.DWORD(0)
    try:
        while True:
            if not k32.ReadFile(h, buf, size, ctypes.byref(read), None):
                break
            if read.value == 0:
                break
            chunks.append(buf.raw[: read.value])
    finally:
        k32.CloseHandle(h)
    return b"".join(chunks)


def master_key():
    with open(os.path.join(USER_DATA, "Local State"), encoding="utf-8") as f:
        st = json.load(f)
    raw = base64.b64decode(st["os_crypt"]["encrypted_key"])
    assert raw.startswith(b"DPAPI"), raw[:8]
    return dpapi_unprotect(raw[5:])


def dec(mk, blob):
    if not blob:
        return ""
    if blob[:3] in (b"v10", b"v11"):
        nonce, payload = blob[3:15], blob[15:]
        return AESGCM(mk).decrypt(nonce, payload[:-16] + payload[-16:], None).decode("utf-8", "replace")
    if blob[:3] == b"v20":
        raise NotImplementedError("v20 App-Bound Encryption")
    return blob.decode("utf-8", "replace")


def main():
    if not os.path.exists(SRC):
        print(f"[!] 找不到 {SRC}")
        return 1
    mk = master_key()
    print(f"[+] master key ok ({len(mk)} bytes)")
    raw = read_shared(SRC)
    print(f"[+] 读到 Cookies 库 {len(raw)} bytes（共享读，未锁原文件）")
    tmp = os.path.join(tempfile.gettempdir(), f"dbc_{os.getpid()}.db")
    with open(tmp, "wb") as f:
        f.write(raw)
    con = sqlite3.connect(tmp)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT host_key,name,value,encrypted_value,path,is_secure,is_httponly,expires_utc FROM cookies"
    ).fetchall()
    print(f"[+] {len(rows)} 行 cookie")
    merged, hosts, v20 = {}, set(), 0
    for r in rows:
        try:
            v = dec(mk, r["encrypted_value"]) if r["encrypted_value"] else (r["value"] or "")
        except NotImplementedError:
            v20 += 1
            continue
        except Exception as e:
            continue
        h = r["host_key"]
        hosts.add(h)
        tag = "DB" if "doubao" in h else "  "
        print(f" {tag} [{h}] {r['name']} = {v[:56]}{'...' if len(v) > 56 else ''}")
        if v and ("doubao" in h or "bytedance" in h):
            merged[r["name"]] = v
    con.close()
    os.unlink(tmp)
    if v20:
        print(f"[!] v20(App-Bound) 未解密: {v20}")
    dest = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "cookies.json")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "w", encoding="utf-8") as f:
        json.dump({"cookies": merged, "hosts": sorted(hosts)}, f, ensure_ascii=False, indent=2)
    print(f"\n[+] {len(merged)} 个 doubao/bytedance cookie -> {os.path.normpath(dest)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
