# IOSRecorder

Rootless 越狱 iOS（15–16，Dopamine + ElleKit）操作录制插件：把真实 UIKit 触摸（点击 / 滑动 / 长按）采集为结构化 JSON，并通过本机 HTTP 接口控制录制、导出结果。

- 主仓库：<https://github.com/HexYao6/IOSRecorder>
- Sileo 软件源：`https://hexyao6.github.io/repo/iosrecorder/`（仓库：<https://github.com/HexYao6/repo>，发布目录 `iosrecorder/`）
- 部署与运维手册：[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)

## 当前版本状态（0.4.6）

| 状态 | 结果 | 证据 |
|---|---|---|
| Build Passed | ✅ | GitHub Actions `build.yml`（main 分支构建成功） |
| Installed | ✅ | `dpkg -s com.hexy.iosrecorder` → `0.4.6`；测试 App 包 `com.hexy.iosrecorder.testapps 1.0.2` |
| Injection Passed | ✅ | SpringBoard 与 RecTest A/B 进程均有 `init.log` + `touch capture installed` 证据 |
| HTTP Tested | ✅ | HTTP 套件 23/23 + 单项 5/5（含控制租约与保险参数校验） |
| Device Tested | ✅ | 15 项测试 / 219 检查全部通过（全部在最终构建上执行，见 `release/0.4.6/device-test-report.json`） |
| Released | ✅ | Sileo 源 `https://hexyao6.github.io/repo/iosrecorder/` 的 `Packages` 已列出 0.4.6，DEB SHA256 与发布记录一致（详见 `release/0.4.6/RELEASE.md`） |

各状态不可互相替代；`0.3.1` 及更早版本未发布到软件源。

## 安装（Sileo）

1. Sileo → 来源（Sources）→ `+` → 输入 `https://hexyao6.github.io/repo/iosrecorder/`
2. 刷新后搜索 **IOSRecorder** 并安装（依赖 `mobilesubstrate`、`firmware (>= 15.0)`）

> 源地址必须全小写（仓库 `repo`、发布子目录 `iosrecorder`）：Sileo 会把主机路径转成小写，而 GitHub Pages 路径区分大小写。

签名公钥见软件源仓库 `iosrecorder/` 目录下的 `IOSRecorderRepo.asc` / `IOSRecorderRepo.gpg`。

## 仓库结构

```text
IOSRecorder/
├── Makefile / control / Tweak.x / IOSRecorder.plist   # Theos Rootless 工程与注入过滤
├── IOSRecorder/                 # Tweak 源码
│   ├── Logger.{h,m}             # 日志、数据目录 /var/mobile/Library/IOSRecorder、版本号
│   ├── DeviceIdentity.{h,m}     # bundle id / 进程名 / 系统版本 / pid
│   ├── TouchCapture.{h,m}       # swizzle -[UIApplication sendEvent:]，采集 Began/Moved/Ended/Cancelled
│   ├── EventClassifier.{h,m}    # click / swipe / long_press 分类
│   ├── IPCTransport.{h,m}       # Unix Domain Socket 跨进程上报（/var/mobile/Library/IOSRecorder/ipc.sock）
│   ├── RecorderCore.{h,m}       # 会话管理、去重、排序、导出数据
│   ├── JSONExporter.{h,m}       # 导出 JSON 文档
│   ├── ControlChannel.{h,m}     # 控制长连接服务（127.0.0.1:18082，租约/心跳/接管）
│   └── HTTPServer.{h,m}         # 原生 BSD socket HTTP 服务（127.0.0.1:18080）
├── TestApps/                    # 第四阶段测试 App（仅开发验证）：RecorderTestA / RecorderTestB
│   ├── Shared/RootViewController.m   # 三个感应区、轨迹可视化、测试编号、本地触摸日志
│   ├── AppA/Resources/Info.plist     # com.hexy.recorder.testapp.a
│   ├── AppB/Resources/Info.plist     # com.hexy.recorder.testapp.b
│   ├── entitlements.plist / Makefile / control
├── app/                         # 电脑端可视化控制台（本地 Web）
│   ├── server.py                # Flask 后端：iproxy 管理、设备代理、导出落盘/校验、日志
│   └── static/index.html        # 单页界面：连接、录制控制、实时事件、Canvas 轨迹、导出历史、日志
├── schemas/recording.schema.json     # 导出 JSON 的 JSON Schema (draft-07)
├── scripts/                     # 校验、HTTP 测试、Sileo 仓库生成与发布校验脚本
├── tests/                       # 阶段 2/4 自动化与交互式真机测试
├── release/0.4.6/               # 发布证据（真机测试报告与发布记录）
├── .github/workflows/build.yml   # 云端构建（Theos rootless DEB + 测试 App DEB）
├── .github/workflows/release.yml # 发布到软件源仓库 HexYao6/repo 的 iosrecorder/（校验→生成→签名→推送→Pages 验证）
├── reports/                     # 本地测试报告输出（gitignored）
└── logs/                        # 本地安装/设备/测试日志（gitignored）
```

