# AIPLC 接口契约（docs/api.md）

> **本文件是全队唯一对外接口契约。**
> 任何接口的变更，必须先改代码、再改本文件，两处不一致时**以代码实际行为为准**，
> 并在本文件《版本记录》里追加一条变更说明。
>
> 本文件由「通读代码反推真实行为」生成，不是设计意图描述。
> 凡代码未实现的行为，本文件一律不写；凡代码实现但与预期不符的，
> 记入文末《待确认清单》，不擅自修改语义。

---

## 一、概述

### 1.1 服务形态

| 项 | 值 | 代码依据 |
| --- | --- | --- |
| Web 框架 | FastAPI（`app` 对象） | `backend/app/api/server.py` 的 `app = FastAPI(...)` |
| 监听端口 | 8000（由 uvicorn 启动参数指定，非代码固定） | `scripts/2_start_backend.bat` |
| 前端页面 | `GET /` 返回内嵌 HTML | `server.py` 的 `async def index()` |
| OpenAPI 文档 | `GET /docs`（FastAPI 自带）、`GET /openapi.json` | FastAPI 内置 |
| 设备协议 | Modbus TCP，平台为主站（master） | `device/config.py` 的 `HOST` / `PORT` / `SLAVE_ID` |
| REST 端点数 | **57** | `server.py` 路由总数 |
| WebSocket 端点数 | **1**（`/ws`） | `server.py` 的 `async def websocket_endpoint(...)` |

> ⚠️ **为什么这里不写行号**（2026-10-23 修订）
>
> 本文档早前用 `server.py` 的 `app = FastAPI(...)` / `server.py` 的 `async def index()` 这类行号定位代码。
> 但行号会随任何一次编辑漂移——实测已漂移：
> `server.py` 的 `async def websocket_endpoint(...)` 现在指向一个 docstring，而它声称的是 `/ws` 端点。
>
> **行号引用会自我失效**：文档越维护越不准，最后没人信它。
> 改为**符号名**（函数名 / 常量名）后，只要符号还在就永远有效。
>
> 需要精确定位时用：`grep -n "def page_root" backend/app/api/server.py`。

### 1.2 三层架构与接口边界

```
前端（浏览器）
  │
  ├── HTTP  GET/POST ──────► backend/app/api/server.py   （57 个端点）
  │                              │
  │                              ├──► services/  业务编排（指令、诊断、存储、智能体）
  │                              └──► device/    Modbus 通信（地址解析、字节序、耗时统计）
  │
  └── WebSocket /ws ────────► services/data_service.py（10Hz 广播）

Sim IPT 数字孪生软件（Modbus TCP 从站，端口 1502）
自研从站模拟器（Modbus TCP 从站，端口 502）
```

**接口边界的三条硬约束**

1. `device/` 层是**唯一**直接接触 Modbus 的地方。`api/` 与 `services/` 不得直接调 pymodbus。
2. **Modbus 地址以 `device/config.py` 的 `ADDR_*` 常量为运行时首选来源**，
   `integration/contract.py` 的 `SIGNALS` 是**兜底**（`config.describe()` 校验时比对）。
   两处内容必须一致，由 `backend/tests/test_load_rate.py` 与
   `backend/tests/test_coordinated.py` 锁住契约。
   ⚠️ 另有**仅仿真从站私有**的两个线圈（见下方说明），它们不属于契约范围。
3. 大模型**不参与**任何控制闭环。LLM 只做语义理解与答案润色，
   动作执行前必过关键词/参数安全校验（`services/command_parser.py`、`services/industrial_agent.py`）。

#### 关于地址表「唯一来源」的准确口径

历史上 `api.md` 写「唯一数据源是 `contract.py` 的 `SIGNALS`」，
而 `config.py` 的 docstring 写「全项目唯一的地址表定义处」—— **两者说法相反**。
核实运行时行为后，准确口径是：

| 位置 | 角色 | 说明 |
| --- | --- | --- |
| `device/config.py` 的 `ADDR_*` | **运行时首选** | `modbus_client.py` 直接消费这些常量定位寄存器 |
| `integration/contract.py` 的 `SIGNALS` | **兜底 + 一致性校验** | `config.py` 在需要时回读，两处不一致会在 `describe()` 暴露 |
| `device/device_profile.py:74-75` | **仅仿真从站私有** | `indicator_light: 3` / `fan: 4` |

**关于那两个私有线圈**：`indicator_light`（指示灯）与 `fan`（风扇）是
官方 2.2.2「控制外围设备」要求的仿真对象，
它们**不在** `contract.SIGNALS` 里——契约的 `COIL_CMD_EXECUTING = 5` 跳过了 3、4。
所以它们既不是「抄漏了」，也不是「配置漂移」，而是**有意的仿真扩展**。
答辩时若被问到「为什么这两个地址不在契约里」，正确回答是：
「它们是赛题要求的外围设备仿真对象，属于从站侧私有地址，
不在孪生数据契约的范围内；地址来源是 `device_profile.py` 的仿真 IO 映射表。」

### 1.3 性能指标常量

定义于 `device/config.py` 的 `METRIC_*` 常量，全项目唯一来源：

| 常量 | 值 | 含义 | 校验点 |
| --- | --- | --- | --- |
| `METRIC_CMD_MAX_MS` | 100 | 指令下发耗时上限（ms） | `data_service.get_status()` 的 `latency.max_ms` |
| `METRIC_STATUS_MAX_MS` | 200 | 状态回传耗时上限（ms） | 同上 |
| `METRIC_SAMPLE_MIN_HZ` | 10 | 采集频率下限（Hz） | `/api/status` 的 `sample_hz_ok` |
| `DEFAULT_SAMPLE_INTERVAL` | 0.1 | 目标采样周期（s） | 采集循环节奏 |

---

## 二、WebSocket 契约

### 2.1 端点与连接生命周期

**端点**：`ws://<host>:8000/ws`，**单一端点，不区分用途**。

**建立**

| 步骤 | 行为 | 代码依据 |
| --- | --- | --- |
| 1 | 客户端发起 HTTP GET Upgrade，**可选**带 `?token=<启动token>` | `web/src/api.js` 的 WebSocket 连接代码 |
| 2 | 服务端 `websocket.accept()` 无条件接受 | `server.py` 的 `websocket_endpoint()` |
| 3 | `data_service.subscribe(ws)` 将 ws 加入订阅者集合 | `data_service.subscribe()` |
| 4 | **立即推送一次当前最新帧**（首帧，含缓存的历史值） | `data_service.py` 的 `_collect_loop()` |

> ⚠️ **鉴权现状**：`/ws` 端点**不经过** `auth_middleware`（FastAPI 的 HTTP 中间件不覆盖 WebSocket 路由）。
> 前端目前会带 token 参数，但服务端 `/ws` 未校验该参数 —— 见《待确认清单》Q1。

**心跳**

**服务端不发送心跳帧，不定义 ping/pong。**
连接存活性完全依赖 TCP 与采集广播。客户端侧无心跳检测实现。

> ⚠️ 无心跳意味着：若链路半开（TCP 未报错但对端已消失），服务端不会主动清理订阅者，
> 会持续向死连接投递直到 `send_json` 抛异常。见《待确认清单》Q2。

**断开**

| 触发 | 服务端行为 | 代码依据 |
| --- | --- | --- |
| 客户端正常关闭 | `WebSocketDisconnect` → `unsubscribe(ws)` | `websocket_endpoint()` 的 `except WebSocketDisconnect` |
| 任意异常 | 捕获后记 warning → `unsubscribe(ws)` | `websocket_endpoint()` 的 `except Exception` |
| 广播时投递失败 | 该 ws 加入 `dead` 列表，本轮结束时 `discard` | `data_service.py` 的 `_broadcast()` |

**重连**

**服务端不实现重连。** 重连完全由客户端负责：
`ws.onclose` → `setTimeout(connect, 3000)`，即**固定 3 秒**重试。
（`web/src/api.js:156-158`；组件卸载时 `clearTimeout(retry)` 清理定时器，
避免切页签后还在重连。）

> ⚠️ **历史记录（单文件版已删除）**：单文件版 `web/static/js/app.js`
> 曾有一版把这里改成指数退避 + 1013 关闭帧（见 PR #22）。
> React 版 `web/src/api.js` 目前仍是固定 3 秒 ——
> 两条实现并存，单文件版删除后只剩这一条。

**广播线程模型**

采集线程是普通线程，不能直接 `await`。实现为：
启动时捕获主事件循环引用 → 每帧用 `asyncio.run_coroutine_threadsafe(ws.send_json(frame), loop)` 投递。
若主事件循环未捕获（如纯后台线程启动的测试场景），**广播整体失效**并记一次 warning。
（`data_service.py:250-262, 385-421`）

### 2.2 服务端 → 客户端消息

**消息总数：1 种。** 服务端只推「数据帧」，无类型字段、无 `type`/`event` 判别键。
所有消息结构完全一致，客户端只能靠 `sample_index` 递增判断是新帧。

#### 消息类型 `DataFrame` —— 采集数据帧

**推送时机**：采集循环每轮末尾，无条件推给全部订阅者。目标频率 ≥10Hz。
**特殊值**：订阅建立时立即推一次 `get_latest()` 缓存帧（可能是 `_empty_frame()` 全零值）。

```json
{
  "connected": true,
  "sample_hz": 10.5,
  "sample_index": 10234,
  "timestamp": 1792900000.123,
  "material_arrived": true,
  "sensors": {
    "temp_1": 26.4,
    "voltage_1": 221.65,
    "current_1": 3.13,
    "load_rate": 42.51,
    "raw_registers": [16851, 11715, 17245, 42512, 16456, 25365, 16938, 2234]
  },
  "load_rate": 42.51,
  "joints": {
    "joint_a1": 24.0,
    "joint_a2": 14.5,
    "joint_a3": 0.0,
    "joint_a4": 91.2,
    "joint_a5": 18.0,
    "joint_a6": 0.0,
    "joints": [24.0, 14.5, 0.0, 91.2, 18.0, 0.0]
  },
  "motion": {
    "speeds": [1.2, 0.3, 0.0, -0.8, 0.1, 0.0],
    "accels": [0.4, 0.1, 0.0, -0.2, 0.0, 0.0],
    "speed_max": 1.2,
    "speed_total": 2.4,
    "accel_max": 0.4,
    "accel_signed_max": 0.4,
    "speed_signed_max": 1.2,
    "moving": true,
    "sample_hz": 2.0,
    "valid": true,
    "angles": [24.0, 14.5, 0.0, 91.2, 18.0, 0.0]
  },
  "alarm_worst": "NORMAL",
  "alarms": [],
  "diagnosis_ms": 0.007,
  "elapsed_ms": 0.41
}
```

**顶层字段表**

| 字段 | 类型 | 单位 | 取值范围 | 可空 | 说明 | 代码依据 |
| --- | --- | --- | --- | --- | --- | --- |
| `connected` | bool | — | true/false | 否 | 本帧读取是否成功 | `data_service.py:269` |
| `sample_hz` | float | Hz | ≥0，典型 10.47 | 否 | 实测采集频率，每帧刷新 | `data_service.py:271` |
| `sample_index` | int | 帧 | 从 0 单调递增 | 否 | 采样计数，**从 0 开始且首帧为 0** | `data_service.py:270` |
| `timestamp` | float | **Unix 秒（UTC）** | 见下方⚠️ | 否 | 采集时刻 | `modbus_client.py` 的 `_timed()` |
| `material_arrived` | bool | — | true/false | 否 | 物料到位（Coil 0） | `modbus_client.py` 的 `_timed()` |
| `sensors` | object | — | — | 否 | 传感器读数，见下表 | `modbus_client.py` 的 `_timed()` |
| `load_rate` | float | **%** | 0~100（已钳位） | 否 | **负载率，推算值非实测**，见Q17。⚠️ 权威值在顶层，`sensors` 内那份是通信层原始位置 | `data_service.py:277-286` |
| `joints` | object/null | — | — | **是** | 六关节角，未接孪生时为 `null` | `data_service.py:286, 296` |
| `motion` | object/null | — | — | **是** | 速度加速度解算结果 | `data_service.py:292, 297` |
| `alarm_worst` | string | — | `NORMAL`/`HINT`/`WARNING`/`CRITICAL` | 否 | 本帧最高报警级别 | `data_service.py:314` |
| `alarms` | array | — | 0~4 条 | 否 | 活动报警详情 | `data_service.py:315` |
| `diagnosis_ms` | float | ms | 实测 0.007~0.01 | 否 | 本帧诊断耗时 | `data_service.py:316` |
| `elapsed_ms` | float | ms | 实测 0.3~0.5 | 否 | 本帧设备读取耗时 | `modbus_client.py` 的 `_timed()` |
| `error` | string | — | Modbus 异常文本 | **仅断线时出现** | 断线后追加到缓存帧 | `data_service.py:353` |

**字段数说明**：`_empty_frame()` 定义 **11 个**顶层字段
（`connected`/`material_arrived`/`sensors`/`load_rate`/`timestamp`/`sample_index`/`joints`/`motion`/`alarm_worst`/`alarms`/`diagnosis_ms`）。
采集循环每帧追加 `sample_hz` 与 `elapsed_ms`（后者来自 `sample_once()`），
所以**正常帧共 13 个顶层字段**，断线帧额外出现 `error`（14 个）。

> 🔴 **`load_rate` 有两个位置，权威值在顶层。**
> 通信层 `read_sensors()` 为了合并报文，把 `load_rate` 与温压流一起放进
> `sensors`（共用一次 FC03）；采集循环随后把它**提升到帧顶层**。
> 下游（诊断规则 / 落库 / 前端）统一读顶层。历史上曾因顶层从未赋值导致
> 落库与展示恒为 0（`sensors` 里那份是对的）—— 现已在
> `data_service.py:277-286` 补上提升。消费方一律读顶层，不要读 `sensors`。

