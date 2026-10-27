# Sim IPT 脚本可用 API 权威清单（2026-10-20 实测）

> 这份清单是**实测**出来的，不是猜的。
> 旧版记录的是官方示例脚本里用到的 `rj.*`，
> 但实测证明**那些 API 在本机根本不存在**（`HedraSim.dll` 缺失），
> 旧清单只能作为「官方意图参考」，不能照抄。

---

## 一、三种脚本宿主（踩坑记录）

| 宿主 | 怎么跑 | 能拿到什么 |
|---|---|---|
| **VS Code / 外部 CPython** | 手动用 `PyCharmMiscProject\.venv\Scripts\python.exe` 跑 | 只能加载 .NET 程序集，**读不到运行中 Sim IPT 的状态**（`GetAllSignalModelName()` 返回长度 0） |
| **ScriptAction** | Sim IPT 里挂 `ScriptAction` 节点 | 同样是**外部进程**（同上面那个 venv），`rj` 不存在 |
| **Sim IPT 内置脚本编辑器** | 菜单 `文件 / 保存 / 运行` 的小窗口 | **进程内 IronPython 2.7** ← **只有这个宿主能操作活场景** |

**结论：脚本必须跑在 Sim IPT 自带编辑器里。** 在 VS Code 跑等于在另一个进程里，
拿到的 .NET 程序集是独立实例，看不到 Sim IPT 的场景。

---

## 二、`rj` 与 `HedraSim`：确认缺失

在**正确宿主**（进程内）实测：

```
rj NOT in main scope: global name 'rj' is not defined
import HedraSim FAILED: No module named HedraSim
import hcOLP OK
```

- `HedraSim.dll` 在Sim IPT 安装目录里**不存在**（只有 `hedrasimpath` 示例脚本文件夹）
- 全目录扫 `simc*` 符号 → **0 命中**（这些 API 应该在 HedraSim 里）
- 官方 21 个示例脚本全部依赖 `import HedraSim` + `rj.simcXxx()`，
  **属于配套示例，与本机版本不匹配**
- `hcOLP.SendMessage()` 命令总线在进程内外**都报 NullReferenceException**
  （`未将对象引用设置到对象的实例`）—— OLP 离线编程层没初始化

**所以：官方那套 `rj.simcSetJointsPosition()` / `simcSetObjectParent()` 用不了。**

---

## 三、真正可用的 API（`Lab3dCore.dll`，921 个类型 / 152 个 signal 方法）

### 加载方式（进程内脚本）
```python
import clr
clr.AddReferenceByPartialName('Lab3dCore')
import Lab3dCore
```

### 场景与对象
```python
W = Lab3dCore.Lab3dPart.World.CurrentWorld      # 当前场景（静态属性）
sel = W.GetSelection()                          # 选中对象
oset = W.GetObjectSet()                         # 对象集合（按名查找的入口）
```

### Part（场景节点）
| 成员 | 类型 | 说明 |
|---|---|---|
| `PartName` | String | 短名，如 `Axis1`、`Cuboid_1` |
| `FullPartName` | String | 全路径名 |
| `Parent` | Part | **可读写** → ★ 挂接/解除父子关系（= 抓取/放下） |
| `ChildList` | List\<Part\> | 子节点 |
| `NameList` / `NameSet` | List/HashSet | 名字集合 |
| `Model` | Part | 所属模型 |
| `PartType` / `ObjectType` | String | 类型标识 |
| `Geodata` | Geometry | **位姿数据** |
| `Visible` / `Locked` / `Wrapper` | Boolean | 可读写属性 |

### 位姿操作
```python
Lab3dCore.Lab3dPart.Part.GetRelativePosition(partA, partB) -> Double[]
Lab3dCore.Lab3dPart.Part.SetRelativePosition(partA, partB, Double[])
```

### 功能节点（可直接 Execute）
```python
Lab3dCore.Lab3dFunction.SetParent()   # .Execute() / .Results / .GetResults()
```
Sim IPT 的「功能」是可执行对象，`SetParent` 就是**挂接**功能节点。