## 工作原理

1. **注入**：`IOSRecorder.plist` 显式列出目标 bundle id（ElleKit 不支持 `*` 通配符，实测无效）。
2. **SpringBoard 进程**：启动 HTTP 服务 `127.0.0.1:18080`、控制通道 `127.0.0.1:18082` 与 IPC 服务端 `ipc.sock`；每个进程都会安装触摸捕获。
3. **触摸采集**：swizzle `-[UIApplication sendEvent:]`，按 `UITouch` 跟踪 Began/Moved/Ended/Cancelled；坐标按 `window.bounds.size` 归一化到 `[0,1]`；时间戳由 `UITouch.timestamp`（系统 uptime）换算为 Unix epoch，保证跨进程同一时间轴。滑动过程中处理 `coalescedTouchesForTouch:`（0.4.3 起）：UIKit 每帧合并的触摸事件里仍携带数字化的全部中间采样（通常 120Hz，而非 60Hz 的显示帧率），逐点按归一化步长 ≥ `0.0015` 采样、最多 4096 点（始终包含起点与终点；达到上限后自动隔点抽稀并加倍最小步长，超长滑动仍覆盖全程），与每点相对时间戳 `swipe.path_t` 一并上报，保留真实手指轨迹与速度曲线而非直线近似。
4. **分类规则**：最大归一化位移 ≥ `0.05` → `swipe`；位移 < `0.05` 且时长 ≥ `0.5s` → `long_press`；否则 `click`（位移优先）。
5. **跨进程上报**：注入 App/SpringBoard 通过 Unix Domain Socket 发送换行分隔 JSON `{"v":1,"kind":"action","action":{...}}`；服务端 `dispatch_async` 处理并回复 `{"ok":true}` / `{"ok":false,"error":"dropped"}`。
6. **去重**：同类型、时间差 ≤ `0.05s`、坐标差 ≤ `1e-3`（swipe 起终点都要匹配，duration 差 ≤ `0.05`）视为同一手势；优先保留前台 App 副本（替换 SpringBoard 副本）。SpringBoard 独占的系统手势保留。
7. **停顿记录（0.4.2）**：`/record/start` 可带 `pause_threshold`（秒，默认 `0` 关闭）。导出时对按时间排序后的相邻动作检查空闲间隔（`下一动作 timestamp - 上一动作结束`）；间隔 ≥ 阈值时插入合成 `pause` 动作（`timestamp`=上一动作结束时刻、`duration`=间隔、`bundle_id`=上一动作所在 App、`event_id`=`pause-<上一事件id>`、`after_event_id`=上一事件 id）。
8. **录制开关**：`start` 时由 SpringBoard 写 `/var/mobile/Library/IOSRecorder/recording.state`，`stop`/respring 删除；注入进程仅在文件存在时捕获。respring 会重置录制状态与会话。
9. **设备不留历史（0.4.6）**：插件只在内存保留当前会话，不向磁盘写轨迹；停止后由控制台自动归档到电脑 `exports/`（含手动停止、空闲/最长/最大动作自动停止）。
10. **控制通道与租约（0.4.6）**：设备在 `18082` 提供换行分隔 JSON 长连接。客户端先发 `{"v":1,"kind":"hello","client_id":"..."}`，设备回 `{"ok":true,"lease_ms":5000}`，之后每 ~1.2s 发 `{"kind":"ping"}` 换 `pong`；设备推送 `state` / `discarded` 事件。同一时间只服务一个活跃控制客户端（每连接独立线程）；连接 ping 超时 5s 后断开，再给 5s 宽限，同 `client_id` 在宽限内重连可恢复，否则录制中会话立即丢弃（`client_disconnected`）。若旧连接已静默 ≥2s（控制台进程被杀、USB 隧道未回传 FIN），新客户端可直接接管；不同 `client_id` 接管时丢弃旧录制（日志 `source=superseded`）。
11. **开始录制的前置条件（0.4.6）**：`POST /record/start` 必须带 `client_id` 且与当前在线的控制客户端一致，否则 409 `no_client_connected` / `client_not_authorized`；没有控制台连接就无法开始录制。
12. **自动停止保险（0.4.6）**：`/record/start` 支持 `idle_timeout_s`（默认 30s，0 关闭，1–3600）、`max_duration_s`（默认 3600s，0 关闭，1–86400）、`max_actions`（默认 50000，0 恢复默认，100–50000）。设备每 250ms 检查一次：`max_duration`/`max_actions` 到达即 **stop**（保留数据，`stop_reason` 对应）；`idle_timeout` 仅在已记录首个动作后计时，且活跃触摸（Began 经 IPC 上报 `activity` begin/ping/end，TouchCapture 每秒对按住的手指 ping，长按/长滑按住期间不算空闲）为 0 且静默 ≥ 阈值时 **stop**。以上停止均保留数据并触发控制台自动归档。
13. **设备休眠丢弃（0.4.6）**：录制中收到 Darwin 通知 `com.apple.springboard.lockcomplete` / `hasBlankedScreen` 时立即丢弃当前会话（不再保留、不导出、不归档），日志记录 `reason=device_sleep actions=N session=... source=lockcomplete|hasBlankedScreen`，控制台状态 `discarded=true` 并弹出提示。
14. **日志轮转（0.4.6）**：`service.log` 超过 512KB 轮转为 `service.log.1`，设备端占用有界。

