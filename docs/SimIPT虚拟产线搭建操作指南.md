# Sim IPT 虚拟产线搭建 · 完整操作指南

> 编写时间：2026-10-19
> 依据：REA 静态逆向（未执行目标程序）+ `CAMData/language/SimplifiedChinese.txt` 语言包 + 你项目 `docs/决赛演示要求对照.md` 的合规要求
> 适用：合规要求 3.2.2 第 3 条「产线搭建：基于数字孪生软件，自主完成虚拟产线搭建」

---

## ✅ 已完成的产线实例（2026-10-20 实测，可直接复用）

**不要从零照着第 5 章重搭** —— 已经搭好并存盘了：

```
D://机器人大赛//产线搭建2.hemz
```

### 场景结构（实测，65 个 Part）

```
IRB 2600-12/1.85
  ::Root
  ::Base → Base_1 ~ Base_16
  ::IRB 2600-12/1.85_1 → ::Axis1~Axis6, ::ShowEnvelope
工作台                ← 工位（不是 TrustStation）
  ::Table
  Conveyor_1 → ::ConveyorShape, ::Start, ::End, SensorCuboid_Conveyor
  Conveyor_2 → ::ConveyorShape, ::Start, ::End, SensorCuboid_Conveyor_0
  Cuboid_1 → ::Cuboid_1, Sensor
```

⚠️ **两台机器人**：第二台叫 `IRB 2600-12/1.85_1`（`_1` = 实例后缀），
`Axis1~Axis6` 在它下面。写脚本按名字找 TCP 时**要用全路径名**，
否则会找错对象。

### 六轴信号（已落盘验证）

| 信号 | 地址 | 类型 | 模式 |
| --- | --- | --- | --- |
| Axis1~Axis6 | 00000 / 00002 / 00004 / 00006 / 00008 / 00010 | FLOAT | write |

⚠️ **必须点左下角【开始】才真正推送**。不点则从站寄存器全 0，
现象与「信号没配好」完全一样，极易误判 —— 排查时先确认这个。

### 关键坐标（mm，实测）

| 对象 | X | Y | Z |
| --- | --- | --- | --- |
| `Cuboid_1`（工件） | -703.5 | 1354.0 | 0 |
| `Conveyor_1` | 146.7 | 1301.2 | 0 |
| `Conveyor_2` | 133.3 | -1320.4 | 0 |
| `工作台`（工位） | 617.5 | 0 | 0 |

### 怎么在脚本里找到这些对象

```python
import clr
clr.AddReferenceByPartialName('Lab3dCore')
import Lab3dCore

W = Lab3dCore.Lab3dPart.World.CurrentWorld
oset = W.GetObjectSet()

robot = oset.FindPartByName('IRB 2600-12/1.85')
axis1 = oset.FindPartByName('IRB 2600-12/1.85::Axis1')   # 全路径名！
workpiece = oset.FindPartByName('Cuboid_1')
station = oset.FindPartByName('工作台')

# RobotManager 要从 ActionList 取，不能直接调 GetAllRobotManagerParts
for a in robot.ActionList:
    if a.ActionType == 'RobotManager':
        mgr = a
```

### 完整的脚本 API 清单

见 `docs/twin_scripts/sim_api.md`（9 个探针的实测结论，含抓取/逆解/信号读写）。

---

## 第 0 章 先读这一页：三个必须知道的真相

在动手之前，有三件事如果按直觉做会走弯路，先说清楚。

### 真相 1：Sim IPT 里没有「产线」这个菜单

不存在「新建产线向导」。它的产线能力被拆成四块**独立可组合**的功能面，你要自己拼：

| 你想要的 | Sim IPT 里的真名 | 承载程序集 |
|---|---|---|
| 产线场景 | **布局（Layout）** | `CAMData/Layout/*.hemz` |
| 物流搬运 | **传送带 + 容器 + 传感器 + 供料机** | `Lab3dCore` / `Lab3dEdit` |
| 上下料码垛 | **码垛 / 拆垛 / 抓取 / 释放** | `Lab3dProgram` |
| 节拍与联动 | **信号 + 节拍数据 + 信号图表** | `Lab3dCore` / `Lab3dProgram` |

