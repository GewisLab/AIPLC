"""
接口层 —— FastAPI 应用入口

对外提供三类接口：
  1. **HTTP GET**：查数据、查状态、查地址表（前端首屏加载用）
  2. **HTTP POST**：下指令（启动机器人、夹爪闭合）
  3. **WebSocket**：实时数据推送（前端每帧刷新用）

启动方式：
    双击 scripts\\2_start_backend.bat
    或命令行（在项目根目录）：
        .venv\\Scripts\\python.exe -m uvicorn backend.app.api.server:app --port 8000
然后浏览器打开 http://127.0.0.1:8000
"""

import logging
import threading
import time
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

from backend.app.device import config
from backend.app.device.device_profile import (
    ROLE_PLC,
    ROLE_ROBOT,
    ROLE_SENSOR,
    DeviceProfile,
    describe_profiles,
    enable_twin_profile,
    profile_store,
)
from backend.app.device.modbus_client import (
    ModbusDeviceClient,
    ModbusError,
    device_client,
    device_manager,
    describe_connection,
)
from backend.app.api.auth import (
    auth_middleware,
    describe_auth,
    get_session_token,
    is_auth_disabled,
)
from backend.app.integration import contract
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
    # ---- 鉴权信息（Step53 H4）----
    if is_auth_disabled():
        logger.warning("[鉴权] 已被环境变量 AUTH_DISABLED 关闭！"
                       "当前任何人都可控制设备，仅限答辩现场临时使用")
    else:
        logger.info("[鉴权] 本机绑定 + 启动 token 已启用")
        logger.info("[鉴权] 本次启动 token = %s",
                    get_session_token())
        logger.info("[鉴权] 非本机的写操作需带此 token（本机请求自动放行）")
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

# ================= 静态资源 =================
# 把 web/static 挂到 /static，使浏览器既能拿到自包含的内联页面，
# 也能按 /static/css/app.css、/static/js/app.js 直接取到磁盘源文件
# —— 现场用开发者工具核对「页面用的就是这份」时不必翻目录。
from backend.app.api.page import mount_static  # noqa: E402

mount_static(app)

# ================= 鉴权中间件（Step53 H4）=====================
#挂在最前面，确保后续所有路由都经过鉴权。
app.middleware("http")(auth_middleware)


# ================= 请求/响应模型 =================

class CommandRequest(BaseModel):
    """指令请求体。"""
    action: str    # robot_on / robot_off / gripper_close / gripper_open
    value: bool = True


class SpeakRequest(BaseModel):
    """中文口令请求体。"""
    text: str      # 操作员说的中文，如「把机器人停下来」


class FaultSimulateRequest(BaseModel):
    """模拟故障注入请求体。"""
    fault: str = "overheat"   # overheat / overload / lowvolt / collide / commbreak / recover


