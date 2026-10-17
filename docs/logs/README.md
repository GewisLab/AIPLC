# 本目录用途：脚本运行日志

本目录存放 `scripts/*.bat` 与 `tools/*.py` 运行后自动落盘的日志，
**不手写、不手改**任何文件。

## 命名规范

```
<脚本名>_<YYYYMMDD>_<HHMMSS>.log
```

示例：`install_env_20261015_201334.log`、`test_modbus_20261015_203646.log`

## 谁会往这里写

| 脚本 | 日志名 | 内容 |
| --- | --- | --- |
| `scripts/install_env.bat` | `install_env_<时间戳>.log` | 环境检查与依赖安装全过程 |
| `scripts/test_modbus.bat` | `test_modbus_<时间戳>.log` | Modbus 连通性自测结果 |
| `scripts/test_ai.bat` | `test_ai_<时间戳>.log` | 大模型连通性自测结果 |
| `tools/check_*.py` | `check_<工具名>.log` | 单项链路检查结果 |
| `tools/switch_to_twin.py` | `switch_to_twin.log` | 孪生产线切换记录 |

## 使用方式

排查故障时按时间倒序找最近的日志。某次日志可作为证据摘录进
`docs/` 下对应的报告（如 `docs/长稳测试报告.md`），摘录时注明来源文件名。

## 入库规则

`*.log` 默认提交（它们是现场取证材料），仅 `*.tmp` 被 `.gitignore` 排除。
若日志中含 API Key 等敏感信息，**不要提交**，改为在 `.gitignore` 追加该文件名。
