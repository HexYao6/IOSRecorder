# API 与数据格式

入口文档见 [README](../README.md)，实现机制见 [ARCHITECTURE](ARCHITECTURE.md)，控制台与测试见 [DEPLOYMENT](DEPLOYMENT.md)。

## 设备 HTTP API

仅监听 `127.0.0.1:18080`（经 iproxy 访问）。统一错误格式：`{"error":{"code":"...","message":"..."}}`；状态码 `200/400/404/405/409/413`。

| 方法 | 路径 | 请求体 | 成功响应 |
|---|---|---|---|
| GET | `/health` | – | `{"status":"ok","service":"IOSRecorder","port":18080,"process_id":...,"bundle_id":"com.apple.springboard","system_version":"15.5.0","recording":bool,"session_id":...\|null,"version":"0.4.7","screen":{"points_width":375,"points_height":812,"pixels_width":1125,"pixels_height":2436,"scale":3}}` |
| POST | `/record/start` | `{"scope":"all","events":["click","swipe","long_press"],"client_id":"<控制通道 client_id>","pause_threshold":0.05,"idle_timeout_s":30,"max_duration_s":3600,"max_actions":50000}`（`client_id` 必填且必须是在线控制客户端；`events` 为该三类的非空子集；`pause_threshold` 0–3600 秒；三个保险参数可选，见 [ARCHITECTURE](ARCHITECTURE.md#工作机制) 第 11 条） | `{"session_id":"session-yyyyMMdd-HHmmss-SSS-NNN","status":"recording","scope":"all","events":[...],"pause_threshold":0.05,"idle_timeout_s":30,"max_duration_s":3600,"max_actions":50000,"client_id":"..."}` |
| POST | `/record/stop` | – | `{"session_id":...,"status":"stopped","action_count":N,"stop_reason":"manual_stop","pause_threshold":T}` |
| GET | `/record/status` | – | `{"recording":bool,"session_id":...\|null,"scope":...\|null,"events":[...],"action_count":N,"pause_threshold":T,"stop_reason":"manual_stop\|idle_timeout\|max_duration\|max_actions\|device_sleep\|client_disconnected","discarded":bool,"has_first_action":bool,"active_touches":N,"idle_timeout_s":T,"max_duration_s":T,"max_actions":N,"idle_remaining_s":T\|null}`（`action_count` 含合成 pause；`idle_remaining_s` 仅在已开始空闲倒计时时给出） |
| GET | `/record/export` | – | `{"session_id":...,"screen":{...},"actions":[...]}`（JSON Schema 校验通过；按 timestamp、event_id 排序；`screen` 为采集设备的实际屏幕信息） |

**错误码**：`invalid_json`、`invalid_scope`、`invalid_events`、`invalid_pause_threshold`、`invalid_idle_timeout`、`invalid_max_duration`、`invalid_max_actions`、`already_recording`(409)、`not_recording`(409)、`no_client_connected`(409)、`client_not_authorized`(409)、`no_session`(404)、`not_found`(404)、`method_not_allowed`(405)、`bad_request`(400)、`payload_too_large`(413)、`internal_error`。

## 控制通道协议

`127.0.0.1:18082`（经 iproxy 转发），换行分隔 JSON：

- `{"v":1,"kind":"hello","client_id":"..."}` → `{"ok":true,"lease_ms":5000}`
- `{"kind":"ping"}` → `{"kind":"pong"}`
- 设备主动推送：`{"kind":"event","event":"state"|"discarded", ...}`
- 握手失败错误：`bad_hello`、`hello_required`、`already_connected`（已有活跃客户端，详见 [ARCHITECTURE](ARCHITECTURE.md#工作机制) 第 9 条）

控制台通过 `scripts/control_lease.py` 的 `ControlLease` 维持长连接与自动重连。

## 导出 actions 字段

- **公共字段**：`type`、`timestamp`(epoch 秒)、`bundle_id`、`process_id`、`event_id`(全局唯一)、`touch_id`
- **`click`**：`x`,`y`、可选 `duration`（真实按住时长）
- **`swipe`**：`start:{x,y}`、`end:{x,y}`、`duration`，可选 `path`（`[{x,y}, ...]`，2–4096 个采样点，超长手势达到上限后自动抽稀继续采样，首尾等于 start/end）与 `path_t`（与 `path` 等长，每点相对时间戳，秒，首项 0、末项等于 duration）
- **`long_press`**：`x`,`y`、`duration`
- **`pause`**（合成）：`timestamp`、`duration`、`bundle_id`，可选 `event_id`、`after_event_id`（无触摸坐标）
- **像素字段**（控制台导出时按目标分辨率追加，归一化坐标保留）：`click`/`long_press` 的 `x_px`、`y_px`；`swipe` 的 `start_px`、`end_px`、`path_px`；顶层 `screen`（采集设备）与 `target_screen`（导出目标：`id`/`label`/`pixels_width`/`pixels_height`/`source` 等）

Schema：`schemas/recording.schema.json`（draft-07）；校验器：`python scripts/validate_json.py --self-test`。

## 控制台后端 API

仅监听 `127.0.0.1:8766`（可用 `--port` 修改），接口：`GET /api/status`、`POST /api/connect`、`POST /api/disconnect`、`POST /api/record/start`、`POST /api/record/stop`、`GET /api/record/live?limit=2000`、`POST /api/export`、`POST /api/export/ascript`、`GET /api/exports`、`GET /api/exports/<file>`、`GET /api/logs`。字段与用法见 [DEPLOYMENT](DEPLOYMENT.md) 第 5 节。
