# -*- coding: utf-8 -*-
# ==============================================================================
# AIPLC 虚拟产线 · 闭环搬运脚本
# ==============================================================================
# 【它做什么】
#   在 Sim IPT 进程内轮询 Modbus 命令通道，收到「搬运取件」命令后：
#     1. 机器人移动到工件位置
#     2. 抓取工件（改父节点 = 模拟抓取）
#     3. 移动到工位
#     4. 放下工件
#     5. 回写反馈码（与命令码一致才算执行成功）
#   全程走 Modbus TCP，不依赖 Sim IPT 的信号 API。
#
# 【为什么自己写 Modbus 客户端】
#   官方脚本用 getModbus()/setModbus()，但这两个函数在本机不存在
#   （HedraSim.dll 缺失，import 就崩），所以反馈码恒为 0。
#   脚本跑在 Sim IPT 进程内（IronPython 2.7），装不了现代 pymodbus，
#   于是用原生 socket 手写 Modbus TCP —— 见 mbmini.py。
#
# 【为什么用 Lab3dCore 而不是 rj】
#   rj 同样是 HedraSim 提供的，本机不可用。
#   Lab3dCore 提供了等价的公开 API：
#     mgr.GetJointsValue() / SetJointsValue()   读写六关节
#     workpiece.SetParent(toolPart)              挂接 = 抓取
#
# 【Python 2 语法】内嵌解释器是 2.7：print 是语句，except X, e
# ==============================================================================

import clr
import sys
import time

# 让同目录的 mbmini.py 可被 import（IronPython 的 sys.path 不含脚本目录）
sys.path.insert(0, r'D:\机器人大赛\Sim IPT\Sim IPT\PyCommand')

import mbmini

result = ["OK", None, "None"]
OUT = 'D:\机器人大赛\pickplace_log.txt'

# ------------------------------------------------------------------ 配置
MODBUS_HOST = '127.0.0.1'
MODBUS_PORT = 1502
MODBUS_UNIT = 1

HR_CMD_CODE = 200        # 命令码
HR_CMD_PAYLOAD = 202     # 命令附加值
HR_CMD_FEEDBACK = 204    # 命令反馈
COIL_CMD_EXECUTING = 5   # 命令执行中（上升沿触发）

CMD_PICK_PLACE = 4001    # 搬运取件
CMD_GO_HOME = 4002       # 回原点

ROBOT_NAME = 'IRB 2600-12/1.85'
WORKPIECE_NAME = 'Cuboid_1'
STATION_NAME = '工作台'

POLL_INTERVAL = 0.2      # 命令轮询间隔（秒）
MOVE_SETTLE = 1.2        # 每次运动后等待时间（秒）

# 关节关键帧（度，A1..A6）。数值需按实际工位标定：
# 明天用「在Sim IPT 里摆好姿态 → 读回 JointValue」的方式标定真实值。
PICK_JOINTS = [0.0, -20.0, 30.0, 0.0, 60.0, 0.0]     # 伸到工件
LIFT_JOINTS = [0.0, -10.0, 20.0, 0.0, 50.0, 0.0]     # 抬起
PLACE_JOINTS = [40.0, -15.0, 25.0, 0.0, 55.0, 0.0]   # 移到工位
HOME_JOINTS = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]          # 原位


# ------------------------------------------------------------------ 日志
_LOG = []


def log(msg):
    """同时写文件与控制台。"""
    try:
        _LOG.append(msg)
    except Exception:
        pass
    try:
        print msg
    except Exception:
        pass


def flush_log():
    """日志落盘。逐行编码，遇中文不让整体失败。"""
    try:
        f = open(OUT, 'w')
        for line in _LOG:
            try:
                f.write(line.encode('utf-8') + '\n')
            except Exception:
                f.write('(skip)\n')
        f.close()
    except Exception:
        pass


# ------------------------------------------------------------------ 场景访问
def get_scene():
    """返回 (World, ObjectSet)。"""
    clr.AddReferenceByPartialName('Lab3dCore')
    import Lab3dCore
    world = Lab3dCore.Lab3dPart.World.CurrentWorld
    return world, world.GetObjectSet()


def get_robot_manager(oset):
    """
    从机器人 part 的 ActionList 里取 RobotManager 实例。

    不能用 Lab3dCore.Lab3dFunction.GetAllRobotManagerParts ——
    那是「功能类」不是方法，直接调用报 has no attribute。
    """
    robot = oset.FindPartByName(ROBOT_NAME)
    if robot is None:
        log('!! 找不到机器人 %s' % ROBOT_NAME)
        return None, None
    for i in range(len(robot.ActionList)):
        act = robot.ActionList[i]
        try:
            if act.ActionType == 'RobotManager':
                return robot, act
        except Exception:
            pass
    log('!! 机器人上没有 RobotManager 动作')
    return robot, None


def find_tool_part(mgr):
    """找工具坐标系（抓取时工件要挂到它下面）。"""
    try:
        lst = mgr.ToolFrameList
        if len(lst) > 0:
            return lst[0]
    except Exception, e:
        log('ToolFrameList err: %s' % e)
    return None