### 仿真控制
```python
S = Lab3dCore.Lab3dSimulation.Simulation.Self   # 静态单例
S.IsSimulating / S.IsPaused / S.HasStoped
S.Simulate() / S.RunAllResetFunction()
S.add_OnStep(Trigger) / add_EachStepFinishing / add_AfterPhysicsStep ...
```

### 信号（Modbus 通道的读写入口）

**★ 核心：`Lab3dCore.Lab3dPart.Action.Signal`（`Signalnew` 的基类）**
每个 part 的 `ActionList` 里都有一个 `Signalnew` 动作 —— **那就是信号对象本身**：
```python
sig = <part>.ActionList 中 ActionType == 'Signalnew' 的那个
sig.GetSignalValue() -> Object          # ★ 读信号值
sig.SetSignalvalue(Object, Boolean) -> Void   # ★ 写信号值
sig.InitSignalValue / sig.ValueResetTime
sig.ToParts / sig.AddToPart(Part)
sig.SetRecieveLinkFlag(String, Boolean)
```

**发送/接收句柄（`ProgramSignal`）**
```python
# ScriptSendSignalHandle
h.GetSignalname() / h.GetSignalvalue() -> String
h.SendSignal() / h.SendSignalRepeat()

# ScriptRecieveSignalHandle
h.GetSignalname() / h.GetSendpartname()
h.RecieveSignal() -> Boolean / h.RecieveSignalRepeat()
h.add_SignalRecievedHandling(SignalRecieveddelegate)
```

**其它信号类**
`ProgramRelated.SendSignal`（`SignalName`/`Signalvalue` 均 RW）、
`ProgramRelated.RecieveSignal`（`SignalName`/`RecievedValue` 均 RW）、
`Action.Signalnew` 的静态方法
`SendASignal1_Static(String, Dictionary<String,String>)` /
`StaticRecieveSignal2(String,String,String,String) -> Boolean` 等 152 个。

---

## 三之一、★ 机器人管理器怎么拿（实测有效路径）

`Lab3dCore.Lab3dFunction.GetAllRobotManagerParts` **不是方法，是「功能类」**，
直接调用会报 `has no attribute`。正确路径：**从 part 的 ActionList 里取**。

```python
robot = oset.FindPartByName('IRB 2600-12/1.85')
for a in robot.ActionList:
    if a.ActionType == 'RobotManager':
        mgr = a          # ★ 这就是 RobotManager 实例
```

**场景里机器人 part 挂的 action（实测）**
| part | action | type |
|---|---|---|
| `IRB 2600-12/1.85` | `RobotManager_0` | **RobotManager** ★ |
| `IRB 2600-12/1.85` | `ScriptAction` | ScriptAction |
| `IRB 2600-12/1.85` | `Signalnew` | Signalnew ★（命令信号挂这里）|
| `Conveyor_1/2` | `ConveyorSingle` | 传送带行为 |
| `SensorCuboid_Conveyor(_0)` / `Sensor` | `ContactSensor` | 检测点 |

共 65 个 part、13 个 action。

---

## 三之二、机器人控制 API（★ 搬运脚本核心）

### Lab3dCore.Lab3dPart.Action.RobotManager
```python
rms = Lab3dCore.Lab3dFunction.GetAllRobotManagerParts()  # 所有机器人实例
mgr = rms[0]

mgr.GetJointsValue() -> Double[]          # ★ 读六轴
mgr.SetJointsValue(IEnumerable<double>)   # ★ 写六轴
mgr.ToolFrameList / mgr.BaseFrameList     # 工具/基坐标系
mgr.Coupler / mgr.ExternalJointsManager
mgr.CreateRobotTarget() -> RobotTarget    # ★ 建目标
mgr.ReachTarget(RobotTarget) -> String    # ★★ 运动到目标（返回状态串）
mgr.CreateRobotFrame(String, IEnumerable) -> Part
```

