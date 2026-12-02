import asyncio
import base64

import httpx
from fastapi.testclient import TestClient

from dapp.auth import Identity
from dapp_gateway.app import create_app
from dapp_gateway.egress import EgressProxy, Policy, host_matches, public_address, valid_rule
from dapp_gateway.store import Store


class FakeHeimdall:
    def identify(self, token):
        return {"alice-key": Identity("alice"), "bob-key": Identity("bob")}.get(token)


def basic(tenant: str, credential: str) -> str:
    return "Basic " + base64.b64encode(f"{tenant}:{credential}".encode()).decode()


def test_host_rules():
    assert host_matches("github.com", ["github.com"])
    assert host_matches("api.github.com", ["*.github.com"])
    assert not host_matches("github.com", ["*.github.com"])          # like Substrate: list both
    assert not host_matches("evilgithub.com", ["*.github.com"])
    assert host_matches("GitHub.com.", ["github.com"])
    assert valid_rule("*.example.com") and valid_rule("pypi.org")
    assert not valid_rule("10.0.0.1") and not valid_rule("example.com:443") and not valid_rule("http://x.com")
    assert public_address("140.82.112.3")
    for ip in ("127.0.0.1", "10.1.2.3", "169.254.169.254", "192.168.1.1", "::1", "fd00::1", "0.0.0.0"):
        assert not public_address(ip), ip


async def _exchange(proxy_port: int, request: bytes, then: bytes = b"") -> bytes:
    r, w = await asyncio.open_connection("127.0.0.1", proxy_port)
    w.write(request)
    await w.drain()
    head = await r.readuntil(b"\r\n\r\n")
    out = head
    if then and head.startswith(b"HTTP/1.1 200"):
        w.write(then)
        await w.drain()
        out += await asyncio.wait_for(r.read(len(then)), 5)
    else:
        out += await asyncio.wait_for(r.read(), 5)
    w.close()
    return out


