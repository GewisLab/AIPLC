"""
异步结果暂存 —— 供「请求-响应」分离的轮询式接口使用。

=======================================================================
【为什么需要这个模块】
=======================================================================
本项目的「大模型异步生成」链路有两种形态（知识问答 / 智能体语义解析），
两者原本各自实现了一遍「生成完写进一个变量、前端轮询来取」，
用的是**单槽位**（self._last_ai / self._last_parse）。

单槽位有三个问题：

1. **新任务覆盖旧任务**
   前端问 A（后台生成中）→ 又问 B → B 的结果写进槽位 → A 的结果丢了。
   A 的前端轮询永远拿不到答案，只能等超时。

2. **回声问题（旧答案串到新问题）**
   前端轮询用的是「问题原文」做 key。槽位被 B 覆盖后，
   若前端拿 A 的原文来查，命中的是 B 的答案吗？—— 取决于实现。
   单槽位下 `last["question"] != question` 这个判断能挡住，
   但只要 key 设计稍有变化（例如按 ID），旧答案就会串到新问题上。

3. **无法回答「这个任务到底属于谁」**
   前端需要知道「我这次请求对应的后台任务是谁」，
   才能在切换问题时正确地丢弃过期的结果。单槽位给不出这个信息。

=======================================================================
【本模块的解法】
=======================================================================
用「多槽位 + 任务 ID」替代「单槽位 + 问题原文做 key」：

* 每次请求分配一个唯一 **job_id**（短随机串），随响应一起返回给前端；
* 生成结果写进**以 job_id 为键**的字典，与其他任务互不干扰；
* 前端拿 job_id 轮询，拿到的一定是**自己那次请求**的结果，
  不存在「串味」，也不存在「被覆盖」；
* 结果带 TTL（过期即删），并有容量上限（超限淘汰最旧），
  保证长时间运行不会把内存吃满。

=======================================================================
【向后兼容】
=======================================================================
原接口用「问题原文」做 key（GET /api/knowledge/ai-result?q=...）。
本模块保留按原文查询的能力（QueryStore.query_by_text），
所以旧版前端不受影响，新前端可以改用 job_id —— 两者可并存。

=======================================================================
【为什么不用现成方案】
=======================================================================
- 用 dict + threading.Lock 自己实现：只有几十行，答辩时可逐行讲解，
  符合本项目「不引入黑箱依赖」的一贯做法（见 llm_client.py 的同类说明）。
- 引入 Redis / 外部缓存：单机演示项目引入外部依赖不划算，
  且答辩现场网络故障会让缓存一起挂掉。
"""

import logging
import secrets
import threading
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: job_id 的字符集 —— 去掉易混淆的 0/O/1/l/I，减少人工抄写错误
_ID_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"

#: 默认结果保质期（秒）
#:
#: 【为什么是 60 秒】
#: 实测 GLM-4 网络调用波动 0.4~7.9 秒（见 knowledge_base.py 的实测记录），
#: 加上网络抖动与重试，15 秒足够覆盖绝大多数情况。
#: 60 秒是为了给「后端生成成功但前端还没来取」留出余量 ——
#: 超过 60 秒还没人取的结果，丢弃也无所谓（用户早就看到知识库答案了）。
DEFAULT_TTL_SECONDS = 60.0

#: 默认容量上限（个结果）
#:
#: 【为什么是 32】
#: 演示场景下同时在途的任务极少（信号量限制 AI 并发为 1），
#: 32 已是极大余量。设上限不是为了「够用」，
#: 而是为了**保证内存有界** —— 长跑演示不能因为内存增长被评委质疑。
DEFAULT_MAX_SLOTS = 32


