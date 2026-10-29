"""程序渲染器包。

把任务 1 的 IRProgram（结构化工艺参数）渲染成各 PLC / 机器人厂商可编译的
程序文本。当前实现：FX5U/H3U 指令表、西门子 SCL、ABB RAPID、库卡 KRL、
发那科 TP、埃夫特 ESTAR。型号矩阵见 registry.py。
"""
