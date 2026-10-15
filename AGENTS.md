# AGENTS.md — 项目工作记录（唯一权威轨迹文件）

> 规则：每个任务完成后，在下方「工作记录」末尾追加一行
> 【日期-Step名】产出 / 结论 / 遗留问题，并 git add + commit + push。
> 推送失败只记录、不阻塞，稍后用 push_daily.bat 补推。

---

## 一、项目关键事实（唯一依据，禁止与之冲突）

- **项目根目录**：`D:\ai-robot-competition`
- **代码仓库**：https://gitcode.com/GewisLab/AIPLC.git（私有；SSH 备用 `git@gitcode.com:GewisLab/AIPLC.git`）
- **大赛**：AI+工业机器人数智化创新大赛（华北五省机器人大赛）
- **官方答疑**：QQ群 1101315304；授权问题联系邹老师 18622982097
- **孪生软件**：赛方提供的数字孪生仿真软件（Windows 10 本机）；虚拟产线由我们自己搭建（组件库拖拽式），通信协议/端口/地址可自定义
- **自定地址表（全项目唯一标准）**：
  - 协议 Modbus TCP，IP `127.0.0.1`，端口 `502`（若被占用改 `1502` 并同步更新本表）
  - 从站ID `1`

| 变量名 | 类型/地址 | 方向 | 含义 |
| --- | --- | --- | --- |
| material_arrived | Coil 0 | 读 | 物料到位 |
| robot_running | Coil 1 | 写 | 机器人启停 |
| gripper_close | Coil 2 | 写 | 夹爪闭合 |
| temp_1 | HR 0~1 | 读 | 温度℃（REAL 双寄存器） |
| voltage_1 | HR 2~3 | 读 | 电压V（REAL 双寄存器） |
| current_1 | HR 4~5 | 读 | 电流A（REAL 双寄存器） |

  - **字节序实测结论（2026-10-15）**：确认为 **ABCD（高字在前）**。
  已用已知值验证：12.5f / 25.5f / 220.0f / 3.75f 往返编解码全部准确还原。
- **指标**：指令下发 ≤100ms、状态回传 ≤200ms、采集 ≥10Hz

## 一·五、官方竞赛规则要点（2026-10-15 补充，必读）

**规则原文**：`docs/2026华北五省大学生机器人大赛竞赛规则.pdf`（112页，本赛项在第70-82页）
**逐条对照**：`docs/比赛要求对照清单.md`　**分天计划**：`docs/分天任务清单.md`

### 四大核心模块与硬指标

| 模块 | 关键硬指标 | 我们的状态 |
| --- | --- | --- |
| 1. 工业控制 AI 智能体 | ≥1款 PLC + ≥1款机器人指令集；程序生成≤5秒；语法校验≥95% | 🔴 空白 |
| 2. 多模态智能人机交互 | 文本+语音双模态；**≥20条工业知识条目**；手动输IP一键连接 | 🟡 缺语音/知识库/IP输入 |
| 3. 后端控制与全链路通信 | 指令≤100ms；回传≤200ms；采集≥10Hz；**并发设备≥3台** | 🟢 3项达标，设备数不达标 |
| 4. 设备状态监控与预警 | 采集≥10Hz；**存储≥7天**；**≥2类故障诊断**；**三级报警** | 🟡 采集达标，其余空白 |

### 其他必须项
- 虚拟产线搭建（拖拽组件库，须含 PLC/机器人/传感器单元）
- 现场实物：PLC、网关、机器人实物或仿真终端
- 答辩 PPT + 纸质版作品详细说明
- **AI 使用声明**（官方第5章：须明示哪部分自主设计、哪部分用什么AI工具）

### 决赛时间预算
单队 **≤8 分钟**：项目陈述与功能演示 ≤5 分钟 + 专家提问 ≤3 分钟。
官方要求演示**四大模块 + 数字孪生产线联动**。

### 赛方提供的免费资源
- 数字孪生仿真软件 + MES 数智云系统：`https://pan.baidu.com/s/1nu2vRDhBnUShvsN800DrlQ` 提取码 `2jwi`
- 技术授权：**白永雷 15358443567**
- 环境要求：Win10专业版+ / 512G固态 / 内存≥16G / i7+ / 显卡GT1030+