class AskRequest(BaseModel):
    """知识库问答请求体。"""
    text: str                  # 提问内容
    use_llm: bool = True       # 是否异步调用大模型润色答案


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

    同时透出「赛题三类核心数据」的分组与来源标注
    （contract.CORE_DATA_GROUPS）：
      - 运动轨迹参数 = 实测回传
      - 驱动系统参数 = 物理建模
      - 负载状态参数 = 动力学推算
    前端据此在卡片上显示来源徽标。
    为什么要在前端标出来：
      这三类数据的真实性不同，界面上明示比被评委追问再解释更主动。
      运动轨迹是 Sim IPT 真实回传，驱动与负载是建模/推算值，
      混在一起不标注容易被误认为全是实测。
    """
    result = config.describe()
    result["core_data_groups"] = contract.CORE_DATA_GROUPS
    return result


@app.get("/api/data/latest", summary="取最新一帧数据")
async def latest():
    """取缓存中的最新一帧采集数据，不触发新的设备读取（低延迟）。"""
    return data_service.get_latest()


@app.get("/api/status", summary="取系统运行状态")
def status():
    """取连接状态、采集频率、操作耗时等运行指标。
        【2026-10-22 改为同步 def：消除事件循环冻结】
        get_status() 内部会调 storage.get_stats()（全表统计，实测 168ms），
        原本跑在事件循环上。
        前端每 2 秒轮询一次这个接口，答辩现场页面会持续产生并发请求，
        命中概率极高——实测该端点执行期间，并发探测被阻塞到 295ms
        （基线 2.5ms），期间 WebSocket 曲线完全卡住。

        改成同步 def 后由线程池承载。

    """
    return data_service.get_status()


# ================= 设备档案与连接管理接口 =================
# 对应官方 2.2.2：「支持手动输入设备 IP 地址，一键建立/断开通信连接」
# 对应官方 2.2.3：「支持同时连接至少 3 台工业设备」

def _resolve_profile(pid: str):
    """
    按 id 取档案，失败时按「名称精确匹配」兜底。

    为什么需要兜底：档案 id 会出现在 URL 路径里，
    如果 id 含中文或特殊字符，浏览器/客户端可能没做URL 编码，
    接口就会找不到。现场时间宝贵，不能因为编码问题就调不通——
    所以按名称再找一次，兼容「人工输入设备名」的场景。
    """
    p = profile_store.get(pid)
    if p is not None:
        return p
    target = pid.strip()
    for item in profile_store.list_all():
        if item.name == target or item.id.lower() == target.lower():
            return item
    return None


class ProfileRequest(BaseModel):
    """设备档案请求体（新增/修改设备档案）。"""
    name: str                    # 设备名称
    host: str = "127.0.0.1"      # IP 地址或主机名
    port: int = 502# Modbus TCP 端口
    slave_id: int = 1            # 从站号 1~247
    role: str = "plc"            # plc / robot / sensor
    model: str = "siemens_s7_1200"   # 型号 key
    byte_order: str = "ABCD"     # REAL 字节序
    address_map: Optional[dict] = None   # 寄存器映射，缺省用默认
    enabled: bool = True         # 是否参与调度
    note: str = ""               # 备注


class ConnectRequest(BaseModel):
    """连接指定设备的请求体。"""
    profile_id: Optional[str] = None      # 空=当前档案
    host: Optional[str] = None            # 直接指定 IP（临时连一台）
    port: Optional[int] = None
    slave_id: Optional[int] = None


class PeripheralRequest(BaseModel):
    """基础外设控制请求体（官方 2.2.2：指示灯开关、风扇启停）。"""
    device: str                # 外设名：indicator_light / fan
    on: bool                   # True=开 False=关
    profile_id: Optional[str] = None   # 空=当前设备


class CoordinatedRequest(BaseModel):
    """多设备协同下发请求体。"""
    actions: list[dict]         # [{"profile_id":"..","coil":"..","value":true}]


@app.get("/api/connection/profiles", summary="设备档案列表")
async def get_profiles():
    """
    列出全部设备档案，含各自IP:端口#站号 与型号。

    官方 2.2.2 要求「手动输入设备 IP」，
    本系统把它做成「设备档案」而非裸输入框——
    一个设备一组参数（IP+端口+站号+型号+地址映射），
    赛前配好锁定，现场点一下就切换。
    """
    return describe_profiles()


@app.post("/api/connection/profiles", summary="新增/更新设备档案")
async def upsert_profile(req: ProfileRequest):
    """
    新增或更新一条设备档案。

    参数校验失败会返回 400 并带明确原因——
    现场调试时间宝贵，参数填错要立刻看到，不能等30 秒超时。
    """
    try:
        p = DeviceProfile(
            name=req.name, host=req.host, port=req.port,
            slave_id=req.slave_id, role=req.role, model=req.model,
            byte_order=req.byte_order, address_map=req.address_map,
            enabled=req.enabled, note=req.note)
    except ValueError as e:
        return {"ok": False, "error": f"参数不合法：{e}"}

    existed = profile_store.get(p.id) is not None
    profile_store.add(p)
    return {
        "ok": True,
        "action": "updated" if existed else "created",
        "profile": p.to_dict(),
        "count": profile_store.count(),
    }


@app.delete("/api/connection/profiles/{pid}", summary="删除设备档案")
def delete_profile(pid: str):
    """
    删除一条档案。至少保留一台，删当前档案会自动切到另一台。

    【2026-10-22 修复：删除档案时回收客户端】
    原来只从 profile_store 删了档案，
    但 device_manager._clients 里对应的客户端条目
    和它持有的 TCP socket 会**永久残留**
    （client_for() 只增不减）。
    反复「新增 → 连接 → 删除」会持续泄漏 socket 与文件句柄。
    现在删除时同步回收客户端。

    【2026-10-23 改为同步 def —— review P2】
    上一版给本端点加了 remove_client()（内含 disconnect → close socket，
    是**同步阻塞**操作），却没把端点从 async 改成 def。
    于是「修 socket 泄漏」的同时**引入了一个新的事件循环冻结**：
    被删设备若正连着一个无响应的设备，close 会耗满
    config.TIMEOUT（3 秒），期间整个后端冻结——
    而这恰恰是最需要页面正常的排障场景。

    本 PR 的核心承诺是「消除事件循环冻结」，
    同步化判据必须贯彻到底，不能只做一半。
    """
    p = _resolve_profile(pid)
    if p is None:
        return {"ok": False, "count": profile_store.count(),
                "error": f"档案不存在：{pid}"}
    ok = profile_store.remove(p.id)
    # 回收客户端（断开连接 + 从缓存移除）。
    # 放在 profile_store.remove 之后：只有真删掉了才需要回收。
    released = False
    if ok:
        released = device_manager.remove_client(p.id)
    return {
        "ok": ok,
        "count": profile_store.count(),
        "message": f"已删除设备「{p.name}」" if ok else "删除失败",
        # 告知调用方连接资源已释放（便于现场确认）
        "client_released": released,
    }


@app.post("/api/connection/profiles/{pid}/switch", summary="切换当前设备")
async def switch_profile(pid: str):
    """
    把某个档案设为当前设备（IP/端口/站号随之切换）。

    这就是「手动输入设备 IP」的落点：切换档案 = 换设备。
    """
    p = _resolve_profile(pid)
    if p is None:
        return {"ok": False, "error": f"档案不存在：{pid}"}
    profile_store.switch(p.id)
    return {
        "ok": True,
        "profile": p.to_dict(),
        "current_target": device_client.target,
    }


@app.post("/api/connection/twin", summary="一键切到数字孪生设备")
def switch_to_twin():
    """
    把数字孪生产线（1502 端口）设为当前设备并建立连接。

    【为什么需要这个接口 —— Step46 实测】
    现场现象：页面关节位置与速度永远 0.00。
    实测根因：后端激活的是 502 的 PLC 档案，
    而Sim IPT 的数据在 1502。
    **不是同步机制坏了，是连错了从站。**
    模拟器 HR 0~11 按设计为空，页面读到真值 0，显示 0.00 而非 --。

    原来要解这个问题得先在页面新建档案再点连接，步骤多。
    这个接口把「启用 + 切换 + 连接」三步合成一次调用。

    注意它**同时改内存与磁盘**（profile_store.add 会落盘），
    因此后端重启后孪生仍是当前设备——
    正式答辩前请用页面切回 502 演示多设备协同。

    【2026-10-23 改为同步 def —— review P2】
    上一版同步化只做了一半，这个端点漏了。
    它内部 `device_client.switch_profile(twin)` 会
    disconnect（旧socket close）+ 重连新从站，
    孪生从站没启动时 connect() 会耗满 config.TIMEOUT（3 秒）。
    写在事件循环上 = 整个后端冻结 3 秒。
    本 PR 承诺「消除事件循环冻结」，判据必须贯彻到底。
    """
    try:
        twin = enable_twin_profile()
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "error": f"启用孪生档案失败：{e}"}

    ok = device_client.switch_profile(twin)
    return {
        "ok": ok,
        "profile": twin.to_dict(),
        "current_target": device_client.target,
        "connected": device_client.connected,
        "message": (
            f"已切到「{twin.name}」{twin.host}:{twin.port}#{twin.slave_id}"
            + ("，连接成功" if ok else "，但连接失败——请确认 1502 从站已启动")
        ),
        "latency": device_client.get_latency_stats(),
    }


@app.post("/api/connection/connect", summary="建立通信连接")
def connect_device(req: ConnectRequest):
    """
    一键建立通信连接。

    两种用法：
      1. 传 profile_id → 连接该档案对应的设备
      2. 传 host/port/slave_id → 临时直连一台（现场应急用，不落盘）

    对应官方 2.2.2「一键建立通信连接」。
    

        【2026-10-22 改为同步 def】
        Modbus 建连是**同步 socket 操作**，设备不可达时会耗满
        config.TIMEOUT（3 秒）。原来写在事件循环上，
        设备没启动时整个后端冻结 3 秒——而这恰恰是最需要页面正常的排障场景。
        改为同步 def 后由线程池承载，事件循环只负责收发。

    """
    if req.profile_id is None and req.host is None:
        # 都没传就用当前档案
        ok = device_client.connect()
        return {
            "ok": ok,
            "target": device_client.target,
            "name": device_client.name,
            "latency": device_client.get_latency_stats(),
        }

    if req.profile_id:
        p = _resolve_profile(req.profile_id)
        if p is None:
            return {"ok": False, "error": f"档案不存在：{req.profile_id}"}
        # 【2026-10-27 修复 review：统一走 connect_profile】
        # 原来这里是 device_manager.client_for(p).connect() ——
        # 与 connect_all() 完全相同的调用序列，却没有「在册复查」，
        # 于是「删档案」与「建连」的竞态在这条路径上原样保留：
        # 客户端已被 pop 出 _clients，socket 却开着 —— 孤儿连接泄漏。
        # 现在统一由 DeviceManager 保证「在册才允许持有连接」。
        cli, ok, still_registered = device_manager.connect_profile(p)
        if not still_registered:
            # 建连期间档案被删 → 客户端已被回收，不能切当前档案
            return {"ok": False,
                    "id": p.id,
                    "name": p.name,
                    "error": f"设备档案在连接过程中被删除：{p.name}"}
        # 【2026-10-23 修复 —— 连上了但页头还显示旧设备】
        # 原来这里只调 client_for(p).connect()，**不切当前档案**：
        #   profile_store._current_id 仍是切之前的那台，
        #   device_client.target / name 都从 profile_store.current() 解析
        #   ⇒ 页头继续显示旧设备（如 1502 孪生），但底层其实连的是 502。
        # 现场表现：点了「连接」换设备，采集数据确实变了，
        #   但页头设备名/IP 不变 ⇒ 评委以为切换没生效。
        # 单文件版时代就有这个毛病（同样调这个端点），
        #   但那时页头信息少，不容易被发现；React 版页头信息全 ⇒ 更显眼。
        # 修法：连上后把该档案设为当前设备，
        #   并让主采集客户端跟随当前档案（_profile=None 即「跟随」）。
        if ok:
            profile_store.switch(p.id)
            device_client.follow_current_profile()
        return {
            "ok": ok,
            "id": p.id,
            "name": p.name,
            "target": cli.target,
            "current_target": device_client.target,
            "latency": cli.get_latency_stats(),
        }

    # 临时直连（不落盘）
    try:
        tmp = DeviceProfile(
            name="临时连接", host=req.host,
            port=req.port or 502, slave_id=req.slave_id or 1)
    except ValueError as e:
        return {"ok": False, "error": f"参数不合法：{e}"}
    cli = ModbusDeviceClient(tmp)
    ok = cli.connect()

    # 【2026-10-29 修复 —— 临时连接只连了「影子客户端」】（来自 master）
    # 原先这里只 connect 了一个独立的 cli 就返回，**没有让业务客户端跟过去**：
    #   device_client 仍在跟原设备（如 1502 孪生）通讯，
    #   而返回值里 target 是临时设备 ⇒ 页面显示「已连接 192.168.x.x:502」，
    #   但 /api/command 与 /api/data/latest 读写的其实还是旧设备。
    # 现场接真实 PLC 走这个分支时，表现就是「显示连上了、下发却有去无回」，
    # 而且因为原设备可能也连着，指令看起来「成功了」，极难察觉。
    #
    # 修法：临时连接也把业务客户端真正切过去（与档案路径行为一致），
    # 只是不写进配置文件（保持「不落盘」语义）。
    #
    # 【2026-10-31 rebase 语义合并 —— 保留 master 的切换语义 + 补齐本 PR 的泄漏修复】
    #   两个改动在这里指向**不同结论**，必须都留：
    #   · master 说「临时连接要把业务切过去」—— 这是对的，
    #     现场「显示连上了却下发无回」比资源泄漏更致命；
    #   · 本 PR 说「临时连接用完即断开、不切档案」—— 它要解决的是
    #     **socket 泄漏**：影子客户端建连后既没 disconnect 也没注册进
    #     device_manager._clients，函数返回后靠 GC 回收对象，
    #     而底层 TCP socket 的释放依赖析构时机，不可控。
    #   合起来就是 master 的做法：**切换业务 + 断开影子客户端** ——
    #   影子客户端只用于「验证可达性」，通了就释放，
    #   后续通讯全部由 device_client 承担（它自己会按 tmp 档案建连）。
    if ok:
        cli.disconnect()            # 影子客户端只为验证可达性，后续由 device_client 通讯
        device_client.switch_profile(tmp)
        return {
            "ok": True,
            "name": tmp.name,
            "target": device_client.target,
            "current_target": device_client.target,
            "note": "临时连接，未保存为档案（业务已切到该设备）",
            "latency": device_client.get_latency_stats(),
        }

    # 【2026-10-31 rebase 补充 —— 失败路径也必须释放影子客户端】
    #   master 的版本里，ok=False 的分支**没有** disconnect ——
    #   而连接失败时 pymodbus 可能已建立并随即断开的 socket，
    #   不显式释放就把它留给 GC（时机不可控）。
    #   这个端点是「手动输入设备 IP 一键连接」的主入口（官方 2.2.2），
    #   现场会反复试不同 IP，每试一次漏一个 socket。
    try:
        latency = cli.get_latency_stats()
    finally:
        try:
            cli.disconnect()
        except Exception as e:               # noqa: BLE001
            # 关闭失败不能影响接口返回——连接结果已经拿到了
            logger.debug("临时连接关闭失败（忽略）: %s", e)
    return {
        "ok": False,
        "name": tmp.name,
        "target": cli.target,
        "error": f"无法连接 {cli.target}，请确认 IP/端口/站号与现场一致",
        "note": "临时连接，未保存为档案（已断开，不占用连接资源）",
        "latency": latency,
    }


@app.post("/api/connection/disconnect", summary="一键断开通信连接")
def disconnect_device(all_devices: bool = False):
    """
    一键断开通信连接。

    all_devices=True 时断开全部设备，否则只断当前设备。

    对应官方 2.2.2「一键断开通信连接」。
    断开后可现场演示「通信中断自动恢复 ≤3 秒」。
    

        【2026-10-22 改为同步 def】
        Modbus 断连涉及 close socket，同步操作。

    """
    if all_devices:
        return {"ok": True, **device_manager.disconnect_all()}
    device_client.disconnect()
    return {
        "ok": True,
        "target": device_client.target,
        "name": device_client.name,
        "message": "已断开，可观察采集页报警与自动重连",
    }


@app.get("/api/connection/status", summary="连接状态总览")
def connection_status():
    """
    返回连接状态总览：当前设备、档案列表、多设备在线情况。

    前端设备面板渲染这个即可，不用自己拼。
    

        【2026-10-22 改为同步 def】
        查询连接状态会触发设备探活（同步 Modbus）。

    """
    return describe_connection()


@app.post("/api/connection/connect-all", summary="连接全部设备")
def connect_all_devices():
    """
    批量连接全部启用的设备档案。

    对应官方 2.2.3「支持同时连接至少 3 台工业设备」。
    部分失败也返回，让现场看到是哪台没连上。
    

        【2026-10-22 改为同步 def】
        批量连接是**串行**的，N 台设备依次 connect，
        最坏 N × TIMEOUT（3 台 = 9 秒）全部占住事件循环。
        改为同步 def 后由线程池承载。

    """
    return device_manager.connect_all()


@app.post("/api/connection/peripheral", summary="基础外设控制")
def control_peripheral(req: PeripheralRequest):
    """
    控制现场基础外设：指示灯开关、风扇启停。

    对应官方 2.2.2「实现基础外设控制（如语音控制现场指示灯开关、
    风扇启停）」。写线圈实现，响应 ≤100ms。
    

        【2026-10-22 改为同步 def】
        写外设线圈是 Modbus 同步写，设备无响应时耗满 TIMEOUT。

    """
    valid = ("indicator_light", "fan")
    if req.device not in valid:
        return {"ok": False,
                "error": f"不支持的外设：{req.device}，"
                         f"仅支持 {'/'.join(valid)}"}
    try:
        if req.profile_id:
            p = profile_store.get(req.profile_id)
            if p is None:
                return {"ok": False, "error": f"档案不存在：{req.profile_id}"}
            cli = device_manager.client_for(p)
        else:
            cli = device_client

        t0 = time.perf_counter()
        if req.device == "indicator_light":
            cli.set_indicator_light(req.on)
        else:
            cli.set_fan(req.on)
        ms = round((time.perf_counter() - t0) * 1000, 2)
    except ModbusError as e:
        return {"ok": False, "error": f"外设控制失败：{e}"}
    except KeyError as e:
        # 【为什么必须单独接住 KeyError（2026-10-29 实测踩到）】
        # 当前设备档案里没有该外设的线圈映射时，_map() 抛的是
        #   KeyError: 设备 数字孪生产线 没有配置 coils.fan
        # 原先只 catch ModbusError，于是页面点「指示灯/风扇」直接 500，
        # 前端只显示「控制异常：响应不是合法 JSON（HTTP 500）」，看不出原因。
        #
        # 客观情况：Sim IPT 的孪生场景里没有指示灯和风扇这两个部件，
        # 从契约推导出的档案自然不含对应线圈。**不能凭空编造地址**
        # （写一个场景里不存在的线圈只会静默失败，更难查），
        # 所以如实告知「当前设备没有该外设」，并指出该怎么解决。
        return {"ok": False,
                "error": f"当前设备没有配置该外设（{e}）。"
                         f"请到「设备联调」切换到带指示灯/风扇的设备档案，"
                         f"或在档案地址表中补上对应线圈。"}

    return {
        "ok": True,
        "device": req.device,
        "device_name": "指示灯" if req.device == "indicator_light" else "风扇",
        "state": "ON" if req.on else "OFF",
        "target": cli.target,
        "cost_ms": ms,
        "metric_limit_ms": config.METRIC_CMD_MAX_MS,
        "metric_ok": ms <= config.METRIC_CMD_MAX_MS,
    }


# ================= 多设备协同接口 =================

@app.get("/api/devices", summary="多设备状态列表")
async def list_devices():
    """
    列出全部设备的在线状态与耗时统计。

    对应官方 2.2.3「支持同时连接至少 3 台工业设备」。
    """
    return device_manager.list_status()


@app.post("/api/devices/coordinated", summary="多设备协同动作")
def coordinated_send(req: CoordinatedRequest):
    """
    向多台设备同时下发指令，并测量动作时序误差。

    对应官方 2.2.3「实现多设备协同调度，确保 PLC 与机器人的动作
    时序精准匹配」，指标为表3「多设备动作时序误差 ≤50ms」。
    

        【2026-10-22 改为同步 def】
        多设备协同下发是**串行** N 次 Modbus 写，
        最坏 N × TIMEOUT 全部占住事件循环。
        改为同步 def 后由线程池承载。

    """
    result = device_manager.coordinated_send(req.actions)
    return result


@app.get("/api/devices/stats", summary="多设备调度统计")
async def device_stats():
    """多设备调度统计，含时序误差历史，用于答辩取证。"""
    return device_manager.get_stats()


# ================= 工业控制 AI 智能体接口 =================

class AgentRunRequest(BaseModel):
    """智能体运行请求体。"""
    text: str                    # 中文工艺需求
    plc: str = "siemens_s7_1200" # 目标 PLC 型号
    # 目标机器人型号。默认用虚拟产线实际运行的那台 ABB IRB 2600-12/1.85，
    # 现场演示时指令生成与轨迹优化是同一台机器人，口径统一。
    # 官方点名的四款（含 ABB IRB120）在下拉里都可选，型号数 5 款。
    robot: str = "abb_irb2600_12_185"
    use_llm: Any = "auto"        # auto=关键词立即返回+AI后台增强 / true=同步等AI / false=纯关键词


@app.get("/api/agent/capabilities", summary="智能体能力清单")
async def agent_capabilities():
    """
    返回智能体支持的 PLC 型号、机器人型号、工艺动作与安全规则。

    官方指标 1、2 的自证：直接展示支持了几款、每款什么规格。
    """
    from backend.app.services.industrial_agent import agent
    from backend.app.services.logic_validator import describe_capacities
    caps = agent.get_capabilities()
    # 补上 IO 分配模板与各型号硬件容量
    # 官方 2.2.1 要求「支持用户输入 IO 端口映射表」并检测 IO 端口冲突，
    # 这两样就是给用户看/改的基准。
    caps["io_templates"] = _io_templates()
    caps["capacities"] = describe_capacities()
    return caps


def _io_templates() -> dict:
    """
    各工序的标准 IO 分配模板。

    官方 2.2.1「支持用户输入 IO 端口映射表」——
    我们提供标准模板，用户可在页面上改，改完立刻重新做冲突检测。
    """
    from backend.app.services.logic_validator import standard_io_map
    out = {}
    for action in ("pick", "place", "glue", "weld", "move", "tool_change"):
        try:
            out[action] = standard_io_map(action=action).to_dict()
        except Exception:
            continue
    return out


class SequenceRequest(BaseModel):
    """多工序序列生成请求体。"""
    template: Optional[str] = None      # 预置模板名
    actions: Optional[list[str]] = None  # 自定义动作列表
    plc: str = "siemens_s7_1200"
    robot: str = "abb_irb2600_12_185"   # 同上：默认对准产线实际机型
    step_timeout_s: int = 30# 每步超时秒数


@app.get("/api/agent/sequence/templates", summary="多工序模板列表")
async def sequence_templates():
    """
    列出所有预置工艺流程模板。

    官方模块1：真实产线的工序是**交替执行**的，
    单工序程序串不起来，必须靠步序状态机连接。
    """
    from backend.app.services.sequence_generator import describe_templates
    return describe_templates()


@app.post("/api/agent/sequence", summary="生成多工序程序")
async def agent_sequence(req: SequenceRequest):
    """
    生成多工序序列程序（含步序状态机、超时保护、互锁）。

    官方模块1 阶段二。生成内容：
    - 步序寄存器驱动的状态转移逻辑
    - 步序继电器（上位机可读当前进度）
    - 每步独立的超时定时器
    - IO 端口映射表（现场照此接线）
    - 状态转移表
    并做「语法 + 逻辑/IO 冲突 + 序列专项」三重校验。
    """
    from backend.app.services.sequence_generator import generate_sequence
    return generate_sequence(
        template=req.template, actions=req.actions,
        plc=req.plc, robot=req.robot,
        step_timeout_s=req.step_timeout_s)


@app.get("/api/agent/conflict-rules", summary="冲突检测规则清单")
async def agent_conflict_rules():
    """
    返回逻辑冲突与 IO 端口冲突的全部检测规则。

    官方 2.2.1 明文要求「检测语法错误、逻辑冲突、IO 端口冲突」，
    这个接口把规则逐条列出，答辩时可直接对照说明。
    """
    return {
        "logic_rules": [
            {"code": "LOGIC_DOUBLE_COIL", "name": "双线圈驱动",
             "level": "ERROR",
             "desc": "同一输出被多个网络同时驱动，构成多重赋值",
             "risk": "PLC 多数直接拒绝编译；即使能编，扫描周期内输出反复跳变"},
            {"code": "LOGIC_SHORT_CIRCUIT", "name": "常开常闭短路",
             "level": "ERROR",
             "desc": "同一网络里 X0 与 /X0 串联，条件恒为假",
             "risk": "程序不报错但设备永不动作，最难排查的一类bug"},
            {"code": "LOGIC_INTERLOCK_CONFLICT", "name": "互锁矛盾",
             "level": "ERROR",
             "desc": "互为反条件的两路输出被同时置位，互锁失效",
             "risk": "正反转同时动作，机械撞车"},
            {"code": "LOGIC_TIMER_CONFLICT", "name": "定时器重复赋值",
             "level": "WARNING",
             "desc": "同一定时器在多处被改预设定时",
             "risk": "扫描周期内被覆盖，计时行为不可预期"},
            {"code": "LOGIC_ACTION_ORDER", "name": "动作顺序矛盾",
             "level": "ERROR",
             "desc": "执行动作排在到位信号之前",
             "risk": "未到位就抓取，抓空气或与工件碰撞"},
            {"code": "LOGIC_DANGLING_COIL", "name": "悬空线圈",
             "level": "WARNING",
             "desc": "输出没有任何触发条件，持续保持 ON",
             "risk": "一上电就动作，机械手可能直接撞机"},
        ],
        "io_rules": [
            {"code": "IO_OVER_CAPACITY", "name": "地址超容量",
             "level": "ERROR",
             "desc": "地址超出该 PLC 型号的实际硬件容量",
             "risk": "语法合法但硬件无此点，设备不认"},
            {"code": "IO_MULTI_ASSIGN", "name": "同址多用途",
             "level": "ERROR",
             "desc": "同一物理点被分配给多个业务信号",
             "risk": "现场接错线且程序里看不出来"},
            {"code": "IO_DIRECTION_CONFLICT", "name": "方向错用",
             "level": "ERROR",
             "desc": "输入点当输出写，或输出点当输入读",
             "risk": "读自己的输出，逻辑必然出错"},
            {"code": "IO_WORD_OVERLAP", "name": "寄存器区间重叠",
             "level": "ERROR",
             "desc": "保持寄存器地址区间相交，后写的覆盖先写的",
             "risk": "参数莫名其妙变化"},
            {"code": "IO_DISCONTINUOUS", "name": "输入输出地址不连续",
             "level": "WARNING",
             "desc": "输入/输出点地址存在多处空洞",
             "risk": "现场接线易漏接或接错"},
        ],
        "desc": ("官方 2.2.1：内置语法校验引擎，检测语法错误、"
                 "逻辑冲突、IO 端口冲突。三类检测均已实装。"),
    }


@app.post("/api/agent/run", summary="自然语言生成PLC 程序")
def agent_run(req: AgentRunRequest):
    """
    核心接口：一句中文工艺需求 → PLC 梯形图 + 机器人指令表。

    完整链路：意图理解 → 安全校验 → 程序生成 → 语法校验。

    【响应时间】实测 0.07~2.8ms，远优于官方「单工序生成 ≤5 秒」。
    原因是程序生成与语法校验本身就在毫秒级，
    大模型语义理解走后台异步（use_llm=auto），不阻塞。
    

        【2026-10-22 改为同步 def】
        use_llm=True 时会同步等 GLM-4（urllib，timeout 8 秒），
        原来写在事件循环上会冻结整个后端。

    """
    from backend.app.services.industrial_agent import agent
    return agent.run(req.text, plc=req.plc, robot=req.robot,
                     use_llm=req.use_llm)


@app.post("/api/agent/verify-execution", summary="解释执行验证（梯形图真跑一遍）")
async def verify_execution(req: AgentRunRequest):
    """
    把刚生成的梯形图**真正执行一遍**，输出行为级验证结果。

    【为什么需要这个接口】
    原来的三层校验全是**静态**的：读文本、数格式、查模式。
    静态校验回答不了「这段程序跑起来对不对」——
    它甚至给一个「夹爪永远不闭合」的程序打过满分。

    本接口用 `services/ladder_runtime.py` 的 PLC 解释器执行：
    解析 → 装载 → 置位启动信号 → 跑N 个扫描周期 → 断言输出是否符合工艺预期。
    它证明的是**行为正确性**，这是静态校验给不出的。

    【官方指标对应】
    指标 8「程序编译执行成功率 ≥95%」——原先标注「依赖孪生，需真实设备执行」，
    现在由 `GET /api/agent/execution-matrix` 用解释器实测给出数字，
    不再依赖外部设备。
    """
    from backend.app.services.ladder import LadderGenerator
    from backend.app.services.ladder_runtime import verify_program
    from backend.app.services.industrial_agent import agent

    parsed = agent._parse_with_keywords(req.text)
    if not parsed.get("ok"):
        return {"ok": False, "error": parsed.get("error", "无法解析工艺需求"),
                "parsed": parsed}

    action = parsed.get("action", "move")
    params = parsed.get("params", {}) or {}

    gen = LadderGenerator()
    prog = gen.generate(action, params, plc=req.plc, robot=req.robot)

    res = verify_program(prog["ladder"], action, req.plc, cycles=10)
    res["ladder"] = prog["ladder"]
    res["plc_name"] = prog["plc_name"]
    res["robot_name"] = prog["robot_name"]
    from backend.app.services.agent_catalog import ACTIONS
    res["action_name"] = ACTIONS.get(action, {}).get("name", action)
    return res


@app.get("/api/agent/execution-matrix", summary="工艺×PLC 执行成功率矩阵")
async def execution_matrix(cycles: int = 5):
    """
    跑「6 类工艺 × 3 款 PLC」全矩阵，输出程序编译执行成功率。

    这是官方量化指标 8 的**直接取证接口**：
    「程序编译执行成功率 ≥95%」，达标线写在 `metric_threshold` 里。

    与 `check-conflicts`（静态冲突检测）的分工：
        静态校验 —— 程序写得对不对（格式、冲突、互锁）
        执行验证 —— 程序跑起来对不对（输出是否按预期动作）
    两者都过，才敢下发到现场设备。
    """
    from backend.app.services.ladder_runtime import run_matrix
    return run_matrix(cycles=max(1, min(cycles, 100)))


@app.post("/api/agent/check-conflicts", summary="检测逻辑冲突与IO冲突")
async def check_conflicts(req: AgentRunRequest):
    """
    单独跑逻辑冲突 + IO 端口冲突检测。

    用途：用户在页面上改了 IO 映射表后，可以立刻复查，
    不必重新走一遍完整生成流程。
    官方 2.2.1 要求的三类检测里，后两类由这个接口独立提供。
    """
    from backend.app.services.logic_validator import (
        LogicValidator,
        standard_io_map,
    )
    from backend.app.services.industrial_agent import LadderGenerator, agent

    parsed = agent._parse_with_keywords(req.text)
    if not parsed.get("ok"):
        return {"ok": False, "error": parsed.get("error", "解析失败")}

    checked = agent.validate(parsed["action"], parsed["params"])
    prog = LadderGenerator.generate(
        action=parsed["action"], params=checked["params"],
        plc=req.plc, robot=req.robot)
    io_alloc = standard_io_map(plc=req.plc, action=parsed["action"])

    result = LogicValidator.validate(
        prog["ladder"], io_alloc.items, plc=req.plc,
        action=parsed["action"], params=checked["params"])
    return {
        "ok": True,
        "ladder": prog["ladder"],
        "io_map": io_alloc.to_dict(),
        **result,
    }


@app.post("/api/agent/parse", summary="仅解析意图与参数")
def agent_parse(req: AgentRunRequest):
    """只做意图理解，不生成程序。用于展示解析准确率。

        【2026-10-22 改为同步 def】
        use_llm=True 时会同步等 GLM-4（urllib，timeout 8 秒），
        原来写在事件循环上会冻结整个后端。

    """
    from backend.app.services.industrial_agent import agent
    if req.use_llm == "auto":
        agent._spawn_parse_task(req.text)
        return agent._parse_with_keywords(req.text) | {"source": "keyword",
                                                        "ai_pending": True}
    if req.use_llm is True:
        got = agent._parse_with_llm(req.text)
        if got:
            return got
    return agent._parse_with_keywords(req.text) | {"source": "keyword",
                                                    "ai_pending": False}


@app.get("/api/agent/parse-result", summary="取后台解析结果")
async def agent_parse_result(q: str):
    """轮询取回后台大模型解析结果。"""
    from backend.app.services.industrial_agent import agent
    return agent.get_parse_result(q)


@app.post("/api/agent/validate", summary="仅做安全校验")
async def agent_validate(req: AgentRunRequest):
    """
    只做安全校验演示。

    答辩时用「速度 9999」这类越界输入演示拦截效果，
    证明我们有大模型输出不可信的安全防线。
    """
    from backend.app.services.industrial_agent import agent
    p = agent._parse_with_keywords(req.text)
    return agent.validate(p["action"], p["params"])


@app.get("/api/agent/stats", summary="智能体调用统计")
async def agent_stats():
    """返回解析/生成/拦截/校验通过率统计。"""
    from backend.app.services.industrial_agent import agent
    return agent.get_stats()


# ================= 多品牌程序生成 + 校验（validator 包）=================
class RenderValidateRequest(BaseModel):
    """多品牌程序生成并校验请求体。"""
    plc_brand: str = "mitsubishi_fx5u"      # PLC 型号 id（见 renderers/registry）
    robot_brand: str = "abb_irb2600"        # 机器人型号 id
    text: str = "搬运500g物料从工位A到工位B，高度提升15mm"
    payload_g: float = 500
    lift_mm: float = 15
    speed: float = 200


@app.get("/api/models", summary="品牌矩阵 + 指令覆盖数")
async def api_models():
    """
    返回所有支持的 PLC / 机器人型号，以及各校验器族的「指令覆盖数」。

    前端下拉框直接消费本接口，与 validator 注册表自动同步——
    新增一款型号只需在 renderers/registry.py 加一行，无需改前端。
    """
    from backend.app.renderers.registry import MODELS
    from backend.app.validator.registry import coverage

    cov = coverage()
    plc, robot = [], []
    for mid, m in MODELS.items():
        entry = {
            "id": mid,
            "name": m["name"],
            "family": m["family"],
            "coverage": cov.get(m["family"], 0),
        }
        (plc if m["category"] == "plc" else robot).append(entry)
    return {"plc": plc, "robot": robot, "coverage": cov}


@app.post("/api/agent/render-validate", summary="生成程序并做证据化校验")
async def agent_render_validate(req: RenderValidateRequest):
    """
    一条接口完成「渲染 + 校验」两件事，返回可直接渲染明细表的报告。

    对 (plc_brand, robot_brand) 这一组合：分别渲染 PLC 程序与机器人程序，
    各自交给对应品牌的校验器，返回结构化 Report（含 overall 与逐项 items）。
    前端据此渲染校验明细表，不再只显示「通过」两个字。
    """
    from backend.app.renderers.registry import (
        MODELS, render_model, build_ir_from_text)
    from backend.app.validator.registry import validate_code

    pm = MODELS.get(req.plc_brand)
    rm = MODELS.get(req.robot_brand)
    if not pm or not rm:
        return {"ok": False, "error": f"未知型号：plc={req.plc_brand} robot={req.robot_brand}"}

    # 【必须用带 action 的构造】原 _build_ir 不解析工艺动作，
    # IRProgram.action 永远停在默认 pick_place，于是本面板无论输入什么
    # 都只生成搬运程序 —— 正是「换命令主体不变」的另一个入口。
    ir = build_ir_from_text(req.text, pm["name"], rm["name"],
                            req.speed, req.payload_g, req.lift_mm)
    action = ir.action

    # 【2026-10-29 补：认不出就不要生成】
    # 原先这里不判 action 就往下渲染 —— 输入「今天天气真好」也会渲染出
    # 59 行 PLC 程序并报「校验通过 12/12」，等于把「关键词没匹配上」
    # 包装成「程序已验证」的假证据。与主链路 AgentPanel 的口径保持一致：
    # 认不出就如实说认不出，不产出任何程序。
    if not action or action == "unknown":
        return {
            "ok": False,
            "recognized": False,
            "action": "unknown",
            "action_name": "识别不到",
            "error": "未能识别到工艺动作，未生成任何程序。"
                     "支持：取件 / 放件 / 涂胶 / 点焊 / 移动 / 换刀。",
            "text": req.text,
        }

    # ---- PLC 端 ----
    pr = render_model(req.plc_brand, ir)
    if pr["family"] == "krl":       # PLC 不会是 KRL，防御性判断
        plc_rep = validate_code("krl", pr["code"], dat=pr["dat"])
    elif pr["family"] == "efort":
        plc_rep = validate_code("efort", pr["code"], lift_mm=int(round(req.lift_mm)))
    else:
        plc_rep = validate_code(pr["family"], pr["code"], action=action)

    # ---- 机器人端 ----
    rr = render_model(req.robot_brand, ir)
    if rr["family"] == "krl":
        rob_rep = validate_code("krl", rr["code"], dat=rr["dat"],
                                action=action, lift_mm=int(round(req.lift_mm)))
    elif rr["family"] == "efort":
        rob_rep = validate_code("efort", rr["code"], lift_mm=int(round(req.lift_mm)),
                                action=action)
    else:
        rob_rep = validate_code(rr["family"], rr["code"], action=action)

    from backend.app.renderers.plc_recipe import build_recipe, ACTION_CN
    recipe = build_recipe(action, params=dict(ir.params), lift_mm=req.lift_mm,
                          tool_id=ir.tool_id, speed=req.speed,
                          payload_g=req.payload_g, shape=ir.shape)

    return {
        "ok": True,
        # 解析出的工艺：前端据此显示「本次生成的是哪种工艺」
        "action": action,
        "action_name": ACTION_CN.get(action, action),
        "recipe": {
            "code": recipe.code,
            "name": recipe.name,
            "words": [{"name": w.name, "label": w.label,
                       "value": w.value, "unit": w.unit}
                      for w in recipe.words],
        },
        "plc": {
            "brand": req.plc_brand,
            "name": pm["name"],
            "code": pr["code"],
            "report": plc_rep.to_dict(),
        },
        "robot": {
            "brand": req.robot_brand,
            "name": rm["name"],
            "code": rr["code"],
            "dat": rr.get("dat"),
            "report": rob_rep.to_dict(),
        },
    }


# ================= 知识库与问答接口 =================

@app.get("/api/knowledge", summary="取知识库全部条目")
async def knowledge_list():
    """
    返回知识库全部条目与分类统计。

    官方指标「内置不少于 20 条专业知识条目」的自证：
    total 与 requirement 字段直接给出条数对比。
    """
    from backend.app.services.knowledge_base import knowledge_base
    return knowledge_base.get_all()


@app.post("/api/knowledge/ask", summary="知识库智能问答")
def knowledge_ask(req: AskRequest):
    """
    自然语言提问，返回答案 + 步骤图解 + 引用条目。

    【响应时间说明】实测同步响应约 0.1ms，远优于「≤3 秒」要求。
    原因是检索用关键词打分，答案直接来自知识库标准条目。

    大模型润色是**异步**的：接口先立即返回知识库答案，
    GLM-4 在后台生成更自然的表述，
    前端用 /api/knowledge/ai-result 轮询取回。

    这样设计的原因：实测 GLM-4 网络调用波动 0.4~7.9 秒，
    若同步等待则无法保证 ≤3 秒指标。
    

        【2026-10-22 改为同步 def】
        知识库问答内部会调 GLM-4（同步 urllib，timeout 8 秒）。
        原来写在事件循环上，实测请求耗时 1628ms 期间
        并发探测被阻塞到 1536ms（基线 2.6ms）——整个后端冻结。
        改为同步 def 后由线程池承载。

    """
    from backend.app.services.knowledge_base import knowledge_base
    return knowledge_base.ask(req.text, use_llm=req.use_llm)


@app.get("/api/knowledge/ai-result", summary="取异步 AI 答案")
async def knowledge_ai_result(q: str):
    """
    轮询取回后台生成的 AI 答案。

    返回 {ready: false} 表示还没生成好，前端继续轮询即可。
    """
    from backend.app.services.knowledge_base import knowledge_base
    return knowledge_base.get_ai_result(q)


@app.get("/api/knowledge/stats", summary="取知识库统计")
async def knowledge_stats():
    """返回知识库统计：条目数、分类分布、提问次数、命中率。"""
    from backend.app.services.knowledge_base import knowledge_base
    return knowledge_base.get_stats()


# ================= 数据存储接口 =================

@app.get("/api/storage/stats", summary="取存储统计")
def storage_stats(fresh: bool = False):
    """
    返回数据库存储统计。

    参数 fresh：true 时强制重算（绕过 30 秒缓存），用于答辩现场取精确值。

    官方指标「数据本地存储时长 ≥7 天」的自证：
    retention_days  是配置的保留天数（7）
    actual_span_days 是实际已存数据跨度（不足7 天时会小于 7）
    
        【2026-10-22 改为同步 def：消除事件循环冻结】
        get_stats() 内部对 samples 表做 COUNT(*) 与 GROUP BY，
        跑满 7 天（60 万行）时是**全表扫描**（alarm_worst 列无索引），
        实测单次 168ms。这段同步 SQLite 调用原本跑在事件循环上，
        期间所有请求（含 WebSocket 推送）全部排队。
        改成同步 def 后由线程池承载，事件循环不被占住。

    【2026-10-23 新增 fresh 出口 —— review P3】
    原来 refresh_stats() 与 fresh=True 都只在内部/测试里用，
    没有任何 HTTP 入口能触达它们 ——
    答辩时评委问「现在库里到底多少条？」只能给一个 30 秒前的数字。

    现在 `?fresh=true` 可以强制重算并当场返回精确值。
    默认仍走缓存（页面每2 秒轮询，不能每次都全表扫描）。

    用法：
        /api/storage/stats              → 缓存值（快，页面用这个）
        /api/storage/stats?fresh=true   → 精确值（慢，答辩取证用这个）

    【2026-10-28 限流 —— review】
    `?fresh=true` 是**匿名 GET**（鉴权规则按「是否会改变硬件/配置状态」
    划分，GET 全部开放），而每次 fresh 都做**全表扫描**
    （实测 168ms @60 万行）⇒ 局域网里任何人都能反复调用，
    持续在磁盘上制造扫描压力。

    现在加了限流（`FRESH_MIN_INTERVAL`，默认 5 秒）：
      · 最小间隔内的重复调用 → 返回缓存，不再扫描
      · 正在扫描中时再来 → 返回缓存（单飞，不排队）
    答辩现场连问几次「现在多少条」都能拿到精确值，
    而高频调用被压到每 5 秒最多一次全表扫描。

    返回里的 `stats_scan_ok` 标明统计扫描是否成功 ——
    数据库故障时它为 False，且 `total_records` 为 null
    （**不是 0**）：区分「库里真的没数据」与「查不出来」。
    """
    from backend.app.services.storage import storage
    if fresh:
        # 【2026-10-28 限流 —— review】
        # 走**限流版**：最小间隔内的重复调用不再触发全表扫描。
        # 限流放在出口层而不是服务层 —— 因为要防的是
        # 「局域网匿名调用方反复触发全表扫描」（传输层问题），
        # 而 `get_stats(fresh=True)` 的语义必须保持「强制重算」。
        stats, was_fresh = storage.try_fresh_stats()
        # 明确告诉调用方这次是不是真的重算了 ——
        # 避免前端/评委把「被限流的缓存值」误读成「精确值」。
        stats["stats_fresh_applied"] = was_fresh
        return stats
    return storage.get_stats(fresh=False)


@app.get("/api/trend", summary="历史数据趋势分析")
def trend(hours: int = 6, predict_minutes: int = 30,
                limit: int = 2000):
    """
    对历史数据做趋势分析并预测未来值。

    对应官方 2.2.4 之2②「支持历史数据的趋势分析」。
    CSV 导出由 /api/export/csv 提供，趋势分析是这一条要求的另一半。

    **和报警的区别**：报警是「已经出事了」，趋势分析是「快出事了」。
    温度 60℃ 不报警，但若每小时升 5℃，再 1 小时就到 65℃——
    不预测就只能等设备真过热才反应。

    参数：
        hours           取多少小时的历史数据（默认 6 小时）
        predict_minutes 预测未来多少分钟（默认 30）
    
        【2026-10-22 改为同步 def：消除事件循环冻结】
        趋势分析要先从 SQLite 取历史数据（同步查询，实测 130ms），
        原本跑在事件循环上。

    """
    from backend.app.services.storage import storage
    from backend.app.services.trend_analyzer import analyze_all

    data = storage.query(hours=hours, limit=limit)
    points = data["points"]
    if len(points) < 2:
        return {"ok": False,
                "error": f"历史数据不足（仅 {len(points)} 个点），"
                          f"请稍后再试或缩短查询时间窗"}

    # 从实际数据推断采样间隔，不靠猜
    interval = max(points[-1]["ts"] - points[-2]["ts"], 1.0)

    result = analyze_all(points, interval_s=interval,
                         predict_minutes=predict_minutes)
    result["query"] = {
        "hours": hours,
        "points": len(points),
        "interval_s": round(interval, 1),
        "cost_ms": data.get("elapsed_ms"),
    }
    return result


@app.get("/api/trend/methods", summary="趋势分析方法说明")
async def trend_methods():
    """
    列出所用的趋势分析方法与阈值。

    答辩用：说明不是「随便画条线」，而是每种方法都有明确的适用场景。
    """
    from backend.app.services.trend_analyzer import describe_methods
    return describe_methods()


@app.get("/api/history", summary="查询历史数据")
def history(hours: int = 24, limit: int = 3000):
    """
    查询历史采样数据，用于画趋势曲线。

    参数：
        hours：回溯小时数。常用 1 / 24 / 168（7 天）
        limit：最多返回点数，超出自动均匀抽稀

    返回里带 elapsed_ms，用于向评委证明「历史查询 ≤2 秒」。
    
        【2026-10-22 改为同步 def：消除事件循环冻结】
        storage.query() 是同步 SQLite 调用（实测 290ms），
        原本跑在事件循环上，期间所有请求与 WebSocket 推送全部排队。

    """
    from backend.app.services.storage import storage
    return storage.query(hours=hours, limit=limit)


@app.get("/api/export/csv", summary="导出 CSV")
def export_csv(hours: int = 24):
    """
    导出历史数据为 CSV 文件。

    响应带 UTF-8 BOM 头，Excel 直接双击打开不会乱码。
    
        【2026-10-22 改为同步 def：消除事件循环冻结】
        export_csv() 最多物化 10 万行到内存（实测 102ms），
        且该端点无鉴权（GET + 不在写操作白名单里），
        局域网内可被反复调用——放在事件循环上风险更高。

    """
    from backend.app.services.storage import storage
    text = storage.export_csv(hours=hours)
    filename = f"samples_{hours}h.csv"
    # 用 attachment 让浏览器直接下载而不是内嵌显示
    return Response(
        content=text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ================= 故障诊断与报警接口 =================

@app.get("/api/alarms", summary="取当前报警状态")
async def alarms():
    """
    返回当前三级报警状态。

    前端报警面板用它渲染：
      worst      当前最高级别（NORMAL/HINT/WARNING/CRITICAL）
      active_count活动报警数量
      alarms[]   每条报警含颜色、说明、传感器快照、处置指引
      levels{}三级报警的颜色与报警方式定义
    """
    from backend.app.services.diagnostics import diagnostics
    return diagnostics.get_status()


@app.get("/api/alarms/history", summary="取报警历史记录")
async def alarm_history(limit: int = 50):
    """
    返回历史报警记录，最新的在前。

    每条记录含起止时间、持续时长、当时的参数快照与处置指引。
    答辩时可用来回放「上午 10:23 发生过什么」。
    """
    from backend.app.services.diagnostics import diagnostics
    return {"items": diagnostics.get_history(limit=limit),
            "total": len(diagnostics.get_history(limit=9999))}


@app.get("/api/diagnostics/rules", summary="取诊断规则表")
async def diag_rules():
    """
    返回诊断算法与阈值表。

    页面「诊断规则」面板用它动态渲染，
    证明我们实装了 4 类诊断算法（官方底线是 2 类）。
    """
    from backend.app.services.diagnostics import diagnostics
    return diagnostics.get_rules()


@app.get("/api/diagnostics/metrics", summary="取报警指标实测数据")
async def diag_metrics():
    """返回官方要求的四项报警指标的实测值，供答辩取证。"""
    from backend.app.services.diagnostics import diagnostics
    return diagnostics.get_metrics()


@app.post("/api/alarms/reset", summary="清空报警历史（演示前重置）")
async def alarm_reset():
    """清空历史记录与计数。演示前调用，避免旧记录干扰现场展示。"""
    from backend.app.services.diagnostics import diagnostics
    diagnostics.clear_history()
    return {"ok": True}


@app.post("/api/diagnostics/simulate", summary="注入模拟故障（演示用）")
async def diag_simulate(req: FaultSimulateRequest):
    """
    注入一次模拟故障，用于答辩现场演示与验收测试。

    官方要求「故障识别率 >=90%」，这个接口让我们能在不拆设备、
    不拔网线的前提下，稳定复现各类故障，确保现场演示 100% 成功。

    示例：
      POST /api/diagnostics/simulate {"fault": "overheat"}
    """
    from backend.app.services.diagnostics import diagnostics
    return diagnostics.inject_fault(req.fault)


# ================= HTTP 指令接口 =================

#: 搬运命令码（Sim IPT 侧约定；见 integration/contract.py COMMAND_CODES）
CMD_PICK_PLACE = 4001


def _do_pick_place(payload: int = 0,
                   command_code: int = CMD_PICK_PLACE) -> dict:
    """
    下发搬运命令，并等孪生侧回传反馈。

    ★ 这是「平台 → 孪生」闭环的**平台侧入口**：
      网页按钮 / 中文口令 → 本函数 → 命令握手协议
      → Sim IPT 脚本执行搬运 → 写反馈码 HR204 → 本函数轮询到 → 返回

    【与 Sim IPT 脚本 v14 的协议对齐】
      写 HR200 命令码（**不清零**）→ 写 HR202 附加值 → 拉高 Coil5
      → 轮询 HR204 直到 == 命令码 → 复位 Coil5
    ⇒ 平台只写一次命令码，孪生侧每次点【启动】都能重复执行。

    【为什么不在这里直接调 send_command 的同步版】
    `send_command` 是同步函数，会**阻塞事件循环**（轮询反馈最长几十秒）
    ⇒ 放到线程里跑，HTTP 立即返回「已受理」，
      真正的结果由 /api/twin/pickplace/status 或日志给出。

    【2026-10-31 rebase 修正 —— 改为同步函数】
    原来本函数是 `async def`，内部只 `await asyncio.sleep(1.2)`
    让后台线程把命令写出去。
    但本 PR 已把调用它的 `command` 端点改成**同步 def**
    （那个端点含阻塞调用，async def 会冻结事件循环）。
    同步函数里不能 await ⇒ 这里改成 `time.sleep(1.2)`。

    为什么这样是安全的：本函数的**阻塞部分已经在后台线程里**
    （`command_channel.send_command` 跑在 `_run` 线程中），
    主流程唯一要等的就是「给命令写出去的时间」——
    那 1.2 秒无论用 asyncio.sleep 还是 time.sleep 都是**纯粹等待**，
    不占用任何需要并发处理的事件循环资源。
    而它在异步版里等待时，主协程是让出控制权的，
    改成 time.sleep 后会占住当前线程 ——
    但当前线程是 FastAPI 为这个同步端点分配的**工作线程**（非事件循环线程），
    所以不会冻结事件循环。

    ⇒ 结论：改成同步后，事件循环照常处理其它请求，
      而这个端点依然不阻塞事件循环（这正是本 PR 的目的）。
    """
    from backend.app.integration import command_channel
    from backend.app.device.modbus_client import device_client

    if not device_client.connected:
        return {"ok": False, "error": "设备未连接，无法下发命令"}

    # 【2026-10-31 rebase 修正】原来这里取 `asyncio.get_running_loop()`
    # （赋值给 loop 却从未使用）—— 改成同步函数后没有运行中的事件循环，
    # 这行会直接抛 RuntimeError。删掉即可（变量本来就没被用到）。
    result_holder: Dict[str, Any] = {}

    def _run():
        try:
            res = command_channel.send_command(
                device_client, command_code, int(payload or 0))
            result_holder["res"] = res.to_dict()
        except Exception as exc:  # noqa: BLE001
            result_holder["res"] = {
                "ok": False, "command_code": command_code,
                "error": f"{type(exc).__name__}: {exc}",
            }

    # 后台线程跑握手（不阻塞事件循环）
    th = threading.Thread(target=_run, daemon=True)
    th.start()
    # 给一点时间让命令真正写出去（写命令码+附加值+拉触发位约 1 秒）
    #
    # 【2026-10-31 rebase 修正 —— await asyncio.sleep(1.2) → time.sleep(1.2)】
    #   原本这里是 `await asyncio.sleep(1.2)`，因为本函数是 `async def`。
    #   但调用方 `/api/command` 是**同步 def**（本 PR 把它从 async 改成 sync，
    #   因为它会走 Modbus 同步写线圈、异常时要耗满 3 秒 TIMEOUT，
    #   不能占住事件循环）⇒ 同步函数里 await 是**语法错误**。
    #
    #   为什么可以用 time.sleep：
    #   真正的握手已经在**后台线程**里跑了（`th = threading.Thread(...)`），
    #   这里等的 1.2 秒只是「给命令写出去的时间」——
    #   同步端点本来就跑在 FastAPI 的线程池里，sleep 不影响事件循环。
    time.sleep(1.2)
    return {
        "ok": True,
        "accepted": True,
        "command_code": command_code,
        "payload": int(payload or 0),
        "note": ("命令已下发；孪生侧需在 Sim IPT 里点【启动】执行。"
                 "反馈码 HR204 会在执行完成后写入。"),
        "result": result_holder.get("res"),
    }


@app.get("/api/twin/pickplace/status", summary="查询孪生搬运状态")
async def twin_pickplace_status():
    """
    读孪生命令通道的四个寄存器，供前端显示「命令 / 反馈 / 完成 / 触发」。

    ★【2026-10-27 21:10 新增】现场演示时，前端要能看到
      「命令码 → 反馈码 → 完成码」三个值的变化，
      才能直观证明「平台下发 → 孪生执行 → 反馈回传」是通的。
    """
    from backend.app.device.modbus_client import device_client
    from backend.app.integration import contract

    def _rd(addr: int) -> Optional[int]:
        try:
            return int(device_client.read_register(addr))
        except Exception:
            return None

    def _coil() -> Optional[bool]:
        try:
            return bool(device_client.read_coil(contract.COIL_CMD_EXECUTING))
        except Exception:
            return None

    code = _rd(contract.HR_CMD_CODE)
    fb = _rd(contract.HR_CMD_FEEDBACK)
    done = _rd(contract.HR_CMD_DONE)
    trig = _coil()
    return {
        "ok": True,
        "connected": bool(device_client.connected),
        "command_code": code,
        "feedback": fb,
        "done": done,
        "executing": trig,
        # 有命令但还没反馈 ⇒ 孪生侧尚未执行（需要在 Sim IPT 点【启动】）
        "pending": bool(code) and (fb != code),
        "matched": bool(code) and (fb == code),
    }


@app.post("/api/command", summary="下发控制指令")
def command(req: CommandRequest):
    """
    下发控制指令。

    支持的 action：
        robot_on       启动机器人
        robot_off      停止机器人
        gripper_close  夹爪闭合
        gripper_open   夹爪张开
        pick_place     **下发搬运命令**（走孪生命令握手协议）

    返回里带 elapsed_ms，用于向评委证明「指令下发 <=100ms」。
    

        【2026-10-22 改为同步 def】
        下发控制指令最终走到 Modbus 同步写线圈，
        设备无响应时耗满 config.TIMEOUT（3 秒）占住事件循环。
        这条路径是赛题「指令下发 ≤100ms」的关键路径，
        正常时 0.5ms，但异常时不能连带冻结整个后端。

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
        if req.action == "pick_place":
            # ★★ 搬运命令：走孪生侧的命令握手协议
            #   （写命令码 → 写附加值 → 拉高触发位 → 轮询反馈 → 复位）
            #   与 Sim IPT 脚本 v15 的协议一致（命令码 HR200 不清零，
            #   孪生侧用完成码 HR206 判断是否重复执行）。
            return _do_pick_place(req.value)
        if req.action == "grasp_only":
            # ★ 只抓取（不搬走）—— 用户 2026-10-27 21:14 明确要求
            return _do_pick_place(req.value, command_code=4003)
        if req.action == "release_only":
            # ★ 只放下
            return _do_pick_place(req.value, command_code=4004)
        if req.action == "go_home":
            # ★ 回原点
            return _do_pick_place(req.value, command_code=4002)
        return {"ok": False, "error": f"未知指令: {req.action}"}
    except ModbusError as e:
        return {"ok": False, "error": str(e)}


