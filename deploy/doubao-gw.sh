#!/bin/sh
# doubao-gw (豆包工作模式三协议网关) 管理脚本
# 用法: sh /home/citie/doubao-gw.sh {start|stop|restart|status}
#
# 说明:
#   * 纯 Python 服务 (标准库 + requests + websocket-client), aarch64 直接跑
#   * 三协议端点: /v1/chat/completions /v1/responses /v1/messages
#   * 必须用 setsid 启动: 否则进程会随 adb/su 会话被回收
#   * 判活优先用端口 (ss -tln), pgrep -f 会匹配到自身命令行造成误判
#   * 凭据在 $APP_DIR/data/accounts.json; 容器内无豆包客户端, 靠网页登录或外部导入

BASE_DIR="/home/citie"
APP_DIR="$BASE_DIR/doubao-gw"
RUN_DIR="$BASE_DIR/run"
LOG_DIR="$BASE_DIR/logs"
PID_FILE="$RUN_DIR/doubao-gw.pid"
LOG_FILE="$LOG_DIR/doubao-gw.log"
PORT=7865
PY=/usr/bin/python3

mkdir -p "$RUN_DIR" "$LOG_DIR"

get_pid() {
    if [ -f "$PID_FILE" ]; then
        pid=$(cat "$PID_FILE" 2>/dev/null)
        if [ -n "$pid" ] && [ -d "/proc/$pid" ] \
           && grep -qi "doubao_gw" "/proc/$pid/cmdline" 2>/dev/null; then
            echo "$pid"
            return 0
        fi
        rm -f "$PID_FILE"
    fi
    # 回退: 端口反查 (避免 pgrep -f 匹配到诊断脚本自身)
    pid=$(ss -tlnp 2>/dev/null | grep ":$PORT " \
          | sed -n 's/.*pid=\([0-9]*\).*/\1/p' | head -1)
    if [ -n "$pid" ]; then
        echo "$pid"
        return 0
    fi
    return 1
}

do_start() {
    pid=$(get_pid)
    if [ -n "$pid" ]; then
        echo "[SKIP] doubao-gw 已在运行 (PID: $pid)"
        return 0
    fi

    if [ ! -f "$APP_DIR/doubao_gw/__main__.py" ]; then
        echo "[FAIL] 未找到程序: $APP_DIR/doubao_gw/__main__.py"
        return 1
    fi
    if [ ! -f "$APP_DIR/data/accounts.json" ]; then
        echo "[WARN] 未找到凭据 $APP_DIR/data/accounts.json"
        echo "       服务仍会启动, 但对话端点返回 503"
        echo "       导入方式: 把宿主机 data/accounts.json 拷到该路径后 restart"
    fi

    echo "[START] 启动 doubao-gw (端口 $PORT)..."
    cd "$APP_DIR" || return 1
    # 环境变量: 容器部署必须放开 admin 回环限制, 否则宿主机访问不到
    DOUBAO_HOST=0.0.0.0 \
    DOUBAO_PORT=$PORT \
    DOUBAO_ADMIN_LOOPBACK_ONLY=0 \
    DOUBAO_EPHEMERAL=1 \
    DOUBAO_PROMPT_MODE=passthrough \
    DOUBAO_CHECKIN=1 \
    DOUBAO_CHECKIN_HOURS=9 \
    PYTHONUNBUFFERED=1 \
    setsid "$PY" -m doubao_gw --host 0.0.0.0 --port $PORT \
        >> "$LOG_FILE" 2>&1 < /dev/null &

    n=0
    while [ $n -lt 20 ]; do
        sleep 1
        pid=$(get_pid)
        [ -n "$pid" ] && break
        n=$((n+1))
    done

    if [ -n "$pid" ]; then
        echo "$pid" > "$PID_FILE"
        echo "[OK] doubao-gw 启动成功 (PID: $pid, 等待 ${n}s)"
        return 0
    else
        echo "[FAIL] doubao-gw 启动失败，查看日志: $LOG_FILE"
        tail -15 "$LOG_FILE" 2>/dev/null | sed 's/^/    /'
        return 1
    fi
}

do_stop() {
    pid=$(get_pid)
    if [ -z "$pid" ]; then
        echo "[SKIP] doubao-gw 未运行"
        rm -f "$PID_FILE"
        return 0
    fi
    echo "[STOP] 停止 doubao-gw (PID: $pid)..."
    kill "$pid" 2>/dev/null
    n=0
    while [ $n -lt 10 ]; do
        sleep 1
        [ ! -d "/proc/$pid" ] && break
        n=$((n+1))
    done
    if [ -d "/proc/$pid" ]; then
        kill -9 "$pid" 2>/dev/null
        sleep 1
    fi
    rm -f "$PID_FILE"
    echo "[OK] doubao-gw 已停止"
    return 0
}

do_status() {
    pid=$(get_pid)
    if [ -n "$pid" ]; then
        echo "[RUNNING] doubao-gw (PID: $pid, 端口 $PORT)"
        # 会话领导者校验: SID 必须 == PID (setsid 生效)
        ps -o pid,ppid,pgid,sid,stat -p "$pid" 2>/dev/null | sed 's/^/    /'
        # 功能级探活, 不只是进程存在
        code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 \
               "http://127.0.0.1:$PORT/health" 2>/dev/null)
        echo "    /health -> HTTP ${code:-timeout}"
        if [ "$code" = "200" ]; then
            curl -s --max-time 5 "http://127.0.0.1:$PORT/health" | sed 's/^/    /'
        fi
        return 0
    else
        echo "[STOPPED] doubao-gw (端口 $PORT 未监听)"
        return 1
    fi
}

case "$1" in
    start)   do_start ;;
    stop)    do_stop ;;
    restart) do_stop; sleep 1; do_start ;;
    status)  do_status ;;
    *)
        echo "用法: sh $0 {start|stop|restart|status}"
        echo "  端口: $PORT   日志: $LOG_FILE   凭据: $APP_DIR/data/accounts.json"
        exit 1
        ;;
esac