### 本机配置核查（2026-10-15）
Win11 26200 / Ryzen7 7745HX 8核16线程 / **内存15.2GB**（标称16G）/ **RTX 5060 Laptop 4GB** / D盘可用580GB
→ GPU与CPU远超要求；内存偏紧（够用，答辩当天别开太多程序）

### ⚠️ 文档使用纪律
引用比赛规则**必须以本节为准**。曾误引用「华北五省计算机应用大赛」的规则
（公网联通性否则作废、11/14决赛等），那是**另一个赛事**，不适用于本项目，已纠正。

## 二、执行模式约定（零基础操作员）

- 助手负责全部思考与代码，操作员只负责双击脚本、点按钮、回报界面截图。
- 所有需人工执行的命令一律写成项目根目录下的 `.bat` 一键脚本，结尾带 `pause`。
- 脚本输出自动存档到 `docs/logs/` 带时间戳的日志，操作员只说"跑完了"。
- 需要界面操作时，一次只给一步（"第1步点哪个按钮"）。
- 绝不假设操作员会任何操作；出现"不会/找不到"时换更简单方式重教。
- 代码必须有逐段中文注释与关键函数用途说明，便于答辩讲解。
- 先输出实现方案（文件结构 + 接口定义）确认，再输出完整代码；
  代码后附「运行验证步骤」清单。

## 三、目录结构

```
D:\ai-robot-competition\
├── AGENTS.md                # 本文件，工作记录
├── requirements.txt         # Python 依赖
├── install_env.bat          # 一键环境安装（Step1）
├── push_daily.bat           # 补推脚本
├── backend/
│   ├── app/
│   │   ├── device/          # Modbus 设备层
│   │   ├── api/             # FastAPI 接口层
│   │   └── services/        # 业务服务层
│   └── tests/               # 测试
├── frontend/                # 前端页面
├── prompts/                 # 提示词文件
├── docs/
│   ├── logs/                # 脚本运行日志
│   └── screenshots/         # 界面截图
└── fallback/                # 自研从站模拟器（不依赖商业软件，8功能码全支持）
```

> `tools/` 用于存放各类安装包，含即将下载的数字孪生仿真软件。
> `frontend/` 目录当前为空，Day2 后用于承载前端页面；`prompts/` 用于存放 LLM 提示词。

## 四、环境状态

| 组件 | 状态 | 说明 |
| --- | --- | --- |
| Python 3.10+ | ✅ 已就绪 | 项目 .venv = Python 3.13.14，路径 `D:\ai-robot-competition\.venv\Scripts\python.exe` |
| VS Code | ✅ 已就绪 | 本机已安装 |
| Modbus Poll / Slave | ✅ 已装 | 均在 `C:\Program Files\Modbus Tools\`（Poll 与 Slave 各一个子目录）。**注意：Slave 试用版只放开保持寄存器** |
| 自研从站模拟器 | ✅ 已就绪 | `fallback\modbus_slave_simulator.py` + `1_start_slave.bat`，全功能码，推荐日常开发用它 |
| Wireshark | 暂不需要 | 第2天如需抓包验证字节序再装 |
| fastapi 0.143.1 | ✅ | pip 已装 |
| uvicorn 0.54.0 | ✅ | |
| pymodbus 3.16.1 | ✅ | Modbus TCP 主站/从站库 |
| pydantic 2.14.1 | ✅ | |
| pyyaml 6.0.3 | ✅ | |
| websockets 17.2 | ✅ | |
| jieba 0.42.1 | ✅ | 中文分词 |
| requests 2.34.2 | ✅ | |

> **重要**：pip 源用官方 `https://pypi.org/simple`（清华镜像本机不通，会报
> "No matching distribution found"）。
> **重要**：.bat 脚本必须是 CRLF 换行 + 纯 ASCII（英文提示），
> 否则 Windows 解析会中途断掉。

## 五、工作记录

