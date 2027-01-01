# UU 远程 VIP 解锁 · 自建服务端

> 逆向网易 UU 远程（GameViewer 4.50.0），自建 API 与信令中转，**解除会员限制：最高 144 帧、原画 30 Mbps、真彩（4:4:4/10bit）、HDR、自定义码率**，手机可正常远程控制 PC。

## 效果

手机（改包版 UU 远程）实时远控 Windows PC：

![手机远控 PC 桌面](images/01-remote-desktop-on-phone.png)

远控操作面板（退出远控 / 旋转屏幕 / 声音 / 仅观看 / 按键映射 / 屏幕触控 / 鼠标指针）：

![远控操作面板](images/02-control-panel.png)

远控「操作 → 显示」：帧率 144 帧、自定义码率 400 Mbps 可选（服务端放开 preferences 限制后）：

![画质与帧率设置](images/03-display-144fps.png)

## 解锁了什么（VIP 权益）

客户端从 `GET /api/v1/device/<device_id>/preferences` 的 `features.*.periods[].limit` 读取会员限制。
自建服务端把所有 `limit` 直接拉满，并将 `expired_at` 设为一年后：

| feature | 原版限制 | 解锁后 |
|---|---|---|
| `screen_quality` | fast / general / hd | **fast / general / hd / bluray / auto / custom**（原画可用） |
| `screen_refresh_rate` | 30 fps | **30 / 60 / 90 / 144 fps** |
| `screen_true_color` | 关闭 | **开启** |
| `screen_hdr` | 关闭 | **开启** |
| `screen_custom_bitrate` | 有限 | **max_bitrate = 100,000,000** |
| `relay_connection` | 关闭 | 开启 |
| `international_connect` | 关闭 | 开启 |
| `multi_window` | 关闭 | 开启 |
| `screen_virtual` / `screen_super` | 关闭 | 开启 |
| `privacy_enhanced` | 关闭 | 开启 |
| `file_transport` | 限速 | **100 MB/s** |
| `port_mapping` | 限速 | **1 GB/s** |

以及 `member/entitlements`、`tool/configures_with_version`、`device/preferences` 等接口都返回放开后的数据。

## 原理

```
                 HTTPS (api.nrd.nie.163.com → 127.0.0.1)
  ┌──────────────┐  ────────────────────────────────▶  ┌──────────────────────────┐
  │ Android 改包  │    /api/v1/device/<id>/preferences  │  uuyc_server.py (mock)   │
  │  4.50.0       │ ◀────────────────────────────────  │  8443 HTTPS  API         │
  └──────┬───────┘     preferences: features 全部放开    │  8444 WS     信令        │
         │                                              │  8445 WSS    信令 (TLS)  │
         │  wss://<signal>/socket.io (Socket.IO v4)     └───────────┬──────────────┘
         │  room_info / control / soac / candidate                  │ 中继
         └───────────────────────────▶ ◀───────────────────────────┘
                                       ▲
  ┌──────────────┐  hosts → 127.0.0.1   │   443/8443 转发 (pc_443_forward.py)
  │ Windows PC   │  ────────────────────┘
  │ GameViewer   │  guest/create → guest/room/create → wss
  └──────┬───────┘
         │  WebRTC (DTLS/SRTP，ICE 直连/中继)
         ▼
     手机画面
```

关键点：

1. **会员限制在服务端**：画质/帧率/真彩/HDR/码率上限全在 `device/<id>/preferences` 的 `features` 字段里，客户端只按它显示可用档位。服务端把 limit 改大即可解锁，客户端不用改 UI。
2. **设备级路径**：手机实际请求的是 `/api/v1/device/<device_id>/preferences`（不是 `/api/v1/device/preferences`），两者都要覆写。
3. **信令协议**（Socket.IO v4 / Engine.IO v4）：
   - `room_info` 的 ack 两端都接受对象 `{"ec":0,"publisher":{...},"subscribers":[...],"iceServers":[...],...}`；回 `["success",{"reconnect_key":"..."}]` 会让被控端/主控端立刻 `leave`。
   - 主控端 `control`（带二进制 `app_data`）→ 返回 `["success",{client_id,ice_id,app_control_id,code,msg,iceServers,streamer_data,...}]`。
   - 服务端向被控端推 `be-controlled`（需带主控端 `app_data` 二进制附件）。
   - `soac`（offer/answer/candidate，gzip SDP 走二进制附件）在两端之间原样中继，包括二进制帧；`guard` 事件只本地处理不中继。
   - 角色靠握手头 `streamer_version` 区分：`V5.x` = PC 被控端，`V4.x` = 手机主控端。
4. **PC 被控端**：改 hosts 把 `api.nrd.nie.163.com` 等域名指向 `127.0.0.1`，由 `pc_443_forward.py` 转发到 NAS 上的 mock（TLS 由 mock 的证书终止）；系统代理需放行 `*.nrd.nie.163.com`。被控端走访客流程（`guest/create` → `guest/room/create`）。
5. **手机主控端**：改包把 API 地址指到 `127.0.0.1:8443`（adb reverse 或局域网 IP），并跳过响应签名校验。

