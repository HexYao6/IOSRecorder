# IOSRecorder 部署与测试指南

面向维护者与贡献者的公开指南：环境准备、构建、安装到真机、测试、调试控制台与发布流程。

相关文档：[README](../README.md) · [架构与实现细节](ARCHITECTURE.md) · [API 与数据格式](API.md)

> 本仓库不包含任何凭据、密钥或本机配置。所需工具路径、代理地址、SSH 密钥等由你本机环境提供（见下）。

## 1. 环境准备

### 1.1 所需工具

| 工具 | 用途 |
|---|---|
| Git / GitHub CLI（`gh`，已登录） | 拉取代码、下载 Actions 产物、触发发布工作流 |
| Python 3.10+（安装 `requests`；控制台另需 `flask`） | 测试脚本与本地控制台 |
| libimobiledevice（`iproxy`、`idevice_id`、`ideviceinfo`、`idevicesyslog`） | USB 端口转发与设备信息 |
| OpenSSH（`ssh` / `scp` / `ssh-keygen`） | 经 USB 隧道连接已越狱设备 |

脚本会自动定位工具：优先 `$IOSRECORDER_TOOLS`（其下含 `iproxy/`、`gh/bin/` 等），其次 `PATH`，最后自动查找磁盘根目录下的 `tools` 文件夹。

如需长期保存本机配置，可在 `scripts/local.env.ps1`（已 gitignore）中设置环境变量，例如：

```powershell
$env:IOSRECORDER_TOOLS = "<工具根目录>"
$env:HTTP_PROXY = "http://127.0.0.1:<端口>"   # 仅当访问 GitHub 需要代理
$env:HTTPS_PROXY = $env:HTTP_PROXY
```

### 1.2 设备前提

- 越狱的 rootless iOS 15–16 设备（Dopamine + ElleKit，`/var/jb`）。
- 已配置免密 SSH（`root` 经 USB 端口转发登录）；设备命令 `/var/jb/usr/bin/{sbreload,uicache,uiopen,dpkg,killall,ldid}` 可用。
- 设置 `NO_PROXY=127.0.0.1,localhost`，避免本机 USB 隧道请求被系统代理接管（仓库脚本已处理）。

### 1.3 端口转发

```powershell
.\scripts\dev.ps1 proxy          # iproxy 2222→22、18080→18080、18082→18082（幂等）
.\scripts\dev.ps1 stopproxy
```

## 2. 构建（GitHub Actions）

`build.yml` 在 push main / PR / workflow_dispatch 触发，使用 GitHub 托管 Runner + Theos + iOS 15.6 SDK 构建：

- `IOSRecorder` rootless DEB（`/var/jb/usr/lib/TweakInject/`）
- 测试 App DEB `com.hexy.iosrecorder.testapps`（仅供开发验证，不随产品发布）
- 校验 schema / plist / 脚本；产物包含两个 DEB、`build.log`、`SHA256SUMS`、`build-info.json`

## 3. 安装到真机

```powershell
.\scripts\dev.ps1 download        # 下载最近成功的 build 产物并校验 SHA256 / build-info
.\scripts\dev.ps1 install         # 安装 DEB → uicache 注册测试 App → sbreload → 注入检查
```

`install` 会校验 `SHA256SUMS`、上传并 `dpkg -i` 主 DEB 与测试 App DEB，重载 SpringBoard 后检查 `init.log`、`last_init.json`、`/health` 与测试 App 注入情况。

## 4. 测试

### 4.1 自动测试

```powershell
.\scripts\dev.ps1 test
```

依次运行 `test_device_connection`、`test_installation`、`test_injection`、`test_http_suite`（HTTP 单项 + `scripts/test_http.py`），收集设备日志并汇总报告到 `reports/test-report.json`。

### 4.2 交互式真机测试（需人工在手机上操作）

运行前先停止本机控制台（控制台自身持有 18082 控制租约，会与测试租约抢占；`console_pause` 除外）。每个测试的 `start` / `finish` 是独立进程，测试框架会自动拉起后台租约守护 `scripts/control_lease_keeper.py` 保持录制，写入报告时停止。

| 命令 | 操作 |
|---|---|
| `python tests\test_click.py start --count 3` → `finish` | 在测试 App 点击区轻点 3 次 |
| `python tests\test_swipe.py start --directions right,left,up` → `finish` | 依次向右、向左、向上滑动 |
| `python tests\test_long_swipe.py start` → `finish` | 在滑动区按住连续滑动 12 秒以上 |
| `python tests\test_long_press.py start --count 2` → `finish` | 静止长按约 1 秒，重复 2 次 |
| `python tests\test_cross_app.py start` → `switch` → `finish` | 在 A 点击 1 次，切换到 B 后点击 1 次 |
| `python tests\test_abnormal_exit.py start` → `relaunch` → `finish` | A 点击 → 强制结束并重开 → 再点击 |
| `python tests\test_long_recording.py start --duration 120 --min-events 12` → `finish` | 2 分钟内陆续点击 ≥12 次 |
| `python tests\test_console_pause.py start --threshold 1.0` → `finish` | 启动控制台后经控制台录制：点击 → 等待 5 秒 → 点击 → 1 秒内再点击 |

`test_console_pause.py` 默认连接 `http://127.0.0.1:8766`，可用环境变量 `IOSRECORDER_UI` 指向其他地址。

### 4.3 报告与隐私