### 真相 2：「线体」不是产线

界面上有个**线体**模块（`线体列表`、`闭合线体`、`点云转线体`、`环形线/螺旋线`…）——那是**工件上的加工轨迹轮廓线**，属于切割/焊接工艺，跟产线布局毫无关系。别在这里浪费时间。

同理，`Lab3dProcess.LinePlanning.dll` 这个文件**不存在**，真实文件名是 `Lab3dPhysics.LinePlanning.dll`，是物理仿真插件（把 Part 丢进物理引擎），与产线规划无关。

### 真相 3：⚠️ Sim IPT 没有温湿度/噪声传感器（重要）

决赛要求原文写「产线必须包含 PLC 控制单元**或**工业机器人单元**或**常用工业传感器」。

我已经把 `Lab3dCore.dll`、`Lab3dEdit.dll`、`Lab3dProgram.dll`、`Lab3dFoundation.dll` 的 ASCII 和 UTF-16 字符串全扫了一遍，**「温湿度」「噪声」「温度」「湿度」零命中**。语言包里只有：

```
传感器          ← 仅此一个词条
默认传感器
传感器位置（0-100）
创建传感器
```

**Sim IPT 的「传感器」是传送带上的检测点**（检测工件有无经过），不是物理环境传感器。

所以你们的合规策略要调整 —— `docs/决赛演示要求对照.md` 第 20 行已经写了正确判断：

> 官方条文是「PLC 控制单元**或**工业机器人单元**或**常用工业传感器」，是**或**关系。你们 PLC ✅ + 机器人 ✅，**已达标**。

**结论：不要为了凑「传感器」去 Sim IPT 里找温度传感器，找不到。传感器那一项应该在你们后端侧演示**（`data_service.py` 的 `sensors.temp_1/voltage_1/current_1` 就是模拟的从站传感器值），而不是在孪生场景里。这条要在答辩时说清楚。

---

## 第 1 章 开工前检查

### 1.1 备份现有配置

Sim IPT 会在配置目录写运行时配置，动手前先备份整个安装目录的关键配置：

```bash
# 在 Git Bash 里执行（路径含空格，务必加引号）
cd "D:/机器人大赛/Sim IPT/Sim IPT"
mkdir -p "D:/机器人大赛/Sim IPT/_backup_20261019"
cp -r CAMData "D:/机器人大赛/Sim IPT/_backup_20261019/"
cp *.config "D:/机器人大赛/Sim IPT/_backup_20261019/" 2>/dev/null
```

> ⚠️ 尤其注意 `CAMData/Layout/DefaultLayout/DefaultLayout.hemz`（10.3 MB）—— **这是全软件唯一的内置布局模板，也是你最好的起点**，别弄丢了。

### 1.2 启动与默认布局

双击 `Sim IPT.exe`。启动时会显示 Splash 画面，然后自动执行：

> **正在载入默认布局，请稍后...**

它会打开 `CAMData/Layout/DefaultLayout/DefaultLayout.hemz`。**这一步成功，你就已经拿到一条官方示例产线了。**

### 1.3 ⭐ 强烈建议：先打开默认布局看看它长什么样

逆向破解了 `DefaultLayout.hemz` 的格式（ZIP → `"binary"` + 4 字节标记 `F8 08 00 00` → MessagePack 场景图，共 195 个键），里面已经包含一套完整的官方示例对象：