> ⚠️ **`timestamp` 是 Unix 秒（epoch），不是毫秒也不是 ISO8601 字符串。**
> 这是 `time.time()` 的原样透传。消费方必须自行 ×1000 转毫秒或本地化。
> 帧内**没有单位声明字段**，单位只能由本契约表提供。见《待确认清单》Q3。

> ⚠️ **帧内无 `device_id` 字段。** 平台目前单设备工作，帧不携带设备标识。
> 多设备并行采集时无法区分数据来源。见《待确认清单》Q4（对应硬性约束 3）。

**`sensors` 子表**

| 字段 | 类型 | 单位 | 取值范围 | 说明 | 代码依据 |
| --- | --- | --- | --- | --- | --- |
| `temp_1` | float | **℃** | 典型 20~60，越界可到 -5~100 | 驱动系统温度 | `modbus_client.py` 的 `_record_latency()` |
| `voltage_1` | float | **V** | 典型 200~240，越界可到 175~250 | 驱动系统电压 | `modbus_client.py` 的 `_record_latency()` |
| `current_1` | float | **A** | 典型 0~5，越界可到 22 | 驱动系统电流 | `modbus_client.py` 的 `_record_latency()` |
| `raw_registers` | array[int] | 无量纲 | 长度 6 | 原始 16 位寄存器（**解码前整数**），用于排障。⚠️ **仅在连续映射路径存在**：地址满足 `voltage==temp+2 && current==voltage+2` 时才有此键；非连续映射时整个键缺失（`modbus_client.py:368-381`） |

> ⚠️ `sensors` 内的数值**不带缩放系数**，即 REAL 值即物理值（缩放系数 = 1.0）。

**`joints` 子表**（对象，`read_joints()` 返回）

| 字段 | 类型 | 单位 | 取值范围 | 说明 |
| --- | --- | --- | --- | --- |
| `joint_a1` ~ `joint_a6` | float | **°（度）** | 型号相关，见 `/api/kinematics/model` | 各关节角，保留 2 位小数 |
| `joints` | array[float] | ° | 长度 6 | 上述 6 值的数组形式，便于直接绘图 |

- 全 0 表示孪生未连上或信号未绑地址（不是「关节在零位」）。
- 关节角**限频 2Hz 读取**（`data_service.JOINT_SAMPLE_INTERVAL = 0.5` 秒），
  非关节帧会复用上一次的值（`frame["joints"] = self._last_joints`），所以**关节数据本身也是 2Hz**，
  而帧是 10Hz。消费方不能假设每帧 joints 都在变。

**`motion` 子表**（对象，`motion_calc.solve()` 返回）

| 字段 | 类型 | 单位 | 取值范围 | 说明 |
| --- | --- | --- | --- | --- |
| `speeds` | array[float]/null | **°/s** | 长度 6 | 每关节角速度（EMA 滤波后） |
| `accels` | array[float]/null | **°/s²** | 长度 6 | 每关节角加速度 |
| `speed_max` | float/null | °/s | ≥0 | 速度绝对值最大 |
| `speed_total` | float/null | °/s | ≥0 | 六关节速度绝对值之和（运动强度） |
| `accel_max` | float/null | °/s² | ≥0 | 加速度绝对值最大 |
| `accel_signed_max` | float/null | °/s² | — | 加速度绝对值最大者的**带符号值** |
| `speed_signed_max` | float/null | °/s | — | 速度绝对值最大者的**带符号值** |
| `moving` | bool | — | true/false | `speed_total > 1.0` 才算运动 |
| `sample_hz` | float | Hz | 实测约 2.0 | 实际解算频率 |
| `valid` | bool | — | true/false | `speeds` 是否已算出 |
| `stale` | bool | — | true/false | 仅 Δt 异常帧出现：本帧解算被跳过，沿用上次结果 |
| `angles` | array[float] | ° | 长度 6 | 本帧关节角快照 |

**`alarms[]` 元素结构**（`AlarmRecord.to_dict()`，`diagnostics.py:580`）

| 字段 | 类型 | 单位 | 说明 |
| --- | --- | --- | --- |
| `code` | string | — | `PARAM_LIMIT` / `MOTOR_OVERLOAD` / `COMM_FAULT` / `COLLISION` |
| `name` | string | — | 参数越限 / 电机过载 / 通信异常 / 碰撞检测 |
| `category` | string | — | 同上 |
| `severity` | string | — | `NORMAL`/`HINT`/`WARNING`/`CRITICAL` |
| `level_name` | string | — | 正常 / 提示级 / 警告级 / 紧急级 |
| `level` | int | 级 | 0（正常）/ 1 / 2 / 3 |
| `color` | string | — | `#eab308` / `#f97316` / `#dc2626` / `#22c55e` |
| `method` | string | — | 界面提示 / 界面提示 + 声音报警 / 界面 + 声音 + 自动停机 |
| `detail` | string | — | 触发详情（含具体数值） |
| `started_at` | float | **Unix 秒** | 起始时刻 |
| `started_at_text` | string | — | `HH:MM:SS` 本地时间 |
| `ended_at` | float | Unix 秒 | 0 = 仍在报警中 |
| `duration_ms` | float | ms | 0 = 仍在报警中 |
| `sensors` | object | — | 触发瞬间的传感器快照 |
| `action` | string | — | 自动停机后填 `已自动停机，耗时 X.Xms` |
| `guidance` | string | — | 处置指引（每类故障 4 步） |

### 2.3 客户端 → 服务端消息

**消息总数：0 种（有效载荷层面）。**

服务端 `/ws` 端点在 `while True` 里调用 `websocket.receive_text()`，
但**读取到的内容不被解析、不被使用、不影响任何状态**（`server.py:1056-1058`）。

客户端发送任意文本，后端静默丢弃。**客户端不需要发送任何内容。**

> ⚠️ 这意味着：客户端无法通过 WebSocket 下发指令，也无法上报心跳。
> 所有控制动作必须走 REST POST。见《待确认清单》Q5。

---

## 三、REST API 清单

### 3.1 鉴权模型

- 鉴权中间件：`app.middleware("http")(auth_middleware)`（`server.py` 的 `mount_static(app)`），**挂载在最前**。
- **读接口（GET/HEAD/OPTIONS）永不鉴权。**
- 写接口需 token，**但仅当来自非本机时**。本机判定看 `request.client.host`
  ∈ `{127.0.0.1, ::1, localhost, testclient}`（`auth.py:107`）。
  **不使用 X-Forwarded-For**（可伪造）。
- token 四种携带方式，任选其一（`auth.py:145-166`）：
  `Authorization: Bearer <t>` / `X-Auth-Token: <t>` / `?token=<t>` / Cookie `auth_token`
- 兜底开关：环境变量 `AUTH_DISABLED=1` 完全关闭鉴权（`auth.py:64`）。

**受保护路径前缀**（`auth.py:71-82`，注意其中 3 条是死前缀，见 Q6）

```
/api/command        /api/speak            /api/connection/connect
/api/connection/disconnect                 /api/connection/twin
/api/alarms/reset   /api/diagnostics/simulate
/api/fault/simulate          ← 无对应路由（死前缀）
/api/agent/generate          ← 无对应路由（死前缀）
/api/sequence/generate       ← 无对应路由（死前缀）
```

> ⚠️ 受保护清单**未覆盖**以下实际存在的写端点（非本机访问时可无 token 调用）：
> `/api/connection/profiles`（增删档案）、`/api/devices/coordinated`（多设备协同下发）、
> `/api/connection/peripheral`（外设控制）、`/api/connection/connect-all`、
> `/api/kinematics/scene-ranges`、`/api/agent/*`（全部 POST）。
> 见《待确认清单》Q7（已于 2026-10-19 按方案 B 补齐控制类端点）。
>
> **当前保护范围**：14 条控制类前缀（含外设控制、多设备协同、设备档案增删改、
> 运动学约束）；8 条生成/查询类端点显式保持开放。
> `/api/auth/status` 会同时返回 `protected_prefixes` 与 `open_write_endpoints`。

### 3.2 查询类（GET，免鉴权）

#### `GET /api/health`

```bash
curl http://127.0.0.1:8000/api/health
```
```json
{"ok": true, "connected": true, "target": "127.0.0.1:502#1"}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `ok` | bool | 恒为 `true`（进程活着即返回 200） |
| `connected` | bool | 当前设备 Modbus 连接状态 |
| `target` | string | `host:port#slave_id` |

#### `GET /api/address-map`

返回全项目唯一地址表（由 `contract.SIGNALS` 推导）。
```bash
curl http://127.0.0.1:8000/api/address-map
```
```json
{
  "protocol": "Modbus TCP",
  "host": "127.0.0.1", "port": 502, "slave_id": 1,
  "byte_order": "ABCD", "byte_order_desc": "ABCD（高字在前）",
  "registers": [
    {"name":"material_arrived","type":"Coil","address":0,"direction":"读","unit":"","desc":"孪生场景中物料到达取料位时置 1"},
    {"name":"joint_a1","type":"HR","address":0,"direction":"读","unit":"°","desc":"Sim IPT 写入的关节角，REAL 双寄存器"}
  ],
  "metrics": {"cmd_max_ms":100,"status_max_ms":200,"sample_min_hz":10}
}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `registers[]` | array | 每项含 `name`/`type`/`direction`/`address`/`unit`/`desc` |
| `type` | string | `"Coil"` 或 `"HR"` |
| `direction` | string | `"读"` / `"写"`（由 `twin_write`/`platform_write` 映射） |

> ⚠️ 本端点返回的是 `config.py` 的 `HOST/PORT`（环境变量值），
> **不是当前激活设备档案的真实链路**。切换设备后此处的 `host/port` 不会变。
> 真实链路见 `/api/connection/status`。见《待确认清单》Q8。

#### `GET /api/data/latest`
返回 `data_service.get_latest()` —— 与 WebSocket 数据帧**完全同构**（见 §2.2）。
不触发新的设备读取。

#### `GET /api/status`

系统运行状态总览，一个接口拿全运行信息。

```bash
curl http://127.0.0.1:8000/api/status
```
```json
{
  "connected": true, "protocol": "Modbus TCP",
  "target": "127.0.0.1:1502#1", "device_name": "Sim IPT 数字孪生",
  "profile_count": 3,
  "sample_hz": 10.5, "sample_hz_ok": true, "total_samples": 102340,
  "errors": 0, "last_error": "",
  "latency": {"avg_ms":0.42,"max_ms":1.8,"min_ms":0.3,"count":200},
  "latency_ok": true,
  "alarm": { "...": "见 GET /api/alarms" },
  "storage": { "...": "见 GET /api/storage/stats" },
  "metrics": {"cmd_max_ms":100,"status_max_ms":200,"sample_min_hz":10}
}
```

| 字段 | 类型 | 单位 | 说明 |
| --- | --- | --- | --- |
| `sample_hz_ok` | bool | — | `sample_hz >= 10` 的判定结果 |
| `latency_ok` | bool | — | `latency.max_ms <= 200` 的判定结果 |
| `latency.count` | int | 次 | 最近 200 次 Modbus 操作的样本数（滚动窗口） |

#### `GET /api/connection/status`

当前设备 + 档案列表 + 多设备在线情况（`describe_connection()`）。

#### `GET /api/connection/profiles`

全部设备档案列表（`describe_profiles()`）。

**档案对象字段**（`DeviceProfile.to_dict()`，`device_profile.py:211`）

| 字段 | 类型 | 单位 | 取值范围 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | string | — | — | 档案 ID |
| `name` | string | — | — | 设备名 |
| `role` | string | — | `plc`/`robot`/`sensor` | 角色 key |
| `role_name` | string | — | PLC 控制单元/工业机器人/传感器 | 角色中文名 |
| `host` | string | — | IP 或主机名 | 默认 `127.0.0.1` |
| `port` | int | — | 1~65535 | 默认 502 |
| `slave_id` | int | — | **1~247** | 从站号 |
| `model` | string | — | 如 `siemens_s7_1200` | 型号 key |
| `byte_order` | string | — | `ABCD`/`CDAB` | REAL 字节序 |
| `byte_order_desc` | string | — | — | 中文说明 |
| `address_map` | object | — | `{coils:{}, holding_regs:{}}` | 地址映射 |
| `enabled` | bool | — | — | 是否参与批量连接 |
| `note` | string | — | — | 备注 |
| `target` | string | — | — | `host:port#slave_id` |
| `created_at` | float | Unix 秒 | — | 创建时刻 |

#### `GET /api/devices`

多设备在线状态与耗时统计（`device_manager.list_status()`）。

#### `GET /api/devices/stats`

多设备调度统计，含**动作时序误差历史**（官方指标 ≤50ms 取证用）。

#### `GET /api/speech-keywords`

```json
{"keywords": {"robot_on": ["启动机器人","开启",...], "robot_off": ["停止机器人",...],
              "gripper_close": ["夹爪闭合",...], "gripper_open": ["夹爪张开",...],
              "query": ["查看状态",...]}}
```

#### `GET /api/ai-status`

```json
{"model":"glm-4-flash","available":true,"call_count":42,"fail_count":0,
 "total_tokens":1860,"provider":"智谱AI (ZhipuAI)",
 "model_name_for_paper":"智谱 GLM-4 (glm-4-flash)","note":"..."}
```

#### `GET /api/auth/status`

⚠️ **不返回 token 本身**（避免日志/截图泄露），只返回 `token_length`。

