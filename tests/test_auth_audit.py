"""Unit tests for HTTP Bearer Auth middleware, CIDR IP allowlist, and rotating JSONL AuditLogger."""

from __future__ import annotations

import pytest

import asyncio
import json

from omni_desktop_mcp.audit import AuditLogger
from omni_desktop_mcp.auth import resolve_http_auth_config, wrap_asgi_with_auth


def test_http_auth_middleware_enforces_token_and_ip(tmp_path):
    audit = AuditLogger(directory=tmp_path)
    policy = resolve_http_auth_config(
        host="0.0.0.0",
        token="secret-token-123",
        allow_ips="127.0.0.1,100.64.0.0/10",
        no_auth=False,
    )

    async def ok_app(scope, receive, send):
        body = b'{"ok":true}'
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    wrapped = wrap_asgi_with_auth(ok_app, policy, audit_logger=audit)

    async def call(client_ip: str, auth_header: str | None):
        headers = []
        if auth_header is not None:
            headers.append((b"authorization", auth_header.encode("latin-1")))
        scope = {"type": "http", "client": (client_ip, 50000), "headers": headers}
        sent = []

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(msg):
            sent.append(msg)

        await wrapped(scope, receive, send)
        return sent[0]["status"]

    async def run_all():
        # 1. Missing token -> 401
        assert await call("127.0.0.1", None) == 401
        # 2. Wrong token -> 401
        assert await call("100.80.1.5", "Bearer wrong") == 401
        # 3. Disallowed IP even with valid token -> 403
        assert await call("192.168.1.99", "Bearer secret-token-123") == 403
        # 4. Tailscale IP + valid token -> 200
        assert await call("100.80.1.5", "Bearer secret-token-123") == 200

    asyncio.run(run_all())

    summary = audit.recent(limit=10)
    assert summary["error_count"] == 3
    codes = [r.get("error_code") for r in summary["recent"]]
    assert codes == ["unauthorized", "unauthorized", "forbidden_ip"]


def test_audit_logger_masks_text_and_rotates(tmp_path):
    audit = AuditLogger(directory=tmp_path, max_bytes=250, keep_backups=2)
    for _i in range(8):
        audit.record(
            tool="desktop_act",
            action="type",
            ok=True,
            delivery="foreground",
            target="w1:e1",
            duration_ms=12.34,
            text_chars=18,
        )
    assert audit.log_path.is_file()
    assert (tmp_path / "actions.jsonl.1").is_file()
    raw = audit.log_path.read_text(encoding="utf-8")
    assert "text_chars" in raw
    obj = json.loads(raw.splitlines()[-1])
    assert obj["action"] == "type" and obj["ok"] is True


def test_no_auth_refuses_non_loopback_and_blocks_cross_origin(tmp_path):
    with pytest.raises(ValueError, match="non-loopback"):
        resolve_http_auth_config(host="0.0.0.0", no_auth=True)
    policy = resolve_http_auth_config(host="127.0.0.1", no_auth=True)
    assert policy.is_origin_allowed(None)
    assert policy.is_origin_allowed("http://127.0.0.1:8765")
    assert not policy.is_origin_allowed("https://evil.com")
    async def ok_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})
    wrapped = wrap_asgi_with_auth(ok_app, policy, audit_logger=AuditLogger(directory=tmp_path))
    sent = []
    async def run_one():
        scope = {"type": "http", "client": ("127.0.0.1", 50000), "headers": [(b"origin", b"https://evil.com")]}
        async def recv(): return {"type": "http.request", "body": b""}
        async def snd(m): sent.append(m)
        await wrapped(scope, recv, snd)
    asyncio.run(run_one())
    assert sent[0]["status"] == 403
