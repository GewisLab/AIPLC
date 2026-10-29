"""
前端面板接口回归 —— 把「点下去就 500」这类缺陷变成可重跑的测试。

【为什么需要这个文件】
2026-10-29 做前端全功能检查时发现：孪生设备档案里没有指示灯/风扇的线圈映射，
而 `/api/connection/peripheral` 只捕获 ModbusError，`_map()` 抛的 KeyError
直接冒到框架层变成 HTTP 500。前端 `request()` 解析失败，用户在
「控制与日志」页签点这两个按钮只能看到：

    控制异常：响应不是合法 JSON（HTTP 500）

既看不出是哪个设备缺什么，也看不出该怎么解决。读接口失败通常只是
某块留白，写接口 500 是实打实的「按了没反应还报错」，必须锁死。

本文件的立场：**500 一律算失败**，业务拒绝（ok:false + 可读 error）算通过。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.app.api.server import app


@pytest.fixture(scope="module")
def client():
    # raise_server_exceptions=False 才看得到真实的 500 而不是测试直接炸
    return TestClient(app, raise_server_exceptions=False)


# ------------------------------------------------------------ 外设控制

def test_peripheral_never_raises_500(client):
    """
    无论当前设备档案里有没有这个外设，都不能 500。

    Sim IPT 孪生场景确实没有指示灯和风扇，所以「业务拒绝」是合理结果；
    但不能凭空编造线圈地址 —— 写一个场景里不存在的线圈只会静默失败。
    """
    for dev in ("indicator_light", "fan"):
        r = client.post("/api/connection/peripheral",
                        json={"device": dev, "on": True})
        assert r.status_code == 200, (
            f"{dev} 返回了 HTTP {r.status_code}：{r.text[:200]}")
        body = r.json()
        assert "ok" in body, f"{dev} 返回体缺 ok 字段：{body}"


def test_peripheral_rejection_is_actionable(client):
    """
    被拒绝时必须给出「缺什么 + 怎么办」，不能是空 error。

    前端是把 error 原样显示给操作员的，空 error 等于什么都没说。
    """
    r = client.post("/api/connection/peripheral",
                    json={"device": "fan", "on": True})
    body = r.json()
    if body.get("ok") is False:
        err = body.get("error") or ""
        assert err, "业务拒绝却没有 error 文本"
        # 应指出具体缺哪个线圈 + 给出解决方向
        assert "coils" in err or "外设" in err
        assert "设备联调" in err or "档案" in err


def test_peripheral_rejects_unknown_device(client):
    """不支持的外设名要明确拒绝，而不是当作风扇处理。"""
    r = client.post("/api/connection/peripheral",
                    json={"device": "laser", "on": True})
    assert r.status_code == 200
    body = r.json()
    assert body.get("ok") is False
    assert "laser" in (body.get("error") or "")


# ------------------------------------------------------------ 控制指令

def test_command_all_frontend_keys_ok(client):
    """
    ControlPanel 的 4 个按钮逐个打一遍。

    key 必须与后端白名单一致 —— 前端发 robot_running 而后端认 robot_on
    这种错位，页面上会显示「未知指令」，但不会崩，很容易长期漏掉。
    """
    for action in ("robot_on", "robot_off", "gripper_close", "gripper_open"):
        r = client.post("/api/command", json={"action": action})
        assert r.status_code == 200, f"{action} -> HTTP {r.status_code}"
        body = r.json()
        assert body.get("ok") is True, (
            f"{action} 被拒绝：{body.get('error')}")
        # 官方指标：指令下发 ≤100ms，返回体要带耗时自证
        assert "elapsed_ms" in body
        assert body["elapsed_ms"] <= 100, (
            f"{action} 耗时 {body['elapsed_ms']}ms 超过 100ms 指标")


def test_command_unknown_action_reported(client):
    """未登记指令要明确报错，不能静默成功。"""
    r = client.post("/api/command", json={"action": "robot_running"})
    body = r.json()
    assert body.get("ok") is False
    assert "未知指令" in (body.get("error") or "")


# ------------------------------------------------------ 写接口不许 500

WRITE_CASES = [
    ("/api/speak", {"text": "启动机器人"}),
    ("/api/alarms/reset", {}),
    ("/api/consistency/verify", {}),
    ("/api/knowledge/ask", {"question": "什么是 Modbus TCP？"}),
    ("/api/agent/run", {"text": "搬运500g物料", "plc": "mitsubishi_fx5u",
                        "robot": "abb_irb2600", "use_llm": "false"}),
    ("/api/agent/render-validate",
     {"plc_brand": "mitsubishi_fx5u", "robot_brand": "abb_irb2600",
      "text": "圆形涂胶，半径50mm", "payload_g": 500,
      "lift_mm": 15, "speed": 200}),
]


@pytest.mark.parametrize("path,body", WRITE_CASES)
def test_write_endpoint_no_500(client, path, body):
    """
    前端会调用到的写接口，任何输入都不能 500。

    500 会让前端 request() 抛出「响应不是合法 JSON（HTTP 500）」，
    操作员完全不知道发生了什么。
    """
    r = client.post(path, json=body)
    assert r.status_code < 500, (
        f"{path} 返回 HTTP {r.status_code}：{r.text[:300]}")
    # 还必须是合法 JSON，否则前端同样无法解析
    assert isinstance(r.json(), dict)