```json
{"enabled":true,"strategy":"本机绑定 + 启动随机 token（双保险）",
 "protected_prefixes":["/api/command",...],"local_requests_allowed":true,
 "token_length":16,"note":"...","disable_switch":"设置环境变量 AUTH_DISABLED=1 可关闭（答辩兜底）",
 "hostname":"DESKTOP-XXXX"}
```

#### `GET /api/alarms`

```json
{
  "worst": "WARNING", "worst_level": "警告级", "worst_color": "#f97316",
  "active_count": 1,
  "alarms": [ /* 见 §2.2 alarms[] 结构 */ ],
  "levels": {"HINT":{...},"WARNING":{...},"CRITICAL":{...}},
  "stats": {"samples":102340,"alarms_total":7,"auto_stops":1,
            "false_alarms":0,"diagnosis_ms_avg":0.007,"diagnosis_ms_last":0.008}
}
```

> `alarms[]` 按 `level` 降序排列，紧急级排最前。

#### `GET /api/alarms/history?limit=50`

```json
{"items": [ /* 同 alarms[] 结构，最新的在前 */ ], "total": 7}
```

> ⚠️ `total` 是用 `limit=9999` 重新查一次算出的，实际历史容量上限 **200 条**（`deque(maxlen=200)`）。
> 所以 `items` 最多 50 条，`total` 最多 200。

#### `GET /api/diagnostics/rules`

诊断规则表：4 类算法 + 完整阈值表 + 级别定义 + 设计说明。

```json
{"count":4,
 "algorithms":[{"code":"PARAM_LIMIT","name":"参数越限","category":"参数越限","doc":"..."}, ...],
 "thresholds":{ /* 见 §5.2 */ },
 "levels":{ /* 见 §5.1 */ },
 "design":{"debounce":"连续多帧确认，抑制单点毛刺",
           "hysteresis":"恢复阈值低于报警阈值，防止边界抖动",
           "baseline":"滑动窗口分位数基线，抗启动尖峰"}}
```

#### `GET /api/diagnostics/metrics`

⚠️ 字段名为**中文**（官方指标取证用）。

```json
{"异常识别耗时ms":0.008,"异常识别要求ms":1000,"诊断耗时余量倍":125000.0,
 "报警总数":7,"自动停机次数":1,"采样帧数":102340,"诊断平均耗时ms":0.007}
```

#### `GET /api/storage/stats`

```json
{"db_path":"D:/new-ai-robot-competition/data/samples.db","db_size_mb":0.42,
 "total_records":86400,"oldest_ts":...,"newest_ts":...,
 "oldest_text":"2026-10-18 09:00:00","newest_text":"2026-10-19 08:00:00",
 "retention_days":7,"actual_span_days":0.96,"retention_ok":true,
 "sample_interval":1.0,"sample_rate_hz":1.0,
 "written":86400,"dropped":0,"write_failed":0,"write_retry":4,"last_write_ms":12.3,
 "alarm_distribution":{"NORMAL":86400}}
```

| 字段 | 单位 | 说明 |
| --- | --- | --- |
| `db_path` | — | 可用环境变量 `AIPLC_DATA_DIR` 覆盖目录 |
| `sample_rate_hz` | Hz | **存储频率 1Hz**（不是采集的 10Hz） |
| `retention_days` | 天 | 固定 7 |
| `actual_span_days` | 天 | 实际数据跨度，不足 7 天时 <7 |
| `write_failed` | 次 | 重试后仍失败的条数，**答辩时应为 0** |
| `dropped` | 条 | 队列满丢弃的条数 |

#### `GET /api/history?hours=24&limit=3000`

```bash
curl "http://127.0.0.1:8000/api/history?hours=24&limit=3000"
```
```json
{"count":86400,"returned":3000,"hours":24,"elapsed_ms":42.3,
 "points":[{"ts":1792900000.0,"temp":25.5,"volt":220.0,"curr":3.75,
            "alarm_worst":"NORMAL","joints":[24.0,...],"motion":{...}}]}
```

| 参数 | 默认 | 单位 | 说明 |
| --- | --- | --- | --- |
| `hours` | 24 | 小时 | 回溯窗口，常用 1 / 24 / 168 |
| `limit` | 3000 | 点 | 超限则**均匀抽稀**并强制保留最新点 |

`points[]` 元素：`ts`(Unix 秒)、`temp`(℃)、`volt`(V)、`curr`(A)、`alarm_worst`(string)、`joints`(array|null)、`motion`(object|null)。
`joints`/`motion` 为数据库 JSON TEXT 列反序列化结果，无数据时 `null`。

#### `GET /api/trend?hours=6&predict_minutes=30&limit=2000`

历史趋势分析 + 未来预测。数据点 <2 时返回 `{"ok":false,"error":"历史数据不足（仅 N 个点）..."}`。

```json
{"ok":true, "temperature":{...}, "voltage":{...}, "current":{...},
 "query":{"hours":6,"points":21600,"interval_s":1.0,"cost_ms":42.3},
 "methods":[...]}
```

响应顶层含 `query` 子对象（`hours`/`points`/`interval_s`/`cost_ms`）；
`interval_s` 从**实际数据推断**，不靠猜。

#### `GET /api/trend/methods`

趋势分析方法与阈值说明（答辩用）。

#### `GET /api/export/csv?hours=24`

返回 CSV 文件流。`Content-Type: text/csv; charset=utf-8`，
`Content-Disposition: attachment; filename="samples_24h.csv"`。
**含 UTF-8 BOM**，Excel 双击不乱码。最大导出 10 万行（`CSV_MAX_ROWS`）。

#### `GET /api/agent/capabilities`

智能体能力清单：支持的 PLC 型号、机器人型号、工艺动作、安全规则，
外加 `io_templates`（各工序标准 IO 分配模板）与 `capacities`（各型号硬件容量）。

#### `GET /api/agent/sequence/templates`

预置工艺流程模板列表。

#### `GET /api/agent/conflict-rules`

检测规则清单，**分两组**：

`logic_rules`（6 条，逻辑冲突）

| code | 名称 | level |
| --- | --- | --- |
| `LOGIC_DOUBLE_COIL` | 双线圈驱动 | ERROR |
| `LOGIC_SHORT_CIRCUIT` | 常开常闭短路 | ERROR |
| `LOGIC_INTERLOCK_CONFLICT` | 互锁矛盾 | ERROR |
| `LOGIC_TIMER_CONFLICT` | 定时器重复赋值 | WARNING |
| `LOGIC_ACTION_ORDER` | 动作顺序矛盾 | ERROR |
| `LOGIC_DANGLING_COIL` | 悬空线圈 | WARNING |

`io_rules`（5 条，IO 端口冲突）

| code | 名称 | level |
| --- | --- | --- |
| `IO_OVER_CAPACITY` | 地址超容量 | ERROR |
| `IO_MULTI_ASSIGN` | 同址多用途 | ERROR |
| `IO_DIRECTION_CONFLICT` | 方向错用 | ERROR |
| `IO_WORD_OVERLAP` | 寄存器区间重叠 | ERROR |
| `IO_DISCONTINUOUS` | 输入输出地址不连续 | WARNING |

#### `GET /api/agent/stats`
解析/生成/拦截/校验通过率统计。

#### `GET /api/agent/optimize-methods`
轨迹优化的检查项与阈值说明。

#### `GET /api/knowledge`
知识库全部条目 + 分类统计，含 `total` 与 `requirement`（官方「≥20 条」自证）。

#### `GET /api/knowledge/stats`
条目数、分类分布、提问次数、命中率。

#### `GET /api/knowledge/ai-result?q=<原问题>`
轮询取回后台 AI 润色答案。未就绪时 `{"ready":false,...}`。

#### `GET /api/kinematics/models`
全部已登记机器人型号的运动学约束。

#### `GET /api/kinematics/model?model_key=abb_irb120`
单个型号约束。未登记时：
```json
{"ok":false,"error":"未登记的机器人型号：xxx","available":["abb_irb120",...]}
```

#### `GET /api/consistency/methods`
一致性验证方法说明（写后读回 round-trip）。

#### `GET /api/consistency/report`

```json
{"generated_at":"2026-10-19 08:00:00",
 "link":{"online":true,...},
 "static_checks":{"passed":11,"total":11,...},
 "roundtrip_checks":{"passed":8,"total":8,"restored":true,...},
 "summary":{"link_online":true,"static_passed":11,"static_total":11,
            "roundtrip_passed":8,"roundtrip_total":8,
            "values_restored":true,"overall_ok":true}}
```

#### `GET /api/integration/install`

Sim IPT 安装位置 + 命中的发现策略（环境变量 → 注册表 → 常见路径 → 浅层扫描）。
**不写死路径**，换机器不失效。

### 3.3 控制类（POST，需 token）

#### `POST /api/command` —— 核心控制接口

```bash
curl -X POST http://127.0.0.1:8000/api/command \
  -H "Content-Type: application/json" \
  -d '{"action":"robot_on","value":true}'
```
**请求体**（`CommandRequest`）

| 字段 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `action` | string | **是** | — | `robot_on`/`robot_off`/`gripper_close`/`gripper_open` |
| `value` | bool | 否 | `true` | **⚠️ 未被使用**，见 Q9 |

**成功响应**（`_timed_action`）

```json
{"ok":true,"action":"启动机器人","elapsed_ms":0.42,"metric_ok":true,"metric_limit_ms":100}
```

| 字段 | 类型 | 单位 | 说明 |
| --- | --- | --- | --- |
| `action` | string | — | **中文动作名**（`启动机器人`/`停止机器人`/`夹爪闭合`/`夹爪张开`），非入参的英文 key |
| `elapsed_ms` | float | ms | 端到端耗时（收到指令 → 现场写成功） |
| `metric_ok` | bool | — | `elapsed_ms <= 100` |
| `metric_limit_ms` | int | ms | 恒为 100 |

**失败响应**

```json
{"ok":false,"action":"启动机器人","error":"<ModbusError 文本>","elapsed_ms":3001.2}
```
未知 action：`{"ok":false,"error":"未知指令: xxx"}`

> ⚠️ 业务错误返回 **HTTP 200 + `ok:false`**，不是 4xx。客户端必须检查 `ok` 字段。

#### `POST /api/speak` —— 中文口令

```bash
curl -X POST http://127.0.0.1:8000/api/speak \
  -H "Content-Type: application/json" \
  -d '{"text":"把机器人停下来"}'
```

**成功（动作类）**
```json
{"ok":true,"text":"把机器人停下来","action":"robot_off",
 "reply":"停止机器人，耗时 0.41ms","source":"llm","confidence":0.95,
 "parse_ms":1240.3,"elapsed_ms":0.41,"metric_ok":true}
```

**成功（查询类）** —— 只读缓存，**不写设备**
```json
{"ok":true,"text":"现在什么情况","action":"query",
 "reply":"当前温度 25.5℃，电压 220.0V，电流 3.75A；物料未到位；从站在线",
 "source":"keyword","confidence":0.6,"parse_ms":0.2,"elapsed_ms":0.01}
```

**识别失败** —— **不猜着执行**
```json
{"ok":false,"text":"把那个东西弄一下","action":"unknown",
 "reply":"没听懂。可说：启动机器人 / 停止机器人 / 夹爪闭合 / 夹爪张开 / 查看状态",
 "source":"llm","confidence":0.3,"parse_ms":890.1,
 "reason":"大模型未识别出明确动作","elapsed_ms":0.01}
```

| 字段 | 类型 | 取值 | 说明 |
| --- | --- | --- | --- |
| `action` | string | `robot_on`/`robot_off`/`gripper_close`/`gripper_open`/`query`/`unknown` | |
| `source` | string | **`llm`** / **`keyword`** | 降级兜底时为 `keyword` |
| `confidence` | float | 0.0~1.0 | LLM 路径默认 0.9；关键词兜底**固定 0.6** |
| `parse_ms` | ms | — | 语义理解耗时（LLM 路径可能达 8s 超时上限） |
| `elapsed_ms` | ms | — | 执行耗时（查询类为读缓存耗时） |

#### `POST /api/connection/connect`

```bash
curl -X POST http://127.0.0.1:8000/api/connection/connect \
  -H "Content-Type: application/json" -d '{}'
```
```json
{"ok":true,"target":"127.0.0.1:1502#1","name":"Sim IPT 数字孪生",
 "latency":{"avg_ms":0.4,"max_ms":1.2,"min_ms":0.3,"count":37}}
```

**三种用法**（三选一，全空 = 用当前档案）

| 用法 | 请求体 | 落盘 |
| --- | --- | --- |
| 用当前档案 | `{}` | — |
| 连指定档案 | `{"profile_id":"twin"}` | — |
| 临时直连 | `{"host":"127.0.0.1","port":1502,"slave_id":1}` | **不落盘** |

`profile_id` 找不到时：`{"ok":false,"error":"档案不存在：xxx"}`

#### `POST /api/connection/disconnect?all_devices=false`

```json
{"ok":true,"target":"...","name":"...","message":"已断开，可观察采集页报警与自动重连"}
```
`all_devices=true` 时返回 `{"ok":true, **device_manager.disconnect_all()}`（结构不同）。

#### `POST /api/connection/twin`

一键切到 Sim IPT 孪生设备（1502 端口）并连接。**同时改内存与磁盘**（落盘），
后端重启后孪生仍是当前设备。

```json
{"ok":true,"profile":{...档案对象...},"current_target":"127.0.0.1:1502#1",
 "connected":true,"message":"已切到「Sim IPT 数字孪生」127.0.0.1:1502#1，连接成功",
 "latency":{"avg_ms":0.4,"max_ms":1.2,"min_ms":0.3,"count":1}}
```

> ⚠️ 正式答辩前需用页面切回 502 演示多设备协同。

