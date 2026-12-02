"""Egress proxy: the one way out of DataOS for agent pods (Claude Code) and apps, with an allow list and a log.

Pods set HTTPS_PROXY / HTTP_PROXY to http://<tenant>:<credential>@dapp-gateway:3128, where <credential> is the pod's own
DataOS API key (a person's pod, e.g. Claude Code: caller "user:<id>") or a dapp app key (caller "app:<name>"). Then:

  - CONNECT host:443 (HTTPS) is checked by host name and tunnelled without being opened (like Agent Substrate's
    tls_passthrough); plain HTTP requests are checked and forwarded.
  - A host is allowed when it is on the gateway's default list (DAPP_EGRESS_DEFAULT_ALLOW) or on the caller's own list
    (added by its owner on the dashboard's Egress page or with `dapp egress allow`). "*.example.com" covers subdomains.
  - Never: loopback, private, link-local (cloud metadata) or other non-public addresses, whatever the name says (the
    resolved address is checked), and only the ports in DAPP_EGRESS_PORTS (80, 443).
  - DAPP_EGRESS_MODE=enforce refuses the rest (403); "log" lets everything through and only records it.
  - Every connection is recorded: who, host, port, allowed or refused and why, bytes each way, time.

Design after https://github.com/agent-substrate/substrate/blob/main/docs/guides/network-egress.md. This proxy only sees
traffic that uses it: the lock that makes it the only way out is a default-deny egress NetworkPolicy on the pods.

Admin API (DataOS token/API key; you see and change your own callers, gateway admins everything):
    GET    /admin/egress/events?subject=&decision=&host=&since_hours=&limit=
    GET    /admin/egress/summary?since_hours=
    GET    /admin/egress/rules                     defaults, mode, and your callers' extra hosts
    POST   /admin/egress/rules  {tenant, subject, host}
    DELETE /admin/egress/rules/{id}
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import ipaddress
import logging
import os
import re
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel

from dapp.auth import Heimdall, Identity, IdentityUnavailable

from .store import Store

log = logging.getLogger("dapp.gateway.egress")

DEFAULT_ALLOW = (
    # Claude Code itself, and its sign-in
    "api.anthropic.com,claude.ai,*.claude.ai,claude.com,*.claude.com,*.anthropic.com,"
    # code and packages
    "github.com,*.github.com,githubusercontent.com,*.githubusercontent.com,pypi.org,files.pythonhosted.org,"
    "registry.npmjs.org,"
    # DataOS docs
    "v2.dataos.info,*.dataos.info"
)
HOST_RE = re.compile(r"^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}$")
MAX_HEADER = 16 * 1024
IDLE_SECONDS = 300


def normalize_host(host: str) -> str:
    return host.strip().lower().rstrip(".")


def valid_rule(host: str) -> bool:
    return bool(HOST_RE.match(normalize_host(host)))


def host_matches(host: str, rules: list[str] | tuple[str, ...]) -> bool:
    """example.com matches "example.com"; a.b.example.com matches "*.example.com" (which does not match example.com)."""
    host = normalize_host(host)
    for r in rules:
        r = normalize_host(r)
        if r == host or (r.startswith("*.") and host.endswith(r[1:])):
            return True
    return False


def public_address(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_global and not a.is_multicast


@dataclass
class Caller:
    tenant: str
    subject: str      # user:<id> or app:<name>
    owner: str        # who may see this caller's log and change its hosts


class Policy:
    def __init__(self, store: Store, *, mode: str | None = None, defaults: str | None = None,
                 ports: str | None = None):
        self.store = store
        self.mode = (mode or os.environ.get("DAPP_EGRESS_MODE", "enforce")).strip().lower()
        raw = defaults if defaults is not None else os.environ.get("DAPP_EGRESS_DEFAULT_ALLOW", DEFAULT_ALLOW)
        self.defaults = tuple(normalize_host(h) for h in raw.split(",") if h.strip())
        self.ports = {int(p) for p in (ports or os.environ.get("DAPP_EGRESS_PORTS", "80,443")).split(",") if p.strip()}

    def decide(self, caller: Caller, host: str, port: int) -> tuple[bool, str]:
        """(allowed, reason). The address check comes later, at connect time."""
        if port not in self.ports:
            return False, f"port {port} is not allowed"
        if host_matches(host, self.defaults):
            return True, "default list"
        if host_matches(host, self.store.egress_hosts(caller.tenant, caller.subject)):
            return True, f"allowed for {caller.subject}"
        if self.mode == "log":
            return True, "not on any list (log-only mode)"
        return False, "not on the allow list"


class EgressProxy:
    """An HTTP proxy (CONNECT tunnels and plain HTTP) on its own port, run inside the gateway process."""

    def __init__(self, store: Store, heimdall: Heimdall | None, *, policy: Policy | None = None,
                 resolve: Callable[[str, int], list[str]] | None = None, allow_private: bool = False):
        self.store = store
        self.heimdall = heimdall
        self.policy = policy or Policy(store)
        self.resolve = resolve or self._resolve
        self.allow_private = allow_private       # tests only: let it reach a local server
        self.server: asyncio.AbstractServer | None = None

    @staticmethod
    def _resolve(host: str, port: int) -> list[str]:
        return sorted({ai[4][0] for ai in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})

    async def start(self, host: str = "0.0.0.0", port: int = 3128) -> int:
        self.server = await asyncio.start_server(self.handle, host, port)
        bound = self.server.sockets[0].getsockname()[1]
        log.info("egress proxy on %s:%s (mode %s, %d default hosts)", host, bound, self.policy.mode,
                 len(self.policy.defaults))
        return bound

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    # ---------------------------------------------------------------- who is calling
    def identify(self, header: str) -> Caller | None:
        """Proxy-Authorization: Basic base64(<tenant>:<credential>). A dapp app key names its own tenant and app; a
        DataOS API key or token is checked with Heimdall and means the person's own pod (user:<id>)."""
        if not header.lower().startswith("basic "):
            return None
        try:
            tenant, _, credential = base64.b64decode(header[6:].strip()).decode().partition(":")
        except (ValueError, UnicodeDecodeError):
            return None
        if not credential:
            return None
        key = self.store.lookup(credential)
        if key is not None:
            if key.app.startswith("user:"):
                return Caller(key.tenant, key.app, key.owner)
            return Caller(key.tenant, f"app:{key.app}", key.owner)
        if self.heimdall is None:
            return None
        try:
            ident: Identity | None = self.heimdall.identify(credential)
        except IdentityUnavailable:
            return None
        if ident is None:
            return None
        return Caller(tenant.strip() or "", f"user:{ident.user_id}", ident.user_id)

    # ---------------------------------------------------------------- one client connection
    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        started = time.monotonic()
        caller: Caller | None = None
        host, port, method = "", 0, ""
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=30)
        except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            writer.close()
            return
        if len(head) > MAX_HEADER:
            await self._reply(writer, 431, "request header too large")
            return
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, version = lines[0].split(" ", 2)
        except ValueError:
            await self._reply(writer, 400, "bad request line")
            return
        headers = [line for line in lines[1:] if line]
        auth = next((h.split(":", 1)[1].strip() for h in headers if h.lower().startswith("proxy-authorization:")), "")

        if method.upper() == "CONNECT":
            host, _, p = target.rpartition(":")
            host = host.strip("[]")
            port = int(p) if p.isdigit() else 443
        else:
            m = re.match(r"^http://([^/:]+)(?::(\d+))?(/.*)?$", target, re.IGNORECASE)
            if not m:
                await self._reply(writer, 400, "only http:// URLs (or CONNECT for https)")
                return
            host, port, path = m.group(1), int(m.group(2) or 80), m.group(3) or "/"

        # Heimdall is a network call: keep it off the event loop the gateway's HTTP API shares
        caller = await asyncio.get_running_loop().run_in_executor(None, self.identify, auth)
        if caller is None:
            self._record(None, host, port, method, "deny", "no or invalid proxy credentials", started)
            await self._reply(writer, 407, "proxy credentials required (tenant:DataOS key or dapp app key)",
                              extra="Proxy-Authenticate: Basic realm=\"dapp egress\"\r\n")
            return
        allowed, reason = self.policy.decide(caller, host, port)
        if not allowed:
            self._record(caller, host, port, method, "deny", reason, started)
            await self._reply(writer, 403, f"egress to {host}:{port} refused: {reason}. The owner can allow it on the "
                                           "dashboard's Egress page or with `dapp egress allow`.")
            return
        try:
            addrs = await asyncio.get_running_loop().run_in_executor(None, self.resolve, host, port)
        except OSError:
            self._record(caller, host, port, method, "deny", "name does not resolve", started)
            await self._reply(writer, 502, f"{host} does not resolve")
            return
        addrs = [a for a in addrs if self.allow_private or public_address(a)]
        if not addrs:
            self._record(caller, host, port, method, "deny", "resolves to a non-public address", started)
            await self._reply(writer, 403, f"egress to {host} refused: it resolves to a non-public address")
            return
        try:
            up_reader, up_writer = await asyncio.wait_for(asyncio.open_connection(addrs[0], port), timeout=15)
        except (TimeoutError, OSError) as e:
            self._record(caller, host, port, method, "allow", f"{reason}; connect failed: {type(e).__name__}", started)
            await self._reply(writer, 502, f"could not connect to {host}:{port}")
            return

        if method.upper() == "CONNECT":
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
        else:  # forward the request with the path only, without the proxy's own headers
            keep = [h for h in headers if not h.lower().startswith(("proxy-authorization:", "proxy-connection:"))]
            up_writer.write(f"{method} {path} {version}\r\n".encode("latin-1")
                            + "".join(f"{h}\r\n" for h in keep).encode("latin-1") + b"\r\n")
            await up_writer.drain()

        out_n, in_n = await asyncio.gather(self._pipe(reader, up_writer), self._pipe(up_reader, writer))
        self._record(caller, host, port, method, "allow", reason, started, out_n, in_n)

    @staticmethod
    async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> int:
        n = 0
        try:
            while True:
                chunk = await asyncio.wait_for(src.read(65536), timeout=IDLE_SECONDS)
                if not chunk:
                    break
                n += len(chunk)
                dst.write(chunk)
                await dst.drain()
        except (TimeoutError, ConnectionError, OSError):
            pass                     # either side went away or went idle: the connection is over
        finally:
            with contextlib.suppress(Exception):
                dst.close()
        return n

    @staticmethod
    async def _reply(writer: asyncio.StreamWriter, status: int, message: str, extra: str = "") -> None:
        reason = {400: "Bad Request", 403: "Forbidden", 407: "Proxy Authentication Required", 431: "Too Large",
                  502: "Bad Gateway"}.get(status, "Error")
        body = (message + "\n").encode()
        try:
            writer.write(f"HTTP/1.1 {status} {reason}\r\n{extra}Content-Type: text/plain\r\nContent-Length: {len(body)}\r\n"
                         f"Connection: close\r\n\r\n".encode() + body)
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    def _record(self, caller: Caller | None, host: str, port: int, method: str, decision: str, reason: str,
                started: float, out_n: int = 0, in_n: int = 0) -> None:
        try:
            self.store.record_egress(tenant=caller.tenant if caller else "", subject=caller.subject if caller else "",
                                     owner=caller.owner if caller else "", host=normalize_host(host)[:253], port=port,
                                     method=method[:16], decision=decision, reason=reason[:160], bytes_out=out_n,
                                     bytes_in=in_n, ms=int((time.monotonic() - started) * 1000))
        except Exception:  # logging must never break the connection
            log.exception("could not record an egress event")
        if decision == "deny":
            log.info("egress deny %s -> %s:%s (%s)", caller.subject if caller else "?", host, port, reason)


