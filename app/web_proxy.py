#!/usr/bin/env python3
"""Same-origin reverse proxy and static WebUI server for v2rayn-fn."""

from __future__ import annotations

import http.client
import json
import mimetypes
import os
import signal
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from tun_manager import TunManager  # noqa: E402

HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}

STRIP_REQUEST_HEADERS = HOP_BY_HOP_HEADERS | {
    "host",
    "origin",
    "referer",
}

EXTRA_MIME_TYPES = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".wasm": "application/wasm",
    ".woff2": "font/woff2",
    ".png": "image/png",
    ".ico": "image/x-icon",
}

WEB_UPDATE_TARGETS = {"v2rayN.WebAPI", "v2rayN.Web"}
FNOS_WEB_UPDATE_REASON_KEY = "maintenance.webUpdateUnsupported"
FNOS_WEB_UPDATE_DETAIL = "v2rayN.WebAPI 在飞牛 OS 中由 .fpk 安装包托管，请通过安装新版 .fpk 升级。"

FALLBACK_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>v2rayN-FN</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; display: grid; place-items: center; min-height: 100vh; }
    .card { max-width: 520px; padding: 28px 32px; background: #1e293b; border: 1px solid #334155; border-radius: 14px; box-shadow: 0 12px 32px rgba(0,0,0,.35); }
    h1 { margin: 0 0 12px; font-size: 20px; color: #38bdf8; }
    p { margin: 8px 0; line-height: 1.6; color: #cbd5e1; font-size: 14px; }
    code { background: #0f172a; padding: 2px 6px; border-radius: 4px; color: #7dd3fc; }
  </style>
</head>
<body>
  <div class="card">
    <h1>v2rayN-FN 代理服务运行中</h1>
    <p>反向代理已就绪，但当前目录尚未包含 <code>v2rayN-WebUI</code> 静态构建产物（<code>app/webui/index.html</code>）。</p>
    <p>请使用 GitHub Actions 构建完整的 <code>.fpk</code> 安装包，或将 <code>v2rayN-WebUI</code> 的 <code>dist/</code> 目录复制到 <code>webui/</code> 后刷新页面。</p>
  </div>
</body>
</html>
"""

TUN_EMBEDDED_WIDGET = """
<style>
#v2fn-tun-root{position:fixed;right:16px;bottom:16px;z-index:9999;font-family:system-ui,-apple-system,sans-serif;color:#e2e8f0}
#v2fn-tun-bar{display:flex;align-items:center;gap:8px;padding:7px 12px;border-radius:999px;background:rgba(15,23,42,0.92);border:1px solid rgba(56,189,248,0.4);backdrop-filter:blur(8px);box-shadow:0 6px 20px rgba(0,0,0,0.35);font-size:13px}
#v2fn-tun-dot{width:8px;height:8px;border-radius:50%;background:#64748b;display:inline-block}
#v2fn-tun-dot.on{background:#34d399;box-shadow:0 0 8px #34d399}
#v2fn-tun-dot.off{background:#fbbf24}
#v2fn-tun-root button{border:0;border-radius:6px;padding:5px 10px;font-size:12px;font-weight:600;cursor:pointer}
#v2fn-tun-btn-toggle{background:#0ea5e9;color:#082f49}
#v2fn-tun-btn-toggle.stop{background:#ef4444;color:#fff}
#v2fn-tun-btn-detail{background:#1e293b;color:#cbd5e1;border:1px solid #334155}
#v2fn-tun-panel{display:none;position:absolute;right:0;bottom:46px;width:360px;max-width:calc(100vw - 32px);background:#111827;border:1px solid #334155;border-radius:12px;padding:14px;box-shadow:0 14px 36px rgba(0,0,0,0.5)}
#v2fn-tun-panel.open{display:block}
#v2fn-tun-panel h4{margin:0 0 10px;font-size:14px;color:#38bdf8;display:flex;justify-content:space-between;align-items:center}
#v2fn-tun-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:10px;font-size:12px}
#v2fn-tun-grid div{background:#0f172a;border:1px solid #1e293b;border-radius:6px;padding:6px 8px}
#v2fn-tun-grid span{display:block;color:#94a3b8;font-size:11px;margin-bottom:2px}
#v2fn-tun-form{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:10px;font-size:12px}
#v2fn-tun-form label{display:block;color:#94a3b8;font-size:11px;margin-bottom:3px}
#v2fn-tun-form input,#v2fn-tun-form select{width:100%;box-sizing:border-box;padding:5px 8px;border-radius:6px;border:1px solid #334155;background:#0f172a;color:#f8fafc;font-size:12px}
#v2fn-tun-msg{font-size:12px;margin-bottom:8px;display:none;padding:6px 8px;border-radius:6px}
#v2fn-tun-msg.show{display:block}
#v2fn-tun-msg.ok{background:rgba(16,185,129,0.15);color:#6ee7b7}
#v2fn-tun-msg.err{background:rgba(239,68,68,0.15);color:#fca5a5}
#v2fn-tun-log{background:#020617;border:1px solid #1e293b;border-radius:6px;padding:8px;font-size:11px;line-height:1.4;max-height:140px;overflow:auto;margin:0;white-space:pre-wrap;color:#cbd5e1}
</style>
<div id="v2fn-tun-root">
  <div id="v2fn-tun-panel">
    <h4><span>飞牛本机 TUN 桥接</span><button id="v2fn-tun-btn-refresh" style="background:#1e293b;color:#94a3b8">刷新</button></h4>
    <div id="v2fn-tun-grid">
      <div><span>TUN 状态</span><b id="v2fn-st-run">-</b></div>
      <div><span>虚拟网卡</span><b id="v2fn-st-if">-</b></div>
      <div><span>本地 SOCKS5</span><b id="v2fn-st-socks">-</b></div>
      <div><span>开机自启</span><b id="v2fn-st-auto">-</b></div>
    </div>
    <div id="v2fn-tun-form">
      <div><label>SOCKS5 端口</label><input id="v2fn-in-port" type="number" min="1" max="65535" value="10808"/></div>
      <div><label>网络栈</label><select id="v2fn-in-stack"><option value="mixed">mixed</option><option value="system">system</option><option value="gvisor">gvisor</option></select></div>
      <div style="grid-column:1 / -1"><label>分流模式</label><select id="v2fn-in-bypass-cn"><option value="true">绕过中国大陆（推荐）</option><option value="false">全局代理</option></select></div>
    </div>
    <div id="v2fn-tun-msg"></div>
    <pre id="v2fn-tun-log">加载中...</pre>
  </div>
  <div id="v2fn-tun-bar">
    <span id="v2fn-tun-dot"></span>
    <span id="v2fn-tun-label">TUN: 检测中</span>
    <button id="v2fn-tun-btn-toggle">开启</button>
    <button id="v2fn-tun-btn-detail">详情</button>
  </div>
</div>
<script>
(function(){
  var running = false;
  var dot = document.getElementById('v2fn-tun-dot');
  var lbl = document.getElementById('v2fn-tun-label');
  var btnT = document.getElementById('v2fn-tun-btn-toggle');
  var btnD = document.getElementById('v2fn-tun-btn-detail');
  var btnR = document.getElementById('v2fn-tun-btn-refresh');
  var panel = document.getElementById('v2fn-tun-panel');
  var msg = document.getElementById('v2fn-tun-msg');
  function setMsg(text, err){
    msg.textContent = text;
    msg.className = 'show ' + (err ? 'err' : 'ok');
  }
  async function refresh(){
    try{
      var r = await fetch('/_fn/api/tun/status', {cache:'no-store'});
      var d = await r.json();
      running = !!d.running;
      dot.className = running ? 'on' : 'off';
      lbl.textContent = running ? 'TUN 运行中' : 'TUN 未开启';
      btnT.textContent = running ? '关闭 TUN' : '开启 TUN';
      btnT.className = running ? 'stop' : '';
      document.getElementById('v2fn-st-run').textContent = running ? ('PID ' + d.pid) : '未运行';
      document.getElementById('v2fn-st-if').textContent = d.interface_name + (d.interface_exists ? ' UP' : ' DOWN');
      document.getElementById('v2fn-st-socks').textContent = '127.0.0.1:' + d.socks_port + (d.socks_reachable ? ' 已通' : ' 未监听');
      document.getElementById('v2fn-st-auto').textContent = d.enabled ? '已开启' : '未开启';
      document.getElementById('v2fn-in-port').value = d.socks_port || 10808;
      document.getElementById('v2fn-in-stack').value = d.stack || 'mixed';
      document.getElementById('v2fn-in-bypass-cn').value = d.bypass_cn === false ? 'false' : 'true';
      document.getElementById('v2fn-tun-log').textContent = d.log_tail || '(暂无日志)';
    }catch(e){
      lbl.textContent = 'TUN 状态异常';
    }
  }
  btnD.onclick = function(){ panel.classList.toggle('open'); if(panel.classList.contains('open')) refresh(); };
  btnR.onclick = refresh;
  btnT.onclick = async function(){
    btnT.disabled = true;
    var act = running ? 'stop' : 'start';
    var body = act === 'start' ? {
      socks_port: parseInt(document.getElementById('v2fn-in-port').value || '10808', 10),
      stack: document.getElementById('v2fn-in-stack').value,
      bypass_cn: document.getElementById('v2fn-in-bypass-cn').value !== 'false'
    } : {};
    try{
      var r = await fetch('/_fn/api/tun/' + act, {
        method:'POST',
        headers:{'Content-Type':'application/json'},
        body: JSON.stringify(body)
      });
      var d = await r.json();
      setMsg(d.message || (d.ok ? '操作成功' : '操作失败'), !r.ok || !d.ok);
      if(!r.ok || !d.ok) panel.classList.add('open');
      await refresh();
    }catch(e){
      setMsg('请求失败: ' + e, true);
      panel.classList.add('open');
    }finally{
      btnT.disabled = false;
    }
  };
  refresh();
  setInterval(refresh, 15000);
})();
</script>
"""

TUN_PANEL_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>v2rayN-FN TUN 桥接控制</title>
  <style>
    :root { color-scheme: dark; }
    body { font-family: system-ui, -apple-system, sans-serif; background: #0b1120; color: #e2e8f0; margin: 0; padding: 24px 16px; }
    .wrap { max-width: 720px; margin: 0 auto; }
    .top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 18px; }
    .top h1 { margin: 0; font-size: 20px; color: #38bdf8; }
    .back { color: #94a3b8; text-decoration: none; font-size: 14px; padding: 6px 12px; border: 1px solid #334155; border-radius: 8px; }
    .back:hover { color: #e2e8f0; border-color: #475569; }
    .card { background: #111827; border: 1px solid #1f2937; border-radius: 12px; padding: 18px 20px; margin-bottom: 16px; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; }
    .stat { background: #0f172a; border: 1px solid #1e293b; border-radius: 8px; padding: 10px 12px; }
    .stat .k { font-size: 12px; color: #94a3b8; margin-bottom: 4px; }
    .stat .v { font-size: 15px; font-weight: 600; }
    .ok { color: #34d399; }
    .bad { color: #f87171; }
    .warn { color: #fbbf24; }
    label { display: block; font-size: 13px; color: #cbd5e1; margin: 12px 0 6px; }
    input, select { width: 100%; box-sizing: border-box; padding: 9px 12px; border-radius: 8px; border: 1px solid #334155; background: #0f172a; color: #f8fafc; font-size: 14px; }
    .row { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    .actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 16px; }
    button { border: 0; border-radius: 8px; padding: 10px 18px; font-size: 14px; font-weight: 600; cursor: pointer; }
    .btn-start { background: #0ea5e9; color: #082f49; }
    .btn-stop { background: #ef4444; color: #fff; }
    .btn-refresh { background: #1e293b; color: #e2e8f0; border: 1px solid #334155; }
    .msg { margin-top: 12px; padding: 10px 12px; border-radius: 8px; font-size: 13px; white-space: pre-wrap; display: none; }
    .msg.show { display: block; }
    .msg.ok { background: rgba(16,185,129,0.12); border: 1px solid rgba(52,211,153,0.4); color: #6ee7b7; }
    .msg.err { background: rgba(239,68,68,0.12); border: 1px solid rgba(248,113,113,0.4); color: #fca5a5; }
    pre { background: #020617; border: 1px solid #1e293b; border-radius: 8px; padding: 12px; font-size: 12px; line-height: 1.5; max-height: 240px; overflow: auto; color: #cbd5e1; margin: 8px 0 0; }
    .hint { font-size: 12px; color: #94a3b8; line-height: 1.6; margin-top: 8px; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="top">
      <h1>v2rayN-FN 本机 TUN 桥接</h1>
      <a class="back" href="/">返回 v2rayN WebUI</a>
    </div>

    <div class="card">
      <div class="grid">
        <div class="stat"><div class="k">TUN 状态</div><div class="v" id="st-running">检测中...</div></div>
        <div class="stat"><div class="k">虚拟网卡</div><div class="v" id="st-iface">-</div></div>
        <div class="stat"><div class="k">本地 SOCKS5</div><div class="v" id="st-socks">-</div></div>
        <div class="stat"><div class="k">开机自启</div><div class="v" id="st-autostart">-</div></div>
      </div>
      <div class="hint">说明：TUN 桥接使用内置 <code>sing-box</code> 仅接管飞牛本机 IPv4 流量，默认通过本地规则集（<code>geoip-cn</code> / <code>geosite-cn</code>）就地直连中国大陆流量，并自动放行私网网段（192.168/10/172.16）防止后台或 SSH 失联。</div>
    </div>

    <div class="card">
      <div class="row">
        <div>
          <label for="socks-port">v2rayN 本地 SOCKS5 端口</label>
          <input id="socks-port" type="number" min="1" max="65535" value="10808" />
        </div>
        <div>
          <label for="tun-stack">TUN 网络栈</label>
          <select id="tun-stack">
            <option value="mixed">mixed（推荐）</option>
            <option value="system">system</option>
            <option value="gvisor">gvisor</option>
          </select>
        </div>
      </div>
      <div>
        <label for="tun-bypass-cn">分流模式</label>
        <select id="tun-bypass-cn">
          <option value="true">绕过中国大陆（推荐，国内流量直接出站）</option>
          <option value="false">全局代理（所有公网 IPv4 转发至 v2rayN）</option>
        </select>
      </div>
      <div class="actions">
        <button class="btn-start" onclick="toggleTun('start')">开启 TUN</button>
        <button class="btn-stop" onclick="toggleTun('stop')">关闭 TUN</button>
        <button class="btn-refresh" onclick="loadStatus()">刷新状态</button>
      </div>
      <div id="msg" class="msg"></div>
    </div>

    <div class="card">
      <div style="font-size:13px;color:#94a3b8;">sing-box TUN 运行日志 (最近 30 行)</div>
      <pre id="log-tail">加载中...</pre>
    </div>
  </div>
  <script>
    function showMsg(text, isErr) {
      const el = document.getElementById('msg');
      el.textContent = text;
      el.className = 'msg show ' + (isErr ? 'err' : 'ok');
    }

    async function loadStatus() {
      try {
        const res = await fetch('/_fn/api/tun/status', { cache: 'no-store' });
        const d = await res.json();
        const runEl = document.getElementById('st-running');
        runEl.textContent = d.running ? ('运行中 (PID ' + d.pid + ')') : '未运行';
        runEl.className = 'v ' + (d.running ? 'ok' : 'warn');

        const ifEl = document.getElementById('st-iface');
        ifEl.textContent = d.interface_name + (d.interface_exists ? ' (UP)' : ' (DOWN)');
        ifEl.className = 'v ' + (d.interface_exists ? 'ok' : 'warn');

        const skEl = document.getElementById('st-socks');
        skEl.textContent = '127.0.0.1:' + d.socks_port + (d.socks_reachable ? ' (已通)' : ' (未监听)');
        skEl.className = 'v ' + (d.socks_reachable ? 'ok' : 'bad');

        document.getElementById('st-autostart').textContent = d.enabled ? '已开启' : '未开启';
        document.getElementById('socks-port').value = d.socks_port || 10808;
        document.getElementById('tun-stack').value = d.stack || 'mixed';
        document.getElementById('tun-bypass-cn').value = d.bypass_cn === false ? 'false' : 'true';
        document.getElementById('log-tail').textContent = d.log_tail || '(暂无日志)';
      } catch (e) {
        showMsg('获取状态失败: ' + e, true);
      }
    }

    async function toggleTun(action) {
      const body = action === 'start' ? {
        socks_port: parseInt(document.getElementById('socks-port').value || '10808', 10),
        stack: document.getElementById('tun-stack').value,
        bypass_cn: document.getElementById('tun-bypass-cn').value !== 'false'
      } : {};
      try {
        const res = await fetch('/_fn/api/tun/' + action, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body)
        });
        const d = await res.json();
        showMsg(d.message || (d.ok ? '操作成功' : '操作失败'), !res.ok || !d.ok);
        await loadStatus();
      } catch (e) {
        showMsg('请求失败: ' + e, true);
      }
    }

    loadStatus();
  </script>
</body>
</html>
"""


def guess_content_type(file_path: Path) -> str:
    ext = file_path.suffix.lower()
    if ext in EXTRA_MIME_TYPES:
        return EXTRA_MIME_TYPES[ext]
    mime, _ = mimetypes.guess_type(str(file_path))
    return mime or "application/octet-stream"


class ProxyConfig:
    def __init__(
        self,
        web_host: str,
        web_port: int,
        api_host: str,
        api_port: int,
        webui_dir: Path,
        api_key: str = "",
        tun_manager: TunManager | None = None,
    ) -> None:
        self.web_host = web_host
        self.web_port = web_port
        self.api_host = api_host
        self.api_port = api_port
        self.webui_dir = webui_dir.resolve()
        self.api_key = api_key
        self.tun_manager = tun_manager or TunManager()
        self._token_lock = threading.Lock()
        self._cached_token: str | None = None
        self._token_expires_at: float = 0.0

    def invalidate_auto_login_token(self, expected_token: str | None = None) -> None:
        with self._token_lock:
            if expected_token is None or self._cached_token == expected_token:
                self._cached_token = None
                self._token_expires_at = 0.0

    def get_auto_login_token(self, force_refresh: bool = False) -> str | None:
        if not self.api_key:
            return None
        with self._token_lock:
            now = time.monotonic()
            if not force_refresh and self._cached_token and now < self._token_expires_at:
                return self._cached_token

            conn = http.client.HTTPConnection(self.api_host, self.api_port, timeout=3)
            try:
                body = json.dumps({"key": self.api_key}).encode("utf-8")
                conn.request(
                    "POST",
                    "/api/auth/login",
                    body=body,
                    headers={
                        "Host": f"{self.api_host}:{self.api_port}",
                        "Content-Type": "application/json",
                        "Content-Length": str(len(body)),
                        "Connection": "close",
                    },
                )
                resp = conn.getresponse()
                raw = resp.read()
                if resp.status != 200:
                    self._cached_token = None
                    self._token_expires_at = 0.0
                    return None
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
                token = None
                if isinstance(parsed, dict):
                    data = parsed.get("data")
                    if isinstance(data, dict):
                        token = data.get("token") or data.get("sessionToken")
                    if not token:
                        token = parsed.get("token") or parsed.get("sessionToken")
                if isinstance(token, str) and token:
                    self._cached_token = token
                    self._token_expires_at = now + 300.0
                    return token
                self._cached_token = None
                self._token_expires_at = 0.0
                return None
            except (OSError, ValueError):
                self._cached_token = None
                self._token_expires_at = 0.0
                return None
            finally:
                conn.close()


class V2raynProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    config: ProxyConfig

    def log_message(self, format: str, *args: object) -> None:
        sys.stderr.write(f"[web_proxy] {self.address_string()} - {format % args}\n")

    def _send_json(self, status: int, payload: dict[str, object], head_only: bool = False) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _is_api_path(self, raw_path: str) -> bool:
        path = urllib.parse.urlsplit(raw_path).path
        return path == "/api" or path.startswith("/api/")

    def _read_json_body(self) -> dict[str, object]:
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return {}
        try:
            length = max(0, int(raw_len))
        except ValueError:
            return {}
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}

    def _handle_tun_route(self, path: str) -> bool:
        if path == "/_fn/tun" and self.command in ("GET", "HEAD"):
            body = TUN_PANEL_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return True

        if path == "/_fn/api/tun/status" and self.command in ("GET", "HEAD"):
            self._send_json(
                200,
                self.config.tun_manager.status(),
                head_only=(self.command == "HEAD"),
            )
            return True

        if path == "/_fn/api/tun/start" and self.command == "POST":
            payload = self._read_json_body()
            raw_bypass_cn = payload.get("bypass_cn")
            bypass_cn = bool(raw_bypass_cn) if raw_bypass_cn is not None else None
            ok, msg = self.config.tun_manager.start(
                socks_port=payload.get("socks_port"),  # type: ignore[arg-type]
                stack=payload.get("stack"),  # type: ignore[arg-type]
                bypass_cn=bypass_cn,
                persist=True,
            )
            self._send_json(
                200 if ok else 400,
                {"ok": ok, "message": msg, "status": self.config.tun_manager.status()},
            )
            return True

        if path == "/_fn/api/tun/stop" and self.command == "POST":
            _ = self._read_json_body()
            ok, msg = self.config.tun_manager.stop(persist=True)
            self._send_json(
                200,
                {"ok": ok, "message": msg, "status": self.config.tun_manager.status()},
            )
            return True

        return False

    def _handle_request(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/_fn/health" and self.command in ("GET", "HEAD"):
            self._send_json(
                200,
                {"status": "ok", "proxy": "v2rayn-fn"},
                head_only=(self.command == "HEAD"),
            )
            return

        if parsed.path == "/_fn/api/session" and self.command in ("GET", "HEAD"):
            token = self.config.get_auto_login_token()
            self._send_json(
                200,
                {"ok": bool(token), "token": token},
                head_only=(self.command == "HEAD"),
            )
            return

        if parsed.path.startswith("/_fn/"):
            if self._handle_tun_route(parsed.path):
                return

        if self._is_api_path(self.path):
            self._proxy_api()
            return

        if self.command in ("GET", "HEAD"):
            self._serve_static(parsed.path, head_only=(self.command == "HEAD"))
            return

        self._send_json(405, {"error": "method_not_allowed"})

    def do_GET(self) -> None:
        self._handle_request()

    def do_HEAD(self) -> None:
        self._handle_request()

    def do_POST(self) -> None:
        self._handle_request()

    def do_PUT(self) -> None:
        self._handle_request()

    def do_PATCH(self) -> None:
        self._handle_request()

    def do_DELETE(self) -> None:
        self._handle_request()

    def do_OPTIONS(self) -> None:
        self._handle_request()

    def _serve_static(self, req_path: str, head_only: bool = False) -> None:
        webui_dir = self.config.webui_dir
        clean_rel = urllib.parse.unquote(req_path).lstrip("/")
        target = (webui_dir / clean_rel).resolve() if clean_rel else (webui_dir / "index.html").resolve()

        # Prevent path traversal outside WEBUI_DIR
        try:
            in_root = os.path.commonpath([str(webui_dir), str(target)]) == str(webui_dir)
        except ValueError:
            in_root = False

        if not in_root:
            self._send_json(403, {"error": "forbidden"}, head_only=head_only)
            return

        if target.is_dir():
            target = target / "index.html"

        if not target.is_file():
            fallback_index = webui_dir / "index.html"
            if fallback_index.is_file():
                target = fallback_index
            else:
                body = FALLBACK_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if not head_only:
                    self.wfile.write(body)
                return

        data = target.read_bytes()
        content_type = guess_content_type(target)
        if target.name == "index.html":
            text = data.decode("utf-8", errors="replace")
            token = self.config.get_auto_login_token()
            if "v2rayn-api-session:" not in text:
                if token:
                    auto_login_script = (
                        "<script>(function(){try{"
                        'localStorage.removeItem("v2rayn-api-endpoint");'
                        f'localStorage.setItem("v2rayn-api-session:"+encodeURIComponent(location.origin),{json.dumps(token)});'
                        "}catch(e){}})();</script>"
                    )
                else:
                    auto_login_script = (
                        "<script>(function(){try{"
                        'localStorage.removeItem("v2rayn-api-endpoint");'
                        'var key="v2rayn-api-session:"+encodeURIComponent(location.origin);'
                        "var tries=0;"
                        "function poll(){"
                        "tries+=1;"
                        'fetch("/_fn/api/session",{cache:"no-store"})'
                        ".then(function(r){return r.ok?r.json():null;})"
                        ".then(function(d){"
                        "if(d&&d.token){localStorage.setItem(key,d.token);location.reload();return;}"
                        "if(tries<15)setTimeout(poll,1500);"
                        "})"
                        ".catch(function(){if(tries<15)setTimeout(poll,1500);});"
                        "}"
                        "if(!localStorage.getItem(key))setTimeout(poll,1500);"
                        "}catch(e){}})();</script>"
                    )
                if "</head>" in text:
                    text = text.replace("</head>", f"{auto_login_script}</head>", 1)
                elif "<body>" in text:
                    text = text.replace("<body>", f"<body>{auto_login_script}", 1)
                else:
                    text = auto_login_script + text
            if "</body>" in text and "v2fn-tun-root" not in text:
                text = text.replace("</body>", f"{TUN_EMBEDDED_WIDGET}</body>", 1)
            data = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if target.name == "index.html":
            self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _send_upstream_request(
        self,
        req_body: bytes | None,
        forward_headers: dict[str, str],
    ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        conn = http.client.HTTPConnection(self.config.api_host, self.config.api_port, timeout=60)
        try:
            conn.request(self.command, self.path, body=req_body, headers=forward_headers)
            resp = conn.getresponse()
            return conn, resp
        except Exception:
            conn.close()
            raise

    def _internal_api_json(
        self,
        method: str,
        path: str,
        auth_header: str | None,
        payload: dict[str, object] | None = None,
    ) -> tuple[int, dict[str, object] | None]:
        headers: dict[str, str] = {
            "Host": f"{self.config.api_host}:{self.config.api_port}",
            "Connection": "close",
        }
        if auth_header:
            headers["Authorization"] = auth_header
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body))
        conn = http.client.HTTPConnection(self.config.api_host, self.config.api_port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            parsed = json.loads(raw.decode("utf-8")) if raw else None
            return resp.status, (parsed if isinstance(parsed, dict) else None)
        finally:
            conn.close()

    def _ensure_web_update_unselected(self, auth_header: str | None) -> None:
        try:
            effective_auth = auth_header
            if not effective_auth and self.config.api_key:
                tok = self.config.get_auto_login_token()
                if tok:
                    effective_auth = f"Bearer {tok}"

            status, web_payload = self._internal_api_json("GET", "/api/web-updates", effective_auth)
            if status != 200 or not web_payload:
                return
            web_data = web_payload.get("data")
            if not isinstance(web_data, dict) or not web_data.get("selected"):
                return

            status, core_payload = self._internal_api_json("GET", "/api/core-updates", effective_auth)
            if status != 200 or not core_payload:
                return
            core_data = core_payload.get("data")
            if not isinstance(core_data, dict):
                return

            selected: list[str] = []
            targets = core_data.get("targets")
            if isinstance(targets, list):
                for item in targets:
                    if isinstance(item, dict) and item.get("selected"):
                        core_type = item.get("coreType")
                        if isinstance(core_type, str) and core_type not in WEB_UPDATE_TARGETS:
                            selected.append(core_type)
            if core_data.get("geoFilesSelected"):
                selected.append("GeoFiles")

            pre_release_list: list[str] = []
            raw_pre = core_data.get("checkPreReleaseCoreTypes")
            if isinstance(raw_pre, list):
                pre_release_list = [
                    x for x in raw_pre if isinstance(x, str) and x not in WEB_UPDATE_TARGETS
                ]

            self._internal_api_json(
                "PUT",
                "/api/core-updates/settings",
                effective_auth,
                payload={
                    "selectedCoreTypes": selected,
                    "checkPreReleaseCoreTypes": pre_release_list,
                    "preRelease": False,
                    "useProxy": bool(core_data.get("useProxy", True)),
                },
            )
        except (OSError, ValueError, http.client.HTTPException):
            return

    @staticmethod
    def _filter_update_settings_body(req_body: bytes | None) -> bytes | None:
        if not req_body:
            return req_body
        try:
            parsed = json.loads(req_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return req_body
        if not isinstance(parsed, dict):
            return req_body

        selected = parsed.get("selectedCoreTypes")
        if isinstance(selected, list):
            parsed["selectedCoreTypes"] = [
                item for item in selected if not (isinstance(item, str) and item in WEB_UPDATE_TARGETS)
            ]
        pre_list = parsed.get("checkPreReleaseCoreTypes")
        if isinstance(pre_list, list):
            parsed["checkPreReleaseCoreTypes"] = [
                item for item in pre_list if not (isinstance(item, str) and item in WEB_UPDATE_TARGETS)
            ]
        parsed["preRelease"] = False
        return json.dumps(parsed, ensure_ascii=False).encode("utf-8")

    @staticmethod
    def _rewrite_update_response(api_path: str, status: int, content_type: str, body: bytes) -> bytes:
        if status != 200 or not body or "json" not in content_type.lower():
            return body
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return body
        if not isinstance(parsed, dict):
            return body

        if api_path == "/api/web-updates":
            data = parsed.get("data")
            if isinstance(data, dict):
                data["deployment"] = "fnos-fpk"
                data["isSupported"] = False
                data["canCheck"] = False
                data["canInstall"] = False
                data["selected"] = False
                data["installReasonKey"] = FNOS_WEB_UPDATE_REASON_KEY
                data["latestVersion"] = None
                return json.dumps(parsed, ensure_ascii=False).encode("utf-8")

        if api_path == "/api/core-updates/progress":
            data = parsed.get("data")
            if isinstance(data, list):
                parsed["data"] = [
                    item
                    for item in data
                    if not (isinstance(item, dict) and item.get("coreType") in WEB_UPDATE_TARGETS)
                ]
                return json.dumps(parsed, ensure_ascii=False).encode("utf-8")

        return body

    def _proxy_api(self) -> None:
        content_length = 0
        raw_len = self.headers.get("Content-Length")
        if raw_len:
            try:
                content_length = max(0, int(raw_len))
            except ValueError:
                self._send_json(400, {"error": "invalid_content_length"})
                return

        req_body = self.rfile.read(content_length) if content_length > 0 else None

        api_path = urllib.parse.urlsplit(self.path).path.rstrip("/")

        if api_path == "/api/web-updates/check" and self.command in ("GET", "HEAD"):
            self._send_json(
                200,
                {
                    "success": False,
                    "code": "web_update_install_unsupported",
                    "messageKey": FNOS_WEB_UPDATE_REASON_KEY,
                    "data": {
                        "updateAvailable": False,
                        "canInstall": False,
                        "installReasonKey": FNOS_WEB_UPDATE_REASON_KEY,
                        "detail": FNOS_WEB_UPDATE_DETAIL,
                    },
                },
                head_only=(self.command == "HEAD"),
            )
            return

        if api_path == "/api/web-updates/update" and self.command == "POST":
            self._send_json(
                409,
                {
                    "success": False,
                    "code": "web_update_install_unsupported",
                    "messageKey": FNOS_WEB_UPDATE_REASON_KEY,
                    "data": None,
                },
            )
            return

        is_public_or_auth = api_path in ("/api/auth/login", "/api/setup", "/api/setup/status", "/api/health")
        is_logout = api_path == "/api/auth/logout"
        is_sse_path = api_path == "/api/events"

        forward_headers: dict[str, str] = {}
        has_auth = False
        used_auth_token: str | None = None
        for key, value in self.headers.items():
            low = key.lower()
            if low in STRIP_REQUEST_HEADERS:
                continue
            if low == "authorization":
                has_auth = True
                if value.lower().startswith("bearer "):
                    used_auth_token = value[7:].strip() or None
            forward_headers[key] = value
        forward_headers["Host"] = f"{self.config.api_host}:{self.config.api_port}"
        forward_headers["Connection"] = "close"

        can_auto_auth = bool(
            self.config.api_key and not is_public_or_auth and not is_logout and not is_sse_path
        )
        if can_auto_auth and not has_auth:
            token = self.config.get_auto_login_token()
            if token:
                forward_headers["Authorization"] = f"Bearer {token}"
                used_auth_token = token

        if api_path == "/api/core-updates/settings" and self.command == "PUT":
            filtered_body = self._filter_update_settings_body(req_body)
            if filtered_body is not req_body and filtered_body is not None:
                req_body = filtered_body
                forward_headers = {
                    k: v for k, v in forward_headers.items() if k.lower() != "content-length"
                }
                forward_headers["Content-Length"] = str(len(req_body))

        if api_path == "/api/core-updates/batch" and self.command == "POST":
            auth_val = next(
                (v for k, v in forward_headers.items() if k.lower() == "authorization"),
                None,
            )
            self._ensure_web_update_unselected(auth_val)

        if is_logout:
            self.config.invalidate_auto_login_token()

        try:
            conn, resp = self._send_upstream_request(req_body, forward_headers)
        except (ConnectionRefusedError, TimeoutError, OSError):
            self.config.invalidate_auto_login_token()
            self._send_json(
                503,
                {
                    "error": "backend_starting",
                    "message": "v2rayN.WebAPI is starting, please retry shortly",
                },
                head_only=(self.command == "HEAD"),
            )
            return

        if resp.status == 401 and can_auto_auth:
            try:
                resp.read()
            except (OSError, http.client.HTTPException):
                pass
            conn.close()
            self.config.invalidate_auto_login_token(used_auth_token)
            new_token = self.config.get_auto_login_token(force_refresh=True)
            if new_token:
                retry_headers = {
                    k: v for k, v in forward_headers.items() if k.lower() != "authorization"
                }
                retry_headers["Authorization"] = f"Bearer {new_token}"
                try:
                    conn, resp = self._send_upstream_request(req_body, retry_headers)
                except (ConnectionRefusedError, TimeoutError, OSError):
                    self.config.invalidate_auto_login_token()
                    self._send_json(
                        503,
                        {
                            "error": "backend_starting",
                            "message": "v2rayN.WebAPI is starting, please retry shortly",
                        },
                        head_only=(self.command == "HEAD"),
                    )
                    return
            else:
                self._send_json(
                    401,
                    {"error": "unauthorized", "message": "failed to refresh auto-login session"},
                    head_only=(self.command == "HEAD"),
                )
                return

        try:
            resp_ct = resp.getheader("Content-Type") or ""
            is_sse = (
                "text/event-stream" in resp_ct.lower()
                or is_sse_path
            )

            if is_sse:
                if conn.sock is not None:
                    conn.sock.settimeout(None)
                self.send_response(resp.status, resp.reason)
                for key, value in resp.getheaders():
                    if key.lower() in HOP_BY_HOP_HEADERS or key.lower() == "content-length":
                        continue
                    self.send_header(key, value)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.flush()
                self.close_connection = True

                while True:
                    chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(1)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            else:
                body = resp.read()
                if api_path in ("/api/web-updates", "/api/core-updates/progress") and self.command == "GET":
                    body = self._rewrite_update_response(api_path, resp.status, resp_ct, body)
                self.send_response(resp.status, resp.reason)
                for key, value in resp.getheaders():
                    if key.lower() in HOP_BY_HOP_HEADERS or key.lower() == "content-length":
                        continue
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD" and body:
                    self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        finally:
            conn.close()


def create_server(config: ProxyConfig) -> ThreadingHTTPServer:
    class ConfiguredHandler(V2raynProxyHandler):
        pass

    ConfiguredHandler.config = config

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    return ReusableThreadingHTTPServer((config.web_host, config.web_port), ConfiguredHandler)


def main() -> int:
    default_webui = Path(__file__).resolve().parent / "webui"
    config = ProxyConfig(
        web_host=os.environ.get("WEB_HOST", "0.0.0.0"),
        web_port=int(os.environ.get("WEB_PORT", "15080")),
        api_host=os.environ.get("API_HOST", "127.0.0.1"),
        api_port=int(os.environ.get("API_PORT", "5080")),
        webui_dir=Path(os.environ.get("WEBUI_DIR", str(default_webui))),
        api_key=os.environ.get("V2RAYN_WEB_API_KEY", ""),
    )
    server = create_server(config)

    def _shutdown(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    sys.stderr.write(
        f"[web_proxy] listening on http://{config.web_host}:{config.web_port} "
        f"-> api http://{config.api_host}:{config.api_port}, webui={config.webui_dir}\n"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
