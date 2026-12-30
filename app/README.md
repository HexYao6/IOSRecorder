# IOSRecorder 电脑端 Web 控制台

本目录是电脑端控制台（Flask 后端 + 单页前端），用于通过 USB 连接已安装 IOSRecorder 插件的越狱 iPhone，完成开始/停止录制、实时事件与轨迹显示、导出 JSON / AScript 与自动归档。设备端插件（`/IOSRecorder`、`Tweak.x` 等）不在本目录。

## 目录结构

| 文件 | 说明 |
|---|---|
| `server.py` | Flask 后端：设备连接（启动/复用 `iproxy` 隧道 + 18082 控制租约）、录制控制、事件轮询、导出与自动归档、AScript 转换 |
| `desktop_entry.py` | PyInstaller 打包入口（无黑框；启动失败写 `console-error.log` 并弹窗提示） |
| `static/index.html` | 单页前端（无外网/CDN 依赖） |
| `requirements.txt` | 运行依赖（`flask`、`requests`） |
| `requirements-build.txt` | 打包依赖（含 `pyinstaller`） |

## 环境要求

- Python 3.10+（开发机与 CI 使用 3.13）。
- Python 包：`pip install -r app/requirements.txt`。
- libimobiledevice 工具：`iproxy`、`idevice_id`（`ideviceinfo` 可选），放在 `$IOSRECORDER_TOOLS\iproxy\`、`<盘符>:\tools\iproxy\` 或 `PATH` 中；控制台会自动探测。
- Windows 需安装 Apple USB 驱动（iTunes / Apple Devices 自带的 Apple Mobile Device 服务）。
- 设备：Dopamine rootless 越狱 iOS 15–16，已安装 IOSRecorder 插件（Sileo 源 `https://hexyao6.github.io/repo/iosrecorder/`）。
- 端口：页面固定 `8766`，设备转发固定 `18080`（HTTP）与 `18082`（控制通道），不做自动避让。

## 源码运行

```powershell
pip install -r app/requirements.txt
python app/server.py                  # 默认 http://127.0.0.1:8766/
python app/server.py --port 8770 --no-browser
```

启动后会自动尝试连接手机（`startup_auto_connect`），也可在页面点击「连接手机」。

## 打包 Windows 便携版

```powershell
pip install -r app/requirements-build.txt
python scripts/build_console_package.py
```

- 产物：`dist/IOSRecorderConsole-<version>-win-x64.zip`（解压双击 `IOSRecorderConsole.exe` 即用，内嵌 Python/Flask/页面/schema）。
- `tools/iproxy/` 由脚本从 NuGet `iMobileDevice-net 1.3.17` 下载并校验固定 SHA256 后提取（仅 `iproxy`、`idevice_id`、`ideviceinfo` 及所需 DLL），附许可证文本。
- 冻结模式下 `exports/` 位于 exe 同目录；工具优先从 exe 同目录 `tools/iproxy` 查找。
- CI：`.github/workflows/console.yml` 在 `app/**`、`schemas/**`、相关 `scripts/*.py`、依赖文件或工作流变化时，用 `windows-latest` 自动构建并上传 zip artifact。

## 相关文档

- 接口与数据格式：[docs/API.md](../docs/API.md)
- 架构与插件机制：[docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md)
- 部署、测试与发布：[docs/DEPLOYMENT.md](../docs/DEPLOYMENT.md)
- 项目总览：[README.md](../README.md)