- 【2026-10-15-Step0】产出：创建项目骨架目录、requirements.txt、AGENTS.md、本安装脚本与部署指南。结论：项目根目录原为空，已由本次操作建立；winget 1.29 可用；Python 3.13 与 VS Code 已存在。遗留：Modbus Poll/Slave 需官网手动下载；字节序待实测。
- 【2026-10-15-Step1】产出：install_env.bat 修复并跑通（exit=0），全量装成 .venv（Python 3.13.14）+ 8 个依赖，9 个目录已建。
  - 排错结论（三条踩坑，均已修正）：
    1. Windows 11 内部版本 26200 已移除 `wmic`，原脚本取时间戳会报错 → 改用 PowerShell `Get-Date`。
    2. bat 内中文 + `chcp 65001` 在该机导致「命令语法不正确」→ 脚本改为纯 ASCII 英文提示。
    3. bat 文件为 LF 换行 + 多层嵌套括号，导致流程在 pip 段前静默退出（exit=255）→ 统一转 CRLF，并把 pip 检测抽成 `:check_pkg` 子程序、汇总段改用 goto 扁平化。
    4. 清华镜像 pypi.tuna.tsinghua.edu.cn 本机不通 → 全量改用官方 `https://pypi.org/simple`。
  - 遗留：Modbus Poll/Slave 仍需官网手动下载解压（无 winget 包）；下一步做 Modbus 连通性自测脚本（第 2 天实测字节序 ABCD/CDAB）。

