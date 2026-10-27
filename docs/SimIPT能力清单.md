# Sim IPT 能力清单（2026-10-27 静态分析产出）

> **本文是对 Sim IPT「能做什么」的完整摸底**，方法全部是**静态分析**
> （读官方示例 + 读 DLL 符号 + 读 XML 文档），**不靠点界面**。
> 摸底的起因：反复盲试 GUI 坐标、盲猜 API，效率极低。

---

## 零、摸底方法与结论速览

| 方法 | 能拿到什么 |
|---|---|
| 读 `hedrasimpath/` 下 **23 个官方示例脚本** | ★ **最有用** —— 官方真实用法 |
| 读 `Lab3dCore.xml`（81 KB 官方 API 文档） | `RobotUtil` / `RobotManager` 全部签名与语义 |
| 读 DLL 符号（正则扫字符串） | 类型名、方法名、命令行 |
| REA（Ghidra） | ✘ **不支持 .NET 程序集**（实测 `managed_target_unsupported`） |
| UIAutomation | ✘ 对这个 WinForms 应用**不暴露控件**（实测枚举到 0 个按钮） |
| win32 API 枚举 | ✔ 能拿到全部 117 个控件的句柄与几何 |
| `SendInput` | ✔ 能点、能按键（`SetCursorPos` 被沙箱禁止） |

---

## 一、Sim IPT 的三大接口层

```
┌──────────────────────────────────────────────────────────┐
│  ① 场景 API 层 —— Lab3dCore.dll（10.7 MB，✔ 存在）        │
│     直接操作场景对象：机器人、坐标系、工件、关节           │
│     · RobotUtil  : MoveTcpTarget / MoveJointsAsync / ...  │
│     · RobotManager: GetJointsValue / MoveTo / ReachTarget │
│     · Common     : GetTcpDragFrame / SetJointValueBy16    │
└──────────────────────────────────────────────────────────┘
┌──────────────────────────────────────────────────────────┐
│  ② 命令总线层 —— hcOLP.dll（1.2 MB，✔ 存在）             │
│     SendMessage("命令 字��") —— 官方示例的主力通道          │
│     getcurrentjoint robot / setcurrentjoint /             │
│     getmatrix tcp / settcpposition FrameMode /           │
│     importlayout / selectmv / selectedcount / getproperty │
└──────────────────────────────────────────────────────────┘
┌──────────────────────────────────────────────────────────┐
│  ③ rj 全局对象层 —— HedraSim.dll（✘ **缺失**）             │
│     rj.simcSetIKObjectMatrix / simcSetJointsPosition /   │
│     rj.simcGetObjectMatrix / simcSetObjectParent / ...    │
│     ⇒ **本机整个 ③ 不可用**（探针4 Q1 实测确认）          │
└──────────────────────────────────────────────────────────┘
```

**★ 最重要的发现**：官方脚本的主力通道是 **② `hcOLP` 命令总线**，
而不是 ③ `rj`（那是旧版 HedraSim 的接口，本机 DLL 都没有）。

⇒ **我们一直在用 ①（场景 API）**，而官方推荐的是 ②。
⇒ ① 的 `MoveTcpTarget` 阻塞（14:29 实测 13 分钟无输出），
   很可能就是因为它内部要走「等仿真推进」，而 ② 是**命令式**的、能立即返回。

---

## 二、② 命令总线（hcOLP）已验证的命令

来源：`hedrasimpath/settcpposition.py`、`settcpdiff.py`、`setjointdiff.py`、
`objectPickup.py`、`startsim - 副本.py`、`lab.py`

| 命令 | 作用 | 官方示例 |
|---|---|---|
| `getcurrentjoint robot` | 读六关节角（返回字符串数组） | `setjointdiff.py` |
| `setcurrentjoint <数组>` | **写六关节角** | `setjointdiff.py` |
| `getmatrix tcp <Base\|Tcp\|Root>` | 读 TCP 的 4x4 矩阵 | `settcpdiff.py` |
| `settcpposition FrameMode <模式> <6元数组>` | **写 TCP 位置**（相对参考系增量） | `settcpdiff.py` |
| `getproperty %select:Single:JobList ModelName` | 读选中对象的模型名 | `lab.py` |
| `selectedcount <Point\|Path\|Job>` | 选中数量 | `startsim.py` |
| `selectmv Single <id>` | 移动选中到指定对象 | `startsim.py` |
| `importlayout <路径>` | **加载场景**（.ttt） | `objectPickup.py` |
| `PickPlaceForm` | 触发官方取放表单 | `objectPickup.py` |

