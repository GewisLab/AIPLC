"""
接口层 —— FastAPI 应用入口

对外提供三类接口：
  1. **HTTP GET**：查数据、查状态、查地址表（前端首屏加载用）
  2. **HTTP POST**：下指令（启动机器人、夹爪闭合）
  3. **WebSocket**：实时数据推送（前端每帧刷新用）

启动方式：
    双击 D:\\ai-robot-competition\\start_backend.bat
    或命令行：
        cd D:\\ai-robot-competition
        .venv\\Scripts\\python.exe -m uvicorn backend.app.api.server:app --port 8000
然后浏览器打开 http://127.0.0.1:8000
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from backend.app.device import config
from backend.app.device.modbus_client import ModbusError, device_client
from backend.app.services.data_service import data_service

# 配置日志格式，便于排查现场问题
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(_app: FastAPI):
    """
    应用生命周期管理。

    【为什么不用 @app.on_event("startup")】
    FastAPI 新版本已把 on_event 标记为废弃，改用 lifespan 上下文管理器更规范可靠。
    进入 with 时执行启动逻辑（连设备 + 起采集线程），退出时执行清理。
    """
    logger.info("=" * 60)
    logger.info("后端启动中... 目标 %s:%s  从站 ID=%d  字节序=%s",
                config.HOST, config.PORT, config.SLAVE_ID, config.BYTE_ORDER)
    device_client.connect()
    data_service.start()
    logger.info("采集线程状态: %s", "运行中" if data_service._thread_alive
                else "未启动")
    logger.info("后端就绪，页面: http://127.0.0.1:8000  接口文档: /docs")
    logger.info("=" * 60)

    yield  # ---- 应用在此期间提供服务 ----

    # 应用关闭时的清理
    logger.info("后端关闭中...")
    data_service.stop()
    device_client.disconnect()
    logger.info("后端已关闭")


app = FastAPI(
    title="AI+工业机器人数智化后端",
    description="与孪生仿真软件通过 Modbus TCP 通信的后端服务",
    version="1.0.0",
    lifespan=lifespan,
)


# ================= 请求/响应模型 =================

class CommandRequest(BaseModel):
    """指令请求体。"""
    action: str    # robot_on / robot_off / gripper_close / gripper_open
    value: bool = True


class SpeakRequest(BaseModel):
    """中文口令请求体。"""
    text: str      # 操作员说的中文，如「把机器人停下来」


# ================= HTTP 查询接口 =================

@app.get("/api/health", summary="健康检查")
async def health():
    """确认后端进程活着，且与从站的连接状态。"""
    return {"ok": True, "connected": device_client.connected,
            "target": f"{config.HOST}:{config.PORT}"}


@app.get("/api/address-map", summary="获取地址表")
async def address_map():
    """
    返回项目唯一地址表。

    前端用它动态渲染「地址表」面板，
    保证页面显示的地址与后端实际使用的地址永远一致（不会写错）。
    """
    return config.describe()


@app.get("/api/data/latest", summary="取最新一帧数据")
async def latest():
    """取缓存中的最新一帧采集数据，不触发新的设备读取（低延迟）。"""
    return data_service.get_latest()


@app.get("/api/status", summary="取系统运行状态")
async def status():
    """取连接状态、采集频率、操作耗时等运行指标。"""
    return data_service.get_status()


# ================= HTTP 指令接口 =================

@app.post("/api/command", summary="下发控制指令")
async def command(req: CommandRequest):
    """
    下发控制指令。

    支持的 action：
        robot_on       启动机器人
        robot_off      停止机器人
        gripper_close  夹爪闭合
        gripper_open   夹爪张开

    返回里带 elapsed_ms，用于向评委证明「指令下发 <=100ms」。
    """
    try:
        if req.action == "robot_on":
            return data_service.set_robot(True)
        if req.action == "robot_off":
            return data_service.set_robot(False)
        if req.action == "gripper_close":
            return data_service.set_gripper(True)
        if req.action == "gripper_open":
            return data_service.set_gripper(False)
        return {"ok": False, "error": f"未知指令: {req.action}"}
    except ModbusError as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/speak", summary="中文口令解析与执行")
async def speak(req: SpeakRequest):
    """
    接收一句中文口令，解析成设备动作并执行。

    这是「自然语言交互」的入口：
      说「把机器人停下来」 → 等价于点击「停止机器人」按钮
      说「夹爪夹紧」        → 等价于点击「夹爪闭合」按钮
      说「现在什么情况」    → 只读状态，不动作

    识别不出来时不会瞎猜，而是返回可用说法，避免现场误操作。
    """
    return data_service.parse_chinese(req.text)


@app.get("/api/speech-keywords", summary="系统能听懂的中文说法")
async def speech_keywords():
    """返回关键词表，前端用它提示操作员可以怎么说。"""
    from backend.app.services.command_parser import explain_keywords
    return {"keywords": explain_keywords()}


@app.get("/api/ai-status", summary="大模型接入状态")
async def ai_status():
    """
    返回大模型接入状态与调用统计。

    答辩时打开这个接口给评委看，可以证明：
      - 我们真的接了智谱 GLM-4（返回模型名）
      - 指令解析确实走了大模型（call_count 在涨）
      - 有完整的降级兜底设计（source 字段会标明 llm 还是 keyword）
    """
    from backend.app.services.llm_client import llm_client
    stats = llm_client.get_stats()
    return {
        **stats,
        "provider": "智谱AI (ZhipuAI)",
        "model_name_for_paper": f"智谱 GLM-4 ({stats['model']})",
        "note": "答辩时需说明所用大模型名称及版本号",
    }


# ================= WebSocket 实时推送 =================

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """
    实时数据推送通道。

    前端连上后，后端按 10Hz 把最新一帧推过来，
    前端直接刷新图表即可，不需要轮询。
    """
    await websocket.accept()
    await data_service.subscribe(websocket)
    try:
        while True:
            # 这里只是挂着等断开，真正的数据由后台采集线程推送
            await websocket.receive_text()
    except WebSocketDisconnect:
        data_service.unsubscribe(websocket)
    except Exception as e:
        logger.warning("WebSocket 异常: %s", e)
        data_service.unsubscribe(websocket)


# ================= 前端页面 =================

@app.get("/", response_class=HTMLResponse)
async def index():
    """
    根路径返回前端页面。

    页面直接内嵌在这里，是为了让零基础操作员不用管静态文件目录，
    启动后浏览器打开 http://127.0.0.1:8000 就能看到界面。
    """
    from backend.app.api.page import PAGE_HTML
    return PAGE_HTML