"""
validator —— 程序生成校验器包

背景：原先「安全校验」只有一个 "通过/拦截" 的二元标签，没有依据。
本包把「生成出的程序代码」做实打实的、可逐项列出的校验：

  - 语法合法性（白名单 / 格式 / 双线圈 / 软元件范围 / END 存在）
  - 逻辑完整性（PLC：启保停、安全门、上升沿、握手、超时；
                机器人：坐标系声明、抓取反馈、超时、过渡点三段）

统一接口：validator.validate_code(family, code) -> Report
前端据此渲染「校验明细表」，不再只显示两个字。

目录：
  base.py           —— Report / ItemResult / Validator 基类
  registry.py       —— {family: 校验器类} 注册表 + 统一入口
  il_validator.py   —— FX5U / H3U 指令表（IL）共享基类 + 两个子类
  scl_validator.py  —— 西门子 SCL
  rapid_validator.py —— ABB RAPID
  krl_validator.py   —— 库卡 KRL（.SRC + .DAT）
  tp_validator.py    —— 发那科 TP
  efort_validator.py —— 埃夫特 ESTAR
"""
