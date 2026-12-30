# IOSRecorder 0.4.7 发布记录

| 项目 | 值 |
|---|---|
| 版本 | `0.4.7`（`com.hexy.iosrecorder`） |
| 测试 App 包 | `com.hexy.iosrecorder.testapps` `1.0.2` |
| 构建工作流 | `build.yml` run `52704085462`（success） |
| 主 DEB | `IOSRecorder_0.4.7_iphoneos-arm64.deb`（33,722 字节），SHA256 `3e7caecde6fcfc7f0bdf10a979d73c355d54f079694c9976c0c8dd22322cea4a` |
| 测试 App DEB | `IOSRecorderTestApps_1.0.2_iphoneos-arm64.deb`（15,770 字节），SHA256 `599e51ea2722416a6321ba5a92f8a620f938ed1d4d5f598d89e7245e94b646a5` |
| 真机测试报告 | `release/0.4.7/device-test-report.json`（verdict `PASS`，15/15 测试，219/219 检查，iPhone10,3 / iOS 15.5） |
| 发布工作流 | `release.yml` run `52715289069`（success） |
| 软件源仓库 | `https://github.com/HexYao6/repo`（发布目录 `iosrecorder/`） |
| 软件源地址 | `https://hexyao6.github.io/repo/iosrecorder/` |
| 签名公钥 | 源仓库 `iosrecorder/IOSRecorderRepo.asc` / `IOSRecorderRepo.gpg` |

## 0.4.7 主要变更

- **未注入 App 的前台归属**：SpringBoard 端采集到的动作会解析当前前台应用 bundle id 写入 `bundle_id`（未注入的第三方 App 不再是 `com.apple.springboard`；桌面、多任务切换等系统界面仍为 `com.apple.springboard`）；已注入 App（如测试 App）仍保留自身进程归属与 `process_id`。
- **控制台启动自动连接**：`python app/server.py` / 便携版启动后自动探测 USB、建立 18080/18082 转发并等待控制通道租约（`startup_auto_connect`）。
- **导出并发修复**：导出写入加互斥锁与唯一临时文件，修复 `stop` 触发的自动归档与手动 `/api/export` 并发时 Windows `os.replace` 失败；导出接口异常统一返回 JSON 错误。
- **控制台分发**：新增 Windows 便携版打包（`scripts/build_console_package.py`）与 CI 工作流 `console.yml`，`app/` 增加 README 与依赖清单。

## 真机验证摘要

- 前台归属专项：未注入 App `Filza` → `com.tigisoftware.Filza`（2 点击 + 2 滑动）、`Sileo` → `org.coolstar.SileoStore`（1 滑动 + 1 点击）；切换过程中的桌面手势为 `com.apple.springboard`。
- 自动测试：`device_connection` 9/9、`installation` 18/18、`injection` 14/14、`http_health` 1/1、`record_start` 3/3（含控制租约/保险参数校验）、`export` 1/1、`http_automation` 23/23。
- 交互真机测试：`click` 15/15、`swipe` 28/28、`long_swipe` 16/16（11.17s / 1036 点）、`long_press` 18/18、`cross_app` 18/18、`abnormal_exit` 18/18、`long_recording` 17/17（120s / 60 次点击 1:1）、`console_pause` 19/19（阈值 2.0s，合成 pause 4.858s，XR 导出 828×1792）。
- 控制台导出并发压测：8 线程并发 `/api/export` 全部 200 成功、文件名互不重复、无残留临时文件。

## 发布校验

1. `verify_release.py` 门禁：版本/构建 run/commit/DEB 名与 SHA256 与报告一致，必需测试全部 passed，无待测项。
2. `release.yml` run `52715289069`：校验 build run `52704085462` 成功且其 commit `3384551` 为发布 commit 的祖先；`build_sileo_repo.py` 生成并签署索引；推送软件源仓库 `HexYao6/repo` 提交 `7df39f9`「Release IOSRecorder 0.4.7 (build run 52704085462)」（`iosrecorder/`）；GitHub Pages 逐字节比对 `PAGES_OK`。
3. 本地独立复核：Pages `Packages` 列出 `0.4.6`、`0.4.7`；下载 `https://hexyao6.github.io/repo/iosrecorder/debs/IOSRecorder_0.4.7_iphoneos-arm64.deb` SHA256 = `3e7caecde6fcfc7f0bdf10a979d73c355d54f079694c9976c0c8dd22322cea4a`；`gpg --verify` 通过。

## 交付状态

| 项目 | 状态 |
|---|---|
| Build Passed | ✅ `build.yml` run `52704085462`（success） |
| Installed | ✅ dpkg 0.4.7（含测试 App 1.0.2） |
| Injection Passed | ✅ SpringBoard 与 RecTest A/B 均有 `touch capture installed`（version=0.4.7） |
| HTTP Tested | ✅ `/health` 0.4.7；HTTP 套件 23/23 + 单项 5/5 |
| Device Tested | ✅ 15/15 测试，219/219 检查（报告见本目录） |
| Released | ✅ Sileo 源已发布 0.4.7（Pages 校验通过、签名有效） |