@app.post("/api/speak", summary="中文口令解析与执行")
def speak(req: SpeakRequest):
    """
    接收一句中文口令，解析成设备动作并执行。

    这是「自然语言交互」的入口：
      说「把机器人停下来」 → 等价于点击「停止机器人」按钮
      说「夹爪夹紧」        → 等价于点击「夹爪闭合」按钮
      说「现在什么情况」    → 只读状态，不动作

    识别不出来时不会瞎猜，而是返回可用说法，避免现场误操作。
    
        【2026-10-22 改为同步 def：消除事件循环冻结】
        原来这里是 async def，而内部 parse_chinese → command_parser 会走
        **同步阻塞**的 urllib 请求（GLM-4，timeout 8s）。
        async def 意味着 FastAPI 不会把它卸载到线程池，
        于是这次 HTTP 请求把整个事件循环占住——
        期间所有其他请求（含 WebSocket 推送）全部排队等待。

        实测（修复前）：
            POST /api/speak 耗时 1544ms 期间，
            并发探测 /api/health 最差被阻塞到 1536ms
            （基线仅 2.6ms）——整个后端冻结。

        改成同步 def 后，FastAPI 自动把整个函数丢到线程池执行，
        事件循环只负责收发，不被业务逻辑占住。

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

    【Step53鉴权注入】
    后端把本次启动的 token 注入页面，页面 fetch 拦截器自动带上，
    因此**操作员无需手动输入任何 token**，演示流程零摩擦。
    这是「本机绑定」之外的第二层保险：
    本机请求本来就被放行，token 只在非本机访问时才起作用。
    """
    from backend.app.api.page import PAGE_HTML
    html = PAGE_HTML
    if not is_auth_disabled():
        token = get_session_token()
        # 注入到 <head> 末尾，页面加载时 window.__AUTH_TOKEN__ 即可用
        inject = (f"<script>window.__AUTH_TOKEN__={token!r};"
                  f"window.__AUTH_REQUIRED__=false;</script>")
        html = html.replace("</head>", inject + "\n</head>", 1)
    else:
        html = html.replace(
            "</head>",
            "<script>window.__AUTH_TOKEN__=null;"
            "window.__AUTH_REQUIRED__=false;</script>\n</head>", 1)
    return html


