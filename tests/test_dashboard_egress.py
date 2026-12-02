"""The Egress page: where pods and apps went, what was refused, and the allow list the owner manages."""
import re
from typing import ClassVar

import pytest
from test_dashboard import FakeGateway


class EgressGateway(FakeGateway):
    calls: ClassVar[list] = []

    def egress_rules(self):
        return {"mode": "enforce", "ports": [80, 443], "defaults": ["github.com", "pypi.org"],
                "rules": [{"id": 7, "tenant": "engineering", "subject": "user:alice", "owner": "alice",
                           "host": "api.example.com", "added_by": "alice", "created": "2026-12-02T10:00:00+00:00"}]}

    def egress_summary(self, since_hours=24):
        return {"mode": "enforce", "since_hours": since_hours,
                "rows": [{"subject": "user:alice", "host": "webhook.site", "allowed": 0, "denied": 3, "bytes_out": 0,
                          "bytes_in": 0, "last": "2026-12-02T10:05:00+00:00"},
                         {"subject": "user:alice", "host": "github.com", "allowed": 12, "denied": 0, "bytes_out": 20480,
                          "bytes_in": 409600, "last": "2026-12-02T10:04:00+00:00"}]}

    def egress_events(self, **params):
        self.calls.append(("events", params))
        return [{"ts": "2026-12-02T10:05:00+00:00", "tenant": "engineering", "subject": "user:alice", "owner": "alice",
                 "host": "webhook.site", "port": 443, "method": "CONNECT", "decision": "deny",
                 "reason": "not on the allow list", "bytes_out": 0, "bytes_in": 0, "ms": 3}]

    def add_egress_rule(self, tenant, subject, host):
        self.calls.append(("add", tenant, subject, host))
        return {"id": 8, "tenant": tenant, "subject": subject, "host": host}

    def delete_egress_rule(self, rule_id):
        self.calls.append(("rm", rule_id))
        return {"deleted": 1}


@pytest.fixture
def c(monkeypatch):
    import test_dashboard
    EgressGateway.calls = []
    monkeypatch.setattr(test_dashboard, "FakeGateway", EgressGateway)
    return test_dashboard.signed_in_with_fakes(monkeypatch)


def test_egress_page_shows_refused_hosts_and_the_allow_list(c):
    html = c.get("/egress?since=168&show=blocked").text
    assert "<h1>Egress</h1>" in html and "are <b>refused</b>" in html and 'aria-current="page"' in html
    assert "webhook.site" in html and '<span class="pill bad">3</span>' in html and "not on the allow list" in html
    assert "api.example.com" in html and "<code>github.com</code>" in html
    assert EgressGateway.calls[-1] == ("events", {"since_hours": 168, "limit": 100, "decision": "deny"})


def test_owner_allows_and_removes_hosts(c):
    token = re.search(r'name="csrf" value="([^"]+)"', c.get("/egress").text).group(1)
    r = c.post("/egress/allow", data={"host": "docs.example.com", "app": "", "csrf": token}, follow_redirects=False)
    assert r.status_code == 303 and "allowed+for" in r.headers["location"]
    who = EgressGateway.calls[-1][2]
    assert EgressGateway.calls[-1][0] == "add" and who.startswith("user:") and EgressGateway.calls[-1][3] == "docs.example.com"
    c.post("/egress/allow", data={"host": "api.x.com", "app": "chatbot", "csrf": token}, follow_redirects=False)
    assert EgressGateway.calls[-1] == ("add", "engineering", "app:chatbot", "api.x.com")
    c.post("/egress/remove/7", data={"csrf": token}, follow_redirects=False)
    assert EgressGateway.calls[-1] == ("rm", 7)
    assert c.post("/egress/remove/7", data={"csrf": "wrong"}, follow_redirects=False).status_code == 403