| 类别 | 实例名 |
|---|---|
| 机器人 | `Robot_Trustrobot`（六轴） |
| **工位** | **`TrustStation`** |
| 关节 | `Joint_1` … `Joint_6` |
| 工具/夹具 | `Tool`, `Tool_1`, `Tool_2`, `Tool_3`, `Flange_`, `TCP` |
| Base 坐标系 | `Base`, `Base_1` … `Base_5` |
| 工件 | `Part_0` … `Part_4`, `Table1`, `Cylinder` |
| 切割工艺 | `Cut_Head`, `Cut_Head_Default_2/5/6/7` |

**操作建议**：打开它 → 另存为你的产线文件名 → 在这个基础上改，比从空白开始快得多，也比自己拖拽摆放坐标准确。

**另存为步骤**：菜单里找 `保存文件`，格式选 `*.hem` 或 `*.hemz`（语言包过滤器原文：`请选择hem文件或hemz文件*.hem *.hemz`）。

---

## 第 2 章 核心操作路径

下面所有中文文案都是**从语言包里原样提取的**，你照着在界面上找就行。

### 2.1 布局管理

| 你要做的 | 界面文案（照这个找） | 内部控件 |
|---|---|---|
| 打开/切换布局 | **打开布局** | `comboBoxLayoutFileName` |
| 切换布局 | **更改布局** | `SwitchLayout` |
| 保存 | **保存文件** / **保存组件** | — |
| 组织结构 | **布局格式** / **组件格式** / **部件** / **线体** / **点位** / **轮廓** | 布局管理器树节点 |

报错提示对应关系：

| 提示 | 含义 |
|---|---|
| `当前布局为空！` | 布局没载入就去操作布局了 |
| `正在切换布局，请稍后...` | 正常，切换中 |
| `当前文件已修改，是否需要保存当前文件？` | 关窗前记得存 |
| `请选择hem文件或hemz文件*.hem *.hemz` | 文件对话框过滤器 |

### 2.2 设备与工件（构成产线的实体）

工具栏按钮及其界面文案：

| 按钮内部名 | 界面文案 | 作用 |
|---|---|---|
| `toolStripButtonCreateRobotManager` | **创建机器人** / 机器人管理器 | 加机器人 |
| `toolStripButtonRobotManagerSet` | **设置机器人类型** | 选机型、轴数、负载、范围 |
| `toolStripButtonCreateModel` / `ImportModel` | **导入模型** | 导入设备/工件 CAD |
| `toolStripButtonCreateConveyor` | **创建传送带** | 物流主线 |
| `toolStripButtonConveyor1/2/3` | **单向传送** / **圆弧传送** / **多出口传送** | 三种传送带 |
| `toolStripButtonCreateContainer` | **创建容器** | 料箱/容器 |
| `toolStripButtonCreateFeeder` | **Create Feeder** | 供料机 |
| `toolStripButtonCreatSensor` | **创建传感器** | 传送带检测点 |
| `toolStripButtonExtraController` | **外部轴控制器** | 变位机/AGV |
| `toolStripButtonAGVController` | **设置AGV** / 匹配AGV | AGV 移动轴 |
| `toolStripButtonDrivenRobotManager` | **匹配从动机器人** | 变位机带动的第二台 |
| `toolStripButtonCarManager` | 车/台管理器 | 传送台 |
| `toolStripButtonSpray` | **喷涂单元** | 喷涂/清洗工位 |

### 2.3 传送带参数（产线的物流命脉）

传送带建好后要配这些（语言包原文）：

| 参数 | 说明 |
|---|---|
| **传送带形状** / **传送带参数** | 几何 |
| **传送带速度** | 运动速度 |
| **传送结束后物体掉落** | 末端行为 |
| **单向传送** / **圆弧传送** / **多出口传送** | 类型 |
| **物料可被传送** / **送入传送带** / **流出传送带** | 物料流控制 |
| **正向传送** / **反向传送** | 方向 |

内部方法（`Lab3dCore.Lab3dFunction.ConveyorFeederFunc`）：
`ModifyConveyor{Parameter, PhysicsParameter, Proportion, Sensor, Shape, ShapeSize}`、
`CreateConveyorUseProportion`