@app.get("/api/auth/status", summary="鉴权状态")
async def auth_status():
    """
    返回鉴权配置（**不含 token 本身**，避免被日志或截图泄露）。
    页面用它提示用户当前是否处于「无鉴权」的危险状态。
    """
    return describe_auth()


# ================= 运动学参数与轨迹优化 =================

@app.get("/api/kinematics/models", summary="机器人运动学参数库")
async def kinematics_models():
    """
    返回全部已登记型号的运动学约束。

    每台含：关节范围、速度/加速度上限、构型分类、负载/臂展/重复精度。
    这些是轨迹优化与安全校验的硬约束来源。

    【与 agent/capabilities 的分工】
    capabilities 讲「支持哪些型号、用什么指令风格」；
    本接口讲「这些型号的物理约束是什么」。
    一个面向代码生成，一个面向运动安全。
    """
    from backend.app.services import kinematics
    return kinematics.describe()


@app.get("/api/kinematics/model", summary="单个型号的运动学约束")
async def kinematics_model(model_key: str):
    """按型号取运动学约束；未登记时返回明确错误，不返回空对象。"""
    from backend.app.services import kinematics
    kin = kinematics.get(model_key)
    if kin is None:
        return {"ok": False,
                "error": f"未登记的机器人型号：{model_key}",
                "available": kinematics.available_models()}
    return {"ok": True, "model": kin.to_dict()}