# ------------------------------------------------------------------ 运动
def move_to_joint(mgr, joints, label):
    """写关节角 + 等待稳定 + 读回校验。"""
    log('[motion] %s -> %s' % (label, list(joints)))
    try:
        mgr.SetJointsValue(joints)
    except Exception, e:
        log('  SetJointsValue err: %s' % e)
        return False
    time.sleep(MOVE_SETTLE)
    try:
        log('  当前关节 %s' % list(mgr.GetJointsValue()))
    except Exception, e:
        log('  GetJointsValue err: %s' % e)
    return True


def grab(wp, tool):
    """抓取：把工件父节点改成工具坐标系。"""
    if wp is None or tool is None:
        log('  grab 缺对象')
        return False
    try:
        old = wp.Parent
        wp.SetParent(tool)
        log('  grab: %s parent %s -> %s'
            % (wp.PartName,
               old.PartName if old is not None else 'None',
               tool.PartName))
        return True
    except Exception, e:
        log('  grab err: %s' % e)
        return False


def release(wp, parent):
    """放下：把工件父节点改回原父节点。"""
    if wp is None or parent is None:
        log('  release 缺对象')
        return False
    try:
        wp.SetParent(parent)
        log('  release: %s parent -> %s' % (wp.PartName, parent.PartName))
        return True
    except Exception, e:
        log('  release err: %s' % e)
        return False


# ------------------------------------------------------------------ 主流程
def main():
    log('=== AIPLC 搬运脚本启动 %s ===' % time.strftime('%H:%M:%S'))
    try:
        world, oset = get_scene()
        log('场景就绪')
    except Exception, e:
        log('!! 场景访问失败: %s' % e)
        flush_log()
        result[0] = 'FAIL scene: %s' % e
        return

    robot, mgr = get_robot_manager(oset)
    if mgr is None:
        flush_log()
        result[0] = 'FAIL no RobotManager'
        return
    log('RobotManager 就绪')

    try:
        log('初始关节 %s' % list(mgr.GetJointsValue()))
    except Exception, e:
        log('GetJointsValue err: %s' % e)

    wp = oset.FindPartByName(WORKPIECE_NAME)
    station = oset.FindPartByName(STATION_NAME)
    tool = find_tool_part(mgr)
    log('工件=%s 工位=%s 工具=%s'
        % (wp.PartName if wp is not None else None,
           station.PartName if station is not None else None,
           tool.PartName if tool is not None else None))
    if wp is None or station is None:
        log('!! 缺工件或工位')
        flush_log()
        result[0] = 'FAIL no workpiece'
        return
    orig_parent = wp.Parent
    log('工件原父节点=%s'
        % (orig_parent.PartName if orig_parent is not None else 'None'))

    try:
        mb = mbmini.ModbusClient(MODBUS_HOST, MODBUS_PORT, MODBUS_UNIT)
        log('Modbus 已连接 %s:%d#%d'
            % (MODBUS_HOST, MODBUS_PORT, MODBUS_UNIT))
    except Exception, e:
        log('!! Modbus 连接失败: %s' % e)
        flush_log()
        result[0] = 'FAIL modbus: %s' % e
        return

    last_trigger = False
    log('进入命令轮询循环...')
    flush_log()

    while True:
        try:
            regs = mb.read_hr(HR_CMD_CODE, 6)
            code = regs[0]
            trigger = mb.read_coil(COIL_CMD_EXECUTING)
        except Exception, e:
            log('!! 轮询异常: %s' % e)
            time.sleep(1.0)
            try:
                mb = mbmini.ModbusClient(MODBUS_HOST, MODBUS_PORT, MODBUS_UNIT)
            except Exception:
                pass
            continue

        # 上升沿 = 新命令
        if trigger and (not last_trigger) and code != 0:
            log('')
            log('>>> 收到命令码 %d' % code)
            ok = False
            try:
                if code == CMD_PICK_PLACE:
                    move_to_joint(mgr, PICK_JOINTS, '移动到工件')
                    grab(wp, tool)
                    move_to_joint(mgr, LIFT_JOINTS, '抬起')
                    move_to_joint(mgr, PLACE_JOINTS, '移动到工位')
                    release(wp, orig_parent)
                    move_to_joint(mgr, HOME_JOINTS, '返回原位')
                    ok = True
                elif code == CMD_GO_HOME:
                    move_to_joint(mgr, HOME_JOINTS, '回原点')
                    ok = True
                else:
                    log('  未知命令码 %d，仅回写反馈' % code)
            except Exception, e:
                log('  执行异常: %s' % e)

            try:
                mb.write_hr(HR_CMD_FEEDBACK, code if ok else 0)
                log('  反馈码 <- %d' % (code if ok else 0))
            except Exception, e:
                log('  反馈码写入失败: %s' % e)

            try:
                mb.write_coil(COIL_CMD_EXECUTING, False)
            except Exception, e:
                log('  复位失败: %s' % e)

            flush_log()
            result[0] = 'done cmd=%d ok=%s' % (code, ok)

        last_trigger = trigger
        time.sleep(POLL_INTERVAL)


try:
    main()
except Exception, e:
    log('!! 致命异常: %s' % e)
    flush_log()
    result[0] = 'FATAL: %s' % e
