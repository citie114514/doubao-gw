# -*- coding: utf-8 -*-
"""Android chroot 容器 adb 操作底座（按 skill 的模板，Python 驱动避开路径转换）。

设备与容器参数来自记忆：
  DEV = 192.168.31.78:5555
  R   = /data/data/com.termux/files/usr/var/lib/chroot-distro/containers/ubuntu/rootfs
"""
import subprocess
import time

ADB = r"C:\Program Files\UotanToolbox\Bin\platform-tools\adb.exe"
DEV = "192.168.31.78:5555"
R = "/data/data/com.termux/files/usr/var/lib/chroot-distro/containers/ubuntu/rootfs"
P = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def shq(s: str) -> str:
    """POSIX 单引号转义：su -c 传参必须走这层。"""
    return "'" + s.replace("'", "'\\''") + "'"


def adb(args, t=300):
    return subprocess.run([ADB, "-s", DEV] + args, capture_output=True, timeout=t)


def ensure() -> bool:
    """adb daemon 会自行重启导致掉线 —— 每次都重连一遍。"""
    for _ in range(5):
        subprocess.run([ADB, "start-server"], capture_output=True, timeout=60)
        subprocess.run([ADB, "connect", DEV], capture_output=True, timeout=30)
        d = subprocess.run([ADB, "devices"], capture_output=True, timeout=30)
        if (DEV + "\tdevice") in d.stdout.decode("utf-8", "replace"):
            return True
        time.sleep(2)
    return False


def h(cmd: str, t=200) -> str:
    """宿主侧执行（su -c）。"""
    if not ensure():
        return ""
    p = adb(["shell", "su", "-c", shq(cmd)], t)
    return p.stdout.decode("utf-8", "replace").strip()


def ch(cmd: str, t=400) -> str:
    """容器内执行。"""
    if not ensure():
        return ""
    inner = "export PATH=%s; %s" % (P, cmd)
    p = adb(["shell", "su", "-c",
             shq("/system/bin/chroot %s /bin/bash -c %s" % (R, shq(inner)))], t)
    return p.stdout.decode("utf-8", "replace").strip()


def push(local: str, name: str) -> bool:
    """推到宿主 /data/local/tmp/<name>（不是容器路径！）。"""
    if not ensure():
        return False
    p = adb(["push", local, "/data/local/tmp/" + name], 300)
    return p.returncode == 0


def pull(remote_container_path: str, local: str) -> bool:
    """从容器拉：先 cp 到宿主 /data/local/tmp，再 adb pull。"""
    if not ensure():
        return False
    tmp = "/data/local/tmp/_pull_" + str(int(time.time()))
    h("cp -f %s%s %s" % (R, remote_container_path, tmp))
    p = adb(["pull", tmp, local], 300)
    h("rm -f " + tmp)
    return p.returncode == 0


if __name__ == "__main__":
    print("ensure:", ensure())
    print("whoami(host):", h("id"))
    print("容器:", ch("uname -a; echo '---'; cat /etc/os-release | head -3"))