class SceneRangesRequest(BaseModel):
    """场景级关节范围注入请求体。"""
    model_key: str
    ranges: list[list[float]]   # [[min,max], ...] 每个关节一项


@app.post("/api/kinematics/scene-ranges", summary="注入场景级关节范围")
async def set_scene_ranges(req: SceneRangesRequest):
    """
    注入孪生场景的实测关节范围，覆盖默认（规格书）值。

    【为什么需要这个接口】
    孪生软件的机器人库是按场景组织关节范围的 —— 同一台 IRB120
    在不同工装、不同安装方式下可用范围本就不同。默认值是保守初值，
    现场导入场景后应注入实测范围，避免把保守值当真实约束用。

    范围个数与轴数不一致会拒绝：静默错位比报错危险得多。
    """
    from backend.app.services import kinematics
    try:
        ok = kinematics.set_scene_ranges(
            req.model_key, [(float(lo), float(hi)) for lo, hi in req.ranges])
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if not ok:
        return {"ok": False,
                "error": f"未登记的机器人型号：{req.model_key}",
                "available": kinematics.available_models()}
    return {"ok": True, "model": kinematics.get(req.model_key).to_dict()}


class TrajectoryRequest(BaseModel):
    """轨迹优化请求体。"""
    points: list[list[float]]   # [[a1..a6], ...] 路径点序列
    # 默认用 IRB 2600-12/1.85 —— 这是我们虚拟产线里实际运行的那台机器人
    # （Sim IPT 场景 产线搭建2.hemz 里 36 个节点都是这个前缀）。
    # 用 IRB 120 的限位去判它的轨迹会出错：A3 范围方向都相反
    # （IRB120 是 -70~200°，IRB2600 是 -180~+75°）。
    model_key: str = "abb_irb2600_12_185"
    interval_s: float = 1.0     # 相邻点间隔（秒），用于速度估算


