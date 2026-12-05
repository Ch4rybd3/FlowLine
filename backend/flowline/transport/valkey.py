"""Valkey (Redis protocol) transport based on Streams and consumer groups."""

from __future__ import annotations

from typing import Any, cast

import redis

from flowline.core.settings import QueueSettings
from flowline.transport.base import (
    GROUP,
    Delivery,
    Subscription,
    Transport,
    TransportError,
    secret_key,
)

MAX_STREAM_LENGTH = 100_000  # approximate trimming of acknowledged history


class _ValkeySubscription(Subscription):
    def __init__(self, pubsub: Any) -> None:
        self._pubsub = pubsub

    def poll(self) -> bytes | None:
        try:
            message = self._pubsub.get_message(ignore_subscribe_messages=True, timeout=0)
        except redis.RedisError:
            return None
        if message and message.get("type") == "message":
            return cast(bytes, message["data"])
        return None

    def close(self) -> None:
        self._pubsub.close()


class ValkeyTransport(Transport):
    def __init__(self, client: redis.Redis) -> None:
        self.client = client

    @classmethod
    def from_settings(cls, settings: QueueSettings) -> ValkeyTransport:
        client = redis.Redis(
            host=settings.host,
            port=settings.port,
            username=settings.user,
            password=settings.password(),
            socket_timeout=30,
            socket_connect_timeout=5,
            health_check_interval=30,
        )
        return cls(client)

    def _call(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except redis.RedisError as exc:
            # Never include connection parameters (password) in the message.
            raise TransportError(f"queue error: {type(exc).__name__}: {exc}") from exc

    def ping(self) -> bool:
        try:
            return bool(self.client.ping())
        except redis.RedisError:
            return False

    def ensure_group(self, stream: str) -> None:
        try:
            self.client.xgroup_create(stream, GROUP, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise TransportError(f"cannot create group on {stream}: {exc}") from exc
        except redis.RedisError as exc:
            raise TransportError(f"queue error: {exc}") from exc

    def send(self, stream: str, payload: bytes) -> str:
        entry_id = self._call(
            self.client.xadd, stream, {"m": payload}, maxlen=MAX_STREAM_LENGTH, approximate=True
        )
        return entry_id.decode() if isinstance(entry_id, bytes) else str(entry_id)

    def exists(self, stream: str, entry_id: str) -> bool:
        return bool(self._call(self.client.xrange, stream, min=entry_id, max=entry_id, count=1))

    def delete(self, stream: str, entry_id: str) -> bool:
        return int(self._call(self.client.xdel, stream, entry_id)) > 0

    def is_delivered(self, stream: str, entry_id: str) -> bool:
        info = self._call(self.client.xinfo_groups, stream)
        for group in info:
            name = group.get("name")
            name = name.decode() if isinstance(name, bytes) else name
            if name != GROUP:
                continue
            last = group.get("last-delivered-id")
            last = last.decode() if isinstance(last, bytes) else str(last)
            return _id_tuple(entry_id) <= _id_tuple(last)
        return False

    def read(self, streams: list[str], consumer: str, count: int, block_ms: int) -> list[Delivery]:
        if not streams:
            return []
        response = self._call(
            self.client.xreadgroup,
            GROUP,
            consumer,
            {s: ">" for s in streams},
            count=count,
            # BLOCK 0 means "wait forever" for Valkey; the Transport contract is
            # "0 = do not wait", so no BLOCK argument is sent in that case.
            block=block_ms if block_ms > 0 else None,
        )
        return _deliveries(response)

    def claim_pending(self, stream: str, consumer: str) -> list[Delivery]:
        response = self._call(self.client.xreadgroup, GROUP, consumer, {stream: "0"}, count=1000)
        return _deliveries(response)

    def ack(self, stream: str, entry_id: str) -> None:
        self._call(self.client.xack, stream, GROUP, entry_id)

    def publish(self, channel: str, payload: bytes) -> None:
        self._call(self.client.publish, channel, payload)

    def subscribe(self, channel: str) -> Subscription:
        pubsub = self.client.pubsub()  # type: ignore[no-untyped-call]
        self._call(pubsub.subscribe, channel)
        return _ValkeySubscription(pubsub)

    # Secret values never appear in error messages: only the exception type is kept.
    def _secret_call(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except redis.RedisError as exc:
            raise TransportError(f"queue error on secret: {type(exc).__name__}") from None

    def put_secret(self, ref: str, value: bytes, ttl_seconds: int) -> None:
        if not self._secret_call(self.client.set, secret_key(ref), value, ex=ttl_seconds, nx=True):
            raise TransportError("secret reference already used")

    def take_secret(self, ref: str) -> bytes | None:
        value = self._secret_call(self.client.getdel, secret_key(ref))
        return bytes(value) if value is not None else None

    def drop_secret(self, ref: str) -> None:
        self._secret_call(self.client.delete, secret_key(ref))


def _id_tuple(entry_id: str) -> tuple[int, int]:
    ms, _, seq = entry_id.partition("-")
    return int(ms), int(seq or 0)


def _deliveries(response: Any) -> list[Delivery]:
    out: list[Delivery] = []
    for stream, entries in response or []:
        stream_name = stream.decode() if isinstance(stream, bytes) else stream
        for entry_id, fields in entries:
            eid = entry_id.decode() if isinstance(entry_id, bytes) else entry_id
            # An entry deleted while pending has no fields: deliver it empty so the
            # consumer acknowledges it and it leaves the pending list.
            payload = (fields or {}).get(b"m") or (fields or {}).get("m") or b""
            out.append(Delivery(stream_name, eid, payload if isinstance(payload, bytes) else b""))
    return out