#### `POST /api/connection/connect-all`
批量连接全部 `enabled=true` 的档案。**部分失败也返回**，逐台列结果。

```json
{"total":3,"connected":2,"results":[
  {"id":"...","name":"...","role":"plc","target":"...","connected":true,
   "connect_ms":12.3,"latency":{...}}, ...]}
```
连接**串行**执行（不打满总线，日志更清晰）。

#### `POST /api/connection/peripheral` —— 基础外设控制

```bash
curl -X POST http://127.0.0.1:8000/api/connection/peripheral \
  -H "Content-Type: application/json" -d '{"device":"indicator_light","on":true}'
```
**请求体**：`device` ∈ `indicator_light` / `fan`；`on` bool；`profile_id` 可选。

```json
{"ok":true,"device":"indicator_light","device_name":"指示灯","state":"ON",
 "target":"127.0.0.1:1502#1","cost_ms":0.44,"metric_limit_ms":100,"metric_ok":true}
```
不支持的外设：`{"ok":false,"error":"不支持的外设：x，仅支持 indicator_light/fan"}`

#### `POST /api/devices/coordinated` —— 多设备协同

```json
{"actions":[{"profile_id":"plc1","coil":"material_arrived","value":true},
            {"profile_id":"robot1","coil":"robot_running","value":true}]}
```
返回含**动作时序误差**（官方指标 ≤50ms）。

#### `POST /api/agent/run` —— 自然语言生成 PLC 程序（核心）

```bash
curl -X POST http://127.0.0.1:8000/api/agent/run \
  -H "Content-Type: application/json" \
  -d '{"text":"把工件从A工位搬到B工位","plc":"siemens_s7_1200","robot":"abb_irb120","use_llm":"auto"}'
```

**请求体**（`AgentRunRequest`）

| 字段 | 类型 | 默认 | 取值 | 说明 |
| --- | --- | --- | --- | --- |
| `text` | string | **必填** | — | 中文工艺需求 |
| `plc` | string | `siemens_s7_1200` | PLC 型号 key | |
| `robot` | string | `abb_irb120` | 机器人型号 key | |
| `use_llm` | any | `"auto"` | `"auto"` / `true` / `false` | ⚠️ 类型是 `Any`，字符串 `"true"` 会被当 `True` 比较失败并落 `false` 路径，见 Q10 |

**响应结构**

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `ok` | bool | 解析成功为 true |
| `input` | string | 原始输入 |
| `parsed` | object | 意图与参数 + `source`(keyword/llm) |
| `validation` | object | 安全校验：`level`/`violations[]` |
| `program` | object | 生成结果：`ladder`(梯形图数组) + 机器人指令表 |
| `syntax` | object | 语法校验：`valid`/`score`/`errors[]` |
| `logic` | object | 逻辑与 IO 冲突：`valid`/`error_count`/`warning_count`/`conflicts[]` |
| `io_map` | object | IO 端口映射表 |
| `layers` | object | 三层校验汇总（见下） |
| `deployable` | bool | **三层全过才为 true** |
| `deploy_note` | string | 人类可读结论 |
| `cost_ms` | float (ms) | 生成+校验耗时，**不含 LLM** |
| `metric_ok` | bool | `cost_ms <= 5000`（官方指标） |
| `metric_limit_ms` | int | 恒为 5000 |
| `ai_pending` | bool | `use_llm=="auto"` 时为 true |

**`layers` 子对象**（`valid` 判定依据各不相同）

| 层 | `name` | `valid` 判定 | 其他字段 |
| --- | --- | --- | --- |
| `safety` | 安全校验 | `level ∈ ("OK","INFO")` | `issues[]` |
| `syntax` | 语法校验 | `vresult["valid"]` | `score`、`issues[]` |
| `logic` | 逻辑与 IO 冲突校验 | `lresult["valid"]` | `error_count`、`warning_count`、`issues[]` |

> ⚠️ **实测 `cost_ms` 为 0.07~2.8ms**，远优于官方 5 秒要求。
> 原因是 `use_llm="auto"` 时 LLM 走后台异步，不计入 `cost_ms`。
> AI 增强结果用 `GET /api/agent/parse-result?q=<text>` 轮询。

#### `POST /api/agent/parse` —— 仅解析意图
响应为 `parsed` 对象 + `source` + `ai_pending`。`use_llm="auto"` 时立即返回关键词结果并后台跑 LLM。

#### `POST /api/agent/validate` —— 仅安全校验
越界拦截演示入口（如 `text` 含「速度 9999」）。

#### `POST /api/agent/check-conflicts` —— 仅冲突检测
```json
{"ok":true,"ladder":[...],"io_map":{...},"valid":true,"error_count":0,
 "warning_count":0,"conflicts":[]}
```

#### `POST /api/agent/sequence` —— 多工序序列生成
```json
{"template":"...","actions":["pick","place"],"plc":"...","robot":"...","step_timeout_s":30}
```
生成步序状态机 + 每步超时定时器 + 互锁，并做三重校验。

#### `POST /api/agent/optimize-trajectory` —— 轨迹优化
```json
{"points":[[24,14,0,91,18,0],...],"model_key":"abb_irb120","interval_s":1.0}
```
返回优化后轨迹 + 全部问题记录 + 统计（含行程缩短量）。
**超速只告警不改轨迹**（降速是工艺决策）。

#### `POST /api/kinematics/scene-ranges` —— 注入场景级关节范围
```json
{"model_key":"abb_irb120","ranges":[[-90,90],[-120,120],...]}
```
范围个数与轴数不一致直接拒绝（静默错位比报错危险）。落盘。

#### `POST /api/knowledge/ask` —— 智能问答

```bash
curl -X POST http://127.0.0.1:8000/api/knowledge/ask \
  -H "Content-Type: application/json" -d '{"text":"ABB IRB120 如何保养？","use_llm":true}'
```
```json
{"ok":true,"question":"...","answer":"...","steps":["..."],"references":[...],
 "source":"keyword","cost_ms":0.09,"ai_pending":true}
```

> **渐进式增强设计**：同步只做关键词检索（实测 0.09ms）立即返回；
> GLM-4 润色走后台线程，前端轮询 `GET /api/knowledge/ai-result`。
> 原因：GLM-4 实测波动 0.4~7.9s，同步等待无法保证 ≤3s 指标。

#### `POST /api/alarms/reset`
清空报警历史与计数。返回 `{"ok":true}`。

#### `POST /api/diagnostics/simulate` —— 故障注入

```bash
curl -X POST http://127.0.0.1:8000/api/diagnostics/simulate \
  -H "Content-Type: application/json" -d '{"fault":"overheat"}'
```

| `fault` | 注入值 | 预期报警 |
| --- | --- | --- |
| `overheat` | temp=100, volt=220, cur=2 | 温度 提示级→紧急级 |
| `warm` | temp=75 | 提示级 |
| `hot` | temp=85 | 警告级 |
| `overload` | cur=22 | 电机过载 |
| `lowvolt` | volt=175 | 欠压 |
| `collide` | cur=19 | 碰撞检测 |
| `commbreak` | connected=**false** | 通信异常 |
| `recover` | — | 清除注入，恢复真实数据 |

未知类型：`{"ok":false,"error":"未知的故障类型: x","available":[...]}`

> **影子帧机制**：注入存在时诊断算法改读注入值，**真实采集链路完全不受影响**，
> 清除注入后立即恢复读真实数据。这是不拆硬件、不拔网线就能稳定演示全部故障类型的关键。

#### `POST /api/consistency/verify` —— 一致性验证
写后读回验证：向每个 `direction=platform_write` 的信号写入已知探测值 → 立即读回 → 比对（容差 0.01）→ **恢复原值**。

```json
{"ok":true,"checks":[{"name":"joint_a1","ok":true,...}],
 "passed":8,"total":8,"restored":true}
```
恢复失败会在结果里明确报 `restored=false`，**不会静默留下探测值**。

### 3.4 档案管理类

#### `POST /api/connection/profiles` —— 新增/更新档案

```bash
curl -X POST http://127.0.0.1:8000/api/connection/profiles \
  -H "Content-Type: application/json" \
  -d '{"name":"Sim IPT 数字孪生","host":"127.0.0.1","port":1502,
       "slave_id":1,"role":"robot","model":"abb_irb120","byte_order":"ABCD"}'
```
```json
{"ok":true,"action":"created","profile":{...档案对象...},"count":3}
```
参数非法：`{"ok":false,"error":"参数不合法：<原因>"}`（HTTP 200，不抛 4xx）。

#### `DELETE /api/connection/profiles/{pid}`
```json
{"ok":true,"count":2,"message":"已删除设备「Sim IPT 数字孪生」"}
```
不存在：`{"ok":false,"count":3,"error":"档案不存在：xxx"}`。**至少保留一台**，删当前档案会自动切到另一台。

#### `POST /api/connection/profiles/{pid}/switch` —— 切换当前设备
```json
{"ok":true,"profile":{...},"current_target":"127.0.0.1:1502#1"}
```

---

## 四、Modbus 寄存器映射表

### 4.1 链路参数

| 项 | 默认值 | 环境变量 | 说明 |
| --- | --- | --- | --- |
| 协议 | Modbus TCP | — | 平台=主站 |
| Host | `127.0.0.1` | `AIPLC_HOST` | |
| Port | **502** | `AIPLC_PORT` | 自研从站模拟器 |
| Port（孪生） | **1502** | 同上 | Sim IPT 数字孪生，`contract.DEFAULT_PORT` |
| Slave ID | 1 | `AIPLC_SLAVE_ID` | 有效范围 1~247 |
| 超时 | 3 s | `AIPLC_TIMEOUT` | 单次请求 |
| 字节序 | **ABCD**（高字在前） | — | ⚠️ 全局硬编码，无环境变量开关 |

> ⚠️ **默认端口 502 与孪生端口 1502 的选择由「设备档案」决定，不由环境变量决定。**
> `config.PORT` 只是默认档案的初值。见 Q11。

### 4.2 信号映射表（唯一数据源：`integration/contract.py` 的 `SIGNALS`）

**缩放系数全部为 1.0** —— REAL 值即物理值，代码中不存在任何缩放变换。

信号总数 **20 个**：`coil` 类 4 个（其中 1 个是命令通道）+ `holding` 类 16 个。

#### 线圈区（Coil，功能码 FC01 读 / FC05 写）

| name | 地址 | 功能码 | 值类型 | 方向 | 单位 | 物理含义 |
| --- | --- | --- | --- | --- | --- | --- |
| `material_arrived` | 0 | FC01 | bool | **孪生写 / 平台读** | — | 物料到达取料位时置 1 |
| `robot_running` | 1 | FC05 | bool | **平台写** | — | 1=启动 / 0=停止 |
| `gripper_close` | 2 | FC05 | bool | **平台写** | — | 1=闭合 / 0=张开 |
| `minglingzhixing` | 5 | FC05 | bool | **平台写** | — | 命令执行中标志，1=触发执行，0=复位通道 |

#### 保持寄存器区（HR，功能码 FC03 读 / FC06 写）

| name | map_key | 地址 | 字数 | 功能码 | 值类型 | 方向 | 单位 | 物理含义 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `joint_a1` | `joint_a1` | 0 | 2 | FC03 | REAL | 孪生写/平台读 | **°** | A1 关节角 |
| `joint_a2` | `joint_a2` | 2 | 2 | FC03 | REAL | 孪生写/平台读 | **°** | A2 关节角 |
| `joint_a3` | `joint_a3` | 4 | 2 | FC03 | REAL | 孪生写/平台读 | **°** | A3 关节角 |
| `joint_a4` | `joint_a4` | 6 | 2 | FC03 | REAL | 孪生写/平台读 | **°** | A4 关节角 |
| `joint_a5` | `joint_a5` | 8 | 2 | FC03 | REAL | 孪生写/平台读 | **°** | A5 关节角 |
| `joint_a6` | `joint_a6` | 10 | 2 | FC03 | REAL | 孪生写/平台读 | **°** | A6 关节角 |
| `velocity` | `velocity` | 12 | 2 | FC03 | REAL | 孪生写/平台读 | **°/s** | 预留，平台走差分解算 |
| `accel` | `accel` | 14 | 2 | FC03 | REAL | 孪生写/平台读 | **°/s²** | 预留，平台走差分解算 |
| `temp_1` | `temp` | 100 | 2 | FC03 | REAL | 孪生写/平台读 | **℃** | 驱动系统温度 |
| `voltage_1` | `voltage` | 102 | 2 | FC03 | REAL | 孪生写/平台读 | **V** | 驱动系统电压 |
| `current_1` | `current` | 104 | 2 | FC03 | REAL | 孪生写/平台读 | **A** | 驱动系统电流 |
| `load_rate` | `load` | 106 | 2 | FC03 | REAL | **孪生推算**/平台读 | **%** | 负载率，⚠️ 推算值非实测，见 Q17 |
| `minglingma` | `minglingma` | 200 | **1** | FC06 | **int** | 平台写 | — | 命令码 |
| `minglingfujiazhi` | `minglingfujiazhi` | 202 | **1** | FC06 | **int** | 平台写 | — | 命令附加值 |
| `minglingmafankui` | `minglingmafankui` | 204 | **1** | FC03 | **int** | 孪生写/平台读 | — | 命令反馈 |
| `minglingzhixingwancheng` | `minglingzhixingwancheng` | 206 | **1** | FC03 | **int** | 孪生写/平台读 | — | 命令执行完成标志 |

> ⚠️ **命令通道是单寄存器 int，不是 REAL。** 已用 `value_type` 字段显式区分
> （`coil`→bool / `words>=2`→real / `words==1`→int），
> 否则一致性验证会把浮点 123.5 截断成 123，比对必然失败却看起来像设备错位。

