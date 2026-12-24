# AIPLC — AI+工业机器人数智化监控平台

面向「AI+工业机器人数智化创新大赛」的全链路智能监控系统。基于 FastAPI 的工业控制 AI 智能体，
通过 Modbus TCP 实时采集 PLC/机器人/传感器数据，集成大模型意图识别、指令生成与语法校验、
多设备并发监控、多类故障诊断与三级报警，并提供零依赖的单页监控前端。

## ★ 数字孪生搬运闭环（2026-10-27 新增）

平台侧下发命令 → Sim IPT 里的 IRB 2600 **真的走过去抓取物料** → 回传反馈码。

**→ 落地指引见 [`docs/孪生搬运落地清单.md`](docs/孪生搬运落地清单.md)**

```bat
scriptsb_start_twin_slave_nocmd.bat    :: 起孪生从站 1502
scripts_start_backend.bat              :: 起后端
.venv\Scripts\python.exe scriptsun_pickplace.py   :: 一键闭环
```

现场脚本：`aiplc_pickplace_v19lite.py`（运行时自动定位坐标）
后端接口：`POST /api/command`（`pick_place` / `grasp_only` / `release_only` / `go_home`）

---

## 功能特性

- **工业控制 AI 智能体**：自然语言 → PLC/机器人指令集 → 程序生成 ≤5s，语法校验 ≥95%
- **多模态人机交互**：文本对话、22 条工业知识库问答、手动输 IP 一键连接
- **全链路通信**：指令下发 ≤100ms、状态回传 ≤200ms、采集 ≥10Hz、并发设备 ≥3 台
- **状态监控与预警**：7 天 SQLite 存储、CSV 导出、≥2 类故障诊断、三级报警
- **数字孪生联动**：支持 Sim IPT 孪生联调（端口 1502），含虚拟产线演示
- **零依赖前端**：单文件 HTML，WebSocket 实时刷新，答辩无需构建

## 技术栈

Python 3.10+ · FastAPI · uvicorn · pymodbus · SQLite · WebSocket

## 目录结构

```
AIPLC/
├── AGENTS.md                # 项目工作记录（唯一权威轨迹文件）
├── README.md                # 本说明
├── LICENSE                  # MIT 许可证
├── pyproject.toml           # 项目元数据 + 工具配置
├── requirements.txt         # Python 依赖
├── .env.example             # 环境变量模板（复制为 .env 填入 GLM-4 Key）
├── scripts/                 # 一键脚本（安装/启动/自测/补推）
├── backend/
│   ├── app/
│   │   ├── api/             # FastAPI 接口层（server.py 为入口）
│   │   ├── device/          # Modbus 设备层（config/codec/modbus_client/device_profile）
│   │   └── services/        # 业务服务层（AI/指令/诊断/存储/知识库等）
│   └── tests/               # 测试
├── docs/                    # 文档（操作手册/合规说明/比赛对照等）
├── tools/                   # 运维/调试工具（.py 与 .bat 成对）
└── fallback/                # 自研 Modbus 从站模拟器
```

## 快速开始（Windows）

### 前置条件

- **Python 3.10+**，安装时务必勾选 `Add python.exe to PATH`
  （[官网下载](https://www.python.org/downloads/)）
- Modbus Poll / Slave 为**可选**，仅手工联调时需要；日常演示用仓库自带的
  `fallback/modbus_slave_simulator.py` 即可，无需任何外部工具

> `scripts\install_env.bat` **不会**自动安装 Python 或 VS Code。
> 早先它会调用 winget，但 winget 在大量 Windows 装机环境（Server 版、LTSC、
> 国内 OEM 预装镜像）里并不存在，那段分支实际是跑不通的死代码，已移除。
> 缺 Python 时脚本会明确提示手动下载，而不是抛出一条让人摸不着头脑的报错。

### 一键启动

```bat
:: 1. 首次安装环境（Python venv + 依赖，约 3-8 分钟）
scripts\install_env.bat

:: 2. 复制配置并填入智谱 GLM-4 API Key（仅智能体对话功能需要，
::    不填不影响后端启动与其他全部功能）
copy .env.example .env

:: 3. ★ 启动（唯一入口）—— 自检 → 502 从站 → 1502 从站 → 后端 + 开页面
AIPLC.bat

:: 4. 停止全部服务
scripts\stop_all.bat
```

> ★ **只有一个启动入口**：`AIPLC.bat`（项目根目录）。
> 它会先跑三项自检（脚本静态检查 / 探针自测 / 场景校验），
> 全过才继续启动，避免"点了没反应"这类问题带到答辩现场。
>
> 命令行方式：
>
> ```bash
> python -m uvicorn backend.app.api.server:app --host 127.0.0.1 --port 8000
> ```

> 脚本均通过 `%~dp0..` 动态定位项目根目录，不依赖固定盘符，仓库可放在任意位置。

### 关于运行时数据

`data/` 目录**不入库**，首次启动时自动生成，无需手工创建：

| 文件 | 生成方式 |
|---|---|
| `data/profiles.json` | 缺失时自动写入三台默认设备档案（PLC / 机器人 / 传感器） |
| `data/samples.db` | 自动建库；旧库缺列时自动 `ALTER TABLE` 迁移 |

因此克隆下来直接跑即可，不需要额外的数据准备步骤。

## 通信约定

- 协议 Modbus TCP，从站 ID=1
- 默认端口 `502`（后端网页采集）；孪生联调用 `1502`（`AIPLC.bat` 会同时起两个）
- 全项目地址表唯一权威定义：`backend/app/device/config.py`

## 运行测试

测试为脚本式设计（顶层直接执行并汇总退出码），按原项目方式逐脚本运行：

```bash
python backend/tests/test_motion_calc.py    # 运动算法　39 项
python backend/tests/test_knowledge.py      # 知识库　　24 项
python backend/tests/test_diagnostics.py    # 故障诊断　22 项
python backend/tests/test_storage.py        # 存储　　　20 项
python backend/tests/test_connection.py     # 连接　　　44 项（需模拟器在线）
```

或使用一键自测脚本：

```bat
scripts\test_ai.bat       :: GLM-4 AI 连通性自测
scripts\test_modbus.bat   :: Modbus 连接自测（需先启动模拟器）
```

## 文档

- `docs/操作手册.md` — 完整操作手册
- `docs/部署指南_环境安装.md` — 环境部署指南
- `docs/比赛要求对照清单.md` — 大赛规则逐条对照
- `docs/合规说明.md` / `docs/长稳测试报告.md` — 合规与稳定性报告

## 许可

[MIT](LICENSE)