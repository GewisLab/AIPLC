"""
大模型客户端 —— 封装智谱 GLM-4 的调用

职责：把「怎么调 API」这件事收拢到一个文件里，
其他模块只管传提示词、拿结果，不用关心 HTTP 细节。

为什么要单独抽出来：
  1. 换模型（比如从 glm-4-flash 换成 glm-4-plus）只改配置不改代码；
  2. 答辩时讲「我们怎么接的大模型」只需看这一个文件；
  3. 统一的超时控制与错误处理，避免每个调用点各写一遍。

【安全设计】答辩现场最怕的事是网络断了 API 调不通，
所以本模块提供「降级」能力：调用方可以传入兜底函数，
LLM 超时/失败时自动走兜底，保证系统不会瘫痪。
"""

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# 智谱 API 端点
API_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"

# 模型配置文件路径
ROOT_DIR = r"D:\ai-robot-competition"
ENV_PATH = os.path.join(ROOT_DIR, ".env")


class LLMError(Exception):
    """大模型调用异常。"""


def load_env(path: str = ENV_PATH) -> dict:
    """
    读取 .env 配置，返回键值对字典。

    自己实现而不引入 python-dotenv 的原因：
    代码只有十几行，答辩时可以逐行讲解「配置是怎么读的」，
    比黑箱式的库调用更清楚。

    规则：
      - 空行与以 # 开头的注释行跳过
      - 按第一个等号拆分（Key 里可能含等号，不能简单 split）
    """
    result = {}
    if not os.path.exists(path):
        logger.warning("配置文件不存在: %s", path)
        return result

    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, value = line.split("=", 1)
                result[key.strip()] = value.strip()
    return result


class LLMClient:
    """
    智谱 GLM-4 调用客户端（单例）

    用法：
        client = LLMClient()
        ok, text = client.chat("把这句话翻译成 JSON")
        # 或者带兜底
        ok, text = client.chat("...", fallback=lambda: '{"action":"unknown"}')
    """

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if getattr(self, "_initialized", False):
            return

        env = load_env()
        self.api_key = env.get("ZHIPUAI_API_KEY", "")
        self.model = env.get("ZHIPUAI_MODEL", "glm-4-flash")

        # 记录调用统计，答辩时可展示「AI 真的被调用了多少次」
        self.call_count = 0
        self.fail_count = 0
        self.total_tokens = 0

        self._initialized = True

        if self.api_key:
            logger.info("LLM 客户端就绪，模型=%s", self.model)
        else:
            logger.warning("未读到 API Key，LLM 功能将不可用")

    @property
    def available(self) -> bool:
        """是否具备调用条件（Key 已配置）。"""
        return bool(self.api_key) and "在这里填" not in self.api_key

    def chat(
        self,
        prompt: str,
        system: Optional[str] = None,
        temperature: float = 0.1,
        max_tokens: int = 300,
        timeout: float = 15.0,
        fallback: Optional[Callable[[], str]] = None,
    ):
        """
        调用大模型，返回 (是否成功, 内容)。

        参数：
            prompt      : 用户提示词
            system      : 系统提示词（可选），用于设定角色与输出格式
            temperature : 随机性。指令识别类任务用 0.1 让结果稳定
            max_tokens  : 最大输出长度
            timeout     : 超时秒数。设短一点，答辩现场网络不好时快速降级
            fallback    : 兜底函数。LLM 失败时调用它返回兜底内容

        返回：
            (True, 模型回复文本) 或 (False, 错误信息)
            若提供了 fallback 且调用失败，返回 (True, 兜底内容) 并在日志中告警
        """
        if not self.available:
            msg = "API Key 未配置，无法调用大模型"
            logger.warning(msg)
            if fallback:
                return True, fallback()
            return False, msg

        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        body = json.dumps({
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }).encode("utf-8")

        req = urllib.request.Request(
            API_URL,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
        )

        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
            data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"]

            self.call_count += 1
            usage = data.get("usage", {})
            self.total_tokens += usage.get("total_tokens", 0)
            logger.info("LLM 调用成功，模型=%s，用量=%s", self.model, usage)

            return True, content

        except urllib.error.HTTPError as e:
            self.fail_count += 1
            detail = e.read().decode("utf-8", errors="ignore")[:300]
            logger.error("LLM HTTP 错误 %s: %s", e.code, detail)
            if fallback:
                return True, fallback()
            return False, f"HTTP {e.code}: {detail}"

        except Exception as e:
            self.fail_count += 1
            logger.error("LLM 调用失败: %s: %s", type(e).__name__, e)
            if fallback:
                return True, fallback()
            return False, f"{type(e).__name__}: {e}"

    def get_stats(self) -> dict:
        """返回调用统计，用于页面展示与答辩举证。"""
        return {
            "model": self.model,
            "available": self.available,
            "call_count": self.call_count,
            "fail_count": self.fail_count,
            "total_tokens": self.total_tokens,
        }


# 模块级单例，供全项目复用
llm_client = LLMClient()