## HTTP API（仅监听 127.0.0.1:18080，经 iproxy 访问）

统一错误格式：`{"error":{"code":"...","message":"..."}}`；状态码 `200/400/404/405/409/413`。

| 方法 | 路径 | 请求体 | 成功响应 |
|---|---|---|---|
| GET | `/health` | – | `{"status":"ok","service":"IOSRecorder","port":18080,"process_id":...,"bundle_id":"com.apple.springboard","system_version":"15.5.0","recording":bool,"session_id":...\|null,"version":"0.4.6","screen":{"points_width":375,"points_height":812,"pixels_width":1125,"pixels_height":2436,"scale":3}}` |
| POST | `/record/start` | `{"scope":"all","events":["click","swipe","long_press"],"client_id":"<控制通道 client_id>","pause_threshold":0.05,"idle_timeout_s":30,"max_duration_s":3600,"max_actions":50000}`（`client_id` 必填且必须是在线控制客户端；events 为该三类的非空子集；`pause_threshold` 0–3600 秒；三个保险参数可选，见工作原理 12） | `{"session_id":"session-yyyyMMdd-HHmmss-SSS-NNN","status":"recording","scope":"all","events":[...],"pause_threshold":0.05,"idle_timeout_s":30,"max_duration_s":3600,"max_actions":50000,"client_id":"..."}` |
| POST | `/record/stop` | – | `{"session_id":...,"status":"stopped","action_count":N,"stop_reason":"manual_stop","pause_threshold":T}` |
| GET | `/record/status` | – | `{"recording":bool,"session_id":...\|null,"scope":...\|null,"events":[...],"action_count":N,"pause_threshold":T,"stop_reason":"manual_stop\|idle_timeout\|max_duration\|max_actions\|device_sleep\|client_disconnected","discarded":bool,"has_first_action":bool,"active_touches":N,"idle_timeout_s":T,"max_duration_s":T,"max_actions":N,"idle_remaining_s":T\|null}`（`action_count` 含合成 pause；`idle_remaining_s` 仅在已开始空闲倒计时时给出） |
| GET | `/record/export` | – | `{"session_id":...,"screen":{...},"actions":[...]}`（JSON Schema 校验通过；按 timestamp、event_id 排序；`screen` 为采集设备的实际屏幕信息） |