> **`map_key` 与 `name` 的差异**：`map_key` 是寻址键（`temp`），`name` 是数据帧字段名（`temp_1`）。
> 两套命名在既有代码里本就是两套，契约显式声明桥接关系。见 Q12。

#### ⚠️ 报文优化：连续即合并

| 读取 | 报文 | 前提 |
| --- | --- | --- |
| 三传感器 + 负载率 | **1 次** FC03 读 **8** 个寄存器 | 地址需满足 `voltage == temp+2`、`current == voltage+2` 且 `load == current+2` |
| 六关节 | **1 次** FC03 读 12 个寄存器 | 从 `joint_a1` 地址起连续 |
| 原生运动量 | **1 次** FC03 读 4 个寄存器 | `accel == velocity+2`，否则退化为 2 次 |

> **负载率不增加报文数**：地址紧邻（106 紧接104），并入同一次 FC03。
> 对端档案缺 `load` 键时（`holding_regs` 无该键），`read_sensors()` 降级为
> 只读 6 个寄存器取三传感器，**不连带把温压流也读崩**。
> 相关：`contract.HR_LOAD`、`config.ADDR_LOAD`。

这是保住「采集 ≥10Hz」硬指标的关键（每次 `sample_once` 只发 2 个报文：1 次 FC03 传感器 + 1 次 FC01 线圈）。

### 4.3 Sim IPT 面板配置对应关系

| Sim IPT 面板项 | 应填值 |
| --- | --- |
| 协议 | Modbus TCP **Server**（从站） |
| Slave ID | `00001` |
| Start address | `00000` |
| **Quantity** | **`12`**（槽位数 = Quantity；每槽 1 个 REAL 占 2 寄存器、地址间隔 2） |
| 覆盖范围 | HR `00000`~`00023` |
| 六关节信号模式 | **必须全部 write**（write=孪生写入平台只读） |

> ⚠️ **Quantity 填 6 只覆盖到 HR 00000~00010，会漏掉 A6。**

> 🔴 **关节锁死陷阱（Step52 实测教训）**
> 六关节信号若误设为 **read** 模式，平台/孪生每次读取都会把该地址的值当作关节角下发，
> **驱动并锁死关节**。典型症状：模拟器 HR 0~11 存了 220.0（电压值），
> 机械臂被甩到异常姿态（A2 = 220°）。
>
> **解锁方法：在 Sim IPT 面板点【停止】再点【开始】**（Step53 用户实测确认）。
> 单纯在树视图里取消/勾选复选框**无效**。
> 机理：read 模式持续驱动关节 → 角度锁死 → 改回 write 后系统只在角度「变化」时才写
> → 角度不变 → 残留值永远等不到覆盖。停止再开始等于拆掉 Modbus 链路，
> read 驱动停止、关节释放，重连时已是 write 模式。

#### 4.3.1 面板配置的补充实测（2026-10-20）

**Slave ID 填 1 即可。** 曾误以为必须连「工业机器人」那个从站号（2），
实测从站 1（PLC 控制单元）与 2（工业机器人）的 **HR 0~11 都是空的**
—— 从站脚本明确不碰这段地址，专留给 Sim IPT 写六关节角度，
所以连 1 还是连 2 对读六轴**没有区别**。以实测为准，别按名字推断。

**六条 write 信号的完整配置（已存盘验证）**：

| 信号 | 地址 | 类型 | 模式 |
| --- | --- | --- | --- |
| Axis1 | `00000` | FLOAT | write |
| Axis2 | `00002` | FLOAT | write |
| Axis3 | `00004` | FLOAT | write |
| Axis4 | `00006` | FLOAT | write |
| Axis5 | `00008` | FLOAT | write |
| Axis6 | `00010` | FLOAT | write |

地址间隔 2（每个 REAL32 占 2 个寄存器），覆盖 HR 00000~00011。

⚠️ **点【开始】按钮才真正开始推送。**
信号配好后若不点左下角「开始」，Sim IPT 不会把关节值写入从站，
从站读到的全是 0 —— 现象与「信号没配好」完全一样，极易误判。

**信号配置在场景文件里的落盘形态**（`产线搭建2.hemz` 内层 MessagePack）：
每个轴 part 带一个 `remote_siemens_plc_robot_joint` 属性字典：

```
{'address': '00000', 'data_type': 'FLOAT', 'control_mode': 'write'}
```

这是脚本侧读取「轴 ↔ Modbus 地址」绑定关系的入口。

### 4.4 命令下发握手协议

对应赛题 2.2.3「指令转发与协同调度」。协议来源：Sim IPT 脚本库实际调用时序，**非推测**。

| 步骤 | 动作 | 信号 | 说明 |
| --- | --- | --- | --- |
| 1 | set | `minglingma` | 下发命令码 |
| 2 | set | `minglingfujiazhi` | 下发命令附加值 |
| 3 | sleep | — | 等待 **0.5 秒**参数落稳 |
| 4 | set=1 | `minglingzhixing` | 拉高执行标志，触发执行 |
| 5 | poll | `minglingmafankui` | 轮询（间隔 **0.1 s**，上限 **5 s**），**反馈 == 命令码** 才算成功 |
| 6 | set=0 | `minglingzhixing` | 撤销执行标志，复位通道 |

**已观察到的命令码取值**（`contract.COMMAND_CODES`）

| 分组 | 取值 | 含义 |
| --- | --- | --- |
| `4000`~`4018` | 4000,4001,...,4018 | 点位/工艺相关（脚本中按工位号递增） |
| `4100`~`4102` | 4100,4101,4102 | 轴启动命令（单轴分别使能） |
| `4300`/`4306` | 4300, 4306 | 流程控制命令 |
| `4400`/`4401` | 4400, 4401 | 成对出现的开始/结束命令 |

**干涉区信号**（Sim IPT 脚本中出现，平台侧未映射为 Modbus 地址）
`GanSheQu1`、`GanSheQu2`、`YouGanSheQu1`、`YouGanSheQu2` —— 见 Q13。

#### 4.4.1 命令通道的实现现状（2026-10-20 实测）

**握手六步已全部跑通并可现场举证**：

| 环节 | 状态 | 证据 |
| --- | --- | --- |
| 步骤 1~2 下发参数 | OK | 写入后回读一致（HR200/HR202） |
| 步骤 3 参数落稳 | OK | 赛题规定的 500ms |
| 步骤 4 拉高触发 | OK | 写 Coil 5 = 1，回读确认已拉高 |
| 步骤 5 反馈码 | OK | **从站自主回写** HR204 = 命令码 |
| 步骤 6 复位通道 | OK | 写 Coil 5 = 0，回读确认已复位 |

**关键判据 —— 反馈码必须由从站回写，不能由平台代写。**
早期版本（`auto_ack=True`）第 5 步是平台自己写反馈码，那属于**自问自答**，
不构成闭环。改为从站受理后做对照实验：只写 `Coil5=1`、不代写反馈码，
轮询 4 秒，`HR204` 纹丝不动 —— 证明当时从站**根本没实现命令受理**。

为此在 `fallback/modbus_slave_simulator.py` 增加了从站侧命令受理线程：

```
command_worker(): 50ms 轮询 Coil 5，检测 0→1 上升沿即受理一次
  → 读 HR200 取命令码、HR202 取附加值
  → 模拟设备处理耗时 CMD_EXEC_DELAY_MS = 150ms
  → 回写 HR204 = 命令码（赛题：一致才算成功）
  → 按命令码分组做业务置位（4000→指示灯 / 4100→运行标志 / 4300→物料到位）
```

**耗时对比即是「从站真的干了活」的证据**：
代写模式总耗时 604ms，从站自主回写 705ms，多出的约 200ms
= 150ms 设计处理耗时 + 轮询间隔。纯指令下发约 4ms，满足赛题「≤100ms」。

验证脚本：`scripts/verify_command_loop.py`（每步回读，可逐条举证）。

#### 4.4.2 孪生侧脚本回写反馈码的通路

**`getModbus()` / `setModbus()` 在本机不存在** —— 官方 21 个脚本无一使用，
全目录二进制扫描仅命中 `nrc_dll.dll` 的 C++ 内部变量名。
原脚本用它们调命令通道，结果一启动就 NameError，反馈码恒为 0。

**替代方案（已实现）**：Sim IPT 脚本用**原生 socket 直连 1502 从站**，
手写 Modbus TCP 报文（7 字节 MBAP + PDU），实现与 `getModbus` 等价的能力。
实现见 `docs/twin_scripts/mbmini.py`（Python 2/3 双兼容）。

自写实现踩过的坑（**静默失效，最危险**）：
FC01 读线圈的响应里，`body[1]` 是**字节数**、`body[2]` 才是**数据位**。
因字节数恰好是 `0x01` 与数据位相同而「碰巧」读对，线圈为 False 时就读不出来 ——
若不测就带进闭环，脚本会永远认为触发标志是拉高的。
**交叉验证法：自写实现与 pymodbus 同时读同一从站，比对结果。**

#### 4.4.3 Sim IPT 侧脚本怎么控制机器人

`rj` 对象（`rj.simcSetJointsPosition()` 等）同样由缺失的 `HedraSim.dll` 提供，
**本机不可用**。已改用 `Lab3dCore.dll` 的公开 API，功能更全：

| 能力 | API |
| --- | --- |
| 读写六关节 | `mgr.GetJointsValue()` / `mgr.SetJointsValue([...])` |
| 逆解到笛卡尔目标 | `mgr.CreateRobotTarget()` → `tgt.setTarget(16元矩阵)` → `mgr.ReachTarget(tgt)` |
| 拖动 TCP | `Common.DragTcpFromDragFrame(frame, mgr, toolName, part)` |
| 抓取/放下 | `workpiece.SetParent(toolPart)` |
| 场景/对象访问 | `World.CurrentWorld` / `ObjectSet.FindPartByName(全路径名)` |

完整清单见 `docs/twin_scripts/sim_api.md`（含 9 个探针的实测结论）。

### 4.5 符号名寻址 vs 地址寻址

Sim IPT 侧脚本用**符号名**访问 Modbus，平台侧用**区号 + 地址**，两套视角描述同一组物理寄存器：

```
Sim IPT 脚本：  cc_client.setModbus('Modbus_1', 'minglingma', <值>)
平台客户端：    write_holding_register(address=200, value=<值>)
```

### 4.6 编码与异常

- **REAL 编解码**：字节序 `ABCD`（高字在前），已用 12.5 / 25.5 / 220.0 / 3.75 往返验证准确。
  ⚠️ 字节序**不随档案走** —— `config.BYTE_ORDER` 全局固定为 ABCD，
  档案里的 `byte_order` 字段被展示但不参与编解码。见 Q14。
- **异常类型**：`ModbusError`（`modbus_client.py` 的 `decode_real()`）。触发场景：
  未连接设备、Modbus 异常响应、写失败。
- **切片安全**：解码时用**相对偏移**而非绝对地址（`regs[off:off+2]`），
  因为 `regs` 已从起始地址切片，直接用绝对地址在 base=0 时碰巧正确、base≠0 时错位。
- **读线圈按地址**：`ModbusDeviceClient.read_coil(address)`（2026-10-20 新增）。
  此前只有 `read_coil_named(key)`（按业务名走地址映射），缺按裸地址的入口，
  导致握手第 4/6 步「拉高执行标志」「复位通道」**无法读回验证** ——
  只写不读的话，评委问「从站到底看见没有」无法举证。

---

## 五、报警级别与阈值

### 5.1 三级报警定义

**四级诊断严重度 → 三级官方报警的映射**（`diagnostics.ALARM_LEVELS`）

| 诊断严重度 | 官方级别 | level | 名称 | 颜色 | 报警方式 | 声音 | 自动停机 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `NORMAL` | — | 0 | 正常 | `#22c55e`（绿） | 无需报警 | 否 | 否 |
| `HINT` | **1 级** | 1 | 提示级 | `#eab308`（黄） | 界面提示 | 否 | 否 |
| `WARNING` | **2 级** | 2 | 警告级 | `#f97316`（橙） | 界面提示 + 声音报警 | 是 | 否 |
| `CRITICAL` | **3 级** | 3 | 紧急级 | `#dc2626`（红） | 界面提示 + 声音报警 + **自动停机** | 是 | **是** |

严重度排序（取最高级依据）：`NORMAL(0) < HINT(1) < WARNING(2) < CRITICAL(3)`。

### 5.2 阈值表

**全部阈值集中定义于 `diagnostics.THRESHOLDS`，答辩可直接指此表。**

#### 温度（℃）

| 常量 | 值 | 级别 |
| --- | --- | --- |
| `temp_hint_low` | 5.0 | HINT |
| `temp_warn_low` | 0.0 | WARNING |
| `temp_crit_low` | -5.0 | CRITICAL |
| `temp_hint_high` | 70.0 | HINT |
| `temp_warn_high` | 80.0 | WARNING |
| `temp_crit_high` | 90.0 | CRITICAL |

#### 电压（V）

| 常量 | 值 | 级别 |
| --- | --- | --- |
| `volt_hint_low` | 200.0 | HINT |
| `volt_warn_low` | 190.0 | WARNING |
| `volt_crit_low` | 180.0 | CRITICAL（欠压保护动作值） |
| `volt_hint_high` | 240.0 | HINT |
| `volt_warn_high` | 245.0 | WARNING |
| `volt_crit_high` | 250.0 | CRITICAL |

#### 电流（A）

| 常量 | 值 | 级别 |
| --- | --- | --- |
| `current_warn_high` | 10.0 | WARNING |
| `current_crit_high` | 15.0 | CRITICAL |
| `overload_trip_ratio` | 1.5 | 持续达到额定值 1.5 倍触发紧急 |

