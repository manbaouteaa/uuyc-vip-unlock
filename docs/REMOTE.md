# 外网访问（5G / 酒店 WiFi）方案

LAN 内手机与 PC 同网段时可直接连。要离开家/同网段也能远控，需要一条能到达家里 PC 的通道。
本方案用「Clash Meta（手机 TUN 模式）→ 自定义代理 → NAS 服务端分流器 → Xray → PC 的 Tailscale IP」实现，
不依赖官方服务器。

## 拓扑

```
手机 UU远程
  │ (候选地址：PC 的 192.168.x.x / 100.99.x.x)
  ▼
Clash Meta (TUN, 规则 IP-CIDR → HOME 组)
  │   HOME = select(home-funnel, home-sakura, DIRECT)
  │   AIR  = url-test(机场订阅里的节点, 每 300s 测速)
  ▼
home-funnel : VLESS + WS + TLS → ugreen-nas.tail75ca0a.ts.net:443
              （可选 dialer-proxy: AIR，经机场节点中转）
    或 home-sakura : VLESS + WS + TLS → frp-sea.com:26126（Sakura Frp 国内隧道）
  ▼
NAS uuyc_server 分流器 :8450
   ├─ /clash-home.yaml            → 默认关闭；仅限授权下载本机配置
   ├─ /vless-ws                   → 转给 127.0.0.1:10001（mux 自己再做一层 TLS）
   ├─ Sec-WebSocket-Key 存在      → 信令 WebSocket :8444
   └─ 其它                        → 纯 HTTP API :8451
  ▼
NAS Xray 127.0.0.1:10001  (VLESS + WS + TLS, path /vless-ws)
   └─ freedom 出站 redirect → <PC 的 Tailscale IP>:原端口（finalRules allow）
  ▼
PC GameViewer 被控端
```

## 服务端需要启动的东西

1. `uuyc_server.py`（8443 HTTPS API / 8444 WS 信令 / 8445 WSS 信令 / 8450 mux / 8451 纯 HTTP API）
2. Xray（VLESS+WS+TLS，监听 127.0.0.1:10001，路径 `/vless-ws`，证书可用 Tailscale 的 Let's Encrypt 证书）
   - 示例配置见 `xray-config.example.json`
3. 一个公网 HTTPS 入口（本方案用 Tailscale Funnel）：
   ```
   tailscale funnel --bg --yes 8450
   ```
   Funnel 会终止 TLS，因此 mux 转发 `/vless-ws` 给 Xray 时需要自己再包一层 TLS（已在
   `uuyc_server.py` 的 `_mux_handle` 里实现），否则 Xray 会报
   `client sent an HTTP request to an HTTPS server`。
4. 手机端 Clash Meta 配置见 `clash-home.example.yaml`（TUN + 规则）。
   - 必须关闭 Clash 的「绕过私有网络（Bypass private networks）」，否则 192.168.x 的流量不进 TUN。
   - `HOME` 组里选 `home-funnel`（不限量、但 Funnel 走海外入口约 400~800ms）或
     `home-sakura`（国内节点延迟低、但 SakuraFrp 普通用户限速 10 Mibit/s）。

## 关键坑（排查记录）

- **`control` ack 里的 `iceServers` 必须是 `[]`**，`room_info` 里的 `iceServers` 保持原值
  （`stun:stun.l.google.com:19302`）。把 STUN 改成国内可用地址后，客户端不再发 `soac` offer，
  会一直卡在「建立服务器连接」。
- **Funnel 路径的两次 TLS**：Funnel 已终止 TLS，客户端到 Xray 是明文；Xray 的入站如果开了
  `security: tls`（为了 Sakura 隧道），mux 转发时必须先对 Xray 做 TLS 再 pipe。
- **Sakura Frp 节点禁止明文 HTTP**（返回 501 要求 HTTPS），所以 Sakura 那条隧道必须
  VLESS+WS+TLS，且隧道本地端口指向 Xray 的 TLS 端口（10001），不是 mux 的 8450。
- **NAS 和 PC 虽然都是 192.168.0.x，但两边不通**（路由器隔离，`No route to host`）。
  Xray 的 freedom 出站用 `"redirect": "<PC 的 Tailscale IP>:0"` 把目标改写到 PC 的
  Tailscale 地址并保留原端口；同时 Clash 的规则要把 PC 的候选 IP 都导向 HOME
  （`192.168.0.0/24`、`192.168.0.103`、`100.99.214.89`）。
- **PC 端转发脚本要开机自启**：`pc_443_forward.py` / `pc_443_forward6.py` / `pc_relay.py`
  建议做成开机计划任务；并且在转发起来后重启一次 `GameViewerService`，
  否则被控端在启动时访问 API 失败就不会再重试（信令里看不到 V5 连接）。
- **退出房间/切网络后会话卡死**：被控端（V5）重连后不会重新协商 ICE。服务端加了 nudge：
  检测到 V5 重连且最近 10 分钟内有 `control`，就把旧的 V4（主控）连接强关，
  逼手机 App 走“正在尝试重连”重新发起 `room_info → control → soac`。
- **打洞不可行**：libstreamer 不会用 `iceServers` 里的 STUN 生成 `srflx` 候选（只有 host），
  改 STUN 没用。

## 延迟与限制

| 路线 | 延迟 | 限制 |
|---|---|---|
| 局域网直连（同网段） | 低 | 只能同网段 |
| Tailscale Funnel（home-funnel） | 400~800ms（海外入口） | 不限量 |
| Sakura Frp（home-sakura） | 国内节点低延迟 | 10 Mibit/s 限速 + 流量额度 |
| Clash 机场节点 → Funnel 链 | 更慢（节点本身延迟高） | 看机场订阅 |
| 家里公网直连（路由器端口转发） | 20~50ms | 无限量；需要路由器后台权限 |

免费方案里「不限量 + 低延迟」只能靠家里公网直连（路由器端口转发）；UPnP 关闭且无公网 IPv6 时无解。
\n
## 全 PC 单机模式（一台电脑 + 一台手机，不需要 NAS）

mock API、信令、mux、Xray 全部跑在 PC 上，用 PC 自己的 Tailscale Funnel 把 8450 暴露成公网 HTTPS。

1. 电脑装 Tailscale 并登录同一 tailnet，开 Funnel：
   `powershell
   tailscale funnel --bg --yes 8450
   `
   得到 https://<pc-node>.<tailnet>.ts.net/（实测：win-pc-new.tail75ca0a.ts.net）。
2. PC 上运行 uuyc_server.py，环境变量：
   `powershell
   set UUYC_BASE=<工程根目录>
   set UUYC_SIGNAL_URL=wss://<pc-node>.<tailnet>.ts.net/
   `
3. 下载 Xray（Xray-windows-64.zip），配置见 xray-config.pc.example.json
   （VLESS+WS+TLS 监听 127.0.0.1:10001，路径 /vless-ws；freedom 出站直接拨号，不需要 redirect）。
4. 443 转发 pc_443_forward.py / pc_443_forward6.py 的目标改成 127.0.0.1:8443
   （PC 被控端 hosts 命中 127.0.0.1 后进本机 API）。
5. 手机端：改包 APK 的 API 主机 = <pc-node>.<tailnet>.ts.net（3 处 const-string）；
   Clash 配置里 home-funnel 的 server / servername 也是它。配置可能包含私密凭据，
   请优先本地导入，不再支持匿名订阅。访问限制见 [日志与本地文件安全](../README.md#日志与本地文件安全)。
6. 开机自启：计划任务运行 server/start_forwarders.bat
   （按顺序起 server → Xray → 443 转发 → 重启 GameViewerService）。