### Lab3dCore.Lab3dPart.Action.RobotTarget
```python
t.getTarget() / t.setTarget(IEnumerable)   # 笛卡尔目标（16 元矩阵）
t.getJointsValue() / t.setJointsValue(IEnumerable)
t.getWarning() / t.getCurveWarning()
t.getMoveType() / t.setMoveType(String)
t.getTargetToolInBase(IEnumerable) / t.getTargetFlangeInRoot(IEnumerable)
t.setVelocity(List) / t.getVelocity()
```

### Lab3dCore.Lab3dPart.Common（IK 工具箱）
```python
Common.SetJointValueBy16(Double[], Part, Part)     # 设置关节
Common.GetDoF(Part) -> String
Common.GetDragFrame(Part, Part, Part) -> Double[]          # 拖拽框架
Common.CalRelMatFromDragFrame(Part, Part, Part) -> Double[]
Common.CalFromDragFrame(Double[], Double[]) -> Double[]      # ★ 笛卡尔→关节
Common.CalFromDragFrame(Double[], Part, Part, Part) -> Double[]
Common.GetTcpDragFrame(RobotManager, String, Part) -> Double[]   # ★ 取 TCP 框架
Common.DragTcpFromDragFrame(Double[], Double[], RobotManager, Part) -> Void  # ★★ 拖 TCP（= 官方 simcSetIKObjectMatrix）
Common.DragTcpFromDragFrame(Double[], RobotManager, String, Part) -> Void
Common.GetCurrentToolRelFrame(RobotManager) -> Part           # ★ 工具坐标系
Common.CalToolRelMatFromDragFrame(RobotManager, String, Part) -> Double[]
Common.AutoInitiate()
```

### 关节与位姿（Part 层）
```python
p.GetProperty('JointValue')      # ★★ 单轴关节角（度）
p.SetProperty('JointValue', 12.5)
p.GetProperty('Position')        # 4x4 矩阵
p.GetPropertyStringList()        # 列出全部属性名（返回 (名, 类型, 默认值) 三元组）
p.hasProperty(k) / p.CreateProperty(k, v) / p.deleteProperty(k)
p.GetPositionInWorld() -> Double[]   # 16 元矩阵，位置在 [12][13][14]，单位 mm
p.GetRelativePosition(other)         # 实例版
p.IsDragJoint                        # 是否可拖拽关节
```

**★ 关键属性（实测枚举结果）**

| part | 属性 | 含义 |
|---|---|---|
| `Axis1` | `(remote_siemens_plc_robot_joint, Object, Dictionary)` | ★ **Modbus 关节信号绑定字典**（信号值应在此） |
| `Axis1` | `(IvcNodeName, String, Axis1)` / `(VarialbeInJogInfo, String, Axis1)` | 节点名 / 点动信息 |
| `Axis1` | `(JointSetting, Dictionary)` / `(InitJointParameters, Dictionary)` | 关节参数 |
| `Cuboid_1` | **`(IsGrasp, Bool, True)`** | ★★ **可抓取标志** |
| `Cuboid_1` | `(CanConvey, Bool, True)` / `(CanContain, Bool, True)` | 可输送/可容纳 |
| `Cuboid_1` | `(SceneObjectType, String, materials)` | 场景对象类型 |
| `工作台` | `(SceneObjectType, String, workbench)` | ★ 确认是工位 |

⚠️ 实测 `Axis1~6` 的 `JointValue` 都是 0.0 且 `IsDragJoint=False`，
而 Modbus 上 `HR0~11` 有真实值（Axis1=-24）。
→ **关节真值可能在 `remote_siemens_plc_robot_joint` 字典里**，
或需用 `mgr.GetJointsValue()` 取（探针 9 验证中）。

