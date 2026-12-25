#!/usr/bin/env python3
"""Manage a sing-box TUN bridge forwarding host traffic to v2rayN's local SOCKS5 port."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "socks_port": 10808,
    "stack": "mixed",
    "mtu": 1500,
    "interface_name": "v2fn_tun0",
    "bypass_cn": True,
}

ROUTING_MARK = 255
BYPASS_RULE_PREF = 8900
MANGLE_CHAIN = "V2FN_BYPASS"
NAT_CHAIN = "V2FN_NAT"
TUN_IPV4_SUBNET = "198.18.0.0/30"

VALID_STACKS = ("mixed", "system", "gvisor")

CN_SRS_RULESETS = (
    ("geoip-cn", "geoip-cn.srs"),
    ("geosite-cn", "geosite-cn.srs"),
    ("geosite-geolocation-cn", "geosite-geolocation-cn.srs"),
)

BYPASS_PROCESS_NAMES = [
    "xray",
    "v2ray",
    "mihomo",
    "v2rayN.WebAPI",
    "sing-box",
    "appcenter",
    "trim_app_center",
    "trim-app-center",
    "appcenter-cli",
]

FNOS_DIRECT_DOMAINS = [
    "fnnas.com",
    "fnnas.cn",
    "fnos.net",
    "fnos.cn",
    "fnconnect.cn",
    "5ddd.com",
    "trim.cn",
]

LAN_EXCLUDE_CIDRS = [
    "127.0.0.0/8",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "100.64.0.0/10",
]


class TunManager:
    def __init__(
        self,
        appdest: Path | None = None,
        pkgetc: Path | None = None,
        pkgvar: Path | None = None,
        bypass_gid: int | None = None,
    ) -> None:
        default_appdest = Path(__file__).resolve().parent
        self.appdest = Path(appdest or os.environ.get("APPDEST", str(default_appdest))).resolve()
        self.pkgetc = Path(pkgetc or os.environ.get("PKGETC", str(self.appdest / "etc"))).resolve()
        self.pkgvar = Path(pkgvar or os.environ.get("PKGVAR", str(self.appdest / "var"))).resolve()

        if bypass_gid is not None:
            self.bypass_gid: int | None = bypass_gid if bypass_gid > 0 else None
        else:
            raw_gid = os.environ.get("V2RAYN_BYPASS_GID", "").strip()
            try:
                parsed_gid = int(raw_gid) if raw_gid else 0
            except ValueError:
                parsed_gid = 0
            self.bypass_gid = parsed_gid if parsed_gid > 0 else None

        self.config_file = self.pkgetc / "tun.json"
        self.singbox_config_file = self.pkgvar / "tun-singbox.json"
        self.pid_file = self.pkgvar / "tun.pid"
        self.log_file = self.pkgvar / "tun.log"

    def load_config(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_CONFIG)
        if self.config_file.is_file():
            try:
                loaded = json.loads(self.config_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cfg.update(loaded)
            except (OSError, ValueError):
                pass
        try:
            cfg["socks_port"] = int(cfg.get("socks_port", 10808))
        except (TypeError, ValueError):
            cfg["socks_port"] = 10808
        if cfg.get("stack") not in VALID_STACKS:
            cfg["stack"] = "mixed"
        if not isinstance(cfg.get("interface_name"), str) or not cfg["interface_name"]:
            cfg["interface_name"] = "v2fn_tun0"
        cfg["bypass_cn"] = bool(cfg.get("bypass_cn", True))
        return cfg

    def save_config(self, cfg: dict[str, Any]) -> None:
        self.pkgetc.mkdir(parents=True, exist_ok=True)
        self.config_file.write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def find_singbox(self) -> Path | None:
        search_roots = [
            self.appdest / "server" / "bin",
            self.pkgvar / "data" / "bin",
            self.pkgvar / "data",
        ]
        for root in search_roots:
            if not root.is_dir():
                continue
            for candidate in root.rglob("sing-box"):
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return candidate
        return None

    def find_srs_rulesets(self) -> list[tuple[str, Path]]:
        search_dirs = [
            self.pkgvar / "data" / "v2rayN" / "bin" / "srss",
            self.pkgvar / "data" / "bin" / "srss",
            self.appdest / "server" / "bin" / "srss",
        ]
        found: list[tuple[str, Path]] = []
        for tag, filename in CN_SRS_RULESETS:
            for d in search_dirs:
                candidate = d / filename
                if candidate.is_file():
                    found.append((tag, candidate))
                    break
        return found

    @staticmethod
    def detect_default_interface(exclude_iface: str = "v2fn_tun0") -> str | None:
        route_path = Path("/proc/net/route")
        if not route_path.is_file():
            return None
        candidates: list[tuple[int, str]] = []
        try:
            lines = route_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return None
        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 8:
                continue
            iface, dest, _, flags_hex, _, _, metric_str = parts[:7]
            if dest != "00000000":
                continue
            if iface == "lo" or iface == exclude_iface or iface.startswith(("tun", "docker", "br-", "veth")):
                continue
            try:
                flags = int(flags_hex, 16)
                metric = int(metric_str)
            except ValueError:
                continue
            if flags & 0x2:
                candidates.append((metric, iface))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]

    @staticmethod
    def detect_interface_ipv4(iface: str | None) -> str | None:
        if not iface:
            return None
        try:
            res = subprocess.run(
                ["ip", "-4", "-o", "addr", "show", "dev", iface],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if res.returncode != 0:
            return None
        for line in res.stdout.splitlines():
            parts = line.split()
            for i, tok in enumerate(parts):
                if tok == "inet" and i + 1 < len(parts):
                    return parts[i + 1].split("/", 1)[0]
        return None

    def build_singbox_config(
        self,
        cfg: dict[str, Any],
        default_interface: str | None = None,
        default_ipv4: str | None = None,
        cn_rulesets: list[tuple[str, Path]] | None = None,
        use_process_bypass: bool = True,
    ) -> dict[str, Any]:
        direct_outbound: dict[str, Any] = {
            "type": "direct",
            "tag": "direct",
            "routing_mark": ROUTING_MARK,
        }
        if default_ipv4:
            direct_outbound["inet4_bind_address"] = default_ipv4
        elif default_interface:
            direct_outbound["bind_interface"] = default_interface

        rules: list[dict[str, Any]] = [
            {"action": "sniff", "sniffer": ["http", "tls", "quic"]},
        ]
        if use_process_bypass:
            rules.append({"process_name": list(BYPASS_PROCESS_NAMES), "outbound": "direct"})
        rules.extend(
            [
                {"domain_suffix": list(FNOS_DIRECT_DOMAINS), "outbound": "direct"},
                {"ip_is_private": True, "outbound": "direct"},
            ]
        )

        route: dict[str, Any] = {
            "auto_detect_interface": (default_ipv4 is None and default_interface is None),
            "default_mark": ROUTING_MARK,
            "final": "v2rayn-socks",
            "rules": rules,
        }

        if cfg.get("bypass_cn", True):
            entries = self.find_srs_rulesets() if cn_rulesets is None else cn_rulesets
            if entries:
                route["rule_set"] = [
                    {
                        "tag": tag,
                        "type": "local",
                        "format": "binary",
                        "path": str(path),
                    }
                    for tag, path in entries
                ]
                rules.append({"rule_set": [tag for tag, _ in entries], "outbound": "direct"})

        return {
            "log": {
                "level": "warn",
                "timestamp": True,
            },
            "inbounds": [
                {
                    "type": "tun",
                    "tag": "tun-in",
                    "interface_name": cfg["interface_name"],
                    "address": ["198.18.0.1/30"],
                    "mtu": min(int(cfg.get("mtu", 1500)), 1500),
                    "auto_route": True,
                    "strict_route": False,
                    "stack": cfg["stack"],
                    "route_exclude_address": list(LAN_EXCLUDE_CIDRS),
                }
            ],
            "outbounds": [
                {
                    "type": "socks",
                    "tag": "v2rayn-socks",
                    "server": "127.0.0.1",
                    "server_port": int(cfg["socks_port"]),
                    "version": "5",
                },
                direct_outbound,
            ],
            "route": route,
        }

    @staticmethod
    def is_socks_reachable(port: int) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", int(port)), timeout=1.0):
                return True
        except OSError:
            return False

    def _read_pid(self) -> int | None:
        if not self.pid_file.is_file():
            return None
        try:
            raw = self.pid_file.read_text(encoding="utf-8").strip()
            pid = int(raw)
            return pid if pid > 0 else None
        except (OSError, ValueError):
            return None

    @staticmethod
    def _is_pid_alive(pid: int | None) -> bool:
        if pid is None:
            return False
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    def _read_log_tail(self, lines: int = 30) -> str:
        if not self.log_file.is_file():
            return ""
        try:
            content = self.log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(content[-lines:])
        except OSError:
            return ""

    @staticmethod
    def _remove_mark_bypass_rules() -> None:
        if not sys.platform.startswith("linux"):
            return
        for family in ("-4", "-6"):
            for _ in range(4):
                try:
                    res = subprocess.run(
                        ["ip", family, "rule", "del", "pref", str(BYPASS_RULE_PREF)],
                        capture_output=True,
                        check=False,
                    )
                except OSError:
                    return
                if res.returncode != 0:
                    break

    @classmethod
    def _install_mark_bypass_rules(cls) -> None:
        if not sys.platform.startswith("linux"):
            return
        cls._remove_mark_bypass_rules()
        try:
            subprocess.run(
                [
                    "ip",
                    "-4",
                    "rule",
                    "add",
                    "pref",
                    str(BYPASS_RULE_PREF),
                    "fwmark",
                    str(ROUTING_MARK),
                    "lookup",
                    "main",
                ],
                capture_output=True,
                check=False,
            )
        except OSError:
            return

    @staticmethod
    def _find_iptables() -> str | None:
        found = shutil.which("iptables")
        if found:
            return found
        for candidate in ("/usr/sbin/iptables", "/sbin/iptables"):
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    @classmethod
    def _remove_gid_bypass_rules(cls) -> None:
        if not sys.platform.startswith("linux"):
            return
        ipt = cls._find_iptables()
        if not ipt:
            return
        for table, parent_chain, chain in (
            ("mangle", "OUTPUT", MANGLE_CHAIN),
            ("nat", "POSTROUTING", NAT_CHAIN),
        ):
            for _ in range(4):
                try:
                    res = subprocess.run(
                        [ipt, "-t", table, "-D", parent_chain, "-j", chain],
                        capture_output=True,
                        check=False,
                    )
                except OSError:
                    return
                if res.returncode != 0:
                    break
            for op in ("-F", "-X"):
                try:
                    subprocess.run(
                        [ipt, "-t", table, op, chain],
                        capture_output=True,
                        check=False,
                    )
                except OSError:
                    return

    @classmethod
    def _install_gid_bypass_rules(cls, bypass_gid: int | None) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        cls._remove_gid_bypass_rules()
        if not bypass_gid or bypass_gid <= 0:
            return False
        ipt = cls._find_iptables()
        if not ipt:
            return False
        commands = [
            [ipt, "-t", "mangle", "-N", MANGLE_CHAIN],
            [ipt, "-t", "mangle", "-F", MANGLE_CHAIN],
            [
                ipt,
                "-t",
                "mangle",
                "-A",
                MANGLE_CHAIN,
                "-m",
                "owner",
                "--gid-owner",
                str(bypass_gid),
                "-j",
                "MARK",
                "--set-mark",
                str(ROUTING_MARK),
            ],
            [ipt, "-t", "mangle", "-I", "OUTPUT", "1", "-j", MANGLE_CHAIN],
            [ipt, "-t", "nat", "-N", NAT_CHAIN],
            [ipt, "-t", "nat", "-F", NAT_CHAIN],
            [
                ipt,
                "-t",
                "nat",
                "-A",
                NAT_CHAIN,
                "-s",
                TUN_IPV4_SUBNET,
                "-m",
                "mark",
                "--mark",
                str(ROUTING_MARK),
                "-j",
                "MASQUERADE",
            ],
            [ipt, "-t", "nat", "-I", "POSTROUTING", "1", "-j", NAT_CHAIN],
        ]
        for cmd in commands:
            try:
                res = subprocess.run(cmd, capture_output=True, check=False)
            except OSError:
                cls._remove_gid_bypass_rules()
                return False
            if res.returncode != 0:
                cls._remove_gid_bypass_rules()
                return False
        return True

    @classmethod
    def _is_gid_bypass_active(cls) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        ipt = cls._find_iptables()
        if not ipt:
            return False
        try:
            res = subprocess.run(
                [ipt, "-t", "mangle", "-C", "OUTPUT", "-j", MANGLE_CHAIN],
                capture_output=True,
                check=False,
            )
            return res.returncode == 0
        except OSError:
            return False

    def stop(self, persist: bool = True) -> tuple[bool, str]:
        cfg = self.load_config()
        if persist:
            cfg["enabled"] = False
            self.save_config(cfg)

        self._remove_gid_bypass_rules()
        self._remove_mark_bypass_rules()

        pid = self._read_pid()
        if pid is not None and self._is_pid_alive(pid):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and self._is_pid_alive(pid):
                time.sleep(0.2)
            if self._is_pid_alive(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        try:
            self.pid_file.unlink(missing_ok=True)
        except OSError:
            pass
        return True, "TUN 已停止"

    def start(
        self,
        socks_port: int | None = None,
        stack: str | None = None,
        bypass_cn: bool | None = None,
        persist: bool = True,
    ) -> tuple[bool, str]:
        cfg = self.load_config()
        if socks_port is not None:
            port_val = int(socks_port)
            if not (1 <= port_val <= 65535):
                return False, f"无效的 SOCKS5 端口: {socks_port}"
            cfg["socks_port"] = port_val
        if stack is not None:
            if stack not in VALID_STACKS:
                return False, f"无效的网络栈类型: {stack}"
            cfg["stack"] = stack
        if bypass_cn is not None:
            cfg["bypass_cn"] = bool(bypass_cn)

        if not Path("/dev/net/tun").exists():
            return False, "系统缺少 /dev/net/tun 设备，无法启动 TUN 模式"

        singbox = self.find_singbox()
        if singbox is None:
            return False, f"未在 {self.appdest / 'server' / 'bin'} 找到可执行的 sing-box 二进制文件"

        if not self.is_socks_reachable(cfg["socks_port"]):
            return (
                False,
                f"本地 SOCKS5 端口 127.0.0.1:{cfg['socks_port']} 未监听，请先在 v2rayN WebUI 中启动代理核心",
            )

        self.stop(persist=False)
        self.pkgvar.mkdir(parents=True, exist_ok=True)
        self._install_mark_bypass_rules()
        gid_bypass_ok = self._install_gid_bypass_rules(self.bypass_gid)

        default_iface = self.detect_default_interface(cfg["interface_name"])
        default_ipv4 = self.detect_interface_ipv4(default_iface)
        singbox_cfg = self.build_singbox_config(
            cfg,
            default_interface=default_iface,
            default_ipv4=default_ipv4,
            use_process_bypass=(not gid_bypass_ok),
        )
        self.singbox_config_file.write_text(
            json.dumps(singbox_cfg, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        with open(self.log_file, "a", encoding="utf-8") as log_fp:
            proc = subprocess.Popen(
                [str(singbox), "run", "-c", str(self.singbox_config_file)],
                stdout=log_fp,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        self.pid_file.write_text(f"{proc.pid}\n", encoding="utf-8")

        iface_path = Path("/sys/class/net") / cfg["interface_name"]
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if not self._is_pid_alive(proc.pid):
                self.pid_file.unlink(missing_ok=True)
                self._remove_gid_bypass_rules()
                self._remove_mark_bypass_rules()
                tail = self._read_log_tail(20)
                return False, f"sing-box 启动后异常退出：\n{tail}"
            if iface_path.exists():
                if persist:
                    cfg["enabled"] = True
                    self.save_config(cfg)
                return True, f"TUN 已启动 ({cfg['interface_name']} -> 127.0.0.1:{cfg['socks_port']})"
            time.sleep(0.2)

        if self._is_pid_alive(proc.pid):
            if persist:
                cfg["enabled"] = True
                self.save_config(cfg)
            return True, f"TUN 进程已启动 (PID {proc.pid})，正在初始化网卡 {cfg['interface_name']}"
        self._remove_gid_bypass_rules()
        self._remove_mark_bypass_rules()
        return False, f"sing-box 启动失败：\n{self._read_log_tail(20)}"

    def autostart(self) -> tuple[bool, str]:
        cfg = self.load_config()
        if not cfg.get("enabled"):
            return True, "TUN 自启未启用，跳过"

        deadline = time.monotonic() + 30.0
        port = int(cfg["socks_port"])
        while time.monotonic() < deadline:
            if self.is_socks_reachable(port):
                return self.start(persist=False)
            time.sleep(2.0)

        return False, f"等待 127.0.0.1:{port} 超时（30s），跳过 TUN 自启"

    def status(self) -> dict[str, Any]:
        cfg = self.load_config()
        pid = self._read_pid()
        running = self._is_pid_alive(pid)
        iface_name = cfg["interface_name"]
        singbox = self.find_singbox()
        default_iface = self.detect_default_interface(iface_name)
        return {
            "running": running,
            "enabled": bool(cfg.get("enabled", False)),
            "pid": pid if running else None,
            "interface_name": iface_name,
            "interface_exists": (Path("/sys/class/net") / iface_name).exists(),
            "socks_port": int(cfg["socks_port"]),
            "stack": cfg["stack"],
            "bypass_cn": bool(cfg.get("bypass_cn", True)),
            "bypass_gid": self.bypass_gid,
            "kernel_gid_bypass": bool(self.bypass_gid and self._is_gid_bypass_active()),
            "cn_rulesets": [tag for tag, _ in self.find_srs_rulesets()],
            "socks_reachable": self.is_socks_reachable(int(cfg["socks_port"])),
            "default_interface": default_iface,
            "default_ipv4": self.detect_interface_ipv4(default_iface),
            "sing_box_path": str(singbox) if singbox else None,
            "log_tail": self._read_log_tail(30),
        }


def main() -> int:
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    mgr = TunManager()

    if action == "status":
        print(json.dumps(mgr.status(), ensure_ascii=False, indent=2))
        return 0
    if action == "start":
        ok, msg = mgr.start()
        print(msg)
        return 0 if ok else 1
    if action == "stop":
        persist = "--no-persist" not in sys.argv[2:]
        ok, msg = mgr.stop(persist=persist)
        print(msg)
        return 0 if ok else 1
    if action == "autostart":
        ok, msg = mgr.autostart()
        print(msg)
        return 0 if ok else 1

    print(f"Usage: {sys.argv[0]} {{status|start|stop [--no-persist]|autostart}}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