### 2.4 信号系统（产线的「神经」— 这是你项目的重点）

信号是把产线设备和 PLC 绑定的桥梁。官方要求「实现全工序流程仿真与**控制逻辑映射**」，靠的就是它。

**四类信号**（工具栏各一个按钮）：

| 按钮 | 文案 |
|---|---|
| `toolStripButtonBoolSingle` | **布尔信号** |
| `toolStripButtonIntSingle` | **整型信号** |
| `toolStripButtonRealSingle` | **实数信号** |
| `toolStripButtonStringSingle` | **字符信号** |

**信号列表**（集中管理）：
`toolStripButtonSignalList` → **信号列表** → 窗体 `SignalsListFormnew` → 表格 `dataGridViewSignalList`

**在路径点上挂信号**：

| 按钮 | 文案 |
|---|---|
| `toolStrBtnSendSignal` | **发信号**（窗体 `SendSignalFormnew`） |
| `toolStrBtnRecieveSignal` | **收信号**（窗体 `RecieveSignalFormnew`） |

发/收信号窗口里的三个单选（关键）：

- `radioButtonPortSignal` → **端口信号（布尔）**
- `radioButtonFunctionSignal` → **功能信号**
- `radioButtonCustomSignal` → **自定义信号或功能信号**

触发方式二选一：**信号保持时** / **信号变化时**

相关控件：`comboBoxSignalType`、`comboBoxSignalnamepanel2`、`comboBoxSignalValue`、`textBoxSignalvalue`

**信号可用的操作原语**（逆向出的方法名，写 Python 时直接用）：

```
AddASendSignal / AddARecieveSignal / RecieveSignal / RecieveSignalRepeat
Event_SetSignalValue / GetSignalValue / InitSignalValue / IsSensorSignal
```

传感器联动：创建传感器后，`CreateSensorCuboid_Conveyor` + `IsSensorSignal` 让「工件经过检测点」自动触发信号。

### 2.5 程序流程（工序编排）

| 按钮 | 文案 |
|---|---|
| `toolStrBtnCreatePTP` | **新建PTP点** |
| `toolStrBtnCreatePath` | **新建路径** |
| `toolStrBtnModifyPoint` | **新建点** |
| `toolStrBtnGrasp1` | **抓取**（拾取） |
| `toolStrBtnRelease` | **释放** |
| `toolStrBtnCallPro` | **调用程序** / 循环调用 |
| `toolStrBtnWait` | **等待** |
| `toolStripButtonIfControl` | **条件号** |
| `toolStripButtonWhileControl` | **循环加工** |
| `toolStripButtonJointCounting` / `ProgramCounting` | 轴数/程序计数 |
| `toolStripButtonPalletize` / `Unpalletize` / `Depalletize` | **码垛** / **拆垛** |
| `toolStripButtonPostProcess` | **开光程序** / 关光程序 |

码垛参数：**码垛点**、**拆垛点**、**垛顶角**、**垛点路径**、**抓取偏移**、**码垛前固定姿态距离**

### 2.6 节拍验证

`toolStripButtonSequencerEditor` → 打开 **信号图表**，可看：

- **信号统计柱状图**（Signal Statistics Bar Chart）
- **信号节拍数据**（Signal Beat Data）
- **节拍数据**（Beat Data）
- **设备_动作** / **设备_耗时** / **耗时** / **循环时间**（Cycle Time）

**这一步很重要** —— 答辩时「循环时间」「节拍数据」是最能体现"这是一条真产线"的证据。

---

## 第 3 章 Python 自动化（进阶，省时间）

界面点多了会很慢。Sim IPT 内嵌 **IronPython 2.7**，可以在 `Lib/` 里写脚本控制场景。

### 3.1 入口

工具栏 `toolStripButtonPythonEdit` → 提示 `请选择py文件*.py`

### 3.2 命令脚本格式

`PyCommand/default.py`：