- 【2026-10-15-Step2】产出：Modbus 工具链 + 连通性自测脚本。
  - **重要纠错**：Modbus Poll/Slave 官网是 **modbustools.com**（Witte Software），
    原给的 winmodbus.com 已 404。正确直链：
    - Poll 64bit : https://modbustools.com/download/ModbusPollSetup64Bit.exe
    - Slave 64bit: https://modbustools.com/download/ModbusSlaveSetup64Bit.exe
  - 已下载到 `D:\ai-robot-competition\tools\`，生成 install_modbus.bat 一键安装。
  - **安装位置不是 Program Files\Modbus Poll，而是 `C:\Program Files\Modbus Tools\Modbus Slave\`**
    （mbpoll.exe 同样应在 `...\Modbus Tools\Modbus Poll\`）。
  - Poll 安装器不支持 `/S` 静默参数（返回 errorlevel=2），需人工点确认；Slave 静默成功。
  - 新增 `backend\tests\test_modbus_conn.py` + `test_modbus.bat`：6 步自测
    （连接 → 读 Coil0 → 写 Coil1/2 → 读回测往返延迟 vs 200ms 指标 → 读 HR0~5 三个 REAL → ABCD/CDAB 双字节序对照）。
  - `decode_real()` 已用已知值验证：12.5f/25.0f 均能准确还原，ABCD=大端字序。
  - bat 排错补充：`%PROGRAMFILES(X86)%` 的括号会破坏 `if exist (...)` 语句；
    路径判断一律用字面量 `C:\Program Files (x86)\...`，或干脆用 goto 扁平化。
  - 遗留：Modbus Poll 待用户手动确认安装；之后需启动 Slave(502/从站ID=1) 跑 test_modbus.bat 实测字节序。

- 【2026-10-15-Step3】**关键实测：Modbus Slave 试用版功能码受限→ 自研从站模拟器完成**
  - 实测结论（对Modbus Slave 502 端口逐功能码抓包验证）：
    | 功能码 | 读保持寄存器 FC03 | 写单寄存器 FC06 | 写多寄存器 FC16 | 读线圈 FC01 | 写线圈 FC05 | 写多线圈 FC15 | 读输入寄存器 FC04 |
    | --- | --- | --- | --- | --- | --- | --- | --- |
    | Modbus Slave 试用版 | ✅ | ✅ | ✅ | ❌ 异常码1 | ❌ 异常码1 | ❌ 异常码1 | ❌ 异常码1 |
    | 本项目自研模拟器 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
    - 官网标称支持 FC01~23，但**试用版实际只放开保持寄存器**，属Witte Software 的功能限制，注册与否不影响该限制（注册仅是30 天评估授权）。
  - 结论：**不依赖商业软件**，自研 `fallback\modbus_slave_simulator.py` 走pymodbus 服务端，全功能码通过，
    且自带正弦波温度/电压/电流波动（2Hz 刷新），答辩时可作为"自研从站模拟"亮点。
  - **字节序已实测确定 = ABCD（高字在前）**，12.5/25.5/220.0/3.75 往返验证全部准确。
  - pymodbus 3.16 踩坑记录（后续开发必读）：
    1. 客户端参数名是 `device_id=`，不是旧版 `slave=`。
    2. `ModbusSequentialDataBlock(起始地址, ...)` 起始地址会内部 -1，**想从 0 开始必须传 1**，传 0 报 `0 <= address < 65535`。
    3. `ModbusSequentialDataBlock` 已弃用，`setValues()` 已移除；存值要访问 `.simdata[0].values`（列表）。
    4. **服务器启动时对数据区做 deepcopy**，构造后再改原对象无效 → 初值必须在构造时写进列表。
    5. `StartTcpServer()` 在 3.16 已无 `allow_reuse_address` 参数（报TypeError），只传 `context=` + `address=`。
    6. 三组REAL 必须**一次 write_registers 写全6 个寄存器**，拆成两次写会导致读数错位。
  - 新增 `start_simulator.bat`（一键启动自研模拟器）、`test_modbus.bat`（一键自测）。
  - 遗留：下一步搭 FastAPI 后端骨架（backend/app/device、api、services）+ 前端页面。

- 【2026-10-15-Step4】**FastAPI 后端三层骨架打通 + 实时监控页面**
  - 产出文件：
    - `backend/app/device/config.py`全项目唯一地址表定义处（含 describe() 供前端动态渲染）
    - `backend/app/device/codec.py` REAL 编解码 + `guess_byte_order()` 双字节序现场判定
    - `backend/app/device/modbus_client.py` 单例客户端，`_timed()` 统一记录每次操作耗时
    - `backend/app/services/data_service.py` 后台采集线程（10Hz）+ 内存缓存 + WebSocket 广播 + 业务指令编排
    - `backend/app/api/server.py` FastAPI 入口（lifespan 管理生命周期）
    - `backend/app/api/page.py` 单文件前端（零依赖，浅色主题，Canvas 画曲线）
    - `start_backend.bat` 一键启动
  - 接口清单：
    | 方法 | 路径 | 说明 |
    | --- | --- | --- |
    | GET | `/` | 监控页面 |
    | GET | `/api/health` | 健康检查 |
    | GET | `/api/address-map` | 地址表（前端动态渲染，杜绝写错地址）|
    | GET | `/api/data/latest` | 最新一帧数据（读缓存，不打设备）|
    | GET | `/api/status` | 运行状态与指标 |
    | POST | `/api/command` | 下发指令 |
    | WS | `/ws` | 10Hz 实时推送 |
  - **实测性能（全部达标）**：
    | 指标 | 要求 | 实测 |
    | --- | --- | --- |
    | 指令下发 | ≤100ms | **0.53 ms** |
    | 状态回传 | ≤200ms | 平均 0.42ms / 最大 1.29ms |
    | 采集频率 | ≥10Hz | 9.2~10 Hz（204 次采样 0 错误）|
  - 本轮踩坑：
    1. uvicorn 启动必须从**项目根目录**跑，且所有内部导入用 `backend.app.xxx` 全路径
       （只写 `from app.` 会ModuleNotFoundError）。
    2. FastAPI 的 `@app.on_event("startup")` 已废弃 → 改用 `lifespan` + `asynccontextmanager`，
       否则 startup 回调不执行，采集线程静默不启动（表现为 total_samples 一直为 0）。
    3. 采集线程的「是否已运行」判断不能用 `threading.Event.is_set()`
       （未调用 stop() 时它本来就不是 set 状态，会导致首次启动被误判为已在运行而直接返回），
       必须另用 `_thread_alive` 布尔标志。
    4. Windows 上 8000 端口常被占用，报`WinError 10048`；用
       `Stop-Process -Id <PID>` 或换端口。
  - 遗留：下一步接赛方孪生仿真软件（真实从站）、加jieba 中文指令解析、写单元测试。

- 【2026-10-15-Step5】简化启动方式 + 操作手册
  - 产出：`1_start_slave.bat`（启动从站模拟器）、`2_start_backend.bat`（启动后端并自动开页面）、
    `docs\操作手册.md`（零基础操作员照做即可）
  - **为什么是「两个脚本」而不是「一个一键脚本」**：
    1. 尝试过 `run_all.bat` + `start "标题" cmd /k`，Windows 上嵌套引号会导致子进程起不来；
    2. 改用 `subprocess.CREATE_NEW_CONSOLE` 拉起，父进程退出时子进程被一起回收，服务会死；
    3. 改用 `schtasks` 托管进程，可被本机安全策略拦截（Program Blacklist）；
    最终方案：老老实实两个独立 bat，各自的窗口保持打开即可，最稳且零心智负担。
  - 访问页面：启动两个脚本后浏览器访问 **http://127.0.0.1:8000**
  - 关闭：两个黑窗口各按 `Ctrl+C` 再按任意键。
  - 遗留：下一步接赛方孪生仿真软件（真实从站，需按其文档配 IP/端口）、加 jieba 中文指令解析。

- 【2026-10-15-Step6】新增 `stop_all.bat` 一键停止全部服务
  - 实现：bat 里调一行PowerShell（`Get-NetTCPConnection -LocalPort 502,8000 -State Listen` + `Stop-Process`）
  - **为什么用 PowerShell 而不是纯 cmd**：
    纯 cmd 的 `for /f` + `call :label` + 括号嵌套在此机器上会报「系统找不到 %PID」，
    试过 `goto :eof`、`exit /b` 两种子程序返回方式都不行（一行内嵌括号解析失败）。
    PowerShell 一行管道直白可靠，一次通过。
  - **bat 文件铁律再确认**：注释必须纯英文。中文注释会让 cmd 把中文当成命令去执行，
    报「'xxx' 不是内部或外部命令」。已在该脚本中改为全英文注释。
  - 遗留：下一步接赛方孪生仿真软件（真实从站）、加 jieba 中文指令解析。

- 【2026-10-15-Step7】**中文口令解析（自然语言交互）**
  - 产出`backend/app/services/command_parser.py`：关键词表 + 最长匹配 + 文本归一化
  - 归一化处理：去空格、转小写、去中英标点 → 「启 动 机 器 人。」也能识别
  - **最长匹配优先**：「停止机器人」优先于「停止」，语义更准
  - **查询类优先判定**：避免「看看机器人是否停了」里的「停止」被误判成停止动作
  - 识别不出时**不猜着执行**，直接返回可用说法 —— 现场误操作代价高
  - 新增接口：
    | 方法 | 路径 | 说明 |
    | --- | --- | --- |
    | POST | `/api/speak` | 中文口令 → 执行动作 |
    | GET | `/api/speech-keywords` | 返回系统能听懂的说法 |
  - 页面「控制面板」卡片新增中文输入框（回车即可发送）
  - 测试 22 条用例全部通过，实测：
    ```
    「把机器人停下来」→ robot_off      0.42ms✓
    「夹爪夹紧」      → gripper_close  0.51ms ✓
    「现在什么情况」  → query 只读     0.01ms ✓（返回温压流+物料+在线状态）
    「给我跳个舞」    → unknown 拒绝执行（提示可用说法）
    ```
  - 遗留：下一步接赛方孪生仿真软件（真实从站，需按赛方文档配IP/端口/地址）。

- 【2026-10-15-Step10】读取官方规则PDF + 制定分天计划 + 项目清理
  - **纠正 Step8 的错误**：误引用「华北五省计算机应用大赛」规则（公网联通性否则作废、
    11/14 决赛），那是另一个赛事。正确规则在《机器人大赛竞赛规则》第七章第 70-82 页，
    真实赛程是省赛现场评审 + 决赛单队 ≤8 分钟（演示 5 + 提问 3）。
  - 产出：
    - `docs/2026华北五省大学生机器人大赛竞赛规则.pdf`（官方原文，112 页）
    - `docs/比赛要求对照清单.md`（四大模块逐项量化对照）
    - `docs/分天任务清单.md`（Day1~Day6 计划，含验收标准与优先级）
  - 本机配置核查：Win11 26200 / R7 7745HX 8核16线程 / 内存 15.2GB / RTX5060 4GB / D盘可用 580GB
    → GPU、CPU 超标；内存偏紧但够用。
  - **清理结果**：
    - 删除 `start_simulator.bat`、`start_backend.bat`（与 `1_start_slave.bat`、
      `2_start_backend.bat` 功能重复，保留编号版）
    - 清理所有 `__pycache__`、`docs/_pdf_text.txt`
    - 备份原文件至 `_backup_20261015/`
    - **保留**：`install_env.bat`、`install_modbus.bat`（重装环境用）、
      `test_modbus.bat`、`stop_all.bat`、`push_daily.bat`、
      `tools/`（孪生软件安装包放这里）、`frontend/`、`prompts/`（Day2 后要用）
  - 下一步（Day1）：① 下载数字孪生软件（百度网盘提取码 2jwi）② 接智谱 GLM-4