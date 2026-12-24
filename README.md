# AIPLC — AI + Industrial Robotics Digital-Intelligent Monitoring Platform

> 中文文档见 [README.md](README.md)（AtomGit 主仓库默认中文）。

A full-chain intelligent monitoring system for the "AI + Industrial Robotics Digital-Intelligent Innovation Competition". Built as a FastAPI industrial-control AI agent, it acquires PLC/robot/sensor data in real time over Modbus TCP and integrates LLM intent recognition, command generation and syntax validation, multi-device concurrent monitoring, multiple fault diagnosis types and three-level alarms, with a zero-dependency single-page monitoring frontend.

## Digital-twin pick-and-place loop (added 2026-10-27)

Platform command → the IRB 2600 in Sim IPT actually walks over and picks up the material → feedback code returned.

See `docs/孪生搬运落地清单.md` for the deployment checklist.

```bat
scripts\b_start_twin_slave_nocmd.bat    :: start twin slave on port 1502
scripts\start_backend.bat               :: start backend
.venv\Scripts\python.exe scripts\run_pickplace.py   :: one-click loop
```

Field script: `aiplc_pickplace_v19lite.py` (auto-locates coordinates at runtime).
Backend API: `POST /api/command` (`pick_place` / `grasp_only` / `release_only` / `go_home`).

## Features

- **Industrial-control AI agent**: natural language → PLC/robot command set → program generation <=5s, syntax validation >=95%
- **Multimodal HCI**: text dialogue, 22-item industrial knowledge base Q&A, manual IP input for one-click connection
- **Full-chain communication**: command dispatch <=100ms, state feedback <=200ms, acquisition >=10Hz, >=3 concurrent devices
- **Status monitoring & early warning**: 7-day SQLite storage, CSV export, >=2 fault diagnosis types, three-level alarms
- **Digital-twin integration**: Sim IPT twin debugging (port 1502), virtual production-line demo
- **Zero-dependency frontend**: single-file HTML with WebSocket real-time refresh, no build step required

## Tech stack

Python 3.10+ · FastAPI · uvicorn · pymodbus · SQLite · WebSocket

## Layout

```
AIPLC/
├── AGENTS.md                # Project work log (authoritative trajectory file)
├── README.md                # This document (Chinese primary)
├── LICENSE                  # MIT
├── pyproject.toml           # Project metadata + tool config
├── requirements.txt         # Python dependencies
├── .env.example             # Environment template (copy to .env and set GLM-4 key)
├── scripts/                 # One-click scripts (install/start/self-test)
├── backend/
│   ├── app/
│   │   ├── api/             # FastAPI interface layer (server.py entry)
│   │   ├── device/          # Modbus device layer (config/codec/client/profile)
│   │   └── services/        # Business services (AI/command/diagnosis/storage/KB)
│   └── tests/               # Tests
├── docs/                    # Manuals, compliance notes, competition mapping
├── tools/                   # Ops/debug tools (.py and .bat pairs)
└── fallback/                # Custom Modbus slave simulator
```

See the Chinese [README.md](README.md) for the full quick start on Windows.