@app.get("/api/agent/optimize-methods", summary="轨迹优化方法说明")
async def optimize_methods():
    """
    列出轨迹优化涵盖的检查项与阈值。

    答辩用：说明不是「做了个优化」而是每类优化都有明确判据与阈值。
    """
    from backend.app.services import trajectory
    return trajectory.describe()


@app.post("/api/agent/optimize-trajectory", summary="轨迹优化")
async def optimize_trajectory(req: TrajectoryRequest):
    """
    对一条关节轨迹做完整优化。

    补齐赛题 2.2.1「程序自动校验与优化」第②条的运动层面要求：
    自动规避奇异点与碰撞风险，缩短无效运动路径。

    返回优化后的轨迹、全部问题记录、统计数据（含行程缩短量）。

    【为什么超速只告警不改轨迹】
    降速会改变现场节拍，那是工艺决策不是算法决策。
    程序负责指出「这段机器人跟不上」，由现场决定降速还是加分点。
    """
    from backend.app.services import trajectory
    result = trajectory.optimize_trajectory(
        req.points, req.model_key, interval_s=req.interval_s)
    payload = result.to_dict()
    if not result.ok:
        payload["available"] = None
        from backend.app.services import kinematics
        payload["available"] = kinematics.available_models()
    return payload


# ================= 一致性验证（决赛取证）=================