### 场景树实况（`产线搭建2.hemz`，65 个 Part）
```
IRB 2600-12/1.85
  ::Root
  ::Base → Base_1 ~ Base_16
  ::IRB 2600-12/1.85_1 → ::Axis1~Axis6, ::ShowEnvelope
工作台
  ::Table
  Conveyor_1 → ::ConveyorShape, ::Start, ::End, SensorCuboid_Conveyor
  Conveyor_2 → ::ConveyorShape, ::Start, ::End, SensorCuboid_Conveyor_0
  Cuboid_1 → ::Cuboid_1, Sensor
```
- 模型名列表：`['IRB 2600-12/1.85', '工作台', 'Conveyor_2', 'SensorCuboid_Conveyor',
  'Conveyor_1', 'SensorCuboid_Conveyor_0', 'Cuboid_1', 'Sensor']`
- ⚠️ **工位叫「工作台」，不是 TrustStation**
- ⚠️ **工件叫 `Cuboid_1`**，父节点是 `工作台`，网格在 `Cuboid_1::Cuboid_1`
- ⚠️ `oset.FindPartByName` **只认全路径名**：
  `'IRB 2600-12/1.85::Axis1'` ✅ / `'Axis1'` ❌ 返回 None
- 实测坐标（mm，探针 3 于 2026-10-26 23:09 复核）：
  - 机器人基座 `IRB 2600-12/1.85` 世界坐标 = **(-316.40, 0.00, 0.00)**
  - `Cuboid_1` 世界坐标 = **(-703.5414, 1354.0158, 0.00)**
  - `工作台` 世界坐标 = **(617.4833, 0.00, 0.00)**
  - `Tool_1` 世界坐标 = (678.5034, -266.5836, 1460.00)
  - `Conveyor_2` 世界坐标 = (133.34, -1320.45, 0.00)
  - `Cuboid_1` 相对 `工作台` = (-1321.02, 1354.02, 0.00)

### ★★★ 探针4 实测契约（2026-10-27，**权威，以此为准**）

探针4 `probe_api.py` 一次问清 7 件事，结果如下。

#### Q1：`rj` 全局对象 —— **不存在**
```
globals() 里有 rj : False
builtins 里有 rj   : False
当前脚本全局里的非本地名: ['WeakParentAction']
```
⇒ **官方 `PickPlaceForm.py` / `settcpposition.py` 那条路彻底走不通**
（官方脚本全靠 `rj.simcSetIKObjectMatrix` / `rj.simcGetJointsPosition`，
且每个都 `import HedraSim`，而**本机没有 `HedraSim.dll`**）。
⇒ **唯一可用通道 = `Lab3dCore.Common` / `Lab3dCore.Lab3dPart.PartUtility.RobotUtil`**

#### Q4：RobotUtil 的 TCP 目标 = **16 元素 4x4 矩阵展开**
```
GetTcpTargetFromJointsValue → [0,0,-1, 0,0.309,0.951, 0,0.951,-0.309,
                               0,0,0, 979.588, -318.287, 1460.000, 1.0]
```
| 位置 | 内容 |
|---|---|
| `[0..11]` | 旋转部分 |
| `[12][13][14]` | **平移** |
| `[15]` | 1.0 |

⇒ **单位 = 毫米**（Z=1460.000，臂展 1.85m）
⇒ **坐标系 = 基座系**（与 `GetTcpDragFrame(mgr,'Tool_1',Base_1)` **完全相等**）

其它：
| API | 值 | 含义 |
|---|---|---|
| `GetConfig(mgr)` | 8 | `GetTcpTarget` 文档说「临时设置配置值为 8」 |
| `GetCurentToolIndex(mgr)` | 0 | 当前工具索引 |
| `GetCurentBaseIndex(mgr)` | 0 | 当前基座索引 |
| `GetCurrentBase(mgr)` | `Base_1` | 当前基座坐标系 |
| `GetCurrentTool(mgr)` | `Tool_1` | **当前工具坐标系 = 抓取挂载点** |
| `GetToolToFlangePos(mgr,'Tool_1')` | **单位矩阵** | ⇒ Tool_1 与法兰**重合** |