错误码：`invalid_json`、`invalid_scope`、`invalid_events`、`invalid_pause_threshold`、`invalid_idle_timeout`、`invalid_max_duration`、`invalid_max_actions`、`already_recording`(409)、`not_recording`(409)、`no_client_connected`(409)、`client_not_authorized`(409)、`no_session`(404)、`not_found`(404)、`method_not_allowed`(405)、`bad_request`(400)、`payload_too_large`(413)、`internal_error`。

控制通道（`127.0.0.1:18082`，经 iproxy 转发）：换行分隔 JSON，`hello`→`{"ok":true,"lease_ms":5000}`；`ping`→`{"kind":"pong"}`；设备主动推送 `{"kind":"event","event":"state"|"discarded",...}`。控制台通过 `scripts/control_lease.py` 的 `ControlLease` 维持长连接。

### 导出 actions 字段

- 公共字段：`type`、`timestamp`(epoch 秒)、`bundle_id`、`process_id`、`event_id`(全局唯一)、`touch_id`
- `click`：`x`,`y`、可选 `duration`（0.4.3 起记录真实按住时长）
- `swipe`：`start:{x,y}`、`end:{x,y}`、`duration`，可选 `path`（`[{x,y}, ...]`，2–4096 个采样点（超长手势达到上限后自动抽稀继续采样），首尾等于 start/end；0.4.1 起采集）与 `path_t`（与 `path` 等长，每个点的相对时间戳，秒，首项 0、末项等于 duration；0.4.3 起采集）
- `long_press`：`x`,`y`、`duration`
- `pause`（0.4.2，合成）：`timestamp`、`duration`、`bundle_id`，可选 `event_id`、`after_event_id`（无触摸坐标）
- 像素字段（控制台导出时按目标分辨率追加，归一化坐标保留）：`click`/`long_press` 的 `x_px`、`y_px`；`swipe` 的 `start_px`、`end_px`、`path_px`；顶层 `screen`（采集设备）与 `target_screen`（导出目标：`id`/`label`/`pixels_width`/`pixels_height`/`source` 等）

Schema：`schemas/recording.schema.json`；校验器：`python scripts/validate_json.py --self-test`。

## 构建（GitHub 托管 Runner）

`build.yml` 在 push main / PR / workflow_dispatch 触发（Theos + iOS 15.6 SDK + ldid）：

- 编译 `IOSRecorder` rootless DEB（`/var/jb/usr/lib/TweakInject/...`）
- 编译测试 App DEB `com.hexy.iosrecorder.testapps`（`/var/jb/Applications/RecorderTestA.app|RecorderTestB.app`）
- 校验 schema / plist / 脚本，产出 `dist/`：两个 DEB、`build.log`、`deb-info.txt`、`deb-contents.txt`、`SHA256SUMS`、`build-info.json`

本项目**不使用 Self-hosted Runner**：真机测试在本地 Windows 手工执行，云端仅做构建与发布（外部 PR 无法在发布链路中写入）。

## Windows 自动化脚本

所有命令通过 `.\scripts\dev.ps1 <command>` 调用（详见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)）：

