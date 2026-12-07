"""Rolling, in-memory conversation history (one buffer per channel).

Messages older than the time limit (60 minutes by default) are dropped
automatically. Nothing here is ever written to disk.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Dict, List


@dataclass
class Message:
    ts: float
    nick: str
    text: str
    is_bot: bool = False


class ConversationMemory:
    def __init__(self, ttl: float = 3600.0, max_per_channel: int = 400,
                 clock: Callable[[], float] = time.time):
        self.ttl = ttl
        self.max_per_channel = max_per_channel
        self.clock = clock
        self._lock = threading.Lock()
        self._buffers: Dict[str, Deque[Message]] = {}

    def add(self, channel: str, nick: str, text: str, is_bot: bool = False) -> None:
        now = self.clock()
        with self._lock:
            buf = self._buffers.setdefault(channel.lower(), deque(maxlen=self.max_per_channel))
            buf.append(Message(now, nick, text, is_bot))
            self._prune(buf, now)

    def _prune(self, buf: Deque[Message], now: float) -> None:
        cutoff = now - self.ttl
        while buf and buf[0].ts < cutoff:
            buf.popleft()

    def prune_all(self) -> None:
        now = self.clock()
        with self._lock:
            for name in list(self._buffers):
                self._prune(self._buffers[name], now)
                if not self._buffers[name]:
                    del self._buffers[name]

    def recent(self, channel: str, limit: int = 30, max_chars: int = 3500) -> List[Message]:
        """Newest messages that fit the limits, returned oldest first."""
        now = self.clock()
        with self._lock:
            buf = self._buffers.get(channel.lower())
            if not buf:
                return []
            self._prune(buf, now)
            out: List[Message] = []
            used = 0
            for msg in reversed(buf):
                used += len(msg.text) + len(msg.nick) + 12
                if out and (len(out) >= limit or used > max_chars):
                    break
                out.append(msg)
        out.reverse()
        return out

    def count(self, channel: str) -> int:
        now = self.clock()
        with self._lock:
            buf = self._buffers.get(channel.lower())
            if not buf:
                return 0
            self._prune(buf, now)
            return len(buf)

    def clear(self, channel: str) -> None:
        with self._lock:
            self._buffers.pop(channel.lower(), None)