#### 通用去抖动（帧数）

| 常量 | 值 | 说明 |
| --- | --- | --- |
| `debounce_hint` | **2** 帧 | HINT 需连续 2 帧 |
| `debounce_warning` | **3** 帧 | WARNING 需连续 3 帧 |
| `debounce_critical` | **2** 帧 | CRITICAL 需连续 2 帧 |

> **为什么紧急级也要去抖动**：单帧即停机会让一次电磁干扰就误停整条产线，
> 与「误报率 ≤5%」直接冲突。10Hz 下 2 帧 = 100ms 确认窗口，
> 加诊断 0.007ms + 写线圈 0.5ms ≈ 100.6ms，仍远优于「紧急停机 ≤200ms」。

#### 各算法专属参数

| 常量 | 值 | 所属算法 | 说明 |
| --- | --- | --- | --- |
| `overload_frames` | 20 帧 | 电机过载 | 10Hz 下即 **2 秒**连续超限才判过载 |
| `comm_warn_frames` | 10 帧 | 通信异常 | 约 1 秒失败 → WARNING |
| `comm_crit_frames` | 30 帧 | 通信异常 | 3 秒失败 → CRITICAL |
| `collision_delta_current` | 3.0 A | 碰撞检测 | 电流相对基线突升阈值 |
| `collision_baseline_a` | 5.0 A | 碰撞检测 | 低于此电流视为空载，不判碰撞 |
| `collision_frames` | 3 帧 | 碰撞检测 | 突升后连续 3 帧仍高 → 确认碰撞 |

### 5.3 四类诊断算法

| code | 名称 | 触发条件 | 处置指引 |
| --- | --- | --- | --- |
| `PARAM_LIMIT` | 参数越限 | 温度/电压越 6 条阈值任一 | 查散热风机/风道、润滑脂、降负载、查驱动器散热片 |
| `MOTOR_OVERLOAD` | 电机过载 | 电流连续 20 帧 >10A，或达额定 1.5 倍 | 查传动卡死/干涉、减速机润滑轴承、负载是否超扭矩、拖动电缆 |
| `COMM_FAULT` | 通信异常 | 连续 10 帧（警告）/30 帧（紧急）读取失败 | 查网线与交换机灯、确认从站进程存活、查 IP 端口配置、重启后等自动重连 |
| `COLLISION` | 碰撞检测 | 基线电流 >5A 时突升 >3A 且持续 3 帧 | 立即停机、查末端工具与夹爪、查示教点位与工装坐标、重新标定原点 |

### 5.4 两道防误报机制

| 机制 | 实现 | 作用 |
| --- | --- | --- |
| **去抖动 debounce** | `_StreakCounter`：命中累加、未命中清零，达目标次数才确认 | 抑制单点毛刺 |
| **迟滞 hysteresis** | 报警阈值与恢复阈值分离（如 80℃ 报警，须降到更低才恢复） | 防止边界反复横跳导致报警灯狂闪 |
| **基线 baseline** | 滑动窗口分位数基线 | 抗启动尖峰 |

### 5.5 自动停机

- 触发：任一规则判定为 `CRITICAL`。
- 停机锁存：`_stop_latched` 置位后**不重复停机**，避免持续故障时反复写线圈。
- 执行器：写 `robot_running=0` + `gripper_close=0` 两个线圈（`data_service._emergency_stop`）。
- 耗时记录：写入 `AlarmRecord.action = "已自动停机，耗时 X.Xms"`。
- 官方指标：紧急停机响应 ≤200ms。

---

## 六、数据库表结构

SQLite，文件路径 `<仓库根>/data/samples.db`（可用 `AIPLC_DATA_DIR` 覆盖目录）。
Python 标准库 `sqlite3`，**无需额外安装数据库**。

### 6.1 PRAGMA 设置

| 项 | 值 | 理由 |
| --- | --- | --- |
| `journal_mode` | **WAL** | 读写并发 |
| `synchronous` | **NORMAL** | 性能与安全的平衡点 |

### 6.2 表 `samples`（唯一一张表）

```sql
CREATE TABLE IF NOT EXISTS samples (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL    NOT NULL,
    temp        REAL,
    volt        REAL,
    curr        REAL,
    material    INTEGER DEFAULT 0,
    alarm_worst TEXT    DEFAULT 'NORMAL',
    joints      TEXT,
    motion      TEXT,
    load_rate   REAL
)
```

> `load_rate` 列由 `_migrate_columns()` 自动补齐（`REAL`），
> 旧数据库无需手工 `ALTER TABLE`。

| 字段 | 类型 | 约束 | 单位 | 可空 | 物理含义 | 来源 |
| --- | --- | --- | --- | --- | --- | --- |
| `id` | INTEGER | **PRIMARY KEY AUTOINCREMENT** | — | 否 | 自增行号 | SQLite |
| `ts` | REAL | **NOT NULL** | **Unix 秒** | 否 | 采样时刻 | `frame["timestamp"]` |
| `temp` | REAL | — | **℃** | 是 | 温度 | `sensors.temp_1` |
| `volt` | REAL | — | **V** | 是 | 电压 | `sensors.voltage_1` |
| `curr` | REAL | — | **A** | 是 | 电流 | `sensors.current_1` |
| `material` | INTEGER | DEFAULT 0 | 0/1 | 是 | 物料到位 | `material_arrived` |
| `alarm_worst` | TEXT | DEFAULT `'NORMAL'` | — | 是 | 该时刻最高报警级别 | `frame["alarm_worst"]` |
| `joints` | **TEXT** | — | — | 是 | 六关节角 **JSON 数组字符串** | `json.dumps` |
| `motion` | **TEXT** | — | — | 是 | 运动量 **JSON 对象字符串** | `json.dumps` |
| `load_rate` | REAL | — | **%** | 是 | 负载率 0~100，⚠️ **推算值非实测**，见 Q17 | `frame["load_rate"]` |

**索引**

| 索引名 | 表 | 列 | 理由 |
| --- | --- | --- | --- |
| `idx_ts` | `samples` | `ts` | 历史查询全部按时间范围过滤，无索引会全表扫描 |

> ⚠️ **无其他索引**：无 `alarm_worst` 索引，而 `get_stats()` 的
> `GROUP BY alarm_worst` 与 `cleanup_old_data()` 的 `DELETE WHERE ts < ?`
> （后者走 `idx_ts`）——前者是全表扫描。当前数据量（7 天 60 万行）下可接受。见 Q15。

> ⚠️ **`joints` / `motion` 是 JSON TEXT 而非数值列。**
> 早期设计是 8 个数值列，实现时改为 JSON TEXT（写入更简单、可扩展、避免 8 次 ALTER）。
> 代价：`GET /api/history` 不带 `with_motion` 时默认不解析这两个字段（省开销）。
> 这不是缺陷，是有意取舍 —— 但**数据库层面不可直接用 SQL 聚合关节角**。

### 6.3 写入策略

| 参数 | 值 | 说明 |
| --- | --- | --- |
| `RETENTION_DAYS` | **7** | 官方要求 ≥7 天 |
| `SAMPLE_INTERVAL` | **1.0 s（1Hz）** | 存储频率，**不是采集的 10Hz** |
| `BATCH_SIZE` | 60 条 或 1 秒 | 触发提交 |
| `CLEANUP_INTERVAL` | 3600 s | 每小时清理过期数据 |
| `CSV_MAX_ROWS` | 100000 | 单次导出上限 |
| `WRITE_RETRY` | 4 次 | 退避 `0.15s × 次数` |

**为什么存储 1Hz 而不是 10Hz**：10Hz 存 7 天 = 600 万条，查询与体积都没必要；
1Hz 存 7 天 = 60 万条（约 30MB），足够画趋势曲线。工程上的合理取舍。

**为什么写入用后台线程**：采集循环是硬指标 10Hz。若在采集线程直接写 SQLite，
磁盘 IO 抖动会拖慢采集频率。采集线程只 `put()` 进内存队列（实测 2.8μs），
独立写库线程批量提交，把抖动隔离在自己身上。

**重试机制**：Windows 上偶发 `attempt to write a readonly database` /
`database is locked`（WAL 被占用、杀软扫描、同步盘锁定）属瞬时错误，重连通常能写进去。
「本地存储 ≥7 天」不能因一次瞬时抖动丢样本。`write_failed` 计数答辩时应为 0。

---

## 七、大模型指令下发链路与语法校验的接口边界

### 7.1 链路总览

```
中文文本 / 工艺需求
      │
      ▼
┌──────────────────────────────────────────────────┐
│ 语义理解层                                        │
│  command_parser.parse_command()                  │
│  主路径 llm_client.chat()  (GLM-4, timeout 8s)   │
│  ↓ 失败/超时/低置信度                             │
│  兜底 _keyword_match()  (confidence 固定 0.6)     │
│  → source: "llm" | "keyword"                     │
└──────────────────────────────────────────────────┘
      │  action ∈ {robot_on, robot_off, gripper_close,
      │            gripper_open, query, unknown}
      ▼
┌──────────────────────────────────────────────────┐
│ 【边界1】安全校验  industrial_agent.validate()   │
│  参数越界拦截（速度/加速度/位置等物理上下限）      │
│  → level: OK/INFO/WARNING/ERROR, violations[]    │
└──────────────────────────────────────────────────┘
      │  只有校验后的 params 才继续
      ▼
┌──────────────────────────────────────────────────┐
│ 程序生成  LadderGenerator.generate()             │
│  → {ladder: 梯形图网络[], robot_cmds: 指令表}    │
└──────────────────────────────────────────────────┘
      │
      ▼
┌──────────────────────────────────────────────────┐
│ 【边界2】语法校验  LadderValidator.validate()    │
│  助记符与操作数格式是否符合该 PLC 指令集           │
│  → valid, score, errors[]                        │
└──────────────────────────────────────────────────┘
      │
      ▼
┌──────────────────────────────────────────────────┐
│ 【边界3】逻辑与 IO 冲突校验                       │
│  LogicValidator.validate(ladder, io_map)         │
│  → valid, error_count, warning_count, conflicts[]│
└──────────────────────────────────────────────────┘
      │
      ▼
  deployable = 三层 valid 之 AND
```

### 7.2 三条不可逾越的边界

| 边界 | 规则 | 依据 |
| --- | --- | --- |
| **LLM 不碰设备** | LLM 只输出 `{action, params}` 结构化对象，**绝不直接产出可执行指令**。任何动作必须过三层校验才能返回 `deployable=true`。 | `industrial_agent.run()` 步骤 2-5 |
| **LLM 不阻塞控制** | `use_llm="auto"` 时 LLM 走后台线程，`cost_ms` 不含 LLM。指标口径是「程序可上设备」的耗时，不是「等 AI 想完」的耗时。 | `industrial_agent.py:407-418` |
| **LLM 可完全旁路** | `use_llm=false` 纯关键词离线可跑。答辩现场断网不影响任何控制功能。 | 同上 |

### 7.3 降级链

| 层级 | 触发条件 | `source` | `confidence` | 耗时 |
| --- | --- | --- | --- | --- |
| 1. 大模型 | GLM-4 返回可解析 JSON 且 action 在枚举内 | `llm` | LLM 给出，默认 0.9 | 实测 1.6s，超时上限 8s |
| 1b. 低置信复核 | LLM 置信度 **< 0.4** | 视复核结果 | 提升至 0.7 | — |
| 2. 关键词表 | LLM 失败/超时/输出不可解析 | `keyword` | **固定 0.6** | 亚毫秒 |
| 3. 拒绝执行 | 两者都无法识别 | `keyword` | — | 返回可用说法，**不猜着执行** |

> **为什么关键词兜底置信度固定 0.6**：它反映「这条规则确实命中了关键词」这一事实，
> 但不代表语义理解。低置信会误导前端展示，故给一个诚实的中间值。

### 7.4 语法校验的接口边界

**LLM 侧的输入约束**

```python
system_prompt  # 定义动作枚举与 JSON 输出格式
temperature=0.1   # 低随机性，保证动作判断稳定
max_tokens=60     # 只需 action + confidence，限制输出长度提速
timeout=8.0       # 8 秒兜底，超时立刻降级
```

**输出格式契约**：`{"action": <枚举>, "confidence": <0~1 float>}`

**校验边界**：
- `action` 不在 `ACTIONS` 枚举内 → 视为解析失败，走关键词兜底。
- `confidence` 强制 `float()` 转换；转换失败用默认值 0.9。
- `params` 强制经 `validate()` 重写后才进入生成器 —— **大模型的原始数值永不被信任**。

**返回的 `action` 值有两个不同的取值空间，容易混淆**：

| 接口 | action 形态 |
| --- | --- |
| `POST /api/speak` | **英文 key**：`robot_on`/`robot_off`/`gripper_close`/`gripper_open`/`query`/`unknown` |
| `POST /api/command` 响应 | **中文名**：`启动机器人`/`停止机器人`/`夹爪闭合`/`夹爪张开` |
| `POST /api/agent/run` 的 `validation` | **中文名**（`agent.validate()` 内部转换） |

> 这是代码现状（`data_service._timed_action` 传的是中文 name，
> `parse_chinese` 传的是英文 key）。契约如实记录，不擅自统一。见 Q16。

---

## 八、错误码总表

### 8.1 HTTP 状态码

**⚠️ 重要：业务错误一律返回 HTTP 200 + `ok:false`，不使用 4xx/5xx。**

| 状态码 | 场景 |
| --- | --- |
| `200` | 全部正常响应 **以及** 全部业务失败（`ok:false`） |
| `401` | **唯一的非 200**：非本机的写操作未携带有效 token |
| `404` | FastAPI 路由未匹配 |
| `422` | FastAPI 请求体校验失败（**本项目唯一会触发 422 的场景**：字段类型/必填不符） |
| `500` | 未捕获异常（如未连接设备时访问部分内部状态） |