| 命令 | 作用 |
|---|---|
| `doctor` / `device` | 本机工具、代理、gh 登录检查 / 端口、SSH、设备信息检查 |
| `proxy` / `stopproxy` | 启动 / 停止 `iproxy 2222 22` 与 `iproxy 18080 18080` |
| `build` / `download` | 触发并等待 `build.yml` / 下载产物并校验 SHA256 与 `build-info.json` |
| `install` | 安装主 DEB 与测试 App DEB → `uicache -p` 注册 → `sbreload` → 注入检查 |
| `injection` / `part4` | 注入检查（`part4` 额外要求测试 App 注入） |
| `test` | 自动测试：设备连接、安装、注入、HTTP 套件、收集设备日志、汇总报告（交互式测试需人工操作手机，见 docs/DEPLOYMENT.md 4.2，运行前先停止控制台以释放 18082 租约） |
| `ui` | 启动电脑端可视化控制台（`http://127.0.0.1:8765`，自动打开浏览器；可传 `-NoBrowser`、`-Port`） |
| `report` | 打印 `reports/test-report.json` 摘要 |
| `release [-DryRun]` | 发布门禁校验；通过后触发 `release.yml` 并等待完成 |
| `open-a` / `open-b` / `logs` / `httptest` | 打开测试 App / 收集设备日志 / 单独运行 HTTP 套件 |

## 可视化控制台（电脑端本地 Web）

```powershell
.\scripts\dev.ps1 ui          # 等价于 python app\server.py，自动打开 http://127.0.0.1:8765/
```

页面为单页应用（无外网/CDN 依赖），后端只监听 `127.0.0.1:8765` 并代为管理 USB 隧道与请求设备服务：

- **设备连接**：显示 USB 设备、机型/iOS、屏幕分辨率（`UIScreen` 实测像素/点尺寸，旧插件按机型内置表回退）、插件版本与服务状态；「连接手机」自动检测设备并按需启动 `iproxy 18080 -> 18080`（端口已存在则复用外部隧道）并建立 18082 控制长连接（`ControlLease`，租约/心跳/自动重连），「断开」先停控制租约再停止由控制台启动的 iproxy。退出控制台时自动清理其启动的 iproxy。状态探测做了防抖与异步化：连续 3 次失败才判定断开（期间提示「连接波动 · 重试中」），`idevice_id`/`ideviceinfo` 后台刷新，`/api/record/live` 按 `(session_id, action_count)` 缓存，避免设备单线程 HTTP 服务被高频导出阻塞造成“已连接/未连接”闪烁。
- **录制控制**：选择事件类型（点击 / 滑动 / 长按）、「记录停顿」开关与阈值（以毫秒输入，默认 **50ms**，最小 10ms；发送给设备时换算为秒，如 50ms → `pause_threshold: 0.05`）、**自动停止保险**（空闲自动停止秒数，默认 30s，0 关闭；最长录制分钟数，默认 60min，0 关闭；最大动作数，默认 50000）、开始 / 停止录制，显示会话 ID、录制计时与实时统计（含停顿数）。50ms 阈值下几乎每次操作间隔都会插入 `pause`。开始录制要求控制通道在线（0.4.6）；空闲/最长/最大动作触发时设备自动停止，页面 toast 提示原因并**自动归档**到电脑 `exports/`；停止接口幂等（会话已自动停止时重复点击只提示“当前没有进行中的录制”）。
- **自动归档与设备不留历史（0.4.6）**：插件只在内存保存当前会话；页面后台每秒检查设备状态，发现会话已停止且未归档（手动停止、空闲/最长/最大动作自动停止）就自动导出并写入 `exports/`（schema 校验）；下次开始录制前也会归档上一条未归档会话。设备休眠/控制台断连导致录制被丢弃时不会归档，并弹出“本次录制已丢弃：设备休眠/控制台连接断开”。
- **实时事件**：录制中每秒轮询（事件数变化时才重新导出），以时间倒序表格显示类型、应用、坐标/轨迹、时长；`pause` 显示为「停顿 · 无操作停顿 · 时长」。
- **轨迹可视化**：Canvas 按手机竖屏比例绘制归一化坐标（0–1）网格，点击为圆点、长按为圆环；滑动按 `swipe.path` 逐点绘制折线（无 `path` 的旧数据回退为起终点直线）并带方向箭头，最新事件高亮。
- **导出**：选择「目标分辨率」（当前连接手机 / iPhone X 1125×2436 / iPhone XR 828×1792）后一键导出当前会话 JSON 到 `exports/`（`IOSRecorder_<会话>_<时间>_<目标>.json`，自动执行 schema 校验）；坐标保留 0–1 归一化值并附带该分辨率的像素字段（`x_px`/`y_px`、`start_px`/`end_px`/`path_px`），顶部写入 `screen` 与 `target_screen`。显示校验结果与类型统计，支持浏览器下载 / 新标签查看；下方列出历史导出（`GET /api/exports`）。
- **导出 AScript**：「导出 AScript」按所选目标分辨率把当前会话转换为 ascript 的 `mouse_actions` 指令列表（`exports/IOSRecorder_<会话>_<时间>_<目标>_ascript.py`，可用「下载 .py」取得）：`click` → `['click', x, y, 按住毫秒]`（0.4.3 起用录制的 `duration`，旧数据回退默认 80ms）、`long_press` → `['click', x, y, 按住毫秒]`、`swipe` → `['down']` + 按 **move 步长**重采样的 `['move', x, y, dt]` + `['up']`（默认 30ms：把 0.4.3 的 120Hz `path_t` 轨迹按时间插值重采样为每段约 30ms 的 move，段数 = 时长 // 步长，时长精确等于录制 `duration`，速度差异体现为每步像素位移；步长可在导出面板或 CLI `--move-step-ms` / API `move_step_ms` 调整为 5–1000ms；旧数据无 `path_t` 时按段长占比分摊）+ `['up']`、停顿 → `['sleep', ms]`（由动作时间戳推算，已扣除 click 按住时长，不重复计数）；`--standalone` / 独立脚本可在列表外附带 `run_mouse_actions` 运行器。命令行参数：`python scripts/convert_to_ascript.py recording.json -o out.py [--screen 1080 2400] [--click-ms 80] [--move-step-ms 30] [--min-sleep-ms 0] [--standalone]`（`--min-move-ms` 为旧的兼容别名）。
- **运行日志**：显示连接、iproxy 启停、控制通道连接/断开、录制与导出、自动归档等操作及设备拒绝原因（如 409 已录制/未连接控制台）。

