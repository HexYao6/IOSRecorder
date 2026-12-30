# IOSRecorder

Rootless 越狱 iOS（15–16，Dopamine + ElleKit）操作录制插件：把真实 UIKit 触摸（点击 / 滑动 / 长按）采集为结构化 JSON，并通过本机 HTTP 接口与可视化控制台控制录制、导出结果与 AScript 指令。

- 主仓库：<https://github.com/HexYao6/IOSRecorder>
- Sileo 软件源：`https://hexyao6.github.io/repo/iosrecorder/`（源仓库 <https://github.com/HexYao6/repo>）
- 文档：[架构](docs/ARCHITECTURE.md) · [API 与数据格式](docs/API.md) · [部署与测试](docs/DEPLOYMENT.md)

## 当前版本状态（0.4.7）

| 状态 | 结果 |
|---|---|
| Build Passed | ✅ GitHub Actions `build.yml`（main 分支构建成功） |
| Device Tested | ✅ 15 项 / 219 检查 PASS（`release/0.4.7/device-test-report.json`） |
| Released | ✅ Sileo 已发布 0.4.7（`release/0.4.7/RELEASE.md`） |

## 安装（Sileo）

1. Sileo → 来源（Sources）→ `+` → 输入 `https://hexyao6.github.io/repo/iosrecorder/`
2. 刷新后搜索 **IOSRecorder** 并安装（依赖 `mobilesubstrate`、`firmware (>= 15.0)`）

> 源地址必须全小写（仓库 `repo`、发布子目录 `iosrecorder`）：Sileo 会把主机路径转成小写，而 GitHub Pages 路径区分大小写。

签名公钥见源仓库 `iosrecorder/` 下的 `IOSRecorderRepo.asc` / `IOSRecorderRepo.gpg`。

## 快速开始

环境要求与工具准备见 [部署与测试](docs/DEPLOYMENT.md) 第 1 节（Windows + PowerShell、`gh`、Python、libimobiledevice/iproxy、OpenSSH，以及已越狱的 rootless iOS 15–16 设备）。

```powershell
.\scripts\dev.ps1 build       # 触发 GitHub Actions 构建并等待产物
.\scripts\dev.ps1 download    # 下载最近成功构建并校验 SHA256 / build-info
.\scripts\dev.ps1 install     # 安装 DEB、注册测试 App、sbreload 并检查注入
.\scripts\dev.ps1 test        # 自动测试（设备连接/安装/注入/HTTP 套件）并汇总报告
.\scripts\dev.ps1 ui          # 启动本地可视化控制台 http://127.0.0.1:8766/
```

真机交互测试（点击/滑动/长按/跨 App/长录制等）需人工在手机上操作，命令见 [部署与测试](docs/DEPLOYMENT.md) 第 4 节；其余脚本命令见同一文档。

## 主要功能

- **真实触摸采集**：点击 / 滑动 / 长按分类；滑动保留高频轨迹 `path` 与逐点时间 `path_t`，速度曲线不失真。
- **跨进程聚合与去重**：SpringBoard 与前台 App 同时看到的手势自动去重，优先保留前台 App 副本；支持跨 App 会话。
- **停顿记录**：按阈值在动作间自动合成 `pause`（控制台默认 50ms，可调）。
- **控制通道与安全保护**：18082 控制长连接（租约 + 心跳）；无控制台连接不允许录制；控制台断连超时或设备锁屏/息屏时丢弃当前会话。
- **自动停止保险**：空闲（默认 30s）、最长录制（默认 60min）、最大动作数（默认 50000）可在控制台设置；触发后自动停止并归档到电脑。
- **设备端不留历史**：只在内存保留当前会话；停止后由控制台自动导出到 `exports/`，`service.log` 超过 512KB 自动轮转。
- **可视化控制台**：设备连接、录制控制、实时事件、Canvas 轨迹、历史导出、运行日志（单页本地 Web，无外网依赖）。
- **分辨率导出**：支持当前设备 / iPhone X（1125×2436）/ iPhone XR（828×1792）；保留归一化坐标并附加像素字段与屏幕元数据。
- **AScript 导出**：转换为 `mouse_actions` 指令（`click` / `long_press` / 按 30ms 重采样的 `move` / `sleep`），保留手势速度与停顿。
- **可验证的发布链**：`build.yml` 云端构建，真机测试报告与构建产物 SHA256 绑定，`release.yml` 校验通过后签名并发布到 Sileo 源。

## 文档索引

| 文档 | 内容 |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 注入、采集、去重、IPC、控制通道、保险、休眠丢弃、日志轮转等实现细节 |
| [docs/API.md](docs/API.md) | 设备 HTTP API、控制通道协议、导出 actions 字段、控制台后端接口 |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | 环境准备、构建、真机安装、自动/交互测试、控制台使用、发布流程、故障排查 |
| [release/0.4.7/RELEASE.md](release/0.4.7/RELEASE.md) | 最新版本发布记录与测试证据说明 |
| [schemas/recording.schema.json](schemas/recording.schema.json) | 导出 JSON 的 JSON Schema（draft-07） |

## 已知限制

- 多指同时触摸：捕获层按 `UITouch` 跟踪多指，但测试 App 仅跟踪第一根手指，真机测试未覆盖多指并发手势。
- 截图：设备未挂载 DeveloperDiskImage，`idevicescreenshot` 不可用，测试以导出 JSON 与本地 UIKit 触摸日志为证据。
- 触摸取消（Cancelled）路径已实现并有本地日志，但未做真机专项测试。
- Respring 会清空进行中的录制会话与 `session_id`（按设计重置状态）。
- 第三方 App 需显式加入 `IOSRecorder.plist` 的 Bundles 列表才会被注入（ElleKit 通配符不可用）。
- 测试 App 仅用于开发验证，不属于最终控制端；正式产品形态为 HTTP 服务 + 控制通道 + 本地控制台。
- 录制依赖控制台在线；设备只在内存保留当前会话，锁屏/息屏或控制台断连会丢弃当前录制（不归档）。
