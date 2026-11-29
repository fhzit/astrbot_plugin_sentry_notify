"""告警去重（冷却窗口）。

Sentry 的 issue 告警在错误持续爆发时会反复投递同一个 issue。群里需要的是
「这件事发生了」，而不是每 30 秒一条重复消息，因此按 issue 维度做冷却：
窗口内同一键只推一次，窗口外再次出现照常推送。
"""

from __future__ import annotations

import time
from typing import Callable, Dict


class Cooldown:
    """基于单调时钟的键级冷却器。

    使用 ``time.monotonic`` 而不是墙上时钟，避免宿主机对时导致窗口失效或
    长时间不推送。
    """

    def __init__(
        self,
        window_seconds: int,
        max_entries: int = 2000,
        clock: Callable[[], float] = time.monotonic,
    ):
        """初始化。

        Args:
            window_seconds: 冷却窗口，小于等于 0 表示不去重。
            max_entries: 最多记录的键数量，超出时淘汰最旧的一半。
            clock: 时钟函数，测试可注入。
        """
        self.window = max(0, int(window_seconds))
        self.max_entries = max(16, int(max_entries))
        self._clock = clock
        self._seen: Dict[str, float] = {}

    def allow(self, key: str) -> bool:
        """判断该键当前是否允许推送。

        Args:
            key: 去重键，通常是 issue ID。

        Returns:
            允许推送时为 True；处于冷却窗口内为 False。
        """
        if not key:
            return True
        if self.window <= 0:
            return True

        now = self._clock()
        previous = self._seen.get(key)
        if previous is not None and now - previous < self.window:
            return False

        self._seen[key] = now
        self._prune(now)
        return True

    def reset(self) -> None:
        """清空全部记录（配置重载或自检时使用）。"""
        self._seen.clear()

    def release(self, key: str) -> None:
        """撤销某个键的冷却记录。

        用于「整批投递失败」：失败的告警不应占用冷却窗口，否则重试会被去重逻辑
        拦掉，管理员永远收不到这条告警。
        """
        if key:
            self._seen.pop(key, None)

    def _prune(self, now: float) -> None:
        """淘汰过期与超量记录，避免长期运行后字典无限增长。"""
        if len(self._seen) <= self.max_entries:
            return
        expired = [key for key, stamp in self._seen.items() if now - stamp >= self.window]
        for key in expired:
            self._seen.pop(key, None)
        if len(self._seen) <= self.max_entries:
            return
        for key, _ in sorted(self._seen.items(), key=lambda pair: pair[1])[
            : len(self._seen) - self.max_entries
        ]:
            self._seen.pop(key, None)

    def __len__(self) -> int:
        return len(self._seen)
