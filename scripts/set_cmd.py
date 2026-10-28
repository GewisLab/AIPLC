# -*- coding: utf-8 -*-
"""
切换从站（1502）的命令码，并清理上一轮的执行状态。

【为什么需要】
2026-10-28 现场踩坑：换刀脚本（`arm_toolchange_cmd.py`）会把 **HR200 写成 4019**，
而 v28/v29/v30 在启动时读 HR200 决定做什么
⇒ 一旦跑过换刀，**HR200 里留着换刀码**，
  下一次点【启动】就会执行「换刀」而不是「搬运」
⇒ 现场表现成「机器人不动 / 行为完全不对」，极难联想到是寄存器残留。

从站只在**启动时**预置一次（`AIPLC.bat` 里的 `--preload-cmd 4001`），
运行期间不会自己恢复 ⇒ 必须能随时手动切回来。

【命令码对照（孪生侧）】
    4001 = 完整搬运（抓取 + 搬运 + 放下 + 回原点）★ 日常演示用这个
    4002 = 回原点
    4003 = 只抓取（走到工件处夹住，**不搬走**）
           ⚠️ 用它做重复演示时，工件会一直挂在末端
    4004 = 只放下（把手上的物料放到工位）
    4019 = 机械手更换（换刀）★ 仅 v30 支持

【用法】
    python scripts/set_cmd.py            # 切到 4001（完整搬运，默认）
    python scripts/set_cmd.py 4003       # 切到只抓取
    python scripts/set_cmd.py --list     # 只读，看当前状态
    python scripts/set_cmd.py --no-trigger  # 只改码，不拉高触发位

【时序（与孪生脚本的读法一致）】
    1. 清 HR204（反馈码）/ HR206（完成码）/ HR210（受理计数）
    2. 写 HR200 = 目标命令码
    3. 拉高 Coil5（触发位）⇒ 孪生脚本在「单次执行模式」下读到并执行
"""
from __future__ import annotations

import argparse
import sys
import time

try:
    from pymodbus.client import ModbusTcpClient
except Exception as e:                                    # pragma: no cover
    print("[X] 缺少 pymodbus: %s" % str(e)[:70])
    sys.exit(1)

PORT = 1502
SLAVE_ID = 1

HR_CMD_CODE = 200
HR_CMD_PAYLOAD = 202
HR_CMD_FEEDBACK = 204
HR_CMD_DONE = 206
HR_CMD_COUNT = 210
COIL_CMD_EXECUTING = 5

CMD_PICK_PLACE = 4001     # 完整搬运
CMD_GO_HOME = 4002        # 回原点
CMD_GRASP_ONLY = 4003     # 只抓取（不搬走）
CMD_RELEASE_ONLY = 4004   # 只放下
CMD_TOOL_CHANGE = 4019    # 机械手更换（仅 v30）

CMD_DESC = {
    4001: '完整搬运（抓取 + 搬运 + 放下 + 回原点）',
    4002: '回原点',
    4003: '只抓取（不搬走）★ 会把工件留在末端',
    4004: '只放下',
    4019: '机械手更换（换刀）★ 仅 v30 支持',
}


def read_state(cli):
    """读当前状态（只读）。"""
    st = {}
    for reg, key in ((HR_CMD_CODE, 'cmd'), (HR_CMD_FEEDBACK, 'feedback'),
                     (HR_CMD_DONE, 'done'), (HR_CMD_COUNT, 'count')):
        try:
            st[key] = cli.read_holding_registers(
                reg, count=1, device_id=SLAVE_ID).registers[0]
        except Exception as e:
            st[key] = '读失败(%s)' % str(e)[:40]
    try:
        st['coil'] = cli.read_coils(
            COIL_CMD_EXECUTING, count=1, device_id=SLAVE_ID).bits[0]
    except Exception as e:
        st['coil'] = '读失败(%s)' % str(e)[:40]
    return st


def main():
    ap = argparse.ArgumentParser(
        description='切换孪生从站的命令码并清理执行状态')
    ap.add_argument('cmd', nargs='?', type=int, default=CMD_PICK_PLACE,
                    help='目标命令码（默认 4001 完整搬运）')
    ap.add_argument('--no-trigger', action='store_true',
                    help='只改码，不拉高触发位 Coil5')
    ap.add_argument('--list', action='store_true', help='只读当前状态')
    args = ap.parse_args()

    cli = ModbusTcpClient('127.0.0.1', port=PORT, timeout=3)
    if not cli.connect():
        print("[X] 连不上从站 127.0.0.1:%d（先跑 AIPLC.bat）" % PORT)
        return 2

    if args.list:
        st = read_state(cli)
        print("当前状态：")
        print("  HR200 命令码   = %s" % st['cmd'])
        print("  HR204 反馈码   = %s" % st['feedback'])
        print("  HR206 完成码   = %s" % st['done'])
        print("  HR210 计数     = %s" % st['count'])
        print("  Coil5 触发位   = %s" % st['coil'])
        cli.close()
        return 0

    code = args.cmd
    print("=== 切换命令码 → %d ===" % code)
    print("  含义：%s" % CMD_DESC.get(code, '（未登记的命令码）'))

    # 1) 清上一轮的执行状态（否则孪生脚本会认为「这码已执行过」）
    cli.write_register(HR_CMD_FEEDBACK, 0, device_id=SLAVE_ID)
    cli.write_register(HR_CMD_DONE, 0, device_id=SLAVE_ID)
    cli.write_register(HR_CMD_COUNT, 0, device_id=SLAVE_ID)
    # 2) 写命令码
    cli.write_register(HR_CMD_CODE, code, device_id=SLAVE_ID)
    # 3) 触发位
    if not args.no_trigger:
        cli.write_coil(COIL_CMD_EXECUTING, True, device_id=SLAVE_ID)
    time.sleep(0.4)

    st = read_state(cli)
    print("=== 写入后 ===")
    print("  HR200 命令码   = %s" % st['cmd'])
    print("  HR204 反馈码   = %s" % st['feedback'])
    print("  HR206 完成码   = %s" % st['done'])
    print("  Coil5 触发位   = %s" % st['coil'])
    cli.close()

    if st['cmd'] != code:
        print("[X] 写入失败：期望 %d，实得 %s" % (code, st['cmd']))
        return 3

    if code in (CMD_PICK_PLACE, CMD_GRASP_ONLY, CMD_RELEASE_ONLY):
        print()
        print("★ 现在到 Sim IPT：打开 aiplc_pickplace_v%dlite.py → 点【启动】"
              % (30 if code == CMD_TOOL_CHANGE else 28))
    elif code == CMD_TOOL_CHANGE:
        print()
        print("★ 换刀命令：需要打开 **v30**（v28/v29 不支持换刀）→ 点【启动】")
    print()
    return 0


if __name__ == '__main__':
    sys.exit(main())
