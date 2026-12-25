# v2rayN-FN (飞牛 OS 原生 `.fpk` 版)

基于官方 [2dust/v2rayN](https://github.com/2dust/v2rayN) (`v2rayN.WebAPI`) 与 [2dust/v2rayN-WebUI](https://github.com/2dust/v2rayN-WebUI) 构建的飞牛私有云 (fnOS, `x86_64`) 原生 `.fpk` 应用包，无需软路由即可在飞牛 NAS 上实现浏览器可视化管理、显式代理及本机 TUN 模式全局分流。

## 架构说明

- **后端 (`v2rayN.WebAPI`)**：通过 `mcr.microsoft.com/dotnet/sdk:10.0` 自包含编译并校验兼容飞牛 OS 底座的 `glibc 2.36`（避免上游包因 `glibc 2.39+` 导致无法启动的问题），仅监听 `127.0.0.1:5080`。
- **同源网关 (`app/web_proxy.py`)**：零第三方依赖的 Python 3 反向代理服务，监听 `0.0.0.0:15080`，同时托管 `v2rayN-WebUI` 静态页面与转发 `/api/*`（含 SSE 实时日志流 `/api/events`），自动剥离跨域头并在本地/局域网模式下自动透明管理后端内部会话，实现浏览器免密直入。
- **离线内核预置**：打包时自动从上游 Release 提取 `xray` / `sing-box` / `mihomo` 内核及 `geoip.dat` / `geosite.dat`，安装后无需联网下载内核即可直接启用。
- **Root 权限 (`config/privilege`)**：声明 `run-as: root`，支持在 `sing-box` 下创建 TUN 虚拟网卡接管系统流量。

## 如何构建 `.fpk` 安装包

### 方式一：GitHub Actions 自动构建

1. 将本仓库推送到你的 GitHub 仓库。
2. 打开仓库的 **Actions** -> **Build v2rayn-fn fpk (x86_64)** -> 点击 **Run workflow**（或推送 `v*` 标签自动触发 Release）。
3. 构建完成后在 Artifacts 中下载：
   - `v2rayn-fn-<版本>-x86_64.fpk`（推荐，点击桌面图标在新浏览器标签页打开管理面板）
   - `v2rayn-fn-<版本>-iframe-x86_64.fpk`（在飞牛桌面内嵌窗口打开管理面板）

### 方式二：在飞牛 NAS 本机通过 SSH 一键构建（免 GitHub）

利用飞牛 OS 自带的 Docker、Python 3 和 `curl`，无需额外安装 `.NET`、`Node.js`、`git` 或 `jq`：

1. 将本仓库文件夹上传到飞牛 NAS（例如 `/vol1/1000/v2rayn-fn`）。
2. SSH 登录飞牛 NAS，进入目录并运行：
   ```bash
   cd /vol1/1000/v2rayn-fn
   bash scripts/build_on_fnos.sh
   ```
   > 当前用户若已加入 `docker` 组可直接运行；否则请加上 `sudo`。如网络访问 GitHub 较慢，可附带加速代理变量：`GH_PROXY=https://ghfast.top/ bash scripts/build_on_fnos.sh`。
3. 构建完成后，在当前目录生成 `.fpk` 安装包，可直接通过 CLI 安装或网页端手动上传：
   ```bash
   sudo appcenter-cli install-fpk ./v2rayn-fn-0.2.11-x86_64.fpk
   ```

## 安装与使用

> [!NOTE]
> 本应用面向**局域网/本地环境免密使用**，请勿将管理端口 `15080` 直接暴露至公网。后端内部仍自动生成随机密钥存于 `/var/apps/v2rayn-fn/etc/v2rayn-fn.env`，仅由本地 `web_proxy.py` 自动维护会话，无需手动输入或查看。

1. 登录飞牛 OS 桌面 -> **应用中心** -> 右上角 **手动安装** -> 上传 `.fpk` 文件。
2. 安装完成后点击飞牛桌面的 **v2rayN-FN** 图标（或浏览器访问 `http://<飞牛IP>:15080`），即可自动免密进入管理页面，添加订阅、切换节点与配置路由。
3. **组件更新说明**：`v2rayN.WebAPI` 本体由飞牛 `.fpk` 安装包托管升级（WebUI 中已屏蔽其在线自更新，避免上游高 glibc 官包不兼容或触发批量更新熔断）；`Xray`、`Mihomo`、`sing-box` 与 `Geo 文件` 可直接在 WebUI 的「更新/备份」页面在线检查并更新。

## 代理模式与防失联提示

- **显式代理**：默认本地代理端口（如 `10808` SOCKS5 / `10809` HTTP，具体以 WebUI 设置为准），可供 Docker 容器或局域网设备填写 `飞牛IP:端口` 使用。
- **TUN 模式（本机全局/分流）**：
  - 由于上游 `v2rayN.WebAPI` 未包含桌面端 TUN 控制界面，`v2rayn-fn` 内置了基于 `sing-box` 的 **TUN 桥接控制页**：点击页面右下角的 **「TUN 开关」** 悬浮控件（或直接访问 `http://<飞牛IP>:15080/_fn/tun`），即可直接一键开启/关闭本机 TUN 模式。
  - TUN 桥接仅接管 IPv4 流量，默认通过本地 `geoip-cn` / `geosite-cn` 规则集就地直连中国大陆流量，并自动放行局域网私有网段（`192.168.0.0/16`、`10.0.0.0/8`、`172.16.0.0/12`）及本地核心进程，避免国内网站异常、路由回环或飞牛后台/SSH 失联；可在 TUN 面板中按需切换「绕过中国大陆 / 全局代理」。