### 辅助工具类
```python
hcOLP.hcOLPConst.AlwaysFunction.StringToDoubleArray(s)   # 字符串 → double[]
hcOLP.hcOLPConst.AlwaysFunction.DoubleArrayToString(a)   # double[] → 字符串
hcOLP.hcOLPConst.AlwaysFunction.IEnumerableToDoubleArray(e)
hcOLP.hcMathBase.Linearity4f.LinearityObjectCreator.CreateMatrix4X4(arr).Value
hcOLP.hcJob.hcJobFactory.JobBaseCreate(id)   # 造一个 Point/Path/Job
hcOLP.hcJob.hcJobFactory.PathCreate(id)
hcOLP.hcJobCommunication.ConnectedNodeFactory.getManager().SendMessage(cmd)
```

### ⚠️ 单位约定（官方示例明确）
```python
# settcpposition.py
mat1[12] /= 1000     # ★ 官方：rj 通道的矩阵平移是**米**
mat1[13] /= 1000
mat1[14] /= 1000
```
⇒ **`rj` 通道是米制**；而 `Lab3dCore.Common`/`RobotUtil` 那套是**毫米制**
（探针4 实测 Z=1460mm 确认）。
⇒ **两套单位不同，混用会差 1000 倍** —— 这正是官方示例里 `/1000` 的来由，
   但它**只适用于 rj 通道**。我们用 `Lab3dCore` 时**不能除 1000**。

---

## 三、① 场景 API 层（Lab3dCore）

### 3.1 `Lab3dCore.Lab3dPart.PartUtility.RobotUtil`（官方 XML 文档全文）

| 方法 | 语义 |
|---|---|
| `MoveJoints(mgr, joints, ex)` | 关节驱动，**直线运动** |
| `MoveJointsAsync(mgr, joints, ex)` | 关节驱动，**异步** |
| `MoveJointsWithTcpTarget(mgr, tcp, ex)` | 按 TCP 目标，**关节运动** |
| `MoveTcpTarget(mgr, tcp, ex)` | 按 TCP 目标，**直线运动** |
| `MoveTcpTargetWithJoints(mgr, tcp, ex)` | 按关节值，**直线运动** |
| `ReachJoints(mgr, joints, ex)` / `ReachTcpTarget(mgr, tcp, ex)` | 到位（无插值） |
| `GetJointsValueFromTcpTarget(mgr, tcp, ex)` | TCP → 关节角（**纯计算**） |
| `GetTcpTargetFromJointsValue(mgr, joints, ex)` | 关节角 → TCP（**纯计算**） |
| `GetCurrentBase(mgr)` / `GetCurrentTool(mgr)` | 当前基座/工具坐标系 |
| `GetToolToFlangePos(mgr, name)` | 工具相对法兰偏移 |
| `GetConfig(mgr)` / `SetConfig(mgr, n)` | 配置值（`GetTcpTarget` 内部会临时设 8） |
| `GetClosestPTarget(...)` | 取离初始关节值最近的点目标 |
| `GetJointTarget` / `GetTcpTarget` | 造 RobotTarget 对象 |

> 所有 `Move*` 的文档都写着：**「如果仿真未开启，会自动开启仿真，操作完成后再关闭仿真」**。

### 3.2 `Lab3dCore.Lab3dPart.Action.RobotManager`

| 方法 | 语义 |
|---|---|
| `MoveTo(RobotTarget)` | 运动到目标 |
| `ReachTarget(RobotTarget)` / `ReachJoints(...)` | 到位 |
| `GetJointsValue()` | 读六关节角 |
| `GetAllJoints()` | 拿全部 Joint part |
| `GetRobotFrame(frameType, index)` | 取基座/工具坐标系 part |
| `get_ToolFrameList()` / `get_BaseFrameList()` | 坐标系清单 |
| `GetFrameChain()` | 帧链 |
| `CreateRobotFrame(frameType, framePosition)` | **新建坐标系** |
| `AddRobotFrame(part, frameType)` | 注册坐标系 |
| `calRobotTime` / `getRobotJointInterp` / `reduceJointsVel` | 插值与速度细节 |
| `RemoveFlange(part)` | 移除法兰 |