#### Q5b：Common 拖拽帧
```
GetTcpDragFrame(mgr,"Tool_1",None)   = [663.188, -318.287, 1460.000]  ← 世界系
GetTcpDragFrame(mgr,"Tool_1",Base_1) = [979.588, -318.287, 1460.000]  ← 基座系
GetCurrentToolRelFrame(mgr)          = Base_1                          ← 基座系
```

#### Q5c：`CalFromDragFrame` 的重载
```
Double[] CalFromDragFrame(Double[] dragframet16, Double[] partindragframet16)
Double[] CalFromDragFrame(Double[] dragframet16, Part part, Part relframe, Part _relativepart)
```
⚠️ 第二参要 **Part**（机器人 part），**不是 RobotManager** —— 传错会报
`TypeError: expected Part, got RobotManager`。

#### Q6：`Joint` part **没有任何关节角字段**
反射结果里只有 `IsDragJoint / Locked / Visible / Wrapped / Geodata /
NameSet / ActionList / Model / Parent / PartName / PartType` 等，
**没有** `jointValue` / `Value` / `JointValue`。
⇒ 读关节角**只能**用 `mgr.GetJointsValue()`。

#### Q7：末端挂载点 —— 场景里**没有**现成法兰
机器人子树结构：
```
IRB 2600-12/1.85
  ::IRB 2600-12/1.85_1 → ::Axis1 → ::Axis1_1, ::Axis2, ::ShowProfile
  ::Root, ::Base → ::Base_1 ~ ::Base_16
```
⚠️ **没有 Flange、没有 TCP、没有 Tool_\*** 节点。
⇒ **唯一正确的抓取挂载点 = `RobotUtil.GetCurrentTool(mgr)` 返回的 `Tool_1`**
（与法兰重合，物理正确）。

⚠️⚠️ **`FindPartByName` 只认全路径名**：
```
FindPartByName('Tool_1')                    → None
FindPartByName('Base_1')                    → None
FindPartByName('IRB 2600-12/1.85::Base_1')  → ✅
```
⇒ 拿坐标系 part **必须**用 `GetCurrentTool` / `GetCurrentBase` /
`GetCurrentToolRelFrame`，不要用 `FindPartByName`。

⚠️ **工件 `Cuboid_1` 的原父节点是 `None`**（不是「工作台」）
⇒ 放下时挂回 None = 扔回场景根，位置会乱
⇒ **落点应该用工位 `工作台`**。

### ★★ 坐标系真相（探针 3 算术验证，非推测）

| 调用 | 平移 (mm) | 含义 |
|---|---|---|
| `GetTcpDragFrame(mgr,'Tool_1',None)` | [678.5034, -266.5836, 1460.0] | 与 `Tool_1.GetPositionInWorld()` **完全相同** ⇒ **世界系** |
| `GetTcpDragFrame(mgr,'Tool_1',Base_1)` | [994.9036, -266.5836, 1460.0] | 差值 = [316.4002, 0, 0] = −基座平移 ⇒ **基座系** |

⇒ **第三参数是参考系**（传 `Base_1` 得到基座系坐标，传 `None` 得到世界系）。

**相对基座的坐标（脚本里该用这套）**：
- 工件 `Cuboid_1` = **(-387.1412, 1354.0158, 0.00)**
- 工位 `工作台` = **(933.8835, 0.00, 0.00)**

⇒ **单位是毫米**（臂展 1.85m，TCP 高 1460mm 才合理；若是米则 1460m 荒谬）。

⚠️⚠️ **单位陷阱（现场故障根因）**：
官方示例 `settcpposition.py` / `getmatrix.py` 里的 `mat[12] /= 1000`、`*= 1000`
是给 **`rj`（HedraSim）通道**用的 —— **那套是米**。
`Lab3dCore.Common` 这套**吃的是毫米**。
两套混用 ⇒ 坐标被缩小 1000 倍 ⇒ 机器人几乎不动 ⇒ 现场表现就是「点了启动没反应」。
⇒ **Common 路径的平移分量不要除 1000。**

⚠️ **IronPython 不会把 list 自动转 Double[]**：
`CalFromDragFrame` 实测报 `TypeError: expected Array[float], got list`
⇒ 必须显式 `System.Array[float]([...])`。

