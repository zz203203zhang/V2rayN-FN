#!/usr/bin/env python3
"""Validate v2rayn-fn package structure, LF line endings, and live web_proxy.py behavior."""

from __future__ import annotations

import http.client
import json
import py_compile
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def assert_lf_only(paths: list[Path]) -> None:
    bad = [str(p.relative_to(ROOT)) for p in paths if b"\r" in p.read_bytes()]
    if bad:
        raise AssertionError(f"CRLF line endings detected in: {', '.join(bad)}")


def parse_manifest(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        result[k.strip()] = v.strip()
    return result


def check_png(path: Path, expected_size: int) -> None:
    if not path.is_file():
        raise AssertionError(f"Missing PNG file: {path}")
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise AssertionError(f"Invalid PNG signature: {path}")
    w, h = struct.unpack(">II", data[16:24])
    if w != expected_size or h != expected_size:
        raise AssertionError(f"Unexpected PNG dimensions for {path}: {w}x{h}, expected {expected_size}x{expected_size}")


def get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def run_proxy_smoke_test() -> None:
    sys.path.insert(0, str(ROOT / "app"))
    import tun_manager  # noqa: E402
    import web_proxy  # noqa: E402

    # Unit test TunManager.build_singbox_config
    with tempfile.TemporaryDirectory() as tm_dir:
        tm_root = Path(tm_dir)
        mgr = tun_manager.TunManager(
            appdest=tm_root / "app",
            pkgetc=tm_root / "etc",
            pkgvar=tm_root / "var",
        )
        sb_cfg = mgr.build_singbox_config(mgr.load_config())
        assert sb_cfg["inbounds"][0]["interface_name"] == "v2fn_tun0"
        assert sb_cfg["inbounds"][0]["address"] == ["198.18.0.1/30"]
        assert sb_cfg["inbounds"][0]["mtu"] == 1500
        assert "192.168.0.0/16" in sb_cfg["inbounds"][0]["route_exclude_address"]
        assert "fc00::/7" not in sb_cfg["inbounds"][0]["route_exclude_address"]
        assert sb_cfg["outbounds"][0]["server_port"] == 10808
        assert sb_cfg["route"]["rules"][0] == {"action": "sniff", "sniffer": ["http", "tls", "quic"]}
        assert any("xray" in r.get("process_name", []) for r in sb_cfg["route"]["rules"])
        assert any("appcenter" in r.get("process_name", []) for r in sb_cfg["route"]["rules"])
        assert any("fnnas.com" in r.get("domain_suffix", []) for r in sb_cfg["route"]["rules"])

        sb_cfg_no_proc = mgr.build_singbox_config(
            mgr.load_config(),
            default_interface="eth0",
            default_ipv4="192.168.50.5",
            use_process_bypass=False,
        )
        assert not any("process_name" in r for r in sb_cfg_no_proc["route"]["rules"])

        # Verify local .srs CN rule-set generation for bypass_cn=True vs False
        srs_dir = tm_root / "var" / "data" / "v2rayN" / "bin" / "srss"
        srs_dir.mkdir(parents=True, exist_ok=True)
        for fname in ("geoip-cn.srs", "geosite-cn.srs", "geosite-geolocation-cn.srs"):
            (srs_dir / fname).write_bytes(b"srs")
        sb_cfg_cn = mgr.build_singbox_config(mgr.load_config())
        assert [rs["tag"] for rs in sb_cfg_cn["route"]["rule_set"]] == [
            "geoip-cn",
            "geosite-cn",
            "geosite-geolocation-cn",
        ]
        assert any(
            r.get("rule_set") == ["geoip-cn", "geosite-cn", "geosite-geolocation-cn"]
            and r.get("outbound") == "direct"
            for r in sb_cfg_cn["route"]["rules"]
        )
        cfg_global = mgr.load_config()
        cfg_global["bypass_cn"] = False
        sb_cfg_global = mgr.build_singbox_config(cfg_global)
        assert "rule_set" not in sb_cfg_global["route"]

        # Validate against bundled sing-box binary when present
        real_singbox = ROOT / "app" / "server" / "bin" / "sing_box" / "sing-box"
        real_srss = ROOT / "app" / "server" / "bin" / "srss"
        if real_singbox.is_file() and real_srss.is_dir():
            import subprocess
            real_mgr = tun_manager.TunManager(
                appdest=ROOT / "app",
                pkgetc=tm_root / "real_etc",
                pkgvar=tm_root / "real_var",
            )
            real_cfg = real_mgr.build_singbox_config(
                real_mgr.load_config(),
                default_interface="eth0",
                default_ipv4="192.168.50.5",
                use_process_bypass=False,
            )
            real_cfg_path = tm_root / "real-tun-singbox.json"
            real_cfg_path.write_text(json.dumps(real_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            chk = subprocess.run(
                [str(real_singbox), "check", "-c", str(real_cfg_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert chk.returncode == 0, f"sing-box check failed: {chk.stderr or chk.stdout}"

        sb_cfg_nic = mgr.build_singbox_config(
            mgr.load_config(),
            default_interface="bond1-ovs",
            default_ipv4="192.168.50.5",
        )
        assert sb_cfg_nic["outbounds"][1]["inet4_bind_address"] == "192.168.50.5"
        assert "bind_interface" not in sb_cfg_nic["outbounds"][1]
        assert sb_cfg_nic["outbounds"][1]["routing_mark"] == 255
        assert sb_cfg_nic["route"]["default_mark"] == 255
        assert sb_cfg_nic["route"]["auto_detect_interface"] is False

        # Ensure failed start does not persist enabled=True
        unused_port = get_free_port()
        ok, _ = mgr.start(socks_port=unused_port, persist=True)
        assert ok is False
        assert mgr.load_config()["enabled"] is False

    token_state = {"gen": 0, "current": ""}
    update_state = {
        "web_selected": True,
        "web_update_hit": False,
        "last_settings": None,
        "web_selected_at_batch": None,
    }

    class MockBackendHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            if self.path == "/api/health":
                body = b'{"status":"healthy"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/api/web-updates":
                body = json.dumps(
                    {
                        "success": True,
                        "data": {
                            "name": "v2rayN.WebAPI",
                            "version": "0.2.9",
                            "deployment": "native-writable",
                            "isSupported": True,
                            "canCheck": True,
                            "canInstall": True,
                            "selected": update_state["web_selected"],
                            "installReasonKey": None,
                            "latestVersion": "8.0.6",
                        },
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/api/web-updates/check":
                update_state["web_update_hit"] = True
                body = b'{"success":true,"data":{}}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/api/core-updates":
                body = json.dumps(
                    {
                        "success": True,
                        "data": {
                            "targets": [
                                {"coreType": "Xray", "selected": True},
                                {"coreType": "mihomo", "selected": True},
                                {"coreType": "sing_box", "selected": True},
                            ],
                            "geoFilesSelected": True,
                            "checkPreReleaseCoreTypes": ["v2rayN.WebAPI", "sing_box"],
                            "useProxy": True,
                        },
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/api/core-updates/progress":
                body = json.dumps(
                    {
                        "success": True,
                        "data": [
                            {"coreType": "Xray", "phase": "completed", "isComplete": True, "success": True},
                            {"coreType": "v2rayN.WebAPI", "phase": "failed", "isComplete": True, "success": False},
                        ],
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/api/protected":
                expected = f"Bearer {token_state['current']}"
                if token_state["current"] and self.headers.get("Authorization") == expected:
                    body = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    body = b'{"error":"unauthorized"}'
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                return

            if self.path == "/api/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(b"event: ping\ndata: ok1\n\n")
                self.wfile.flush()
                time.sleep(0.05)
                self.wfile.write(b"event: ping\ndata: ok2\n\n")
                self.wfile.flush()
                return

            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self) -> None:
            if self.path == "/api/auth/login":
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length) if length > 0 else b""
                token_state["gen"] += 1
                token_state["current"] = f"mock-session-tok-{token_state['gen']}"
                payload = json.dumps({"success": True, "data": {"token": token_state["current"]}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            if self.path == "/api/web-updates/update":
                update_state["web_update_hit"] = True
                body = b'{"success":true}'
                self.send_response(202)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/api/core-updates/batch":
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length) if length > 0 else b""
                update_state["web_selected_at_batch"] = update_state["web_selected"]
                payload = json.dumps(
                    {"success": True, "webSelectedAtBatch": update_state["web_selected"]}
                ).encode("utf-8")
                self.send_response(202)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            if self.path == "/api/echo-headers":
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length) if length > 0 else b""
                payload = json.dumps(
                    {
                        "host": self.headers.get("Host"),
                        "origin": self.headers.get("Origin"),
                        "referer": self.headers.get("Referer"),
                        "auth": self.headers.get("Authorization"),
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_PUT(self) -> None:
            if self.path == "/api/core-updates/settings":
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                parsed = json.loads(raw.decode("utf-8"))
                update_state["last_settings"] = parsed
                update_state["web_selected"] = "v2rayN.WebAPI" in parsed.get("selectedCoreTypes", [])
                payload = b'{"success":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    api_port = get_free_port()
    web_port = get_free_port()
    backend = HTTPServer(("127.0.0.1", api_port), MockBackendHandler)
    backend_thread = threading.Thread(target=backend.serve_forever, daemon=True)
    backend_thread.start()

    with tempfile.TemporaryDirectory() as tmpdir:
        webui_dir = Path(tmpdir)
        (webui_dir / "index.html").write_text("<html><head></head><body>V2RAYN_WEBUI_OK</body></html>", encoding="utf-8")
        (webui_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")

        tun_mgr = tun_manager.TunManager(
            appdest=webui_dir,
            pkgetc=webui_dir / "etc",
            pkgvar=webui_dir / "var",
        )
        proxy_cfg = web_proxy.ProxyConfig(
            web_host="127.0.0.1",
            web_port=web_port,
            api_host="127.0.0.1",
            api_port=api_port,
            webui_dir=webui_dir,
            api_key="test-secret-key-1234",
            tun_manager=tun_mgr,
        )
        proxy = web_proxy.create_server(proxy_cfg)
        proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        proxy_thread.start()

        try:
            # 1. Health endpoint
            with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/_fn/health", timeout=5) as r:
                assert r.status == 200
                data = json.loads(r.read().decode("utf-8"))
                assert data["status"] == "ok"

            # 2. Static & SPA fallback + TUN floating link & auto-login injection
            with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/", timeout=5) as r:
                assert r.status == 200
                html_body = r.read().decode("utf-8")
                assert "V2RAYN_WEBUI_OK" in html_body
                assert "v2fn-tun-root" in html_body
                assert 'localStorage.setItem("v2rayn-api-session:' in html_body
                assert "mock-session-tok-1" in html_body

            # 2b. /_fn/api/session returns active cached token
            with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/_fn/api/session", timeout=5) as r:
                assert r.status == 200
                sess = json.loads(r.read().decode("utf-8"))
                assert sess["ok"] is True and sess["token"] == "mock-session-tok-1", sess

            # 2c. Transparent Bearer injection when client omits Authorization
            with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/api/protected", timeout=5) as r:
                assert r.status == 200
                assert json.loads(r.read().decode("utf-8"))["ok"] is True

            # 2d. Simulated backend restart invalidates old token -> proxy refreshes & retries once
            token_state["current"] = "rotated-invalidates-tok-1"
            req_stale = urllib.request.Request(
                f"http://127.0.0.1:{web_port}/api/protected",
                headers={"Authorization": "Bearer mock-session-tok-1"},
            )
            with urllib.request.urlopen(req_stale, timeout=5) as r:
                assert r.status == 200
                assert json.loads(r.read().decode("utf-8"))["ok"] is True
            assert token_state["current"] == "mock-session-tok-2", token_state

            with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/", timeout=5) as r:
                assert r.status == 200
                html_body_after = r.read().decode("utf-8")
                assert "mock-session-tok-2" in html_body_after

            with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/_fn/tun", timeout=5) as r:
                assert r.status == 200
                assert "TUN" in r.read().decode("utf-8")

            with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/_fn/api/tun/status", timeout=5) as r:
                assert r.status == 200
                tun_st = json.loads(r.read().decode("utf-8"))
                assert tun_st["interface_name"] == "v2fn_tun0"
                assert tun_st["bypass_cn"] is True

            conn_stop = http.client.HTTPConnection("127.0.0.1", web_port, timeout=5)
            conn_stop.request("POST", "/_fn/api/tun/stop", body=b"{}", headers={"Content-Type": "application/json"})
            resp_stop = conn_stop.getresponse()
            assert resp_stop.status == 200
            conn_stop.close()

            with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/some/spa/route", timeout=5) as r:
                assert r.status == 200
                assert "V2RAYN_WEBUI_OK" in r.read().decode("utf-8")

            with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/app.js", timeout=5) as r:
                assert r.status == 200
                assert "javascript" in r.headers.get("Content-Type", "")

            # 3. API header rewrite & Origin stripping
            req = urllib.request.Request(
                f"http://127.0.0.1:{web_port}/api/echo-headers",
                data=b'{"test":1}',
                method="POST",
                headers={
                    "Origin": f"http://192.168.1.50:{web_port}",
                    "Referer": f"http://192.168.1.50:{web_port}/login",
                    "Authorization": "Bearer test-token",
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=5) as r:
                assert r.status == 200
                echoed = json.loads(r.read().decode("utf-8"))
                assert echoed["host"] == f"127.0.0.1:{api_port}", echoed
                assert echoed["origin"] is None, echoed
                assert echoed["referer"] is None, echoed
                assert echoed["auth"] == "Bearer test-token", echoed

            # 4. SSE streaming
            conn = http.client.HTTPConnection("127.0.0.1", web_port, timeout=5)
            conn.request("GET", "/api/events")
            resp = conn.getresponse()
            assert resp.status == 200
            assert "text/event-stream" in (resp.getheader("Content-Type") or "")
            sse_body = resp.read().decode("utf-8")
            conn.close()
            assert "data: ok1" in sse_body and "data: ok2" in sse_body, sse_body

            # 5. WebAPI self-update blocking & settings sanitization
            with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/api/web-updates", timeout=5) as r:
                assert r.status == 200
                web_upd = json.loads(r.read().decode("utf-8"))["data"]
                assert web_upd["deployment"] == "fnos-fpk", web_upd
                assert web_upd["isSupported"] is False, web_upd
                assert web_upd["canCheck"] is False, web_upd
                assert web_upd["canInstall"] is False, web_upd
                assert web_upd["selected"] is False, web_upd
                assert web_upd["installReasonKey"] == "maintenance.webUpdateUnsupported", web_upd
                assert web_upd["latestVersion"] is None, web_upd

            with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/api/core-updates/progress", timeout=5) as r:
                assert r.status == 200
                prog = json.loads(r.read().decode("utf-8"))["data"]
                assert [p["coreType"] for p in prog] == ["Xray"], prog

            with urllib.request.urlopen(f"http://127.0.0.1:{web_port}/api/web-updates/check", timeout=5) as r:
                assert r.status == 200
                chk = json.loads(r.read().decode("utf-8"))
                assert chk["success"] is False, chk
                assert chk["messageKey"] == "maintenance.webUpdateUnsupported", chk
            assert update_state["web_update_hit"] is False

            conn_wu = http.client.HTTPConnection("127.0.0.1", web_port, timeout=5)
            conn_wu.request("POST", "/api/web-updates/update", body=b"{}", headers={"Content-Type": "application/json"})
            resp_wu = conn_wu.getresponse()
            wu_body = json.loads(resp_wu.read().decode("utf-8"))
            conn_wu.close()
            assert resp_wu.status == 409, resp_wu.status
            assert wu_body["success"] is False and wu_body["messageKey"] == "maintenance.webUpdateUnsupported", wu_body
            assert update_state["web_update_hit"] is False

            # Direct batch request must unselect legacy v2rayN.WebAPI before forwarding
            assert update_state["web_selected"] is True
            conn_bt = http.client.HTTPConnection("127.0.0.1", web_port, timeout=5)
            conn_bt.request("POST", "/api/core-updates/batch", body=b'{"apply":true}', headers={"Content-Type": "application/json"})
            resp_bt = conn_bt.getresponse()
            bt_body = json.loads(resp_bt.read().decode("utf-8"))
            conn_bt.close()
            assert resp_bt.status == 202, resp_bt.status
            assert bt_body["webSelectedAtBatch"] is False, bt_body
            assert update_state["web_selected_at_batch"] is False

            # Explicit PUT settings must strip v2rayN.WebAPI and force preRelease=False
            req_put = urllib.request.Request(
                f"http://127.0.0.1:{web_port}/api/core-updates/settings",
                data=json.dumps(
                    {
                        "selectedCoreTypes": ["Xray", "mihomo", "GeoFiles", "v2rayN.WebAPI"],
                        "checkPreReleaseCoreTypes": ["v2rayN.WebAPI", "sing_box"],
                        "preRelease": True,
                        "useProxy": True,
                    }
                ).encode("utf-8"),
                method="PUT",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req_put, timeout=5) as r:
                assert r.status == 200
            saved = update_state["last_settings"]
            assert saved is not None
            assert "v2rayN.WebAPI" not in saved["selectedCoreTypes"], saved
            assert saved["selectedCoreTypes"] == ["Xray", "mihomo", "GeoFiles"], saved
            assert saved["checkPreReleaseCoreTypes"] == ["sing_box"], saved
            assert saved["preRelease"] is False, saved
        finally:
            proxy.shutdown()
            proxy.server_close()
            backend.shutdown()
            backend.server_close()


def main() -> int:
    required_cmds = [
        "main",
        "install_init",
        "install_callback",
        "uninstall_init",
        "uninstall_callback",
        "upgrade_init",
        "upgrade_callback",
        "config_init",
        "config_callback",
    ]
    missing_cmds = [name for name in required_cmds if not (ROOT / "cmd" / name).is_file()]
    if missing_cmds:
        raise AssertionError(f"Missing required cmd scripts: {', '.join(missing_cmds)}")

    lf_targets = [
        ROOT / "manifest",
        ROOT / "config" / "privilege",
        ROOT / "config" / "resource",
        ROOT / "wizard" / "install",
        *sorted(p for p in (ROOT / "cmd").glob("*") if p.is_file()),
        ROOT / "app" / "ui" / "config",
        ROOT / "app" / "web_proxy.py",
        ROOT / "app" / "tun_manager.py",
        ROOT / "scripts" / "build_on_fnos.sh",
        ROOT / ".github" / "workflows" / "build-fpk.yml",
    ]
    assert_lf_only(lf_targets)
    print(f"[OK] LF line endings verified for {len(lf_targets)} files")

    for json_path in [
        ROOT / "config" / "privilege",
        ROOT / "config" / "resource",
        ROOT / "wizard" / "install",
        ROOT / "app" / "ui" / "config",
    ]:
        json.loads(json_path.read_text(encoding="utf-8"))
    print("[OK] JSON configs parsed cleanly")

    manifest = parse_manifest(ROOT / "manifest")
    for required_key in [
        "appname",
        "version",
        "arch",
        "platform",
        "desktop_uidir",
        "desktop_applaunchname",
        "service_port",
    ]:
        if not manifest.get(required_key):
            raise AssertionError(f"Missing manifest key: {required_key}")

    ui_cfg = json.loads((ROOT / "app" / "ui" / "config").read_text(encoding="utf-8"))
    launch_name = manifest["desktop_applaunchname"]
    if launch_name not in ui_cfg.get(".url", {}):
        raise AssertionError(f"app/ui/config missing key {launch_name}")
    print("[OK] manifest and app/ui/config cross-checked")

    check_png(ROOT / "ICON.PNG", 64)
    check_png(ROOT / "ICON_256.PNG", 256)
    check_png(ROOT / "app" / "ui" / "images" / "panel_64.png", 64)
    check_png(ROOT / "app" / "ui" / "images" / "panel_128.png", 128)
    check_png(ROOT / "app" / "ui" / "images" / "panel_256.png", 256)
    print("[OK] All 5 PNG icons verified")

    py_compile.compile(str(ROOT / "app" / "web_proxy.py"), doraise=True)
    py_compile.compile(str(ROOT / "app" / "tun_manager.py"), doraise=True)
    run_proxy_smoke_test()
    print("[OK] web_proxy.py compiled and passed live proxy + SSE smoke test")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