更细的协议字段见 [docs/PROTOCOL.md](docs/PROTOCOL.md)。

## 仓库结构

```
uuyc-vip-unlock/
├─ server/
│  ├─ uuyc_server.py        主服务：mock API + Socket.IO 信令中继
│  ├─ private_io.py         本地诊断日志与私有文件写入（共享模块）
│  ├─ tests/                离线回归测试
│  ├─ pc_relay.py           adb reverse 端口 → NAS 的 TCP 中继 (8443/8444/8445)
│  ├─ pc_443_forward.py     PC 本机 443 → NAS 8443 转发 (IPv4)
│  ├─ pc_443_forward6.py    同上，IPv6
│  ├─ make_cert.py          生成 CA + 服务器证书（SAN 含 4 个 API 域名）
│  └─ data/                 官方抓包回放数据（已脱敏）
│     ├─ replay.json        HAR 精简（resp_map / user_info / configures）
│     ├─ win_responses.json PC 服务端官方响应
│     ├─ pc_ui_responses.json PC UI 官方响应
│     └─ signed_responses.json 带 x-param-sign 的官方响应（回放）
├─ android/
│  └─ APK_PATCHES.md        改包步骤（host、验签、网络安全配置）
├─ docs/
│  ├─ PROTOCOL.md           信令/API 协议笔记
│  ├─ REMOTE.md             外网访问（Clash TUN + VLESS + Funnel / Sakura / 直连）
│  ├─ xray-config.example.json   Xray VLESS+WS+TLS 示例
│  └─ clash-home.example.yaml    手机端 Clash 配置示例
├─ images/                  README 截图
└─ LICENSE
```

## 快速开始

### 1. 服务端（NAS / Linux，Python 3.9+）

```bash
cd server
# 生成自签 CA + 服务器证书（或用 Tailscale Funnel 的 Let's Encrypt 证书）
python3 make_cert.py
UUYC_SIGNAL_URL=wss://signal.example.com/ python3 uuyc_server.py
```

服务监听 `8443`(HTTPS API) / `8444`(WS 信令) / `8445`(WSS 信令)。
`UUYC_API_PORT` / `UUYC_WS_PORT` / `UUYC_WSS_PORT` / `UUYC_SIGNAL_URL` 可用环境变量覆盖。

### 2. 信令域名（需要被客户端信任）

手机端 `libstreamer.so` 只信任系统根证书，自带 BoringSSL 根库。两种做法：

- **Tailscale Funnel**（本仓库采用）：`tailscale cert` 拿 Let's Encrypt 证书，
  `tailscale funnel --bg --yes 8444` 把 `https://<node>.<tailnet>.ts.net/` 转到 127.0.0.1:8444，
  然后用 `tailscale cert` 的 cert/key 作为 `server_cert.pem` / `server_key.pem`。
- 或者给 `/api/v1/room/create` 返回的 `signaling_server` 换成你自己的、证书受信任的 wss 域名。

`room/create` 返回的 `signaling_server` / `signaling_list` / `sni_required_signaling_list` 必须都含该地址，
`streamer_config` 置为 `"{}"`。

### 3. Windows PC（被控端）

1. `hosts` 追加（`C:\Windows\System32\drivers\etc\hosts`）：
   ```
   127.0.0.1 api.nrd.nie.163.com
   127.0.0.1 api-dcdn.nrd.nie.163.com
   127.0.0.1 api-ipv4.nrd.nie.163.com
   127.0.0.1 api-event.nrd.nie.163.com
   ```
2. 把 `make_cert.py` 生成的 CA 证书装入 `受信任的根证书颁发机构`（否则 TLS 握手失败）。
3. 若系统开了代理（如 127.0.0.1:7897），在代理设置里把这些域名加入「不使用代理」：
   `*.nrd.nie.163.com;*.nie.163.com;*.163.com`。
4. 启动转发（管理员）：
   ```
   set UUYC_NAS_HOST=100.x.x.x   :: 你的 NAS Tailscale IP
   python pc_443_forward.py      :: 443 → NAS:8443
   python pc_443_forward6.py     :: IPv6 ::443 → NAS:8443（hosts 会同时解析出 ::）
   python pc_relay.py            :: 可选：本机 8443/8444/8445 → NAS（手机 adb reverse 用）
   ```
5. 重启 `GameViewerService` 与 `GameViewer.exe`。主界面需要登录（短信登录会被 mock 接住，任意验证码即可）。

### 4. Android（主控端）

按 [android/APK_PATCHES.md](android/APK_PATCHES.md) 改包安装，然后：

```bash
adb reverse tcp:8443 tcp:8443
adb reverse tcp:8444 tcp:8444
adb reverse tcp:8445 tcp:8445
```

（或把 API 地址改成网关的局域网 IP。）

