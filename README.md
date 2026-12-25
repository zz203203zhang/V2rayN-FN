# v2rayN-FN（飞牛 OS 原生 `.fpk` 版）

基于上游 [2dust/v2rayN](https://github.com/2dust/v2rayN)（`v2rayN.WebAPI`）与 [2dust/v2rayN-WebUI](https://github.com/2dust/v2rayN-WebUI) 构建的飞牛私有云（fnOS，`x86_64` / Debian 12 / `glibc 2.36`）原生 `.fpk` 代理管理应用。

无需额外软路由或 Docker 容器，即可在飞牛 NAS 上获得完整的浏览器可视化管理、显式代理服务（SOCKS5 / HTTP）以及面向本机流量的高性能 **IPv4 TUN 全局/大陆分流桥接**。

- **当前版本**：`0.2.11`
- **应用标识**：`v2rayn-fn`
- **架构平台**：`x86_64`（`platform = x86`）
- **默认 Web 管理端口**：`15080`
- **内部后端 API 端口**：`127.0.0.1:5080`
- **默认本地 SOCKS5 端口**：`127.0.0.1:10808`

---

## 核心特性

1. **`glibc <= 2.36` 原生兼容编译**：使用 `mcr.microsoft.com/dotnet/sdk:10.0` 自包含发布 `v2rayN.WebAPI`（`linux-x64`），并在打包前通过 `objdump -T` 校验符号表，严禁引入 `GLIBC_2.37+` 依赖，彻底规避上游官包在 fnOS（Debian 12 / `glibc 2.36`）下无法启动的问题。
2. **零依赖 Python 3 同源网关（`app/web_proxy.py`）**：
   - 仅依赖 Python 3 标准库，同时托管 `v2rayN-WebUI` 静态资源与反向代理 `/api/*` 请求（含 SSE 实时日志流 `/api/events`）。
   - 面向本地/局域网实现**免密直入**：自动管理与缓存后端内部会话 Token，冷启动时前端自动轮询 `/_fn/api/session`，遇上游 `401` 自动刷新 Token 并透明重试一次。
   - 自动剥离 `host` / `origin` / `referer` 等跨域头，消除前后端同源与反向代理兼容性问题。
3. **内置 `sing-box` IPv4 本机 TUN 桥接（`app/tun_manager.py`）**：
   - 由于上游 `v2rayN.WebAPI` 不含桌面端 TUN 控制台，本项目向 WebUI 右下角注入轻量悬浮控制栏，并提供独立控制页 `/_fn/tun`。
   - 仅接管 IPv4 流量（`v2fn_tun0`，`198.18.0.1/30`），默认开启**绕过中国大陆**（加载本地 `geoip-cn.srs`、`geosite-cn.srs`、`geosite-geolocation-cn.srs` 规则集），并自动排除局域网私有网段与飞牛官方域名，防止后台或 SSH 失联。
4. **内核级 GID + `fwmark` + `MASQUERADE` 防回环绕过**：
   - 通过 `setpriv` 让 `v2rayN.WebAPI` 及其所有子核心（`xray`、`mihomo`、`sing-box` 测速进程等）保留 `uid=0` 并统一运行在专用 `bypass_gid`（优先取系统组 `v2rayn-fn`，回退 `23333`）下。
   - 配合 `iptables`（`mangle/V2FN_BYPASS` + `nat/V2FN_NAT`）与策略路由（`ip -4 rule pref 8900 fwmark 255 lookup main`）在内核态直接绕过 TUN，无需在 `sing-box` 中启用高开销的 `process_name` 规则，彻底解决 **TUN 下订阅测速全超时** 及 **`sing-box` 扫描 `/proc` 导致 CPU 100%+ 占用**的问题（实测可将 `sing-box` CPU 占用从 ~90%–107% 降至 ~1%）。
5. **离线内核与 Geo / SRS 资源预置**：打包时自动从上游 `v2rayN-linux-64-WebAPI.zip` 提取 `bin/` 目录（含 `xray`、`sing-box`、`mihomo`、`geoip.dat`、`geosite.dat` 与 `srss/*.srs`），安装即用。
6. **安全的组件更新隔离策略**：彻底屏蔽 WebUI 对 `v2rayN.WebAPI` 本体的在线自更新（防止触发上游 prerelease 校验失败或下载到高 glibc 官包），同时完整保留 `Xray`、`Mihomo`、`sing-box` 与 `Geo 文件` 的在线检查与更新能力。
7. **双构建通道**：既支持 GitHub Actions 云端自动构建（手动触发或推送 `v*` Tag 自动发布 Release），也支持飞牛 NAS 本机通过 `scripts/build_on_fnos.sh` 一键构建（支持代理加速、持久缓存与上游产物增量复用）。

---

## 系统架构

```mermaid
flowchart TD
    Browser["浏览器 / 飞牛桌面"] --> Proxy["web_proxy.py (0.0.0.0:15080)"]
    Proxy --> Static["v2rayN-WebUI 静态页面 + TUN 悬浮控件"]
    Proxy --> FnApi["内置控制接口 (/_fn/*)"]
    Proxy --> Api["v2rayN.WebAPI (127.0.0.1:5080, uid=0, gid=v2rayn-fn/23333)"]
    Api --> Core["代理核心 xray / mihomo / sing-box (继承同一 bypass_gid)"]
    Core --> Socks["本地 SOCKS5 (127.0.0.1:10808)"]

    Host["飞牛本机 IPv4 流量"] --> Tun["v2fn_tun0 (198.18.0.1/30, sing-box)"]
    Tun -->|"私网 / 飞牛域名 / 大陆 .srs"| Direct["direct 出站 (绑定物理出口 IPv4, fwmark 255)"]
    Tun -->|"其余公网 IPv4"| Socks

    Core -->|"内核态绕过"| Mangle["iptables mangle V2FN_BYPASS (匹配 gid-owner 打标 255)"]
    Mangle --> Rule["ip -4 rule pref 8900 (fwmark 255 lookup main)"]
    Direct --> Rule
    Rule --> Nat["iptables nat V2FN_NAT (198.18.0.0/30 + mark 255 MASQUERADE)"]
    Nat --> NIC["物理默认出口网卡 (直连出站)"]
```

### 核心模块说明

| 模块 | 路径 | 职责说明 |
| --- | --- | --- |
| 生命周期入口 | `cmd/main` | 负责 `start` / `stop` / `restart` / `status`；自动生成内部随机密钥、通过 `setpriv` 以 `bypass_gid` 启动 `v2rayN.WebAPI`、拉起 `web_proxy.py`、异步触发 `tun_manager.py autostart`；停止时按目录清理残留核心进程。 |
| 同源网关 | `app/web_proxy.py` | 监听 `0.0.0.0:15080`；托管 `webui/`、注入免密会话脚本与 TUN 悬浮栏、代理 `/api/*` 与 SSE `/api/events`、维护内部 Bearer Token（缓存 300s，401 自动刷新重试）、屏蔽 `v2rayN.WebAPI` 在线自更新、提供 `/_fn/*` 接口。 |
| TUN 桥接管理器 | `app/tun_manager.py` | 管理 `sing-box` 进程与 `tun-singbox.json` 生成、探测默认物理出口网卡与 IPv4、加载本地 `.srs` 规则集、维护 `ip -4 rule` 与 `iptables`（`V2FN_BYPASS` / `V2FN_NAT`）绕过链、处理 `autostart` 与优雅停机。 |
| 后端与前端 | `app/server/`、`app/webui/` | 构建期生成（已加入 `.gitignore`）。`app/server/v2rayN.WebAPI` 为 `.NET 10` 自包含编译产物；`app/server/bin/` 为上游预置内核与规则文件；`app/webui/` 为 `v2rayN-WebUI` `dist/` 静态构建产物。 |

---

## 安装与快速上手

### 安装包版本说明

每次构建会同时产出两种 `.fpk` 安装包，按使用习惯任选其一即可：

| 文件名 | `app/ui/config` 类型 | 桌面图标打开方式 | 适用场景 |
| --- | --- | --- | --- |
| `v2rayn-fn-<版本>-x86_64.fpk` | `type: "url"` | 在浏览器**新标签页**打开 | **推荐**，视野完整，无内嵌滚动条或 iframe 限制 |
| `v2rayn-fn-<版本>-iframe-x86_64.fpk` | `type: "iframe"` | 在飞牛桌面**内嵌窗口**打开 | 希望直接在飞牛 OS 桌面多窗口内管理的用户 |

### 安装方式

- **方式一：飞牛桌面手动上传**
  打开飞牛 OS 桌面 -> **应用中心** -> 右上角 **手动安装** -> 选择下载或构建好的 `.fpk` 文件完成安装。
- **方式二：SSH 命令行安装**
  ```bash
  sudo appcenter-cli install-fpk "/path/to/v2rayn-fn-0.2.11-x86_64.fpk"
  ```

### 初次使用步骤

1. 点击飞牛桌面 **v2rayN-FN** 图标，或直接在浏览器访问 `http://<飞牛IP>:15080`。
2. 页面会自动完成免密会话注入并进入 `v2rayN-WebUI`；若服务刚启动、后端仍在初始化，前端会自动每 `1.5s` 轮询 `/_fn/api/session`（最多 15 次），就绪后自动刷新进入。
3. 在 WebUI 中添加订阅或节点，并将路由模式建议设为**绕过大陆（白名单）**。
4. 按需选择使用**显式代理**（给局域网设备 / Docker 使用）或开启**本机 TUN 桥接**（让飞牛本机应用直接走分流）。

> [!WARNING]
> 本应用面向**本地/局域网免密使用**，请勿将管理端口 `15080` 直接暴露到公网或做公网端口转发。后端仍会自动生成随机密钥并保存在 `/var/apps/v2rayn-fn/etc/v2rayn-fn.env`（权限 `600`），但仅用于本机 `127.0.0.1:5080` 回环通信，用户无需手动输入或查看。

---

## 代理模式详解

### 1. 显式代理（SOCKS5 / HTTP）

v2rayN 核心启动后默认在本地监听代理端口（通常为 SOCKS5 `10808`、HTTP `10809`，具体以 WebUI 设置为准）。局域网内其他设备或 NAS 上的 Docker 容器可直接配置 `飞牛IP:端口` 作为代理服务器。

### 2. 本机 TUN 桥接（推荐用于接管飞牛本机流量）

可通过以下两个入口管理：

- **WebUI 右下角悬浮栏**：实时显示运行状态与开关按钮，点「详情」可展开配置和日志；
- **独立控制页面**：`http://<飞牛IP>:15080/_fn/tun`。

#### TUN 可配置参数（持久化于 `etc/tun.json`）

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `enabled` | `false` | 是否随应用启动自动拉起 TUN。**仅在 TUN 启动成功后才会写入 `true`**，避免异常配置导致开机反复失败。 |
| `socks_port` | `10808` | v2rayN 核心的本地 SOCKS5 监听端口（启动前会先探测 `127.0.0.1:<port>` 是否已通）。 |
| `stack` | `"mixed"` | `sing-box` TUN 网络栈，可选 `mixed`（推荐）、`system`、`gvisor`。 |
| `bypass_cn` | `true` | `true` 为绕过中国大陆（推荐，国内流量直接出站）；`false` 为全局代理（所有公网 IPv4 转发至 v2rayN）。 |
| `interface_name` | `"v2fn_tun0"` | 虚拟网卡名，固定分配 IPv4 网段 `198.18.0.1/30`。 |
| `mtu` | `1500` | TUN 网卡 MTU，代码内上限钳制为 `1500`。 |

#### 分流与防失联规则明细

生成 `tun-singbox.json` 时会自动写入以下规则：

1. **协议嗅探**：`http`、`tls`、`quic`。
2. **局域网与保留地址排除（`route_exclude_address`，仅 IPv4）**：
   - `127.0.0.0/8`
   - `10.0.0.0/8`
   - `172.16.0.0/12`
   - `192.168.0.0/16`
   - `169.254.0.0/16`
   - `100.64.0.0/10`
3. **飞牛官方域名直连（`domain_suffix`）**：
   - `fnnas.com`、`fnnas.cn`、`fnos.net`、`fnos.cn`、`fnconnect.cn`、`5ddd.com`、`trim.cn`
4. **私网 IP 直连**：`ip_is_private: true` -> `direct`。
5. **中国大陆本地 `.srs` 规则集（`bypass_cn: true` 时启用）**：
   按以下优先级搜索 `geoip-cn.srs`、`geosite-cn.srs`、`geosite-geolocation-cn.srs`：
   1. `$PKGVAR/data/v2rayN/bin/srss/`（WebUI 在线更新后的最新规则集）
   2. `$PKGVAR/data/bin/srss/`
   3. `$APPDEST/server/bin/srss/`（安装包内置离线规则集）
6. **默认出站**：`direct` 出站固定 `routing_mark: 255` 并绑定探测到的物理默认出口 IPv4（`inet4_bind_address`）或网卡（`bind_interface`）；其余流量经 `v2rayn-socks` 转发给 `127.0.0.1:<socks_port>`。

#### 内核级 GID 防回环与低 CPU 原理

早期的 TUN 方案若在 `sing-box` 中配置 `process_name` 来排除 `xray` / `v2rayN.WebAPI` 等进程，在进程数较多的 NAS 上会触发频繁的 `/proc/<pid>/fd/*` 遍历，导致 `sing-box` CPU 飙升至 `100%+`、新连接卡顿数秒，甚至引起订阅批量测速全部超时。

`0.2.11` 改为**内核态 GID + `fwmark` 绕过**：

1. `cmd/main` 启动 `v2rayN.WebAPI` 时解析系统组 `v2rayn-fn` 的 GID（若不可用则回退为 `23333`），并通过：
   ```bash
   setpriv --reuid=0 --regid="$BYPASS_GID" --clear-groups ...
   ```
   保留 `uid=0`（兼容 `drwx------ root:root` 数据目录），同时让 `v2rayN.WebAPI` 及其所有子进程（`xray`、`mihomo`、测速临时核心等）自动继承同一 `bypass_gid`。
2. `app/tun_manager.py` 在启动 TUN 时安装以下内核规则：
   - 策略路由：`ip -4 rule add pref 8900 fwmark 255 lookup main`
   - `mangle` 链 `V2FN_BYPASS`：`iptables -t mangle -A V2FN_BYPASS -m owner --gid-owner <gid> -j MARK --set-mark 255`（挂载到 `OUTPUT` 第 1 条）
   - `nat` 链 `V2FN_NAT`：`iptables -t nat -A V2FN_NAT -s 198.18.0.0/30 -m mark --mark 255 -j MASQUERADE`（挂载到 `POSTROUTING` 第 1 条，修复被重路由后的源 IP）
3. 当内核 GID 绕过安装成功时，**不再**向 `tun-singbox.json` 写入 `process_name` 规则；若宿主机缺少 `setpriv` 或 `iptables`，则自动平滑降级回 `process_name` 规则（包含 `xray`、`v2ray`、`mihomo`、`v2rayN.WebAPI`、`sing-box`、`appcenter`、`trim_app_center`、`trim-app-center`、`appcenter-cli`）。

#### 开机自启与优雅停止

- 应用启动完成后，`cmd/main` 会在后台异步执行 `tun_manager.py autostart`，若 `tun.json` 中 `enabled: true`，最多等待 **30 秒**直到本地 SOCKS5 端口就绪后自动拉起 TUN。
- 应用停止时，`cmd/main` 调用 `tun_manager.py stop --no-persist`，清理 `sing-box` 进程与 `iptables` / `ip rule` 规则，但**保留** `tun.json` 中原本的 `enabled` 开关，以便下次应用启动时自动恢复。

---

## 组件在线更新策略

在 WebUI 的「更新 / 备份」页面中，不同组件的升级方式如下：

| 组件 | 升级方式 | 说明 |
| --- | --- | --- |
| `v2rayN.WebAPI`（及 `v2rayN-WebUI`） | **通过新版 `.fpk` 升级** | WebUI 在线自更新已被 `web_proxy.py` 屏蔽 |
| `Xray` / `Mihomo` / `sing-box` | 支持 WebUI 在线更新 | 更新后的核心与资源存放在 `/var/apps/v2rayn-fn/var/data/v2rayN/bin/` |
| `Geo 文件`（`geoip.dat` / `geosite.dat` / `.srs`） | 支持 WebUI 在线更新 | 更新后 `tun_manager.py` 会优先加载 `$PKGVAR/data/v2rayN/bin/srss/` |

### 为何屏蔽 `v2rayN.WebAPI` 在线自更新？

1. 上游 `2dust/v2rayN` 携带 `WebAPI-update.json` 的 `8.0.x` Release 均标记为 `prerelease: true`，在线检查会失败并导致整个批量更新流程中断；
2. 上游预编译官包针对更高版本 glibc 构建（`glibc 2.39+`），覆盖到飞牛 OS（`glibc 2.36`）后会导致后端无法启动。

为此，`app/web_proxy.py` 对以下接口进行了安全重写与拦截：

- `GET /api/web-updates`：重写 `deployment: "fnos-fpk"`，`isSupported` / `canCheck` / `canInstall` / `selected` 均设为 `false`，`installReasonKey: "maintenance.webUpdateUnsupported"`，`latestVersion: null`。
- `GET /api/web-updates/check`：直接返回 `200`（`success: false`，`code: "web_update_install_unsupported"`）。
- `POST /api/web-updates/update`：直接返回 `409` 阻止覆盖安装。
- `GET /api/core-updates/progress`：过滤掉 `v2rayN.WebAPI` / `v2rayN.Web` 条目。
- `PUT /api/core-updates/settings`：剥离 `selectedCoreTypes` 和 `checkPreReleaseCoreTypes` 中的 `v2rayN.WebAPI` / `v2rayN.Web`，并强制 `preRelease: false`。
- `POST /api/core-updates/batch`：执行前主动检测并取消可能残留的历史 `v2rayN.WebAPI` 勾选状态。

---

## 内置管理接口与 CLI 参考

### `web_proxy.py` 内置 HTTP 接口

| 方法与路径 | 说明 |
| --- | --- |
| `GET /_fn/health` | 反向代理健康检查，返回 `{"status": "ok", "proxy": "v2rayn-fn"}` |
| `GET /_fn/api/session` | 获取当前后端自动登录会话 Token（供前端冷启动轮询使用） |
| `GET /_fn/tun` | 独立 TUN 桥接控制页面 |
| `GET /_fn/api/tun/status` | 查询 TUN 运行状态、GID 绕过状态、已加载 `.srs` 规则集、默认网卡与最近 30 行日志 |
| `POST /_fn/api/tun/start` | 启动 TUN；JSON 请求体可选 `{"socks_port": 10808, "stack": "mixed", "bypass_cn": true}` |
| `POST /_fn/api/tun/stop` | 停止 TUN 并将 `enabled` 持久化为 `false` |

示例：

```bash
curl -s http://127.0.0.1:15080/_fn/health
curl -s http://127.0.0.1:15080/_fn/api/tun/status
curl -s -X POST http://127.0.0.1:15080/_fn/api/tun/start \
  -H 'Content-Type: application/json' \
  -d '{"socks_port": 10808, "stack": "mixed", "bypass_cn": true}'
curl -s -X POST http://127.0.0.1:15080/_fn/api/tun/stop -d '{}'
```

`/_fn/api/tun/status` 关键返回字段说明：

- `running` / `enabled` / `pid`：TUN 进程当前运行状态、自启持久化状态及 PID；
- `interface_name` / `interface_exists`：虚拟网卡名及内核网卡是否存在；
- `bypass_gid` / `kernel_gid_bypass`：绕过 GID 值及 `mangle/V2FN_BYPASS` 链是否生效；
- `cn_rulesets`：当前已成功加载的本地 `.srs` 规则集标签列表；
- `socks_port` / `socks_reachable`：本地 SOCKS5 端口与连通性；
- `default_interface` / `default_ipv4`：探测到的物理默认出口网卡与 IPv4；
- `sing_box_path` / `log_tail`：使用的 `sing-box` 路径及最近 30 行日志。

### CLI 管理命令

```bash
# 应用服务生命周期控制（飞牛安装目录下）
/var/apps/v2rayn-fn/cmd/main {start|stop|restart|status}

# TUN 桥接管理器直接调用
python3 /var/apps/v2rayn-fn/target/tun_manager.py {status|start|stop [--no-persist]|autostart}
```

---

## 运行时目录与配置说明（飞牛 NAS）

安装后应用目录结构如下（以 fnOS 默认 `/var/apps/v2rayn-fn/` 为例）：

| 路径 | 用途 |
| --- | --- |
| `/var/apps/v2rayn-fn/target/`（`APPDEST`） | 程序本体，含 `web_proxy.py`、`tun_manager.py`、`webui/`、`server/v2rayN.WebAPI`、`server/bin/` |
| `/var/apps/v2rayn-fn/etc/v2rayn-fn.env` | 服务环境变量（`V2RAYN_WEB_API_KEY`、`V2RAYN_WEB_PORT`、`V2RAYN_API_PORT`，权限 `600`） |
| `/var/apps/v2rayn-fn/etc/tun.json` | TUN 桥接持久化配置 |
| `/var/apps/v2rayn-fn/var/data/` | `v2rayN.WebAPI` 的 `V2RAYN_DATA_HOME` 数据目录（订阅、节点、配置） |
| `/var/apps/v2rayn-fn/var/data/v2rayN/bin/` | WebUI 在线更新后的代理核心及 Geo / `.srs` 文件 |
| `/var/apps/v2rayn-fn/var/tun-singbox.json` | 自动生成的 `sing-box` TUN 运行时配置 |
| `/var/apps/v2rayn-fn/var/webapi.log` | `cmd/main` 与 `v2rayN.WebAPI` 日志 |
| `/var/apps/v2rayn-fn/var/webproxy.log` | `web_proxy.py` 请求与错误日志 |
| `/var/apps/v2rayn-fn/var/tun.log` | `tun_manager.py` 与 `sing-box` TUN 日志 |
| `/var/apps/v2rayn-fn/var/*.pid` | `webapi.pid`、`webproxy.pid`、`tun.pid` |

### 权限声明（`config/privilege` 与 `config/resource`）

- `config/privilege` 声明 `"run-as": "root"`，用于创建 `v2fn_tun0` 虚拟网卡、配置策略路由与 `iptables` 绕过链。
- `config/resource` 声明数据共享目录 `v2rayn-fn`（对 `v2rayn-fn` 读写授权）。

---

## 如何构建 `.fpk` 安装包

### 方式一：GitHub Actions 云端自动构建

工作流文件位于 [.github/workflows/build-fpk.yml](.github/workflows/build-fpk.yml)。

1. 打开仓库 **Actions** -> **Build v2rayn-fn fpk (x86_64)** -> 点击 **Run workflow**，可选参数：
   - `version`：目标版本号（留空时自动读取 `manifest` 中的 `version`）
   - `v2rayn_ref`：`2dust/v2rayN` 的 Git 分支或 Tag（默认 `master`）
   - `webui_ref`：`2dust/v2rayN-WebUI` 的 Git 分支或 Tag（默认 `main`）
2. 或直接推送 `v*` 标签（如 `git tag v0.2.11 && git push origin v0.2.11`），自动构建并发布 GitHub Release，附件包含 `url` 与 `iframe` 两个 `.fpk` 包。
3. CI 产物默认保留 14 天（Artifact 名称 `v2rayn-fn-fpk-x86_64-<sha>`）。

### 方式二：飞牛 NAS 本机 SSH 一键构建

使用 [scripts/build_on_fnos.sh](scripts/build_on_fnos.sh)，仅依赖飞牛 OS 自带的 `docker`、`curl`、`python3` 和 `tar`（无需本地安装 `.NET`、`Node.js`、`git` 或 `jq`）：

```bash
cd /path/to/V2rayN-FN
bash scripts/build_on_fnos.sh
```

> 若当前用户未加入 `docker` 组，请加 `sudo` 执行。脚本会自动下载并 SHA256 校验 `fnpack 1.2.1` 至 `/tmp/fnpack`，并以 `-u "$(id -u):$(id -g)"` 运行 Docker 容器避免产出 root 属主文件。

脚本共执行 7 个步骤：

1. 环境预检与创建构建缓存目录；
2. 下载 `2dust/v2rayN` 源码并在 `mcr.microsoft.com/dotnet/sdk:10.0` 容器中自包含编译 `v2rayN.WebAPI`（校验 `glibc <= 2.36`）；
3. 自动拉取上游最新包含 `v2rayN-linux-64-WebAPI.zip` 的 Release（失败回退 `8.0.6`）并提取 `bin/` 目录；
4. 下载 `2dust/v2rayN-WebUI` 并在 `node:22-bookworm` 容器中执行 `npm ci && npm run build`；
5. 下载并 SHA256 校验 `fnpack 1.2.1`；
6. 规范权限、生成应用图标（`scripts/gen_icon.py`）并运行全量校验（`scripts/verify_package.py`）；
7. 分别构建 `url` 版与 `iframe` 版 `.fpk` 包（构建完毕自动恢复 `app/ui/config` 为 `url`）。

#### `scripts/build_on_fnos.sh` 环境变量参考

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `VERSION` | 读取 `manifest` | 覆盖构建版本号 |
| `GH_PROXY` | 空 | GitHub 下载镜像前缀（如 `https://ghfast.top/`） |
| `BUILD_PROXY` | 空 | 传入 Docker 容器的 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` |
| `BUILD_CACHE_DIR` | `/tmp/v2rayn-fn-cache` | 持久化缓存目录（子目录 `nuget/`、`npm/`、`downloads/`） |
| `LOCAL_BIN_DIR` | 空 | 指定本地已有的上游 `bin/` 目录，跳过下载 `WebAPI.zip` |
| `REUSE_EXISTING_UPSTREAM` | `0` | 设为 `1` 时直接复用已存在的 `app/server/v2rayN.WebAPI`、`app/server/bin` 和 `app/webui`（仅改 Python / 脚本时秒级重新打包） |
| `DOTNET_IMAGE` | `mcr.microsoft.com/dotnet/sdk:10.0` | 编译后端的 Docker 镜像 |
| `NODE_IMAGE` | `node:22-bookworm` | 构建前端的 Docker 镜像 |
| `V2RAYN_REF` | `master` | `2dust/v2rayN` 源码分支 |
| `WEBUI_REF` | `main` | `2dust/v2rayN-WebUI` 源码分支 |
| `V2RAYN_WEBAPI_TAG` | 空（自动最新） | 手动指定提取 `WebAPI.zip` 的上游 Release Tag |
| `V2RAYN_WEBAPI_FALLBACK_TAG` | `8.0.6` | 自动查询上游 Release 失败时的回退 Tag |
| `GH_TOKEN` | 空 | 查询 GitHub Releases API 时携带的 Bearer Token |

常见构建示例：

```bash
# 使用 GitHub 加速前缀构建
GH_PROXY=https://ghfast.top/ bash scripts/build_on_fnos.sh

# 通过本地代理构建（同时加速 NuGet / npm / Docker 内网访问）
BUILD_PROXY=http://127.0.0.1:10809 bash scripts/build_on_fnos.sh

# 仅修改了 web_proxy.py / tun_manager.py / cmd/main 后快速复用上游产物重新打包
REUSE_EXISTING_UPSTREAM=1 bash scripts/build_on_fnos.sh
```

### 自动化校验（`scripts/verify_package.py`）

构建流程会自动调用，也可单独执行：

```bash
python3 scripts/verify_package.py
```

校验覆盖：
- 所有文本/脚本/配置文件严格使用 LF 换行符（无 CRLF）；
- `manifest`、JSON 配置文件与图标 PNG 尺寸有效性；
- `TunManager.build_singbox_config` 单元测试（IPv4 排除网段、飞牛域名直连、`.srs` 分流开关、`use_process_bypass=False` 模式）；
- 若存在 `app/server/bin/sing_box/sing-box`，调用真实 `sing-box check` 验证生成配置合法性；
- `web_proxy.py` 集成冒烟测试（静态页注入、免密会话轮询、401 自动刷新重试、SSE 流透传、屏蔽 `v2rayN.WebAPI` 自更新等）。

---

## 项目目录结构

```text
V2rayN-FN/
├── .github/
│   └── workflows/
│       └── build-fpk.yml       # GitHub Actions 云端自动构建与 Release 工作流
├── app/
│   ├── ui/
│   │   ├── config              # 飞牛桌面图标启动配置（url / iframe）
│   │   └── images/             # 桌面面板图标（64 / 128 / 256 px）
│   ├── tun_manager.py          # sing-box TUN 桥接、.srs 分流与内核 GID 绕过管理
│   ├── web_proxy.py            # 零依赖同源反向代理、免密会话注入与更新拦截
│   ├── server/                 # [构建产物，已忽略] v2rayN.WebAPI 与离线 bin/
│   └── webui/                  # [构建产物，已忽略] v2rayN-WebUI dist/
├── cmd/
│   ├── main                    # 应用启停、setpriv GID 隔离与残留进程清理
│   ├── install_init            # 安装初始化钩子
│   ├── install_callback        # 安装回调钩子
│   ├── upgrade_init            # 升级初始化钩子
│   ├── upgrade_callback        # 升级回调钩子
│   ├── config_init             # 配置初始化钩子
│   ├── config_callback         # 配置回调钩子
│   ├── uninstall_init          # 卸载初始化钩子
│   └── uninstall_callback      # 卸载回调钩子
├── config/
│   ├── privilege               # 声明 run-as: root（TUN 与路由规则需要）
│   └── resource                # 声明 data-share 共享目录 v2rayn-fn
├── scripts/
│   ├── build_on_fnos.sh        # 飞牛 NAS 本机一键构建脚本
│   ├── gen_icon.py             # 生成应用与桌面面板 PNG 图标
│   └── verify_package.py       # 包结构、LF、sing-box 配置与代理冒烟校验
├── wizard/
│   └── install                 # 安装向导提示页（免密说明与防失联提醒）
├── .gitattributes              # 统一 LF 换行与二进制文件属性
├── .gitignore                  # 排除 *.fpk、app/server/、app/webui/、__pycache__/
├── ICON.PNG / ICON_256.PNG     # 应用中心主图标
├── manifest                    # 飞牛 .fpk 包元信息（版本、架构、端口等）
└── README.md                   # 项目说明文档
```

---

## 常见问题与排障手册（FAQ）

### 1. 如何查看服务运行状态和日志？

```bash
# 查看应用主进程状态
/var/apps/v2rayn-fn/cmd/main status

# 分别查看后端、网关与 TUN 日志
tail -n 50 /var/apps/v2rayn-fn/var/webapi.log
tail -n 50 /var/apps/v2rayn-fn/var/webproxy.log
tail -n 50 /var/apps/v2rayn-fn/var/tun.log
```

### 2. 如何确认内核级 GID 绕过已生效且 CPU 正常？

```bash
# 检查 kernel_gid_bypass 是否为 true 以及 bypass_gid 值
curl -s http://127.0.0.1:15080/_fn/api/tun/status

# 确认 v2rayN.WebAPI 与 xray 的 GID 与 bypass_gid 一致，且 sing-box CPU 正常
sudo ps -eo pid,gid,pcpu,comm | grep -E 'sing-box|v2rayN|xray'

# 检查内核规则与 iptables 链
sudo ip -4 rule list | grep 8900
sudo iptables -t mangle -S V2FN_BYPASS
sudo iptables -t nat -S V2FN_NAT
```

### 3. 开启 TUN 时提示「本地 SOCKS5 端口 `127.0.0.1:10808` 未监听」？

请先在 WebUI 中确认已选定可用节点并启动代理核心；如果 WebUI 中修改了本地 SOCKS5 入站端口，请在 TUN 悬浮栏或 `/_fn/tun` 页面将「SOCKS5 端口」同步修改为一致的端口后再开启。

### 4. 开启 TUN 后部分国内应用或网站（如 Lucky 在线更新）无法连接？

1. 确认 WebUI 内的路由模式已设为**绕过大陆（白名单）**，而非全局代理；
2. 确认 `/_fn/api/tun/status` 中 `bypass_cn` 为 `true`，且 `cn_rulesets` 包含 `geoip-cn`、`geosite-cn`、`geosite-geolocation-cn`；
3. 若国内应用的更新域名未被规则集覆盖，可在 WebUI 路由规则中将该域名加入直连。

### 5. `tun.log` 中偶发 `router: process DNS packet: unpack request: dns: overflowing header size`？

这是本机或局域网中某些进程（常见于 BT/P2P 客户端或网络探测）向 53 端口发送了非标准 UDP 报文，`sing-box` 解析失败后直接丢弃并记录一条错误日志，不影响正常 DNS 解析，也不会拉高 CPU，可放心忽略。

### 6. 极端情况下如何通过 SSH 紧急关闭 TUN 恢复网络？

```bash
sudo python3 /var/apps/v2rayn-fn/target/tun_manager.py stop
```

该命令会终止 `sing-box` 进程，自动清理 `V2FN_BYPASS`、`V2FN_NAT` 链与 `pref 8900` 策略路由，并将 `tun.json` 中的 `enabled` 重置为 `false`。

### 7. 如何修改默认 Web 管理端口 `15080` 或内部 API 端口 `5080`？

编辑 `/var/apps/v2rayn-fn/etc/v2rayn-fn.env`，调整 `V2RAYN_WEB_PORT` / `V2RAYN_API_PORT` 后重启应用：

```bash
sudo /var/apps/v2rayn-fn/cmd/main restart
```

（若同步修改了 `V2RAYN_WEB_PORT`，飞牛桌面图标仍会指向 `app/ui/config` 中打包时的端口 `15080`，如需桌面图标同步跳转请修改 `app/ui/config` 与 `manifest` 后重新打包。）

---

## 版本演进记录（Changelog）

- **`0.2.11`**：引入内核级 GID（`setpriv`）+ `fwmark 255` + `MASQUERADE` 防回环绕过机制，移除高开销 `process_name` 规则，彻底修复开启 TUN 后订阅批量测速全超时以及 `sing-box` CPU 占用过高（~107% -> ~1%）的问题；`/status` 新增暴露 `bypass_gid` 与 `kernel_gid_bypass`。
- **`0.2.10`**：TUN 桥接收敛为纯 IPv4 模式并默认开启绕过中国大陆（加载本地 `geoip-cn` / `geosite-cn` / `geosite-geolocation-cn` `.srs` 规则集）；悬浮栏与 `/_fn/tun` 页面新增分流模式切换；`scripts/build_on_fnos.sh` 新增持久缓存、`BUILD_PROXY`、`LOCAL_BIN_DIR` 与 `REUSE_EXISTING_UPSTREAM` 增量构建支持。
- **`0.2.9`**：彻底屏蔽 WebUI 对 `v2rayN.WebAPI` 的在线自更新，解决上游 prerelease 检查失败拖垮核心/Geo 批量更新以及误覆盖高 glibc 官包的风险。
- **`0.2.8`**：移除面向用户的管理密钥登录向导，改为本地/局域网免密直入；强化 `web_proxy.py` 自动会话 Token 刷新与冷启动轮询；修复 `tun_manager.py` 启动成功后才持久化 `enabled: true`；对齐 `scripts/build_on_fnos.sh` 与 GitHub Actions 构建逻辑；扩展 `cmd/main` 停止时的多路径核心进程清理。

---

## 致谢与上游项目

- [2dust/v2rayN](https://github.com/2dust/v2rayN) — 核心代理管理与 `v2rayN.WebAPI`
- [2dust/v2rayN-WebUI](https://github.com/2dust/v2rayN-WebUI) — 现代化 Web 管理界面
- [SagerNet/sing-box](https://github.com/SagerNet/sing-box) — 本机 TUN 桥接与 `.srs` 规则集引擎
- [XTLS/Xray-core](https://github.com/XTLS/Xray-core) — 主力代理内核
- [MetaCubeX/mihomo](https://github.com/MetaCubeX/mihomo) — 可选代理内核
- 飞牛 OS（fnOS）`fnpack` 打包工具