def test_proxy_allows_listed_hosts_refuses_the_rest_and_logs(tmp_path):
    store = Store(f"sqlite:///{tmp_path}/g.db")
    app_key = store.issue_key(tenant="ai", app="chatbot", owner="alice", rotate=False)

    async def main():
        seen: list[bytes] = []

        async def echo(reader, writer):          # stands in for an internet host
            data = await reader.read(4096)
            seen.append(data)
            if data.startswith(b"GET "):
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            else:
                writer.write(data)
            await writer.drain()
            writer.close()

        up = await asyncio.start_server(echo, "127.0.0.1", 0)
        up_port = up.sockets[0].getsockname()[1]
        policy = Policy(store, mode="enforce", defaults="allowed.test", ports=f"80,443,{up_port}")
        proxy = EgressProxy(store, FakeHeimdall(), policy=policy, allow_private=True,
                            resolve=lambda host, port: ["127.0.0.1"])
        port = await proxy.start("127.0.0.1", 0)

        # no credentials: 407
        out = await _exchange(port, f"CONNECT allowed.test:{up_port} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        assert out.startswith(b"HTTP/1.1 407")
        # a person's pod (DataOS key) to an allowed host: tunnelled, bytes pass both ways
        auth = basic("ai", "alice-key")
        out = await _exchange(port, f"CONNECT allowed.test:{up_port} HTTP/1.1\r\nProxy-Authorization: {auth}\r\n\r\n"
                              .encode(), then=b"hello")
        assert out.startswith(b"HTTP/1.1 200") and out.endswith(b"hello")
        # a host on no list: 403, and nothing reaches it
        out = await _exchange(port, f"CONNECT webhook.site:{up_port} HTTP/1.1\r\nProxy-Authorization: {auth}\r\n\r\n"
                              .encode())
        assert out.startswith(b"HTTP/1.1 403") and b"not on the allow list" in out
        # a port that isn't allowed: 403
        out = await _exchange(port, f"CONNECT allowed.test:22 HTTP/1.1\r\nProxy-Authorization: {auth}\r\n\r\n".encode())
        assert out.startswith(b"HTTP/1.1 403") and b"port 22" in out
        # the owner adds a host for their own pods: now it passes
        store.add_egress_rule(tenant="ai", subject="user:alice", owner="alice", host="*.example.org", added_by="alice")
        out = await _exchange(port, f"CONNECT api.example.org:{up_port} HTTP/1.1\r\nProxy-Authorization: {auth}\r\n\r\n"
                              .encode(), then=b"x")
        assert out.startswith(b"HTTP/1.1 200")
        # plain HTTP with an app key: forwarded with the path only and without the proxy credentials
        app_auth = basic("ai", app_key)
        out = await _exchange(port, f"GET http://allowed.test:{up_port}/v1/x HTTP/1.1\r\nHost: allowed.test\r\n"
                              f"Proxy-Authorization: {app_auth}\r\n\r\n".encode())
        assert out.startswith(b"HTTP/1.1 200") and out.endswith(b"ok")
        get = next(s for s in seen if s.startswith(b"GET "))
        assert get.startswith(b"GET /v1/x HTTP/1.1") and b"Proxy-Authorization" not in get
        await proxy.stop()
        up.close()

    asyncio.run(main())
    events = store.egress_events(owner=None, since_hours=1)
    by = {(e["subject"], e["host"], e["decision"]) for e in events}
    assert ("user:alice", "allowed.test", "allow") in by
    assert ("user:alice", "webhook.site", "deny") in by
    assert ("app:chatbot", "allowed.test", "allow") in by
    assert ("", "allowed.test", "deny") in by               # the call without credentials is recorded too
    tunnelled = next(e for e in events if e["host"] == "allowed.test" and e["method"] == "CONNECT"
                     and e["decision"] == "allow")
    assert tunnelled["bytes_out"] == 5 and tunnelled["bytes_in"] == 5
    summary = store.egress_summary(owner="alice", since_hours=1)
    assert summary[0]["denied"] >= 1 and summary[-1]["denied"] == 0            # refused hosts first
    assert {"subject": "user:alice", "host": "webhook.site", "allowed": 0, "denied": 1}.items() <= \
        next(r for r in summary if r["host"] == "webhook.site").items()


def test_proxy_never_reaches_private_addresses(tmp_path):
    store = Store(f"sqlite:///{tmp_path}/g.db")

    async def main():
        policy = Policy(store, mode="log", defaults="", ports="443")
        proxy = EgressProxy(store, FakeHeimdall(), policy=policy, resolve=lambda host, port: ["169.254.169.254"])
        port = await proxy.start("127.0.0.1", 0)
        out = await _exchange(port, f"CONNECT metadata.example.com:443 HTTP/1.1\r\nProxy-Authorization: "
                                    f"{basic('ai', 'alice-key')}\r\n\r\n".encode())
        await proxy.stop()
        return out

    out = asyncio.run(main())
    assert out.startswith(b"HTTP/1.1 403") and b"non-public" in out


def test_egress_admin_api_owner_only(tmp_path, monkeypatch):
    monkeypatch.setenv("DATAOS_FQDN", "x.dataos.cloud")
    monkeypatch.delenv("DAPP_EGRESS_PORT", raising=False)
    store = Store(f"sqlite:///{tmp_path}/g.db")
    store.issue_key(tenant="ai", app="chatbot", owner="alice", rotate=False)
    c = TestClient(create_app(store=store, heimdall=FakeHeimdall(),
                              dataos_transport=httpx.MockTransport(lambda r: httpx.Response(404, json={}))))
    alice, bob = {"apikey": "alice-key"}, {"apikey": "bob-key"}

    assert c.get("/admin/egress/rules").status_code == 401
    r = c.get("/admin/egress/rules", headers=alice).json()
    assert r["mode"] == "enforce" and "github.com" in r["defaults"] and r["rules"] == []

    ok = c.post("/admin/egress/rules", json={"tenant": "ai", "subject": "user:alice", "host": "Docs.Example.com"},
                headers=alice)
    assert ok.status_code == 200 and ok.json()["host"] == "docs.example.com"
    assert c.post("/admin/egress/rules", json={"tenant": "ai", "subject": "app:chatbot", "host": "api.example.com"},
                  headers=alice).status_code == 200
    # bob can't open hosts for alice's pods or her app, and can't add IPs or ports
    assert c.post("/admin/egress/rules", json={"tenant": "ai", "subject": "user:alice", "host": "evil.com"},
                  headers=bob).status_code == 403
    assert c.post("/admin/egress/rules", json={"tenant": "ai", "subject": "app:chatbot", "host": "evil.com"},
                  headers=bob).status_code == 403
    assert c.post("/admin/egress/rules", json={"tenant": "ai", "subject": "user:bob", "host": "10.0.0.1"},
                  headers=bob).status_code == 422

    assert len(c.get("/admin/egress/rules", headers=alice).json()["rules"]) == 2
    assert c.get("/admin/egress/rules", headers=bob).json()["rules"] == []
    rule_id = ok.json()["id"]
    assert c.delete(f"/admin/egress/rules/{rule_id}", headers=bob).status_code == 403
    assert c.delete(f"/admin/egress/rules/{rule_id}", headers=alice).json()["deleted"] == 1

    store.record_egress(tenant="ai", subject="user:alice", owner="alice", host="webhook.site", port=443,
                        method="CONNECT", decision="deny", reason="not on the allow list")
    assert len(c.get("/admin/egress/events", headers=alice).json()) == 1
    assert c.get("/admin/egress/events", headers=bob).json() == []
    assert c.get("/admin/egress/summary", headers=alice).json()["rows"][0]["denied"] == 1