```python
def Execute(parameters):
    # parameters 是序列，parameters[0] 常作输出目录
    return ToArray(['OK', result])      # 成功
    # return ToArray(['*NULL*', None])   # 空返回
```

返回值是**两层嵌套**：`ToArray(['OK', ToArrayT([1.0, 2.0, 3.0])])`

### 3.3 可用的场景操作句柄 `rj`

```
rj.simcConnect()                          # 连接
rj.SimcStart()                            # 启动
rj.simcStopSimulation()                  # 停止
rj.simcLoadScene(filename)                # 加载布局/场景
rj.simcSaveScene(filename + '.hct')       # 保存场景
rj.simcCreateDummy('dm' + model)          # 创建模型占位
rj.simcSetObjectMatrix(name, mat16)       # 设置位置（16 元素矩阵）
rj.simcSetObjectParent(child, parent)     # 设置父子
rj.simcSetJointsPosition(...)             # 设关节
rj.simcExGetJointsPosition()              # 读关节
rj.simcSetIKObjectMatrix(rj.strDummyTarget, mat)  # IK
rj.simcGetJointsFromObjectMatrix_(...)    # 正解
```

平移在矩阵的 `[12..14]` 位置，单位换算 **×1000**（mm）。

### 3.4 命令总线（全局字符串指令）

通过 `hcOLP.hcJobCommunication.ConnectedNodeFactory.getManager().SendMessage(...)` 发送：

| 命令 | 作用 |
|---|---|
| `importlayout <file>` | 加载布局 |
| `setmodelposition "<model>" <mat16> [Center]` | 摆工件，`Center` = 对齐到 Table |
| `gohome now` | 回原点 |
| `getmatrix model` | 读矩阵 |
| `select Single <JobID>` | 选中对象 |
| `getproperty %select:Single:JobList ModelName` | 读属性 |
| `loadotherform <form>` | 加载窗体 |
| `getexjointsnum` / `getcurrentexternaljointsvalue` | 外部轴 |

### 3.5 可直接复用的现成脚本

`hedrasimpath/` 目录下有 21 个官方脚本，**建议直接改而不是从零写**：

| 脚本 | 用途 |
|---|---|
| `importlayout.py` | 加载布局 |
| `importmodel.py` | 导入模型 |
| `savesimscene.py` | 保存场景 |
| `simconnect.py` / `simdisconnect.py` / `resetsim.py` | 连接/停止/复位 |
| `PickPlaceForm.py` + `.xaml` | **WPF 取放料界面**（可拖料箱，10 步插值） |
| `_robotsimpath/gohome.py` | 回 home 位 |
| `_robotsimpath/getmatrix.py` | 读 tcp/base/model 矩阵 |
| `_robotsimpath/setmodelposition.py` | 摆工件 |
| `_robotsimpath/reachtarget.py` | IK 到目标 |

### 3.6 ⚠️ 坑

- **内嵌 Python 2**：`Lib/` 是 py2 标准库，脚本里用 `print x` 语法，不能写 py3 代码
- `simcSaveScene` 只写 `.hct`，**布局 `.hemz` 仍需走 GUI 保存**
- 路径分隔符 `2000`/`3000` 混用，部分脚本已硬编码 `\`

---

## 第 4 章 模型导入

### 4.1 支持格式（语言包过滤器原文）

```
*.brep *.stp *.step *.igs *.iges *.stl *.dxf *.xyz *.txt *.dat *.pcd *.ply *.obj
```

### 4.2 商业 CAD 直读能力

`ImportModel.dll` 逆向出的能力比格式过滤器显示的更强，支持 **CGM 直读协议**：

| 类型 | 对应软件 |
|---|---|
| CATIA V4 / V5（含装配） | CATIA |
| ACIS | — |
| SPAIop CgmContainer / ProductStructure | **Creo、NX、SolidWorks、Solid Edge、Inventor** |

也就是说，**SolidWorks/UG 装配体有机会直接导入**，不用先转 STEP。相关类：`ImportAndExportModel`、`ImportWithPolicy`、`SPAIopCgmContainerImporter`、`SPAIopProductStructureImporter`。

另有 `IFXCore.dll` / `IFXImporting` / `IFXExporting`、`TKSTEP.dll`、`TKIGES.dll`、`OCCTProxy.dll`（OpenCASCADE 全套）。

导出：`L3dU3DExporter.dll`（可导出 U3D 给 Unity 用）。

---

## 第 5 章 🎯 实操：搭一条满足合规要求的产线

### 5.1 产线设计

按你们项目的技术栈（`LKB 2600-12/1.65` PLC + `IRB 2600` 机器人），设计这条线：

```
   [供料机/容器] →→→ [传送带 单向] →→→ [检测点]
                                        ↓
                              [IRB 2600 机器人 工位]
                                        ↓
                              [传送带] →→→ [容器/料箱]
