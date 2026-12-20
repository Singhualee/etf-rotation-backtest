#!/usr/bin/env python3
"""serve.py — 本地小服务: 让 Safari / Firefox 也能把刷新后的数据直接写回本地网页文件。

背景: Chrome/Edge 的 File System Access API 可直接写回用户选定的 HTML 文件, 但 Safari /
Firefox 明确不实现该 API(只有浏览器私有存储 OPFS)。本服务把页面通过
http://127.0.0.1:<port>/ 提供出来, 页面刷新成功后 POST /api/save, 由服务端原子写回
项目目录里的 ETF动量轮动回测Pro.html(写前备份旧文件)。

用法:
    python3 serve.py                  # 启动并打印地址(默认 127.0.0.1:8765)
    python3 serve.py --open safari    # 启动并用 Safari 打开
    python3 serve.py --open default   # 启动并用系统默认浏览器打开
    python3 serve.py --port 9000      # 指定起始端口(占用时自动顺延)

安全:
  - 只监听 127.0.0.1, 不对外网开放;
  - 校验 Host 必须是 127.0.0.1 / localhost(防 DNS rebinding);
  - POST 必须带自定义头 X-Rotation-Save: 1(跨站请求会触发 CORS 预检而被拦下),
    且 Origin(若存在) 必须是本服务自身;
  - 写入目标固定为项目目录下的 ETF动量轮动回测Pro.html(可用 ROTATION_PRO_FILE 覆盖,
    供测试使用), 不接受的客户端路径参数;
  - 写入的内容必须是通过结构校验的网页(含 var ETF_DATA / btnRefresh / </html>)。
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote

DIR = os.path.dirname(os.path.abspath(__file__))
TARGET = os.environ.get("ROTATION_PRO_FILE") or os.path.join(DIR, "ETF动量轮动回测Pro.html")
BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(TARGET)), ".backup")
APP_ID = "etf-rotation-pro"
MAX_BODY = 16 * 1024 * 1024
MIN_BODY = 100 * 1024
KEEP_BACKUPS = 10
WRITE_LOCK = threading.Lock()


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def make_backup():
    """把当前目标文件备份到 .backup/ETF动量轮动回测Pro_YYYYmmdd-HHMMSS.html, 返回相对名。"""
    if not os.path.exists(TARGET):
        return None
    os.makedirs(BACKUP_DIR, exist_ok=True)
    base = os.path.splitext(os.path.basename(TARGET))[0]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"{base}_{stamp}.html"
    n = 1
    while os.path.exists(os.path.join(BACKUP_DIR, name)):
        n += 1
        name = f"{base}_{stamp}_{n}.html"
    shutil.copy2(TARGET, os.path.join(BACKUP_DIR, name))
    # 只保留最近 KEEP_BACKUPS 份
    backups = sorted(
        (f for f in os.listdir(BACKUP_DIR) if f.startswith(base + "_") and f.endswith(".html")),
        key=lambda f: os.path.getmtime(os.path.join(BACKUP_DIR, f)),
    )
    for old in backups[:-KEEP_BACKUPS]:
        try:
            os.remove(os.path.join(BACKUP_DIR, old))
        except OSError:
            pass
    return name


def save_html(data: bytes):
    """结构校验 + 备份 + 原子写回。返回 backup 文件名(无旧文件时为 None)。"""
    text = data.decode("utf-8")
    if not text.lstrip().startswith("<!DOCTYPE html>"):
        raise ValueError("内容不是完整网页(缺少 <!DOCTYPE html>)")
    for marker in ("var ETF_DATA", 'id="btnRefresh"', "</html>"):
        if marker not in text:
            raise ValueError(f"内容缺少必要标记: {marker}")
    with WRITE_LOCK:
        backup = make_backup()
        fd, tmp = tempfile.mkstemp(prefix=".pro_save_", suffix=".html", dir=os.path.dirname(os.path.abspath(TARGET)))
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if os.path.exists(TARGET):
                try:
                    shutil.copymode(TARGET, tmp)
                except OSError:
                    pass
            os.replace(tmp, TARGET)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
    return backup


class Handler(BaseHTTPRequestHandler):
    server_version = "RotationProLocal/1.0"

    def log_message(self, fmt, *args):  # 静默默认访问日志, 只打印关键动作
        pass

    def _send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        hostname = host.rsplit(":", 1)[0] if ":" in host else host
        return hostname in ("127.0.0.1", "localhost")

    def _origin_ok(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True  # 非浏览器客户端(如 curl/测试)不带 Origin
        p = urlparse(origin)
        if p.hostname not in ("127.0.0.1", "localhost"):
            return False
        return p.port == self.server.server_address[1]

    def do_GET(self):
        if not self._host_ok():
            self._send_json(403, {"ok": False, "error": "Host not allowed"})
            return
        path = unquote(urlparse(self.path).path)
        if path == "/api/ping":
            try:
                st = os.stat(TARGET)
                mtime = st.st_mtime
                size = st.st_size
            except OSError:
                mtime, size = 0, 0
            self._send_json(200, {"ok": True, "app": APP_ID, "version": 1,
                                  "file": os.path.basename(TARGET), "mtime": mtime, "bytes": size})
            return
        if path in ("/", "/index.html", "/" + os.path.basename(TARGET)):
            try:
                with open(TARGET, "rb") as f:
                    body = f.read()
            except OSError as e:
                self._send_json(500, {"ok": False, "error": f"无法读取文件: {e}"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        self._send_json(404, {"ok": False, "error": "Not found"})

    def do_OPTIONS(self):
        # 不返回任何 CORS 允许头: 跨站预检直接失败, 页面同源 POST 不受影响
        self.send_response(405)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if not self._host_ok():
            self._send_json(403, {"ok": False, "error": "Host not allowed"})
            return
        path = unquote(urlparse(self.path).path)
        if path != "/api/save":
            self._send_json(404, {"ok": False, "error": "Not found"})
            return
        # 先把请求体读完再校验/响应: 否则大文件上传会被提前关连接, 浏览器只看到网络错误
        try:
            n = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            n = 0
        if n > MAX_BODY:
            self._send_json(413, {"ok": False, "error": f"内容过大({n} 字节)"})
            return
        data = self.rfile.read(n) if n > 0 else b""
        # 自定义头: 浏览器跨站请求必须先过 CORS 预检, 而我们不放行预检;
        # 同时 Origin(若存在) 必须指向本服务自身。
        if self.headers.get("X-Rotation-Save") != "1":
            self._send_json(403, {"ok": False, "error": "缺少 X-Rotation-Save 头"})
            return
        if not self._origin_ok():
            self._send_json(403, {"ok": False, "error": "Origin not allowed"})
            return
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "text/html":
            self._send_json(415, {"ok": False, "error": "Content-Type 需为 text/html"})
            return
        if n <= 0:
            self._send_json(411, {"ok": False, "error": "缺少 Content-Length"})
            return
        if n < MIN_BODY:
            self._send_json(400, {"ok": False, "error": f"内容过小({n} 字节), 不是完整网页"})
            return
        try:
            backup = save_html(data)
        except ValueError as e:
            self._send_json(400, {"ok": False, "error": str(e)})
            return
        except Exception as e:  # 磁盘/权限错误
            self._send_json(500, {"ok": False, "error": f"写入失败: {e}"})
            return
        log(f"已写回 {os.path.basename(TARGET)} ({len(data)} 字节)" + (f", 旧文件备份: {backup}" if backup else ""))
        self._send_json(200, {"ok": True, "bytes": len(data), "backup": backup,
                              "savedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def ping_existing(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=0.6) as r:
            j = json.loads(r.read().decode("utf-8"))
            return j.get("app") == APP_ID
    except Exception:
        return False


def pick_port(start):
    """从 start 起找可用端口; 若该端口已运行本服务则返回 (port, already=True)。"""
    for p in range(start, start + 30):
        if ping_existing(p):
            return p, True
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", p))
            s.close()
            return p, False
        except OSError:
            continue
    raise SystemExit(f"端口 {start}~{start + 29} 均被占用, 请用 --port 指定其它端口")


def open_browser(kind, url):
    if kind == "none":
        return
    if kind == "safari":
        try:
            subprocess.Popen(["open", "-a", "Safari", url],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except Exception:
            pass
    try:
        webbrowser.open(url)
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser(description="ETF动量轮动回测Pro 本地服务(Safari 直接写回本地文件)")
    ap.add_argument("--port", type=int, default=8765, help="起始端口(默认 8765)")
    ap.add_argument("--open", choices=["safari", "default", "none"], default="none",
                    help="启动后打开的浏览器(默认不打开)")
    args = ap.parse_args()

    if not os.path.isfile(TARGET):
        raise SystemExit(f"找不到目标文件: {TARGET}\n请先运行 build_pro.py 生成单文件版。")
    port, already = pick_port(args.port)
    url = f"http://127.0.0.1:{port}/"
    if already:
        log(f"本地服务已在运行: {url}")
        open_browser(args.open, url)
        return

    srv = Server(("127.0.0.1", port), Handler)
    log(f"本地服务已启动: {url}")
    log(f"写回目标: {TARGET}")
    log("保持本窗口开启; 在页面点\"刷新数据\"后会直接写回该文件(旧文件自动备份到 .backup/)。按 Ctrl+C 停止。")
    open_browser(args.open, url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("已停止本地服务")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
