"""In-process transport for tests (single process, no persistence)."""

from __future__ import annotations

import itertools
import time
from collections import defaultdict

from flowline.transport.base import Delivery, Subscription, Transport, TransportError, secret_key


class _MemorySubscription(Subscription):
    def __init__(self) -> None:
        self.queue: list[bytes] = []
        self.closed = False

    def poll(self) -> bytes | None:
        return self.queue.pop(0) if self.queue else None

    def close(self) -> None:
        self.closed = True


class MemoryTransport(Transport):
    def __init__(self) -> None:
        self._counter = itertools.count(1)
        self.entries: dict[str, dict[str, bytes]] = defaultdict(dict)
        self.delivered: dict[str, dict[str, str]] = defaultdict(dict)  # stream -> id -> consumer
        self.acked: dict[str, set[str]] = defaultdict(set)
        self.subscribers: dict[str, list[_MemorySubscription]] = defaultdict(list)
        self.groups: set[str] = set()
        self.available = True
        self.secrets: dict[str, tuple[bytes, float]] = {}  # key -> (value, expiry)

    def ping(self) -> bool:
        return self.available

    def ensure_group(self, stream: str) -> None:
        self.groups.add(stream)

    def send(self, stream: str, payload: bytes) -> str:
        entry_id = f"{next(self._counter)}-0"
        self.entries[stream][entry_id] = payload
        return entry_id

    def exists(self, stream: str, entry_id: str) -> bool:
        return entry_id in self.entries[stream]

    def delete(self, stream: str, entry_id: str) -> bool:
        self.delivered[stream].pop(entry_id, None)
        return self.entries[stream].pop(entry_id, None) is not None

    def is_delivered(self, stream: str, entry_id: str) -> bool:
        return entry_id in self.delivered[stream]

    def read(self, streams: list[str], consumer: str, count: int, block_ms: int) -> list[Delivery]:
        out: list[Delivery] = []
        for stream in streams:
            for entry_id, payload in list(self.entries[stream].items()):
                if entry_id in self.delivered[stream]:
                    continue
                self.delivered[stream][entry_id] = consumer
                out.append(Delivery(stream, entry_id, payload))
                if len(out) >= count:
                    return out
        return out

    def claim_pending(self, stream: str, consumer: str) -> list[Delivery]:
        return [
            Delivery(stream, entry_id, self.entries[stream][entry_id])
            for entry_id, owner in self.delivered[stream].items()
            if owner == consumer
            and entry_id not in self.acked[stream]
            and entry_id in self.entries[stream]
        ]

    def ack(self, stream: str, entry_id: str) -> None:
        self.acked[stream].add(entry_id)

    def publish(self, channel: str, payload: bytes) -> None:
        for sub in self.subscribers[channel]:
            if not sub.closed:
                sub.queue.append(payload)

    def subscribe(self, channel: str) -> Subscription:
        sub = _MemorySubscription()
        self.subscribers[channel].append(sub)
        return sub

    def put_secret(self, ref: str, value: bytes, ttl_seconds: int) -> None:
        key = secret_key(ref)
        if key in self.secrets:
            raise TransportError("secret reference already used")
        self.secrets[key] = (value, time.monotonic() + ttl_seconds)

    def take_secret(self, ref: str) -> bytes | None:
        item = self.secrets.pop(secret_key(ref), None)
        if item is None or item[1] < time.monotonic():
            return None
        return item[0]

    def drop_secret(self, ref: str) -> None:
        self.secrets.pop(secret_key(ref), None)