- 报告输出：`reports/test-report.json` / `.txt`、`reports/parts/<测试>.json`、`reports/screenshots/`；失败时非零退出。
- **跨版本重测前先清空 `reports/parts/`**（旧 parts 不会按版本过滤，可备份到 `reports/archive-<版本>/`）。
- 报告只写入设备的稳定假名标识（`device-xxxxxxxx`，由设备 UDID 单向哈希得到），不写入真实 UDID、本机用户名路径或密钥路径。

## 5. 可视化控制台（电脑端）

```powershell
.\scripts\dev.ps1 ui                        # 默认 http://127.0.0.1:8766/，自动打开浏览器
.\scripts\dev.ps1 ui -Port 8770 -NoBrowser
```

- **连接手机**：检测 USB 设备，按需启动 18080 转发并建立 18082 控制长连接（租约 + 心跳 + 自动重连）。
- **录制控制**：事件类型（点击/滑动/长按）、停顿阈值（毫秒输入，默认 50ms）、自动停止保险（空闲默认 30s、最长默认 60min、最大动作数默认 50000）；开始录制要求控制台在线。
- **自动归档**：设备只在内存保留当前会话；停止后控制台自动导出到 `exports/` 并做 schema 校验；休眠或控制台断开超过宽限期会丢弃录制并提示，不归档。
- **实时事件与轨迹**：Canvas 按手机比例绘制归一化坐标与滑动轨迹；显示点击、长按、滑动、停顿。
- **导出**：选择目标分辨率（当前设备 / iPhone X 1125×2436 / iPhone XR 828×1792）导出 JSON（归一化坐标 + 像素字段 + `screen`/`target_screen`）。
- **导出 AScript**：把会话转换为 `mouse_actions` 指令（click / long_press / move+down+up / sleep），`move` 默认按 30ms 重采样保留速度。
- **后端接口**：`/api/status`、`/api/connect`、`/api/disconnect`、`/api/record/start|stop|live`、`/api/export`、`/api/export/ascript`、`/api/exports`、`/api/logs`。

## 5.5 打包 Windows 便携版（无需安装 Python）

面向 Windows 同事的分发包，详细说明见 [app/README.md](../app/README.md)。

- 本地打包：`pip install -r app/requirements-build.txt` → `python scripts/build_console_package.py`，生成 `dist/IOSRecorderConsole-<version>-win-x64.zip`。
- CI 打包：`.github/workflows/console.yml`（`windows-latest`）仅在 `app/**`、`schemas/recording.schema.json`、相关 `scripts/*.py`、`requirements*.txt`、`control` 或该工作流本身变化时触发（也可手动 `workflow_dispatch`），上传 zip 与 `SHA256SUMS.txt` artifact（保留 14 天）；只改插件不会触发它。
- 打包内容：PyInstaller `--onedir --windowed` 打包 `app/desktop_entry.py`（内嵌 Python/Flask/requests、静态页面与 schema；排除 numpy/PIL/cryptography/jedi 等未使用的第三方包）；`tools/iproxy/` 从 NuGet `iMobileDevice-net 1.3.17` 下载并校验固定 SHA256 后提取（附许可证）；压缩包另含 `exports/README.txt` 与 `使用说明.txt`。
- 冻结模式下 `exports/` 位于 exe 同目录，工具优先从 exe 同目录 `tools/iproxy` 查找；启动后自动尝试连接手机（`startup_auto_connect`）；端口固定 8766 / 18080 / 18082，不做自动避让。
- 插件只通过 Sileo 源分发（`https://hexyao6.github.io/repo/iosrecorder/`），便携包不再内嵌插件 DEB。

## 6. 发布流程（Sileo 软件源）

- 发布由 `release.yml`（仅 `workflow_dispatch`，输入 `version` 与 `build_run_id`）执行，不手工上传产物。
- 发布前须在仓库 Settings 中配置好工作流所需的 Secrets / Variables（变量名见 `release.yml`），并在 `release/<version>/` 提交真机测试报告（`verdict=PASS`，且与构建 run、DEB 名称与 SHA256 完全绑定）。
- `verify_release.py` 校验构建 run、产物哈希、测试报告与版本号；通过后在源仓库生成并签名 `Packages`/`Release`（签名密钥仅在 CI 临时环境中使用），推送并逐字节核对 GitHub Pages 内容。
- 签名公钥随软件源仓库公开发布；本仓库与源仓库均不包含任何私钥或口令。

## 7. 故障排查

| 现象 | 处理 |
|---|---|
| 端口 2222/18080 连接被拒 | iproxy 进程被回收：重新执行 `.\scripts\dev.ps1 proxy` |
| Sileo 刷新 404 | 源地址必须使用全小写路径（仓库名与子目录均为小写），见源仓库 README |
| 测试 App 无图标 | 重新执行 `.\scripts\dev.ps1 install`（含 uicache 注册与 sbreload） |
| 测试 App 手势没有事件 | 检查 `init.log` 与 `service.log` 的注入记录，确认录制已开始且未点测试 App 顶部切换按钮 |
| 控制台提示“本次录制已丢弃：设备休眠/控制台连接断开” | 设计行为：休眠或控制租约丢失时丢弃当前会话，不会归档；重新开始录制即可 |
| 报告截图不可用 | 设备未挂载 DeveloperDiskImage，测试以导出 JSON 与本地 UIKit 触摸日志为证据 |
| 发布工作流 `RELEASE_CHECK_FAILED` | 对照提示检查版本同步、构建 run 是否成功、报告是否 PASS 且与产物绑定 |