@app.get("/api/consistency/methods", summary="一致性验证方法说明")
async def consistency_methods():
    """
    说明一致性验证怎么做、为什么这样做。

    决赛要求原文是「验证虚拟仿真与实体控制逻辑的一致性」。
    本接口与 /api/consistency/verify 一起构成这个要求的答卷。
    """
    from backend.app.integration import consistency
    return consistency.describe()


@app.post("/api/consistency/verify", summary="执行一致性验证")
def consistency_verify():
    """
    执行写后读回的一致性验证。

    方法：向每个可写信号写入已知探测值 → 立即读回 → 比对 → 恢复原值。
    这比被动只读更强：只读只能证明「有数据」，写后读回才能证明
    「字节序与地址映射没有错位」。

    【安全性】
      1. 只碰契约里 direction=platform_write 的信号；
      2. 探测值是安全量级，不触发机器人动作；
      3. 每项验证完立即恢复原值，恢复失败会在结果里明确报告
         （restored=false），不会静默留下探测值。
    

        【2026-10-22 改为同步 def】
        写后读回一致性验证会做多次 Modbus 往返（含故意写错再恢复），
        是同步 socket 操作。改为同步 def 后由线程池承载。

    """
    from backend.app.integration import consistency
    return consistency.verify_roundtrip(device_client)