后端 API 一览：`GET /api/status`、`POST /api/connect`、`POST /api/disconnect`、`POST /api/record/start`、`POST /api/record/stop`、`GET /api/record/live`、`POST /api/export`、`POST /api/export/ascript`、`GET /api/exports`、`GET /api/exports/<file>`、`GET /api/logs`。`exports/` 已在 `.gitignore` 中。

## 测试

- HTTP 自动化：`scripts/test_http.py`（23 项）与 `tests/test_http_health.py`、`test_record_start.py`、`test_export.py`
- 真机（阶段 4）：`tests/phase4_common.py` 为公共库；测试项：

| 测试脚本 | 内容 |
|---|---|
| `test_device_connection.py` | USB、iproxy 端口、SSH root、系统版本、rootless、`/health` |
| `test_installation.py` | 主 DEB 与测试 App DEB 安装、版本、plist、`uicache` 注册 |
| `test_injection.py` | 启动 A/B 后校验 `init.log`、`touch capture installed`、`last_init.json`、进程 pid |
| `test_click.py start/finish` | 测试 App 点击区 3 次点击；导出与 App 本地 UIKit 触摸日志 1:1 比对 |
| `test_swipe.py start/finish` | 滑动区 右/左/上 三次滑动；方向、起终点、时长、顺序 |
| `test_long_press.py start/finish` | 长按区 2 次长按；分类、时长、无重复 click |
| `test_cross_app.py start/switch/finish` | 录制中从 RecTest A 切到 RecTest B 各点击 1 次；bundle/pid/event_id/时间戳统一 |
| `test_abnormal_exit.py start/relaunch/finish` | 录制中 `kill -9` 测试 App 并重开，两次点击归属于不同 pid |
| `test_long_recording.py start/finish` | 120 秒会话，226 次点击 1:1 匹配，无测试 App 的 IPC 拒绝 |
| `test_http_suite.py` | HTTP 单项（健康、录制生命周期/控制租约与保险参数校验、导出 schema）与 `scripts/test_http.py` 23 项自动化套件并入统一报告 |
| `test_long_swipe.py` | 真实触摸：>10s 超长滑动，校验 IPC 512KB 缓冲、>1024 点自适应抽稀与轨迹精度 |
| `test_console_pause.py` | 经电脑端控制台录制点击/停顿，校验合成 `pause`、像素字段与分辨率元数据（需先启动控制台） |

