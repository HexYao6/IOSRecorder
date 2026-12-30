# 架构与实现细节

面向开发者的内部机制说明。入口文档见 [README](../README.md)，接口定义见 [API](API.md)，部署与测试见 [DEPLOYMENT](DEPLOYMENT.md)。

## 组件概览

- **注入**：`IOSRecorder.plist` 显式列出目标 bundle id（ElleKit 不支持 `*` 通配符，实测无效）。
- **SpringBoard 进程**：启动 HTTP 服务 `127.0.0.1:18080`、控制通道 `127.0.0.1:18082` 与 IPC 服务端 `ipc.sock`；每个被注入进程都会安装触摸捕获。
- **被注入 App**：通过 Unix Domain Socket 上报动作与触摸活跃状态。
- **电脑端控制台**（`app/`）：管理 `iproxy` 隧道（2222/18080/18082），持有 `ControlLease` 控制长连接，负责导出、归档与页面展示。

## 工作机制

1. **触摸采集**：swizzle `-[UIApplication sendEvent:]`，按 `UITouch` 跟踪 Began/Moved/Ended/Cancelled；坐标按 `window.bounds.size` 归一化到 `[0,1]`；时间戳由 `UITouch.timestamp`（系统 uptime）换算为 Unix epoch，保证跨进程同一时间轴。
2. **高频轨迹**：滑动过程中处理 `coalescedTouchesForTouch:`（UIKit 每帧事件里携带数字化的全部中间采样，通常 120Hz 而非 60Hz 显示帧率），逐点按归一化步长 ≥ `0.0015` 采样、最多 4096 点（始终包含起点与终点；达到上限后自动隔点抽稀并加倍最小步长，超长滑动仍覆盖全程），与每点相对时间戳 `swipe.path_t` 一并上报，保留真实手指轨迹与速度曲线而非直线近似。
3. **分类规则**：最大归一化位移 ≥ `0.05` → `swipe`；位移 < `0.05` 且时长 ≥ `0.5s` → `long_press`；否则 `click`（位移优先）。
4. **跨进程上报**：注入 App/SpringBoard 通过 Unix Domain Socket 发送换行分隔 JSON `{"v":1,"kind":"action","action":{...}}`；服务端串行队列处理并回复 `{"ok":true}` / `{"ok":false,"error":"dropped"}`。`kind:"activity"` 用于上报触摸活跃状态（`begin`/`ping`/`end`）。
5. **去重**：同类型、时间差 ≤ `0.05s`、坐标差 ≤ `1e-3`（swipe 起终点都要匹配，duration 差 ≤ `0.05`）视为同一手势；优先保留前台 App 副本（替换 SpringBoard 副本）。SpringBoard 独占的系统手势保留。
6. **停顿记录**：`/record/start` 可带 `pause_threshold`（秒，默认 `0` 关闭；控制台默认 50ms）。导出时对按时间排序后的相邻动作检查空闲间隔（`下一动作 timestamp - 上一动作结束`）；间隔 ≥ 阈值时插入合成 `pause` 动作（`timestamp`=上一动作结束时刻、`duration`=间隔、`bundle_id`=上一动作所在 App、`event_id`=`pause-<上一事件id>`、`after_event_id`=上一事件 id）。
7. **录制开关**：`start` 时由 SpringBoard 写 `/var/mobile/Library/IOSRecorder/recording.state`，`stop`/respring 删除；注入进程仅在文件存在时捕获。respring 会重置录制状态与会话。
8. **设备不留历史**：插件只在内存保留当前会话，不向磁盘写轨迹；停止后由控制台自动归档到电脑 `exports/`（含手动停止、空闲/最长/最大动作自动停止）。
9. **控制通道与租约**：设备在 `18082` 提供换行分隔 JSON 长连接。客户端先发 `{"v":1,"kind":"hello","client_id":"..."}`，设备回 `{"ok":true,"lease_ms":5000}`，之后每 ~1.2s 发 `{"kind":"ping"}` 换 `pong`；设备推送 `state` / `discarded` 事件。同一时间只服务一个活跃控制客户端（每连接独立线程）；连接 ping 超时 5s 后断开，再给 5s 宽限，同 `client_id` 在宽限内重连可恢复，否则录制中会话立即丢弃（`client_disconnected`）。若旧连接已静默 ≥2s（控制台进程被杀、USB 隧道未回传 FIN），新客户端可直接接管；不同 `client_id` 接管时丢弃旧录制（日志 `source=superseded`）。
10. **开始录制的前置条件**：`POST /record/start` 必须带 `client_id` 且与当前在线的控制客户端一致，否则 409 `no_client_connected` / `client_not_authorized`；没有控制台连接就无法开始录制。
11. **自动停止保险**：`/record/start` 支持 `idle_timeout_s`（默认 30s，0 关闭，1–3600）、`max_duration_s`（默认 3600s，0 关闭，1–86400）、`max_actions`（默认 50000，0 恢复默认，100–50000）。设备每 250ms 检查一次：`max_duration`/`max_actions` 到达即 **stop**（保留数据，`stop_reason` 对应）；`idle_timeout` 仅在已记录首个动作后计时，且活跃触摸（Began 经 IPC 上报 `activity` begin/ping/end，TouchCapture 每秒对按住的手指 ping，长按/长滑按住期间不算空闲）为 0 且静默 ≥ 阈值时 **stop**。以上停止均保留数据并触发控制台自动归档。
12. **设备休眠丢弃**：录制中收到 Darwin 通知 `com.apple.springboard.lockcomplete` / `hasBlankedScreen` 时立即丢弃当前会话（不再保留、不导出、不归档），日志记录 `reason=device_sleep actions=N session=... source=lockcomplete|hasBlankedScreen`，控制台状态 `discarded=true` 并弹出提示。
13. **控制台状态与归档**：控制台每秒轮询设备状态并按 `(session_id, action_count)` 缓存实时导出；后台监视线程检测到会话已停止且未归档时自动导出到 `exports/`；状态探测对连续失败做防抖（连续 3 次才判定断开），`idevice_id`/`ideviceinfo` 后台异步刷新。
14. **日志轮转**：`service.log` 超过 512KB 轮转为 `service.log.1`，设备端占用有界。