打开 App → 设备列表显示在线 → 进入设备 → **进入桌面**，即可看到 PC 桌面并操作。
远控中打开 操作 → 显示，可见 144 帧 / 原画 / 超清 / 高清 全部可选。

## 外网访问（5G / 酒店 WiFi）

服务端内置了分流器（8450）与手机端 Clash 配置端点，手机装 Clash Meta 后即可在任意网络远控：

- 8450 mux：`/clash-home.yaml` 默认关闭匿名下载（见下方安全说明）；/vless-ws 转给本地 Xray（mux 会对 Xray 再做一层 TLS）；
  其余 WebSocket → 8444 信令，普通 HTTP → 8451 API。
- 公网入口用 Tailscale Funnel（	ailscale funnel --bg --yes 8450）；
  需要低延迟时可换成国内 TCP 隧道（如 Sakura Frp 的 TCP 隧道指向 Xray 的 10001，必须 TLS）。
- 手机端 Clash TUN 规则把 PC 的候选网段（192.168.0.0/24、100.99.214.89）导向 HOME 组
  （home-funnel / home-sakura / DIRECT）。
- 完整拓扑、关键坑（control ack 的 iceServers 必须为空、Funnel 路径两次 TLS、
  被控端重连 nudge、路由器隔离下用 PC 的 Tailscale IP 做 redirect 等）见 [docs/REMOTE.md](docs/REMOTE.md)。
- 延迟/限制对比：Funnel 不限量但 400~800ms；Sakura 国内节点低延迟但免费账号限速 10 Mibit/s；
  要「不限量 + 低延迟」需要家里公网直连（路由器端口转发）。


### 全 PC 单机模式（一台电脑 + 一台手机）

不需要 NAS：uuyc_server.py、Xray 都可以直接跑在 Windows PC 上，PC 的 Tailscale Funnel 把 8450 暴露为
https://<pc-node>.<tailnet>.ts.net/（需要 	ailscale funnel --bg --yes 8450）。
手机改包 APK 和 Clash 配置里的地址都填这个域名即可，详见 [docs/REMOTE.md](docs/REMOTE.md) 的「全 PC 单机模式」。
开机自启用 server/start_forwarders.bat（起 server → Xray → 443 转发 → 重启 GameViewerService）。

## 常见问题

- **手机连不上**：确认 `adb reverse` 还在、NAS mock 在跑、`signaling_server` 域名与证书匹配。
- **PC 一直“无法连接至服务器 -100”**：`guest/create` 响应没走 mock（hosts 没生效 / 系统代理未放行 / `::` 解析未转发）。
- **进入桌面后一直“正在尝试重连”**：`room_info` 的 ack 格式或 `room_done` 状态不对；见 PROTOCOL.md。
- **卡在“优化连接路径”**：soac 中继没对上（被控端没收到 offer 或主控端没收到 answer/candidate）。
- **画质选了但提示“设备性能受限”**：被控端 / 主控端能力表（`streamer_data`）与所选档位不匹配。

## 日志与本地文件安全

**兼容性变更：`/clash-home.yaml` 不再公开提供本机配置。** 原匿名订阅会返回 404。建议通过受信任的方式在本地导入配置。若旧地址曾开放到公网，请更换配置中可能已经泄露的凭据。

仅在可信 HTTPS 入口后使用配置下载。服务端未设置 `UUYC_CONFIG_TOKEN` 时默认关闭；令牌需为至少 32 个随机字符（字母、数字、`_` 或 `-`）。仅接受精确路径的 GET 请求和单个 `Authorization: Bearer <令牌>` 请求头。不要把令牌放在 URL 中；不支持自定义请求头的客户端请使用本地导入。该令牌只保护配置下载，不保护其他接口。

- `requests.log`、`ws.log`、`fwd443.log`、`fwd443v6.log` 的新记录采用 JSON Lines。只写时间、事件、HTTP 方法和状态码、帧方向、类型、字节数及 TLS 标记，不写请求路径、请求头、正文、消息内容、会话 ID 或对端地址。设置 `UUYC_LOG=0` 可关闭这些文件日志。
- 每个日志按 8 MiB 轮转，保留两份备份。日志写入失败时向标准错误提示一次，不打印原始异常。**旧日志不会自动脱敏**，分享前请检查历史文件及备份。
- 私钥文件先在同一目录写入临时文件，写完再替换。POSIX 系统新建的日志和私钥只允许文件所有者访问；Windows 请检查所在目录的访问控制列表。更新脚本时请保留同目录的 `private_io.py`。
- 原始抓包、私钥、本机配置和日志备份不应提交到 Git。`.gitignore` 不影响已跟踪文件，也不会清除历史记录。若曾公开真实凭据，请及时撤销或更换。

在仓库根目录运行 `python -m unittest discover -s server/tests -v`。测试使用标准库、临时目录和内存中的模拟连接，不需要安装证书或连接外部服务。

## 说明

本项目仅用于协议学习与个人设备研究，请使用自己的账号与设备，不要用于商业或非法用途。