报告输出：`reports/test-report.json`、`reports/test-report.txt`、`reports/screenshots/`（失败时非零退出码）。**重测前先清空 `reports/parts/`**（旧版本 parts 不会自动过滤；可备份到 `reports/archive-<版本>/`）。最新真机结果：**15/15 测试、219/219 检查通过**（`release/0.4.6/device-test-report.json`）。交互式测试的 `start` 与 `finish` 分属不同进程，控制租约由后台守护 `scripts/control_lease_keeper.py` 保持，测试结束（写入报告）时自动停止。

测试 App 的每个真实手势同时写入设备本地日志 `/var/mobile/Library/IOSRecorder/testapp.log` 作为 ground truth，测试脚本通过 SSH 读取并逐项比对坐标/时长/时间戳/方向/pid。

## 发布

`release.yml`（仅 `workflow_dispatch`，输入 `version` 与 `build_run_id`）执行：

1. 校验该 run 为成功的 `build` 工作流，且其 commit 是当前发布 commit 的祖先；
2. 下载该 run 的产物，`scripts/verify_release.py` 校验 `SHA256SUMS`、`build-info.json`（commit/version/run_id/全 SHA256/架构/测试 App 版本）；
3. 校验 `release/<version>/device-test-report.json`：`verdict=PASS`、无失败/待测项、必需测试全部 passed，且报告中的版本/构建 run/commit/产物名/SHA256 与构建产物一一对应；
4. 在软件源仓库对应目录生成 `Packages`、`Packages.gz`、`Release`，并使用仓库 Settings 中配置的发布签名密钥在临时环境中签署 `InRelease` 与 `Release.gpg`（结束后清理临时密钥材料）；
5. 推送软件源仓库并逐字节核对 GitHub Pages 内容。

发布所需的 Secrets / Variables 在仓库 Settings 中配置（变量名见 `.github/workflows/release.yml`）；仓库不包含任何凭据或私钥。

发布证据见 `release/0.4.6/RELEASE.md`。

## 已知限制

- 多指同时触摸：捕获层按 `UITouch` 跟踪多指，但测试 App 仅跟踪第一根手指；真机测试未覆盖多指并发手势。
- 截图：设备未挂载 DeveloperDiskImage，`idevicescreenshot` 不可用，`reports/screenshots/UNAVAILABLE.txt` 有说明；测试仍以导出 JSON 与本地触摸日志作证据。
- 触摸取消（Cancelled）路径已实现并有本地日志，但未做真机专项测试。
- Respring 会清空进行中的录制会话与 `session_id`（按设计重置状态）。
- 第三方 App 需显式加入 `IOSRecorder.plist` 的 Bundles 列表才会被注入（ElleKit 通配符不可用）。
- 测试 App 仅用于开发验证，不属于最终控制端；正式产品形态为 HTTP 服务 + 控制通道 + 导出 JSON。
- 设备端不保存历史轨迹（0.4.6）：内存里只保留当前/最近一次会话，respring 或丢弃即清空；未归档前不要重启 SpringBoard。
- 无控制台连接时不能开始录制（409 `no_client_connected`）；控制台异常退出后设备最多等待约 5s 心跳超时 + 5s 宽限才丢弃录制中的会话（新控制台若在旧连接静默 ≥2s 后连接可直接接管并丢弃旧会话）。
- 空闲自动停止从记录到第一个动作后才开始计时（刚开始录制、尚未操作时只有“最长录制”保险生效）。
- 录制中锁屏/息屏会丢弃本次录制（设计如此，避免采集到解锁后的无关操作）。