**客户端必须同时检查 HTTP 状态码和 `ok` 字段**，二者都要判。

### 8.2 401 响应体

```json
{"ok":false,"error":"未授权：本机以外的控制请求需携带有效 token",
 "hint":"token 在后端启动时打印于控制台"}
```

### 8.3 业务错误（`ok:false`）对照

| 错误文案 | 触发端点 | 原因 |
| --- | --- | --- |
| `档案不存在：{pid}` | profiles DELETE/switch、connect、peripheral | pid 或 profile_id 查不到 |
| `参数不合法：{原因}` | profiles POST、connect（临时直连） | 档案字段校验失败（端口范围、slave_id 1~247 等） |
| `未知指令: {action}` | `/api/command` | action 不在四个枚举内 |
| `不支持的外设：{x}，仅支持 indicator_light/fan` | `/api/connection/peripheral` | device 枚举错 |
| `外设控制失败：{ModbusError}` | `/api/connection/peripheral` | 写线圈失败 |
| `历史数据不足（仅 N 个点），请稍后再试或缩短查询时间窗` | `/api/trend` | 点数 <2 |
| `未登记的机器人型号：{key}` | kinematics model / scene-ranges / optimize-trajectory | 型号不在库中（附 `available`） |
| `未知的故障类型: {x}` | `/api/diagnostics/simulate` | fault 不在 8 个预设内（附 `available`） |
| `问题不能为空` | `/api/knowledge/ask` | text 为空 |
| `{ModbusError 文本}` | `/api/command`、`/api/speak` | 通信失败 |
| `解析失败` | `/api/agent/run`、`/api/agent/check-conflicts` | 意图解析未通过 |
| `启用孪生档案失败：{e}` | `/api/connection/twin` | 内部异常 |
| 未连接设备的 `ModbusError` | 多数设备相关 | 文本形如 `未连接到设备「{name}」，无法读取传感器` |

### 8.4 校验层的错误码（`logic_validator`）

这些码在 `logic.conflicts[].code` 中返回，**HTTP 层仍是 200**。

**逻辑冲突（6 类）**：`LOGIC_DOUBLE_COIL`、`LOGIC_SHORT_CIRCUIT`、
`LOGIC_INTERLOCK_CONFLICT`、`LOGIC_TIMER_CONFLICT`、`LOGIC_ACTION_ORDER`、
`LOGIC_DANGLING_COIL`

**IO 端口冲突（5 类）**：`IO_OVER_CAPACITY`、`IO_MULTI_ASSIGN`、
`IO_DIRECTION_CONFLICT`、`IO_WORD_OVERLAP`、`IO_DISCONTINUOUS`

**等级**：`ERROR` / `WARNING`（见 §3.2 `GET /api/agent/conflict-rules`）

### 8.5 诊断规则码

`PARAM_LIMIT`、`MOTOR_OVERLOAD`、`COMM_FAULT`、`COLLISION` —— 见 §5.3。

### 8.6 指标判定位（`metric_*`）

所有指标判定都返回**布尔位 + 阈值 + 实测值**三件套，便于答辩取证：

| 字段 | 判定条件 | 官方要求 |
| --- | --- | --- |
| `metric_ok`（`/api/command`） | `elapsed_ms <= 100` | 指令下发 ≤100ms |
| `metric_ok`（`/api/agent/run`） | `cost_ms <= 5000` | 程序生成 ≤5 秒 |
| `metric_ok`（peripheral） | `cost_ms <= 100` | 外设响应 ≤100ms |
| `sample_hz_ok` | `sample_hz >= 10` | 采集 ≥10Hz |
| `latency_ok` | `latency.max_ms <= 200` | 状态回传 ≤200ms |
| `retention_ok` | `retention_days >= 7` | 本地存储 ≥7 天 |

---

## 九、一致性自查

### 9.1 代码 → 文档 覆盖检查

| 代码实现 | 文档位置 | 状态 |
| --- | --- | --- |
| `server.py` 57 个 REST 路由 | §3.2 / §3.3 / §3.4 | ✅ 全覆盖 |
| `server.py` 1 个 WebSocket 路由 | §2 | ✅ |
| `data_service._empty_frame()` 全部 13 字段 | §2.2 顶层字段表 | ✅ |
| `read_joints()` 返回 7 字段 | §2.2 `joints` 子表 | ✅ |
| `motion_calc.solve()` 返回 12 字段（含 `stale`） | §2.2 `motion` 子表 | ✅ |
| `AlarmRecord.to_dict()` 16 字段 | §2.2 `alarms[]` / §5.1 | ✅ |
| `contract.SIGNALS` 全部 20 个信号 | §4.2 映射表 | ✅ |
| `contract.command_protocol()` 6 步 | §4.4 | ✅ |
| `diagnostics.THRESHOLDS` 全部 24 个常量 | §5.2 | ✅ |
| `diagnostics.ALARM_LEVELS` 3 级 | §5.1 | ✅ |
| `storage` 表 `samples` 10 列 + 1 索引 | §6.2 | ✅ |
| `auth.WRITE_PREFIXES` 10 项 | §3.1 | ✅ |
| `agent.run()` 返回 15 字段 | §3.3 `/api/agent/run` | ✅ |
| `llm_client.get_stats()` 5 字段 | §3.2 `/api/ai-status` | ✅ |
| `DeviceProfile.to_dict()` 15 字段 | §3.2 档案对象字段表 | ✅ |

### 9.2 文档 → 代码 反查检查

本文档出现的每一个 JSON 字段名，均在代码中检索到定义位置（见各表「代码依据」列）。

### 9.3 已知不一致（标 ⚠️，均已列入待确认清单）

| 项 | 说明 | 清单编号 |
| --- | --- | --- |
| `/ws` 不鉴权 | 前端带 token 但服务端不校验 | Q1 |
| WebSocket 无心跳 | 无 ping/pong，半开连接不可检测 | Q2 |
| 帧无 `device_id` | **违反硬性约束 3**，多设备无法区分来源 | Q4 |
| 帧无单位声明字段 | **违反硬性约束 3**，单位仅存在于本契约文档 | Q3 |
| 3 条死鉴权前缀 | `/api/fault/simulate` 等无对应路由 | Q6 |
| 鉴权未覆盖多个写端点 | ✅ 已修复（14 条控制类前缀，见 Q7） |~~Q7~~ |
| `timestamp` 为 Unix 秒 | 与 `started_at_text` 等 HH:MM:SS 字段混用 | Q3 |
| `/api/address-map` 的 host/port 非激活设备 | 切设备后不同步 | Q8 |
| `CommandRequest.value` 字段未被使用 | 死参数 | Q9 |
| `use_llm` 声明为 `Any` | 传字符串 `"true"` 行为异常 | Q10 |
| 端口由档案决定而非环境变量 | `config.PORT` 仅默认值 | Q11 |
| `map_key` 与 `name` 双命名 | `temp` vs `temp_1` | Q12 |
| 干涉区信号未映射 | `GanSheQu1` 等只在孪生侧 | Q13 |
| 档案 `byte_order` 不参与编解码 | 全局固定 ABCD | Q14 |
| 无 `alarm_worst` 索引 | `GROUP BY` 全表扫描 | Q15 |
| action 中英文双取值空间 | `/api/speak` 英文 / `/api/command` 中文 | Q16 |

---

## 十、待确认清单

> 以下 16 项**均需维护者拍板**，本文档未自行决定。
> 每项都给出「代码现状」与「选项」，供选择后我再改文档。

---

### Q1. `/ws` 端点是否需要鉴权？

**代码现状**：`/ws` 不经过 HTTP 鉴权中间件（FastAPI 中间件不覆盖 WebSocket 路由）。
前端会带 `?token=`，服务端**未校验**（`server.py` 的 `websocket_endpoint()`）。
安全影响：同网段任何人可订阅实时数据流（含全部传感器读数与报警记录）。

**选项**：
- A. 保持现状（只读数据流，答辩场景本机访问）
- B. 在 `/ws` 端点内校验 `?token=`，非本机无 token 直接 `close(1008)`
- C. 校验 + 增加「只读模式」：无 token 可连但脱敏掉 `sensors`

**影响**：B/C 会改变前端连接逻辑（需确认前端已有 token 注入可用）。

---

### Q2. WebSocket 是否需要心跳？

**代码现状**：无心跳。服务端依赖 TCP 与广播异常清理订阅者。
风险：半开连接时服务端持续向死连接投递，直到 `send_json` 抛错才移除。

**选项**：
- A. 保持现状（内网单场景，异常总能被发现）
- B. 服务端每 N 秒发 `{"type":"ping"}` 心跳帧，客户端回 `pong`
- C. 服务端依赖 TCP keepalive（需在 `uvicorn` 启动参数加 `--ws-ping-interval`）
- D. 服务端加空闲超时：无数据帧发出且无客户端消息超过 N 秒则主动关闭

**注**：B/C/D 若采纳，会引入**第二种服务端→客户端消息类型**，
需回写 §2.2 并给前端加处理分支。

---

### Q3. `timestamp` 与单位声明的处理方式

**代码现状（两处违反硬性约束 3）**：
1. 帧内**无 `device_id` 字段**（见 Q4）。
2. 帧内**无单位声明字段** —— `temp_1` 是 `25.5` 还是 `25500`（×1000 缩放），
   消费方**无法从数据本身判断**，只能查本契约文档。
   `timestamp` 为 Unix 秒（epoch），与系统内 `started_at_text` 等 HH:MM:SS 字段混用。

**关于缩放系数**：经代码核查，`modbus_client` **不存在任何缩放变换**，
REAL 值即物理值（缩放系数 = 1.0），已在 §4.2 明确标注。
所以问题只在于「这个事实没有编码进数据本身」。

**选项（单位）**：
- A. 保持现状（单位仅存于本契约文档）
- B. 帧内加 `units` 对象：`{"temp_1":"℃","voltage_1":"V","current_1":"A"}`
- C. 字段名带单位后缀：`temp_c` / `voltage_v` / `current_a`

**选项（时间戳）**：
- A. 保持 Unix 秒
- B. 改为毫秒（`int(time.time()*1000)`）
- C. 改用 ISO8601 字符串

**我的建议**：约束 3 明确要求「必须带单位信息」，选 B（加 `units` 对象）
改动最小、不破坏现有字段名、不影响已有前端与数据库。
但这是接口形态变更，**必须由你确认**。

---

### Q4. 帧内是否需要 `device_id`？

**代码现状**：数据帧**完全没有设备标识**。平台目前是「单设备广播」架构
（`_broadcast` 向全部订阅者推同一份 frame），多设备并行采集时无法区分来源。

**冲突点**：硬性约束 3 要求「设备数据消息必须带 `device_id`」。
但当前架构下 `_broadcast` 只推一份帧，加 `device_id` 只能是「当前激活设备」，
**不是「该数据的真实来源设备」** —— 在 `switch_profile` 期间两者可能不一致。

**选项**：
- A. 加 `device_id`（取当前激活档案 id）+ `device_name`，并在 `switch_profile` 时清空缓存帧，避免歧义
- B. 帧结构改为 `{"devices":[{device_id, ...帧...}]}`，支持真正的多设备并行推送
- C. 保持现状（单设备架构不需要）

**注**：选 B 是架构级变更，影响 `_broadcast` / `sample_once` / 前端渲染 / 数据库表结构，
工作量与风险都明显更高。当前官方要求是「同时连接 ≥3 台设备」，
但那是「连接」与「协同下发」，不必然要求「并行推送多路数据」。

---

### Q5. 客户端是否需要通过 WebSocket 发送心跳/指令？

**代码现状**：客户端发任何内容都被静默丢弃（`receive_text()` 结果不使用）。
所有控制必须走 REST POST。

**选项**：
- A. 保持现状（纯下行推送，架构最简单）
- B. 定义 `{"type":"ping"}` 上行心跳（配合 Q2-B）
- C. 定义 `{"type":"command", ...}` 上行指令通道（可实现更低延迟，但需处理与 REST 的鉴权/并发）

---

### Q6. 三条死鉴权前缀如何处理？

**代码现状**：`WRITE_PREFIXES` 含 3 条**没有对应路由**的路径：
- `/api/fault/simulate`（实际是 `/api/diagnostics/simulate`）
- `/api/agent/generate`（实际是 `/api/agent/run`）
- `/api/sequence/generate`（实际是 `/api/agent/sequence`）

推测是早期命名残留。

**选项**：
- A. 保留（未来可能真的加这些路由）
- B. 删除死前缀，改为当前真实路径
- C. 保留但加注释标注为「历史遗留，暂无路由」

---

### Q7. 鉴权未覆盖的写端点是否需要补进白名单？ **（已按方案 B 修复）**

**代码现状**：`WRITE_PREFIXES` 只覆盖 10 条路径，但项目实际有 **20+ 个 POST 端点**。
未被保护的非本机可无 token 调用的写操作包括：

| 端点 | 危害 |
| --- | --- |
| `POST /api/connection/profiles` | 可改写设备档案（改 IP → 把指令发到别处） |
| `DELETE /api/connection/profiles/{pid}` | 可删除档案 |
| `POST /api/connection/profiles/{pid}/switch` | 可切换当前设备 |
| `POST /api/connection/peripheral` | **可控制指示灯/风扇** |
| `POST /api/connection/connect-all` | 可连接全部设备 |
| `POST /api/devices/coordinated` | **可向多设备下发协同动作** |
| `POST /api/kinematics/scene-ranges` | 可改写运动学约束（影响后续安全校验） |
| `POST /api/agent/*`（7 个） | 可触发程序生成（只读性质，风险低） |

