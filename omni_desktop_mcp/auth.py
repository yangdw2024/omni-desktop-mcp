"""HTTP security middleware: Bearer token verification and CIDR IP allowlist for Streamable HTTP mode."""

from __future__ import annotations

import hmac
import ipaddress
import os
import secrets
from dataclasses import dataclass, field
from typing import Any


def parse_allow_ips(raw: str | None) -> list[ipaddress._BaseNetwork]:
    if not raw or not raw.strip():
        return []
    nets: list[ipaddress._BaseNetwork] = []
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError as exc:
            raise ValueError(f"invalid_ip_cidr: '{item}' ({exc})") from exc
    return nets


def resolve_http_auth_config(
    host: str,
    token: str | None = None,
    allow_ips: str | None = None,
    no_auth: bool = False,
) -> "HttpAuthPolicy":
    env_tok = os.environ.get("OMNI_DESKTOP_TOKEN", "").strip()
    effective_token = (token or env_tok or "").strip() or None
    env_ips = os.environ.get("OMNI_DESKTOP_ALLOW_IPS", "").strip()
    nets = parse_allow_ips(allow_ips if allow_ips is not None else env_ips)

    generated = False
    if no_auth:
        effective_token = None
    elif effective_token is None:
        effective_token = secrets.token_urlsafe(24)
        generated = True

    return HttpAuthPolicy(
        token=effective_token,
        token_generated=generated,
        allow_networks=nets,
        require_auth=(not no_auth),
        bind_host=host,
    )


@dataclass
class HttpAuthPolicy:
    token: str | None
    token_generated: bool = False
    allow_networks: list[ipaddress._BaseNetwork] = field(default_factory=list)
    require_auth: bool = True
    bind_host: str = "127.0.0.1"

    def is_ip_allowed(self, client_ip: str | None) -> bool:
        if not self.allow_networks:
            return True
        if not client_ip:
            return False
        try:
            addr = ipaddress.ip_address(client_ip)
        except ValueError:
            return False
        return any(addr in net for net in self.allow_networks)

    def check_token(self, auth_header: str | None) -> bool:
        if not self.require_auth or self.token is None:
            return True
        if not auth_header:
            return False
        parts = auth_header.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return False
        supplied = parts[1].strip()
        return hmac.compare_digest(supplied.encode("utf-8"), self.token.encode("utf-8"))


def wrap_asgi_with_auth(app: Any, policy: HttpAuthPolicy, audit_logger: Any | None = None) -> Any:
    """Wrap a Starlette/ASGI app with IP allowlist + Bearer token enforcement."""

    async def _asgi(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await app(scope, receive, send)
            return

        client = scope.get("client")
        client_ip = client[0] if client else None

        if not policy.is_ip_allowed(client_ip):
            if audit_logger is not None:
                audit_logger.record(
                    tool="http_auth",
                    action="ip_check",
                    ok=False,
                    error_code="forbidden_ip",
                    client_ip=client_ip,
                )
            await _send_json_error(send, 403, "Forbidden: client IP is not in allowlist.")
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        auth_val = headers.get("authorization")
        if not policy.check_token(auth_val):
            if audit_logger is not None:
                audit_logger.record(
                    tool="http_auth",
                    action="bearer_check",
                    ok=False,
                    error_code="unauthorized",
                    client_ip=client_ip,
                )
            await _send_json_error(
                send,
                401,
                "Unauthorized: missing or invalid Bearer token.",
                extra_headers=[(b"www-authenticate", b"Bearer")],
            )
            return

        await app(scope, receive, send)

    return _asgi


async def _send_json_error(
    send: Any,
    status: int,
    detail: str,
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    import json

    body = json.dumps({"error": detail}).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    if extra_headers:
        headers.extend(extra_headers)
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