class ResultStore:
    """
    带 TTL 与容量上限的异步结果暂存。

    线程安全：所有读写都在同一把锁内完成。
    本项目里写入方是后台线程、读取方是 HTTP 处理线程，
    必须在同一把锁下做「检查-写入」才不会出现竞态。

    用法：
        store = ResultStore(ttl=60.0, max_slots=32)
        job_id = store.allocate("我的问题")
        store.put(job_id, {"answer": "..."})
        result = store.get(job_id)          # -> {"ready": True, ...}
    """

    def __init__(self, ttl: float = DEFAULT_TTL_SECONDS,
                 max_slots: int = DEFAULT_MAX_SLOTS):
        self._ttl = ttl
        self._max_slots = max_slots
        # key -> {"data": ..., "text": 查询用的原文, "ts": 完成时刻,
        #         "created_ts": 分配时刻, "seq": 分配序号}
        self._slots: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._seq = 0              # 分配序号（用于「淘汰最老的」）
        # 统计：便于答辩举证「这个机制真的在起作用」
        self._allocated = 0      # 分配过多少个任务
        self._expired = 0        # 因过期被清理多少个
        self._evicted = 0        # 因超容量被淘汰多少个
        self._hits = 0           # 取到过结果的次数
        self._misses = 0         # 没取到（还没好/已过期）的次数
        self._failed = 0         # 失败写入终结态的次数

    # ================= 任务 ID =================

    def allocate(self, text: str = "") -> str:
        """
        分配一个任务 ID，并把「查询用原文」登记进去。

        text 只用于**按原文反查**（向后兼容旧接口），
        真正的关联靠 job_id 本身。
        """
        # 8 位随机串：足够短（好放进 URL）且碰撞概率极低
        # （32 字符集，8 位 ⇒ 约 1.1e12 种组合）
        job_id = "".join(secrets.choice(_ID_ALPHABET) for _ in range(8))
        with self._lock:
            self._allocated += 1
            self._seq += 1
            self._slots[job_id] = {
                "data": None,
                "text": text,
                "ts": None,       # None 表示还在生成中
                # 【2026-10-31 新增 —— 分配时刻】
                #   「生成中」的槽位 ts 是 None，但它**同样需要过期**：
                #   后台任务可能永远不结束（网络挂住、线程被杀、
                #   异常路径没写终结态），此时槽位会永久停留，
                #   前端拿着 job_id 一直轮询到天荒地老。
                #   用分配时刻作为 pending 槽位的过期基准，
                #   就能保证「再长寿的任务，超过 TTL 也会被回收」。
                "created_ts": time.time(),
                "seq": self._seq,  # 分配序号 —— 用于「淘汰最老的」
            }
            # 【顺序很重要】必须**先登记再清理**：
            # 反过来的话，清理时看不到刚登记的这条，
            # 于是「先清理后登记」会把超限状态留到下一次调用才纠正，
            # 极端情况下上限会被突破（实测：上限 4 却出现 5 个槽位）。
            self._purge_locked()
        return job_id

    # ================= 写入 =================

    def put(self, job_id: str, data: dict) -> bool:
        """
        写入生成结果。

        返回 False 表示该 job_id 已不存在（已过期或被淘汰）——
        这时结果无处可放，属于「用户早就走了」的情况，直接丢弃即可。
        """
        with self._lock:
            slot = self._slots.get(job_id)
            if slot is None:
                self._expired += 1
                return False
            slot["data"] = data
            slot["ts"] = time.time()
            self._purge_locked()
            return True

    def fail(self, job_id: str, error: str = "") -> bool:
        """
        写入**失败终结态** —— 后台任务出错时调用。

        【为什么必须有这个方法】
        原来只有 `put()` 一个出口写结果 ⇒ **任务失败时没有任何东西写进槽位**，
        槽位就一直停在「生成中」：
          · 前端拿着 job_id 轮询，`is_pending` 恒为 True ⇒ 无限轮询；
          · 槽位也永远不会完成，只能等 TTL —— 而修复前 pending 槽位
            连 TTL 都不参与（见 _purge_locked），于是**永久占位**。
        写进一个带 error 的终结态后：
          · 前端立刻能判断「失败了」而不是「还在生成」；
          · 槽位进入正常 TTL 流程，到期自动回收。

        返回 False 表示该 job_id 已不存在（已过期或被淘汰），忽略即可。
        """
        with self._lock:
            slot = self._slots.get(job_id)
            if slot is None:
                return False
            slot["data"] = {"error": error or "生成失败"}
            slot["ts"] = time.time()
            self._failed += 1
            self._purge_locked()
            return True

    def discard(self, job_id: str) -> bool:
        """
        丢弃一个**尚未开始执行**的槽位（不写结果，也不写失败态）。

        【什么时候用】
        「先 allocate 拿 job_id，再抢信号量起后台线程」这个顺序里，
        抢不到信号量时后台任务**根本没启动** ——
        此时槽位是一个「永远不会完成的孤儿」：
        它不会产出结果，也不会失败，
        前端若拿到它就会一直轮询到 TTL 到期。

        所以抢不到时必须**主动释放**这个槽位，
        让「本次没有 AI 任务」这件事在存储层也成立。

        返回 True 表示确实删掉了一个槽位。
        """
        with self._lock:
            if job_id in self._slots:
                del self._slots[job_id]
                return True
            return False

    # ================= 读取 =================

    def get(self, job_id: str) -> Optional[dict]:
        """
        按 job_id 取结果。

        返回 None 表示「还没好或已过期」；
        返回 dict 表示「好了」，dict 里含 ready=True 与结果内容。
        """
        with self._lock:
            self._purge_locked()
            slot = self._slots.get(job_id)
            if slot is None:
                self._misses += 1
                return None
            if slot["data"] is None:
                self._misses += 1
                return None
            self._hits += 1
            return {"ready": True, **slot["data"]}

    def is_pending(self, job_id: str) -> bool:
        """该任务是否仍在生成中（已分配但尚无结果）。"""
        with self._lock:
            self._purge_locked()
            slot = self._slots.get(job_id)
            return slot is not None and slot["data"] is None

    def query_by_text(self, text: str) -> Optional[dict]:
        """
        按原文反查结果 —— **向后兼容**旧版前端（用 ?q=... 轮询）。

        【语义说明】
        同一段原文可能被反复提问，此时会有多个 job_id。
        这里返回**最新完成**的那一个（ts 最大），
        与旧版「只存最后一个」的行为一致。

        旧版还有一句「同一个问题只返回一次，避免重复覆盖」——
        但旧实现其实并没有真的「只返回一次」
        （每次 get 都返回同样的内容，直到被新问题覆盖）。
        本实现保持「可重复读取」，因为前端轮询天然会读多次，
        读到就消失反而会让前端漏掉结果。
        """
        with self._lock:
            self._purge_locked()
            best = None
            best_ts = None
            for slot in self._slots.values():
                if slot["text"] != text or slot["data"] is None:
                    continue
                if best_ts is None or slot["ts"] > best_ts:
                    best_ts = slot["ts"]
                    best = slot["data"]
            if best is None:
                self._misses += 1
                return None
            self._hits += 1
            return {"ready": True, **best}

    # ================= 清理 =================

    def _purge_locked(self) -> None:
        """
        清理过期与超限的槽位。**必须在锁内调用**。

        清理时机：每次 allocate / put / get 时顺手做。
        不用后台定时器，是因为这个量级下顺手清理足够，
        而且定时器在演示项目里是多一个可能出问题的东西。
        """
        now = time.time()

        # 1) 过期清理
        #
        # 【2026-10-31 修正 —— 「生成中」的槽位也必须参与 TTL】
        #   原来只有 `s["ts"] is not None`（已完成的槽位）才检查过期，
        #   而「生成中」的槽位 ts 是 None ⇒ **永远不过期**。
        #   后果：后台任务若没走到写结果那一步（异常、网络挂住、
        #   进程被杀），槽位就永久停留 ⇒ 内存缓慢泄漏，
        #   且前端拿着 job_id 永远轮询得到 pending。
        #
        #   现在按「结果完成时刻」与「分配时刻」二者中**更早的那个**算存活时长：
        #     · 已完成 → 用 ts（结果生成后 TTL 才开始算，语义不变）
        #     · 生成中 → 用 created_ts（从分配起算，保证不会永久占位）
        def _age_of(s: dict) -> float:
            base = s["ts"] if s["ts"] is not None else s["created_ts"]
            return now - base

        expired = [k for k, s in self._slots.items()
                   if _age_of(s) > self._ttl]
        for k in expired:
            del self._slots[k]
            self._expired += 1

        # 2) 容量上限 —— 淘汰最旧的
        #    注意「还在生成中」的槽位**优先不淘汰**：
        #    它对应的后台线程还在跑，淘汰了结果就无处可放（见 put 的返回值）。
        #    所以先淘汰已完成的，实在不够再淘汰最老的待完成项。
        #
        #    【排序依据】必须按**分配序号 seq**（= 分配先后），
        #    不能靠 dict 的插入顺序或 key 的字母序 ——
        #    job_id 是随机串，按字母排序等于随机淘汰，
        #    会把「刚分配的、正在生成的」任务先淘汰掉。
        if len(self._slots) > self._max_slots:
            done = sorted((k for k, s in self._slots.items()
                           if s["ts"] is not None),
                          key=lambda k: self._slots[k]["ts"])
            for k in done:
                if len(self._slots) <= self._max_slots:
                    break
                del self._slots[k]
                self._evicted += 1

            # 全部都是「生成中」时，淘汰**分配最早**的那个
            # （此时必然超限，因为生成中的槽位数不会减少）
            if len(self._slots) > self._max_slots:
                pending = sorted(self._slots.keys(),
                                 key=lambda k: self._slots[k]["seq"])
                for k in pending:
                    if len(self._slots) <= self._max_slots:
                        break
                    del self._slots[k]
                    self._evicted += 1

    # ================= 诊断 =================

    def get_stats(self) -> dict:
        """统计信息，供答辩举证。"""
        with self._lock:
            now = time.time()
            pending = sum(1 for s in self._slots.values() if s["data"] is None)
            done = len(self._slots) - pending
            # 【2026-10-31】oldest_age_s 也要算上「生成中」的槽位 ——
            #   原来只取已完成槽位的 ts，若全是 pending 则这个值恒为 0，
            #   看起来「没有陈旧槽位」，掩盖了「有槽位卡了很久」的事实。
            #   现在按与 _purge_locked 相同的口径（完成时刻 / 分配时刻取早者）算。
            _ages = []
            for _s in self._slots.values():
                _base = _s["ts"] if _s["ts"] is not None else _s["created_ts"]
                _ages.append(now - _base)
            return {
                "slots": len(self._slots),
                "pending": pending,
                "done": done,
                "allocated": self._allocated,
                "expired": self._expired,
                "evicted": self._evicted,
                "hits": self._hits,
                "misses": self._misses,
                "failed": self._failed,
                "ttl_seconds": self._ttl,
                "max_slots": self._max_slots,
                "oldest_age_s": (round(max(_ages), 1) if _ages else 0.0),
            }

    def clear(self) -> None:
        """清空所有槽位（测试用）。"""
        with self._lock:
            self._slots.clear()