```

**三类单元对应关系**（对照官方条文）：

| 官方列举 | 本方案 | 状态 |
|---|---|---|
| PLC 控制单元 | `LKB 2600-12/1.65`（西门子 S7-1200） | ✅ |
| 工业机器人单元 | `IRB 2600` 六轴（HR 0~11） | ✅ |
| 常用工业传感器 | **传送带检测点**（软件内唯一支持的传感器形态）+ 后端侧温湿度/电压/电流 | ⚠️ 见下 |

### 5.2 逐步搭建

**Step 1 — 复制默认布局作为起点**（约 2 分钟）

启动 Sim IPT，等 `正在载入默认布局，请稍后...` 完成 → 菜单 `保存文件` → 存为 `我的产线.hemz`（放 `CAMData/Layout/` 下，方便 `打开布局` 找到）。

**Step 2 — 清掉不需要的示例对象**（约 5 分钟）

默认布局里有 `Robot_Trustrobot`、`Cut_Head_*` 等示例件。选中不需要的 → 删除。保留或替换成你们的 IRB 2600。

**Step 3 — 加入机器人**（约 10 分钟）

工具栏 → **创建机器人** → 填：
- 型号 / 生厂商
- **轴数 = 6**
- 负载、范围（IRB 2600-12/1.65 的参数）
- 实重

然后 **设置机器人类型** 确认。

⚠️ 常见报错：
- `请导入机器人` → 选机器人时上下文不对
- `有些路径未指定机器人，请在指定机器人后再导入` → 先建机器人再导模型

**Step 4 — 设 Base 与 TCP**（约 10 分钟）

逆出的逻辑（见 `hedrasimpath/setproperty.py`）：
- 参数 `BaseValue` → 写 `Base` / `Base_*`
- 参数 `TCPValue` → 写 `TCP`

界面文案：**设置TCP类型**、**机器人法兰**、**机器人底座**、**机器人支架**。
报错：**创建坐标系！**、**请正确输入坐标系创建的个数！**

TCP 要对准夹爪中心，Base 要对准机器人底座安装面 —— 这两个错了，后面所有点位全错。

**Step 5 — 加传送带**（约 15 分钟）

**创建传送带** → **单向传送** → 设参数：
- **传送带速度**（建议先设慢，便于观察）
- **传送带形状**
- **传送结束后物体掉落**（决定工件是否落到末端容器）
- 勾选 **物料可被传送**

再复制一条做输出段，形成「进料 → 工位 → 出料」。

**Step 6 — 加容器与检测点**（约 10 分钟）

- **创建容器** ×2（进料箱、出料箱）
- **创建传感器** 放在传送带中段，设 **传感器位置（0-100）**，勾 **默认传感器**
- 传感器参数：`CreateSensorCuboid_Conveyor`

**Step 7 — 加工件**（约 10 分钟）

**导入模型** → 选 `.stp`/`.stl` 等，放到传送带上。
若不知道位置，用命令总线：`setmodelposition "<模型名>" <mat16> Center`（`Center` 对齐到 Table）。

**Step 8 — 绑定 Modbus 信号**（约 20 分钟，🔴 最关键）

这步实现官方要求的「**控制逻辑映射**」。

1. 打开 **信号列表**（`toolStripButtonSignalList`）
2. 建 6 个**实数信号**给六个关节：`joint_1` ~ `joint_6`
3. 在机器人路径点上加 **发信号** / **收信号**，选 `joint_1`~`joint_6`
4. 触发方式选 **信号变化时**（角度变就写）

然后按你项目已验证的配置接线：

| 项 | 值 |
|---|---|
| 服务器 | `SIEMENS_PLC` |
| IP | `127.0.0.1` |
| 端口 | **1502** |
| Slave ID | **1** |
| Address | **00000** |
| Quantity | **12** |

> 📌 这套配置逆向已印证：`register_quantity` 默认 **12** = 6 轴 × 2 寄存器，FLOAT32 大端，与你们实测的「HR 0~11 是六关节角、HR 12~23 是速度加速度和空槽」完全吻合。

**Step 9 — 接传感器到 PLC**（可选，加分项）

如果要让传送带检测信号传给 PLC：
- 用**布尔信号**，传感器触发时 `Event_SetSignalValue` 置位
- 绑到 PLC 的输入点

⚠️ 但注意第 0 章说的：Sim IPT **没有**温湿度/噪声传感器。你们后端 `data_service.py` 里的 `sensors.temp_1 / voltage_1 / current_1` 是**自研从站模拟**的。答辩时的正确说法：

> 「虚拟产线侧，Sim IPT 提供机器人 + 传送带 + 检测点的物流仿真；PLC 侧的温湿度、电压、电流传感器由我们自研的数字孪生从站模拟并回传，两者通过 Modbus TCP 组成完整产线数据链路。」

这比硬说"Sim IPT 里有温度传感器"要稳得多。

**Step 10 — 节拍验证**（约 10 分钟）

`toolStripButtonSequencerEditor` → **信号图表**，确认：
- 信号在变
- 有 **节拍数据** / **设备_耗时**
- **循环时间**（Cycle Time）能算出来

**这是"这是一条真产线"的最有力证据**，答辩时一定要截这一屏。

**Step 11 — 碰撞检查与保存**

- `toolStripButtonCollision`（**碰撞**）→ 确认机器人不会撞工位
- 配置文件类型：`collidePartGroups` / `realCollideGroups` / `isCollideStopMoveFlag`
- 菜单 **保存文件**

### 5.3 联调验证

搭完后按你们项目现有脚本走：

```bash
# 1. 先起自研从站
cd D:/new-ai-robot-competition
scripts\1_start_slave.bat          # 端口 502