@app.get("/api/consistency/report", summary="一致性验证报告")
def consistency_report():
    """
    生成完整的一致性验证报告（含结论摘要），可直接作为答辩证据。

    报告含三部分：
      link             链路是否在线、契约信号探测结果
      static_checks    静态字段比对（契约声明的信号是否都能读到）
      roundtrip_checks 写后读回数值比对

    【2026-10-23 改为同步 def —— review P2】
    上一版同步化只做了一半，这个端点漏了。
    build_report 内部会调 verify_roundtrip(client)，
    对多个信号做**写后读回**——那是十几次 Modbus 同步往返
    （设备不可达时每次都耗满 config.TIMEOUT）。
    写在事件循环上会让整个后端连续冻结数秒。
    """
    from backend.app.integration import consistency
    return consistency.build_report(device_client)


# ================= 孪生软件安装位置 =================

@app.get("/api/integration/install", summary="孪生软件安装位置")
def install_location():
    """
    定位 Sim IPT 的安装位置，并说明命中的发现策略。

    【为什么不写死路径】
    每台机器的安装位置不同（默认在 Program Files，也可能在
    自定义盘符或绿色解压版）。写死路径等于换机器即失败，
    且报错看不出是路径问题。这里按四级策略现场发现：
    环境变量 → 注册表 → 常见路径 → 浅层扫描。
    

        【2026-10-22 改为同步 def】
        Sim IPT 安装位置发现含**全盘浅层扫描**（深度 ≤4），
        最坏要遍历整块磁盘，耗时可达数秒。
        改为同步 def 后由线程池承载。

    """
    from backend.app.integration import installation
    return {
        **installation.find_install_root(allow_deep_scan=False).to_dict(),
        "strategies": installation.describe_discovery(),
    }