⚠️ **`Joint` part 没有 `jointValue` 属性**（探针 3 实测 `AttributeError`）
⇒ 读关节角用 `mgr.GetJointsValue()`；`GetAllJoints()` 返回对象的真实成员名待探针 4 反射确认。

### 仿真状态
```
Simulation.Self: IsSimulating=False  HasStoped=True  Interval=0.05  IntervalEnable=True
S.Simulate() / S.RunAllResetFunction()
S.add_OnStep(Trigger) / add_EachStepFinishing / add_AfterPhysicsStep / add_BeforeStart
```
**注意：默认仿真处于停止状态**，若发现「值变了但模型不动」，先确认仿真是否在跑。

---

## 四、抓取搬运的正确实现

### 4.1 官方有两条路，先看哪条能用

**路线 A：`rj` 全局对象（官方示例主用）**
官方 `hedrasimpath/PickPlaceForm.py`（完整搬运示例）、`settcpposition.py`、
`_robotsimpath/reachtarget.py` / `getcurrentjoint.py` / `setcurrentjoint.py` 全走这套：

```python
rj.simcGetObjectMatrix(name)              # 读矩阵
rj.simcSetIKObjectMatrix(rj.strDummyTarget, mat)   # ★ 驱动 TCP（笛卡尔）
rj.simcGetJointsPosition()                # 读关节
rj.simcSetJointsPosition(joints)          # 写关节
rj.simcSetObjectParent(obj, parent)       # 抓取（官方是设 parent）
```

⚠️ 官方脚本每个都 `import HedraSim`，**但本机没有 `HedraSim.dll`**（已核实）
⇒ 官方脚本在本机一行都跑不了。
⇒ 但 `rj` 是**宿主注入到脚本全局命名空间**的裸名（官方脚本没 import 它就直接用），
**所以 `rj` 仍有可能可用** —— 探针 4 的 Q1/Q2/Q3 就是查这个。

**路线 B：`Lab3dCore.Lab3dPart.PartUtility.RobotUtil`（官方封装，推荐）**
从 `Lab3dCore.xml` 反射出来的完整文档：

| 方法 | 说明 |
|---|---|
| `MoveTcpTarget(mgr, tcpTarget, exJoints)` | 按 TCP 目标**直线**移动 |
| `MoveJointsWithTcpTarget(mgr, tcp, ex)` | 按 TCP 目标**关节**方式移动 |
| `ReachTcpTarget(mgr, tcp, ex)` | 按 TCP 目标移动 |
| `MoveJoints(mgr, joints, ex)` / `ReachJoints(mgr, joints, ex)` | 关节驱动 |
| `GetJointsValueFromTcpTarget(mgr, tcp, ex)` | TCP 目标 → 关节角（**纯计算**） |
| `GetTcpTargetFromJointsValue(mgr, joints, ex)` | 关节角 → TCP 目标（**纯计算**） |
| `GetCurrentBase(mgr)` / `GetCurrentTool(mgr)` | 当前基座 / 工具坐标系部件 |
| `GetToolToFlangePos(mgr, name)` | 工具相对法兰的偏移 |

★★ 文档明确写着：**「如果仿真未开启，会自动开启仿真，操作完成后再关闭仿真」**
⇒ **这套 API 自带仿真开关**，比手工控制 Sim IPT 的开始/停止可靠得多。

⚠️ 但 **TCP 目标数组的长度与单位文档里没写** ⇒ 探针 4 用**闭环判定**钉死：
`关节角 → GetTcpTargetFromJointsValue → 平移 +δ → GetJointsValueFromTcpTarget → 看关节角变没变`。
变了 ⇒ 格式与单位都对。（只调纯计算 API，不产生运动。）

### 4.2 抓取：改父节点
```python
workpiece.SetParent(toolPart)     # 抓取：挂到工具/末端
workpiece.SetParent(worldPart)    # 放下：挂回世界
```
官方 `PickPlaceForm.py` 用的是 `rj.simcSetObjectParent("Cuboid0", rj.strDummyTarget)`，
语义一致（都是设 parent）。