# 2. 起孪生联调从站（端口 1502）
scripts\3_start_twin_slave.bat

# 3. 起后端
scripts\2_start_backend.bat
```

然后在 Sim IPT 里：
- 信号列表里应该能看到寄存器数据流动
- 后端主页应显示六关节角实时回传
- `tools/check_cmd_channel.py` 可校验通道

⚠️ **read 模式锁死关节的老坑**：read 会持续驱动关节把角度锁死，改回 write 后因为角度不变而写不进去。**可靠解法是在 Sim IPT 面板点「停止」再点「开始」**（不是重启软件）。试 read 前务必先记下当前六关节角度。

---

## 第 6 章 答辩要点

| 评委可能问 | 怎么答 |
|---|---|
| 「这算产线吗？」 | 指着场景：供料机→传送带→检测点→机器人工位→输出传送带→料箱，共 X 个设备单元 + Y 个信号通道 |
| 「传感器呢？」 | 官方条文的「PLC/机器人/传感器」是**或**关系，我们的 PLC（S7-1200 仿真）和机器人（IRB 2600）均已具备；温湿度/电压/电流传感器由自研从站模拟回传，构成完整数据链路 |
| 「控制逻辑映射在哪？」 | 打开**信号列表**和**信号图表**，展示信号绑定与节拍数据 |
| 「节拍多少？」 | 打开 **循环时间 / 设备_耗时** |
| 「和真实 PLC 怎么联？」 | Modbus TCP，主站 127.0.0.1:1502，Slave ID 1，Quantity 12（6 轴×2 寄存器 FLOAT32） |

**演示顺序建议**：先讲架构 → 打开 Sim IPT 产线场景 → 展示信号图表节拍 → 切到后端页面看关节实时回传 → 下发一次 LLM 指令让机器人动 → 回孪生侧看信号变化 → 收尾。

---

## 第 7 章 排错表

| 现象 | 原因与解法 |
|---|---|
| `当前布局为空！` | 布局没载入就操作布局 |
| `请导入机器人` | 选机器人时上下文不对，先建机器人 |
| `有些路径未指定机器人，请在指定机器人后再导入` | 先建机器人再导模型 |
| `创建坐标系！` | Base/TCP 没设，点数无处依附 |
| `请正确输入坐标系创建的个数！` | 坐标系数量输入非法 |
| 关节角度锁死改不动 | read 模式残留 → 面板点「停止」再「开始」 |
| 连不上从站 | 检查端口：自研模拟器 **502**，孪生联调 **1502**，别连错 |
| 连上了但全 0 | 同上，连错从站 |
| `更新为清洗(打磨，喷涂，抛光，熔覆)效果，请重新读取布局！` | 切换清洗工艺后要重载布局 |
| Python 脚本报语法错 | 内嵌 **Python 2**，别用 py3 语法（`print x` 而非 `print(x)`） |
| 找不到温度/噪声传感器 | 软件不支持，见第 0 章真相 3 |

---

## 附录 A：一句话速查

1. Sim IPT **没有「产线」菜单**，产线 = 布局(Layout) + 传送带/容器/传感器 + 信号 + 程序流程，四块拼装
2. **「线体」是加工轨迹，不是产线**；`Lab3dPhysics.LinePlanning.dll` 是物理插件不是产线规划
3. **软件内没有温湿度/噪声传感器**，「传感器」= 传送带检测点。合规靠 PLC + 机器人（「或」关系）达成
4. `DefaultLayout.hemz` 是官方示例产线（`Robot_Trustrobot` + `TrustStation`），**先另存为再改**
5. `.hemz` 格式已破解：ZIP → `"binary"+F8 08 00 00` → MessagePack，195 键
6. 推荐路线：**GUI 搭一次 → Python 自动化复制/参数化**。纯手工改二进制不划算
7. Modbus：`SIEMENS_PLC` @ `127.0.0.1:1502`, Slave 1, Addr 0, **Quantity 12**（已双向印证）

## 附录 B：本文档的证据来源

| 结论 | 来源 |
|---|---|
| 所有中文界面文案 | `CAMData/language/SimplifiedChinese.txt`（5055 行，中英双语同文件）与 `English.txt` |
| 控件名与按钮内部名 | REA 解析 `Lab3dEdit.dll` / `Lab3dProgram.dll` / `Lab3dView2d.dll` 的元数据 |
| 默认布局内容 | `DefaultLayout.hemz` 逆向（ZIP+MessagePack，键频次统计） |
| 无温湿度传感器 | 4 个核心 DLL 的 ASCII + UTF-16 全量字符串扫描，零命中 |
| Quantity=12 的含义 | `CuLab3dConnectModuleEx.dll` 的 `create_default_servers` 字面量 + 你项目实测配置 |
| Python API | `PyCommand/default.py`、`PyModule/Lab3dOnePyLib.py`、`hedrasimpath/*.py` |
| 导入格式 | 语言包过滤器 + `ImportModel.dll` 的 SPAIop CGM 协议类 |

> 全部为**静态分析**，未运行目标程序。标注 ⚠️ 的地方需实机确认。