class RuleRequest(BaseModel):
    tenant: str
    subject: str      # user:<id> or app:<name>
    host: str


def mount_egress(api: FastAPI, *, store: Store, caller: Callable[..., Identity], admins: set[str],
                 policy: Policy) -> None:
    def may_manage(ident: Identity, tenant: str, subject: str) -> str:
        """The owner of a caller: a person owns user:<self>; an app's owner is whoever holds its gateway keys."""
        if subject.startswith("user:"):
            owner = subject[5:]
        elif subject.startswith("app:"):
            owner = store.key_owner(tenant, subject[4:]) or ""
            if not owner:
                raise HTTPException(404, f"no app {tenant}/{subject[4:]} with gateway keys")
        else:
            raise HTTPException(422, "subject is user:<id> or app:<name>")
        if ident.user_id != owner and ident.user_id not in admins:
            raise HTTPException(403, f"only {owner} may change the egress hosts of {subject}")
        return owner

    def scope(ident: Identity, everyone: bool) -> str | None:
        return None if (everyone and ident.user_id in admins) else ident.user_id

    @api.get("/admin/egress/rules")
    def rules(everyone: bool = False, ident: Identity = Depends(caller)) -> dict[str, Any]:
        return {"mode": policy.mode, "ports": sorted(policy.ports), "defaults": list(policy.defaults),
                "rules": store.egress_rules(scope(ident, everyone)), "you": ident.user_id}

    @api.post("/admin/egress/rules")
    def add_rule(body: RuleRequest, ident: Identity = Depends(caller)) -> dict[str, Any]:
        host = normalize_host(body.host)
        if not valid_rule(host):
            raise HTTPException(422, "host: a name like example.com or *.example.com (no IPs, ports or paths)")
        owner = may_manage(ident, body.tenant, body.subject)
        rule = store.add_egress_rule(tenant=body.tenant, subject=body.subject, owner=owner, host=host,
                                     added_by=ident.user_id)
        log.info("egress: %s allowed %s for %s/%s", ident.user_id, host, body.tenant, body.subject)
        return rule

    @api.delete("/admin/egress/rules/{rule_id}")
    def delete_rule(rule_id: int, ident: Identity = Depends(caller)) -> dict[str, Any]:
        rule = store.get_egress_rule(rule_id)
        if rule is None:
            raise HTTPException(404, f"no egress rule {rule_id}")
        may_manage(ident, rule["tenant"], rule["subject"])
        return {"deleted": store.delete_egress_rule(rule_id), **rule}

    @api.get("/admin/egress/events")
    def events(request: Request, subject: str | None = None, decision: str | None = None, host: str | None = None,
               since_hours: int = 24, limit: int = 200, everyone: bool = False,
               ident: Identity = Depends(caller)) -> list[dict]:
        return store.egress_events(owner=scope(ident, everyone), subject=subject, decision=decision, host=host,
                                   since_hours=since_hours, limit=limit)

    @api.get("/admin/egress/summary")
    def summary(since_hours: int = 24, everyone: bool = False, ident: Identity = Depends(caller)) -> dict[str, Any]:
        return {"mode": policy.mode, "since_hours": since_hours,
                "rows": store.egress_summary(owner=scope(ident, everyone), since_hours=since_hours)}