⚠️⚠️ **挂载点存疑，探针 4 的 Q7 在查**：
探针 3 显示 `Tool_1` ~ `Tool_16` 的 `GetPositionInWorld()` **全部相同**
（都是 [678.5034, -266.5836, 1460.0]）⇒ 这些工具坐标系**当前都挂在默认位姿、
没有挂到机器人末端**。若把工件 `SetParent` 到一个不随机器人运动的 part，
视觉上就是「工件不跟着走」—— **抓取是假的**。
⇒ 必须先找到真正的末端件（`Flange` / `TCP` / 机器人子树里的末端 part）。


---

## 五、脚本编写规范（血泪）

| 项 | 要求 | 原因 |
|---|---|---|
| 宿主 | **必须**在 Sim IPT 内置编辑器跑 | 外部进程看不到活场景 |
| 语法 | **Python 2**：`print` 是语句、`except X, e` | IronPython 2.7 |
| 入口 | `def main(): ... main()` | 模块级代码不执行（探针 3 踩过） |
| 输出 | 同时写文件 + `result[0]` | 界面输出不可靠；`print` 也可能不显示 |
| 写文件 | 逐行 `line.encode('utf-8')` | 一次 `write(整串)` 遇中文会 UnicodeEncodeError，**且异常发生在 close() 刷缓冲时 → 文件变成 0 字节，探测结果全丢** |
| 顶层 import | 全部包 try，或挪进函数 | 顶层 import 失败 → 模块 ImportError → 「点启动完全没反应」且无任何线索 |
| 语法复杂度 | 避免多行表达式 | 编辑器会吞引号 → `unexpected indent` |
| 结果落地 | 写 `D:\机器人大赛\probeN.txt` | 我直接从磁盘读，不依赖截图 |

---

## 六、探针文件位置

`D:\机器人大赛\Sim IPT\Sim IPT\PyCommand\`

| 文件 | 用途 | 状态 |
|---|---|---|
| `aiplc_probe.py` | v1 全局命名空间探测 | 已跑，globals=10 |
| `aiplc_probe2.py` | hcOLP 命令总线 | 已跑，全 NullReference |
| `aiplc_probe3.py` | PyCommand 规范 | import 失败（外部进程无 pythonnet） |
| `aiplc_probe4.py` | **进程内 rj 探测** | 已跑，确认 rj 缺失 |
| `aiplc_probe5.py` | 命令总线 + Parent API | 已跑，挖出 Lab3dSimulation/Lab3dFunction |
| `aiplc_probe6.py` | **场景结构只读探测** | 待跑 |

---

## 七、外部进程用 pythonnet 反射（辅助手段）

在外部 Python 里可以**反射**这些 API（虽然操作不了活场景，但查接口很好用）：

```bash
"C:\Users\hmhlo\PyCharmMiscProject\.venv\Scripts\python.exe"
```
```python
import pythonnet, os, clr, System
pythonnet.load('netfx')          # 用系统 .NET Framework 4.x，别用 coreclr
BASE = r'D:\机器人大赛\Sim IPT\Sim IPT'
for a in ['Lab3dCore.dll','Lab3dFoundation.dll','Lab3dScript.dll','hcOLP.dll']:
    clr.AddReference(os.path.join(BASE, a))   # 必须绝对路径，partial name 找不到
asm = System.Reflection.Assembly.LoadFrom(os.path.join(BASE, 'Lab3dCore.dll'))
types = asm.GetTypes()
```

**注意**：
- `pythonnet.load('netfx')` 而不是 `coreclr`（Sim IPT 是 .NET Framework 程序集）
- `clr.AddReference` 必须给**绝对路径**，用 partial name 会报「找不到文件」
- `coreclr` 加载 .NET Framework 程序集会失败
- 本 venv 原本**没装 pythonnet**，已装 `pythonnet 3.2.1`（有 cp314 轮子）
