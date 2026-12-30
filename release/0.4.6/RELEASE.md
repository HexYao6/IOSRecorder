# IOSRecorder 0.4.6 发布记录

| 项目 | 值 |
|---|---|
| 版本 | `0.4.6`（`com.hexy.iosrecorder`） |
| 测试 App 包 | `com.hexy.iosrecorder.testapps` `1.0.2` |
| 构建工作流 | `build.yml` run `52672834865`（success） |
| 主 DEB | `IOSRecorder_0.4.6_iphoneos-arm64.deb`（31,842 字节），SHA256 `2e427db766b1c4477aeb2c19424477412702eb47e57de36e94407fc1185c8a98` |
| 测试 App DEB | `IOSRecorderTestApps_1.0.2_iphoneos-arm64.deb`（15,784 字节），SHA256 `83a70fda32d83209ecff36e459ef6b67a762d1570ae374ab364ae98654582809` |
| 真机测试报告 | `release/0.4.6/device-test-report.json`（verdict `PASS`，15/15 测试，219/219 检查，iPhone10,3 / iOS 15.5） |
| 发布工作流 | `release.yml` run `52679580086`（success） |
| 软件源仓库 | `https://github.com/HexYao6/repo`（发布目录 `iosrecorder/`） |
| 软件源地址 | `https://hexyao6.github.io/repo/iosrecorder/` |
| 签名公钥 | 源仓库 `iosrecorder/IOSRecorderRepo.asc` / `IOSRecorderRepo.gpg` |

## 0.4.6 主要变更

- **设备端不留历史**：插件只在内存保留当前会话，不向磁盘写轨迹；停止后由电脑端控制台自动归档到 `exports/`；`service.log` 超过 512KB 轮转。
- **控制通道（127.0.0.1:18082）**：换行分隔 JSON 长连接（`hello`/`ping`/`pong` 与 `state`/`discarded` 推送）；没有控制台连接不允许开始录制（409 `no_client_connected` / `client_not_authorized`）；ping 超时 5s + 5s 宽限，宽限内同 `client_id` 重连可恢复，否则丢弃录制；旧连接静默 ≥2s 时新客户端可接管，不同客户端接管会丢弃旧录制。
- **自动停止保险（250ms 巡检，触发为 stop 并保留数据）**：`idle_timeout_s`（默认 30s，首个动作后计时，活跃触摸按住不算空闲）、`max_duration_s`（默认 3600s）、`max_actions`（默认 50000）；控制台可配置并自动归档。
- **设备休眠丢弃**：录制中收到锁屏/息屏 Darwin 通知立即丢弃会话（不保留、不导出、不归档），日志含 `reason=device_sleep actions=N session=... source=...`。
- **控制台健壮性**：停止接口幂等（重复停止返回 `already_stopped:true`）；隧道健康探测不再产生 400 日志；去重/丢弃日志措辞与字段完善。

## 真机验证摘要

- 保护机制人工验证：空闲 5s 自动停止并归档；长按 9.7s（空闲 5s）不误停、松手 5s 后自动停止并归档；录制中锁屏 `recording discarded reason=device_sleep` 且无导出。
- 自动测试：`device_connection` 9/9、`installation` 18/18、`injection` 14/14、`http_health` 1/1、`record_start` 3/3（含控制租约/保险参数校验）、`export` 1/1、`http_automation` 23/23。
- 交互真机测试：`click` 15/15、`swipe` 28/28、`long_swipe` 16/16（37.39s / 3318 点）、`long_press` 18/18、`cross_app` 18/18、`abnormal_exit` 18/18、`long_recording` 17/17（121.8s / 195 次点击 1:1）、`console_pause` 19/19（阈值 1.0s，XR 导出 828×1792）。

## 发布校验

1. `verify_release.py`：`verdict=PASS`、15/15 测试、219/219 检查，报告与构建 run `52672834865` 及 DEB SHA256 绑定。
2. `release.yml` run `52679580086`：构建 run 校验通过、生成并签署软件源索引、推送源仓库、GitHub Pages 逐字节比对 `PAGES_OK`。
3. 发布后复核：源仓库 `Packages` 含 `0.4.6`，下载 `debs/IOSRecorder_0.4.6_iphoneos-arm64.deb` 的 SHA256 与上表一致。

## 版本状态

| 状态 | 结果 |
|---|---|
| Build Passed | ✅ run `52672834865` |
| Installed | ✅ dpkg 0.4.6（含测试 App 1.0.2） |
| Injection Passed | ✅ SpringBoard + RecTest A/B |
| HTTP Tested | ✅ `/health` 0.4.6；HTTP 套件 23/23 + 单项 5/5 |
| Device Tested | ✅ 15 项 / 219 检查 |
| Released | ✅ Sileo 源已发布 0.4.6（Pages 校验通过、签名有效） |