### 3.3 `Lab3dCore.Lab3dPart.Common`
`GetTcpDragFrame` / `DragTcpFromDragFrame` / `GetDragFrame` /
`CalFromDragFrame` / `CalRelMatFromDragFrame` / `SetJointValueBy16` /
`GetCurrentToolRelFrame` / `GetFormerJoint` / `AddASendSignal` / `AddARecieveSignal` /
`Event_SetSignalValue` / `GetSignalValue` / `IsSensorSignal`

> ★ **`AddASendSignal` / `AddARecieveSignal` / `Event_SetSignalValue`**
> —— 这些是**在场景里挂信号**的 API。
> ⇒ **这就是「Sim IPT 面板里那 6 个信号」的编程接口！**
> ⇒ 我们不需要手工在 GUI 里配信号，**可以用代码建**。

### 3.4 仿真开关
```python
HedraSim.hsCommand.Const.isSim = True    # 开仿真（官方 pausesim.py / startsim.py）
HedraSim.hsCommand.Const.isSim = False   # 关仿真
HedraSim.hsCommand.Const.SimStepDistance # 步长
HedraSim.hsCommand.Const.getVrepPointList
```
⚠️ 但 `HedraSim.dll` **不存在** ⇒ 这条路在本机**不可用**。

---

## 四、这套能力能实现什么（对照赛题要求）

| 赛题要求 | Sim IPT 侧能否实现 | 用哪条通道 |
|---|---|---|
| **机器人六关节运动** | ✔ | ① `MoveJoints` / ② `setcurrentjoint` |
| **按 TCP 目标运动（笛卡尔）** | ✔ | ① `MoveTcpTarget` / ② `settcpposition` |
| **工件抓取/放置（改父节点）** | ✔ | `Part.SetParent` / ③ `rj.simcSetObjectParent`（③不可用） |
| **传送带运动** | ✔ | 场景里 Conveyor 的行为节点 + `Path`/`Job` 编排 |
| **传感器检测（工件到点）** | ✔ | `IsSensorSignal` + `CreateSensorCuboid_Conveyor` |
| **六关节实时回传后端** | ✔ | ① `GetJointsValue` 或 ② `getcurrentjoint robot` |
| **Modbus TCP 与后端联机** | ✔ | Sim IPT 面板（`CuLab3dConnectModuleEx.dll`）作 **Server**，后端作 Client |
| **信号↔寄存器绑定** | ✔ | **③ `AddASendSignal`/`AddARecieveSignal`**（编程接口） |
| **多设备并发** | ✔ | 后端侧多档案切换（已实现） |
| **路径/工序编排（示教）** | ✔ | ② `hcJob` / `PathCreate` / `Point` |

---

## 五、当前最该解决的一件事

**14:29 实测**：v5 脚本用 ① `MoveTcpTarget` 驱动，**日志停在调用处 13 分钟**，机器人没动。

三条候选路径（按优先级）：

1. **改用 ② 命令总线** —— 官方示例的主力通道，命令式、立即返回
   ```python
   SendMessage("getcurrentjoint robot")      # 读
   SendMessage("setcurrentjoint [...]")      # 写
   SendMessage("settcpposition FrameMode Base [...]")  # TCP 定位
   ```
   ⇒ **最有可能直接解决问题**（官方走这条路，说明它是被支持的路径）

2. **① 换 `MoveJointsAsync`** —— 官方 XML 明确标注「异步」，
   而 `MoveTcpTarget` 没标异步 ⇒ 也许它才是会阻塞的那个

3. **① 在后台线程里调** —— 已实现（v6），主线程让出消息循环让仿真推进

⇒ **下一步应该先试 ②**：它是官方示例的路径，且不依赖 `rj`（本机没有）。
