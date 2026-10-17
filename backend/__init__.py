"""
backend 包的命名空间声明。

本文件有意**不导入任何子模块**。

原因：backend.app.services.llm_client 在导入时即创建单例并读取 .env，
而 backend.app.device.device_profile 在导入时会创建档案仓库并可能写盘。
若在包入口处触发这些副作用，那么「import backend.app.api.server」之外的
任何一次导入（包括测试收集、静态检查工具扫描）都会连带启动 LLM 客户端、
建数据库、写 profiles.json。

保持本文件为空（仅 docstring）可以让「导入一个模块」永远只导入它自己，
副作用由真正使用该模块时才发生 —— 这也是本项目测试能各自独立运行的前提。
"""