**这是 Step53 审计声称已修复的问题的实际残留**：`/api/devices/coordinated`
与 `/api/connection/peripheral` 都是**直接控制硬件**的接口，却不在保护范围内。

**选项**：
- A. 全部补进 `WRITE_PREFIXES`（最安全，但本机以外任何写操作都需 token）
- **B. 只补控制类（peripheral / coordinated / profiles 系列），生成类保持开放 ← 已采纳**
- C. 改用「凡非 GET 一律鉴权」的简单规则，不再维护前缀清单
- D. 保持现状（依赖本机绑定兜底）

**落地情况（2026-10-19）**：按B 执行，`WRITE_PREFIXES` 从 10 条扩到 **14 条**，
新增 4 条控制类前缀：`/api/connection/peripheral`、`/api/devices/coordinated`、
`/api/connection/profiles`（含 DELETE）、`/api/kinematics/scene-ranges`。

同时新增 `OPEN_WRITE_ENDPOINTS`（8 条）**显式声明**保持开放的生成/查询类端点，
让「刻意取舍」与「漏改」在代码里可区分。

**风险边界的准确表述（实测后修正）**：
`coordinated_send()` 内部是 `cli._map("coils", a["coil"])`，按**契约名**查地址，
名字不在 `contract.SIGNALS` 中会直接抛 `KeyError`。
所以它**不能写任意线圈地址**，可写的仅 `kind=="coil"` 的 4 个
（`material_arrived` / `robot_running` / `gripper_close` / `minglingzhixing`）。
危害是「能启停机器人与夹爪」，**不是**「能写任意寄存器」。

实测三层行为（构造非本机 client）：

| 场景 | 结果 |
| --- | --- |
| 非本机调4 个控制类端点 | 🔒 全部拒绝 |
| 非本机调 8 个生成/查询类端点 | 放行（刻意保持开放） |
| **本机调 4 个控制类端点** | ✅ **放行**（答辩零摩擦不受影响） |

> ⚠️ 修复的实际收益要说清楚：`needs_auth()` 第 4 条**本机一律放行**，
> 服务又绑定 `127.0.0.1`。所以本项目当前**不构成真实可利用的漏洞**，
> 真实风险场景是「赛场上把绑定改成 `0.0.0.0`，或接入真实 PLC」。
> 本次修复是为那种场景兜底，不是修补当前可被利用的洞。

---

### Q8. `/api/address-map` 的链路参数来源

**代码现状**：该端点返回 `config.HOST/PORT/SLAVE_ID`（环境变量值），
**不是当前激活设备档案的真实链路**。切换到孪生后，此处仍显示 502。

`config.py` 的 docstring 已声明该端点「只补充当前激活设备的链路参数」，
但实现并未读 `profile_store.current()`，与自身注释**不符**。

**选项**：
- A. 改为读当前激活档案（与注释一致）
- B. 保持现状，但在响应里加 `active_target` 字段区分两者
- C. 拆成两个端点：`/api/address-map`（纯寄存器表）+ `/api/connection/status`（链路）

---

### Q9. `CommandRequest.value` 死参数如何处理？

**代码现状**：`POST /api/command` 的请求体声明了 `value: bool = True`，
但函数体**完全不使用它** —— 动作语义完全由 `action` 决定
（`robot_on` 恒启动、`robot_off` 恒停止）。

**选项**：
- A. 删除该字段
- B. 保留但语义化：`action` 支持 `robot` + `value`，废弃四个具体 action
- C. 保留并在文档注明「为兼容预留，当前不生效」

---

### Q10. `use_llm` 字段类型声明为 `Any` 是否恰当？

**代码现状**：`AgentRunRequest.use_llm: Any = "auto"`。
内部比较用 `use_llm == "auto"` / `use_llm is True` / `use_llm is False`。

因为用的是 `is True` / `is False`（**身份比较**），JSON 传入的 `true` 会
被 Pydantic 解析成 Python `True`（小整数缓存，`is True` 成立），
但传入字符串 `"true"` 则两个分支都不命中，静默落到**纯关键词路径**且无任何提示。

**选项**：
- A. 改为 `Union[bool, str] = "auto"`（至少让类型检查器/IDE 提示正确）
- B. 改为 `Literal["auto", "fast", "full"]` 三态字符串，语义更明确
- C. 保持 `Any`，在文档注明「只接受布尔与 `"auto"`」（已在 §3.3 注明）

---

### Q11. 端口由设备档案还是环境变量决定？

**代码现状**：`config.PORT`（环境变量 `AIPLC_PORT`，默认 502）与
`contract.DEFAULT_PORT`（孪生 1502）是**两套独立定义**。
实际连接目标由**设备档案**决定，环境变量只影响默认档案的初值。

**风险**：新成员看到 `AIPLC_PORT` 会以为改环境变量就能切端口，实际不会
（除非同时改档案，或调 `/api/connection/twin`）。

**选项**：
- A. 文档明确「端口由档案决定，环境变量仅默认值」（已在 §4.1 注明，需确认是否够）
- B. 代码改为「环境变量未显式设置时，档案端口优先」——需改代码
- C. 废弃 `AIPLC_PORT` 等环境变量，全部走档案

---

### Q12. `map_key` 与 `name` 双命名是否保留？

**代码现状**：契约里每个信号有两个名字。
传感器 `map_key="temp"`（寻址键）/ `name="temp_1"`（数据帧字段名）。
代码注释说「两者在既有代码里本就是两套命名，契约显式声明桥接关系」。

**选项**：
- A. 保留（如实记录，已在 §4.2 双列并出）
- B. 统一为一套（需改代码 + 前端 + 数据库 + 测试）
- C: 保留但加注释说明「不要试图合并」

---

### Q13. 干涉区信号是否需要纳入映射表？

**代码现状**：`contract.INTERFERENCE_SIGNALS` 列了 4 个符号名
（`GanSheQu1`、`GanSheQu2`、`YouGanSheQu1`、`YouGanSheQu2`），
来自 Sim IPT 脚本，但**没有对应的 Modbus 地址映射**，平台无法读写。

**选项**：
- A. 保持现状（仅作为孪生侧信息记录）
- B. 分配 HR 地址并纳入 `SIGNALS`，让平台能读干涉区状态
- C. 补充调研 Sim IPT 实际用它们做什么，再决定

---

### Q14. 档案的 `byte_order` 是否应真正生效？

**代码现状**：`DeviceProfile.byte_order` 被保存、展示、返回给前端，
但 `modbus_client._byte_order()` **读的是 `config.BYTE_ORDER`（全局固定 ABCD）**，
不读档案字段。

**风险**：若将来接字节序非 ABCD 的设备，档案里填 CDAB 也无效，会静默读出错值。

**选项**：
- A. 改为真正读档案字段（需改代码 + 测试）
- B. 去掉档案里的 `byte_order` 字段，只保留全局常量
- C. 保持现状，文档注明「当前所有设备均为 ABCD」（已在 §4.6 注明）

---

### Q15. 是否需要给 `alarm_worst` 加索引？

**代码现状**：`samples` 只有 `idx_ts`。`get_stats()` 的
`SELECT alarm_worst, COUNT(*) ... GROUP BY alarm_worst` 是全表扫描。
当前量级（7 天 60 万行）实测无明显问题。

**选项**：
- A. 不加（YAGNI，当前量级够用）
- B. 加 `idx_alarm ON samples(alarm_worst)`，提前为更大数据量做准备

---

### Q16. `action` 字段的中英文双取值空间是否统一？

**代码现状**：
- `POST /api/speak` 的 `action` 返回**英文 key**（`robot_off`）
- `POST /api/command` 响应的 `action` 返回**中文名**（`停止机器人`）

两者都是 `action` 字段，取值空间却不同。

**选项**：
- A. 统一为英文 key（中文名另加 `action_name` 字段），需改代码
- B. 统一为中文名，需改代码
- C. 保持现状（如实记录，已在 §7.4 注明）

### Q17. `load_rate` 是推算值，是否需要在接口层更显著地标注？

**代码现状**：
- `load_rate` 已在 `contract.SIGNALS`（HR 106）与 `samples` 表中落地
- 前端已加🟠「动力学推算」徽标与公式说明
- 但 **REST / WS 返回体本身没有任何字段表明它是推算值** ——
  消费方（如外部评测脚本）拿到 `"load_rate": 42.51` 无从判断其数据性质

**背景**：赛题三类核心数据中，本项目只有运动轨迹参数是真实回传，
驱动系统参数靠物理建模、负载状态参数靠动力学推算（本机无传感器与真实 PLC）。
答辩时主动说明是安全表述，但若第三方程序消费接口，标注缺失有误导风险。

**选项**：
- A. 保持现状，性质说明只在前端与文档呈现（改动最小）
- B. 在 WS 帧加一个顶层元信息字段（如 `data_provenance` 字段，
  标明三类数据各自的来源），消费方可自辨
- C. 把 `load_rate` 改名为 `load_rate_estimated` 等带暗示的名字
  （⚠破坏兼容，且改名不解决语义问题）

**倾向B**，但需评估是否值得为一个字段扩展协议。

---

## 十一、版本记录

### v1.2 @ 2026-10-19

**修复 Q7：鉴权白名单补齐控制类端点。**

| 变更 | 内容 |
| --- | --- |
| `WRITE_PREFIXES` | 10 条 → **14 条**，新增 `connection/peripheral`、`devices/coordinated`、`connection/profiles`（含 DELETE）、`kinematics/scene-ranges` |
| `OPEN_WRITE_ENDPOINTS` | **新增** 8 条显式声明的开放端点，让「刻意取舍」与「漏改」可区分 |
| `/api/auth/status` | 新增 `open_write_endpoints` 与 `classification_rule` 字段 |

同时修正 Q7 中一处**风险表述夸大**：`coordinated_send()` 按契约名查线圈地址
（`_map("coils", ...)`），不能写任意寄存器，原文「可向下发协同动作」的
隐含风险被读成了任意地址写入。实际可写仅 `kind=="coil"` 的 4 个。

### v1.1 @ 2026-10-19

**同步 `feat(负载)` 提交带来的接口变更**（`c1e7323`）。

变更点：

| 位置 | 变更 |
| --- | --- |
| §2.2 顶层字段表 | 新增 `load_rate`（顶层权威位置）；字段数 10→11，正常帧 12→13 |
| §4.2 映射表 | 新增 `load_rate` 行（`map_key=load`，HR 106，REAL，单位 %）；信号数 19→20（4 Coil + 16 HR） |
| §4.2 报文优化 | 「三传感器 6 寄存器」改为「三传感器 + 负载率 8 寄存器」，并补降级条件说明 |
| §6.2 建表语句 | `samples` 新增 `load_rate REAL`（旧库由 `_migrate_columns()` 自动迁移） |
| §9.1 覆盖检查 | 信号总数 19→20 |
| 待确认清单 | 新增 Q17（`load_rate` 数据性质标注） |

顺带修正：§2.2 WS 示例 JSON 原来的 `raw_registers` 取值越界
（`17218` 超出单字节范围，无法解码），替换为真实抓取的一帧，
字节序与负载率公式均已逐项验证自洽。

### v1.0 @ 2026-10-19

首次建立接口契约文档。生成方式：**通读代码反推真实行为**，
不参考既有设计文档的意图描述。

**覆盖范围**

| 类别 | 内容 |
| --- | --- |
| WebSocket | 1 个端点（`/ws`）、连接生命周期 4 阶段、1 种下行消息（正常帧 13 顶层字段 + 5 传感器 + 7 关节 + 12 运动 + 16 报警字段）、0 种有效上行消息 |
| REST API | **57 个端点**（52 GET/DELETE + 全部 POST 逐一记录请求体与响应体） |
| Modbus | 链路参数 7 项、**20 个信号**（4 Coil + 16 HR）全字段映射、字节序、报文合并规则、命令握手 6 步协议、4 组命令码 |
| 报警 | 三级报警定义与颜色/方式、**24 个阈值常量**、4 类诊断算法、去抖动与迟滞机制、自动停机流程 |
| 数据库 | 1 张表 `samples`（**10 列**）、1 个索引、2 个 PRAGMA、7 项写入参数 |
| AI 链路 | 三层校验流程图、三条边界、降级链 4 级、语法校验的输入输出约束 |
| 错误码 | 5 个 HTTP 状态码、12 类业务错误、11 个校验错误码、4 个诊断规则码、6 个指标判定位 |

**关键发现（均已列入待确认清单）**

- 帧内**无 `device_id`、无单位声明** —— 与硬性约束 3 直接冲突（Q3、Q4）
- `/ws` **不经过鉴权中间件**，前端带的 token 服务端不校验（Q1）
- 鉴权白名单**漏掉 8 个控制类写端点**，含 `coordinated` / `peripheral`（Q7）
- `/api/address-map` 实现与其自身注释不符，不返回激活设备链路（Q8）
- `CommandRequest.value` 为死参数（Q9）
- `use_llm` 声明为 `Any`，字符串入参会静默降级（Q10）
- 档案 `byte_order` 不参与实际编解码（Q14）
- `action` 字段存在中英文双取值空间（Q16）

**核对方法**

```bash
# 端点总数核对
grep -c '@app\.\(get\|post\|delete\|put\)("' backend/app/api/server.py   # → 57

# 地址表核对（本文档 §4.2 与此输出应完全一致）
curl -s http://127.0.0.1:8000/api/address-map

# 阈值表核对
curl -s http://127.0.0.1:8000/api/diagnostics/rules
```

**下一步**：待维护者逐节核对并拍板《待确认清单》16 项后，
追加 v1.1 小节记录修订内容。