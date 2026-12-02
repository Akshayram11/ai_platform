# Network egress for agents (Claude Code on DataOS)

Written 2026-12-02. Reference design: Agent Substrate's egress guide,
https://github.com/agent-substrate/substrate/blob/main/docs/guides/network-egress.md

## The problem

A Claude Code pod holds its owner's full DataOS API key (`DATAOS_RUN_AS_APIKEY`) and reads untrusted text (web pages, docs,
logs). A prompt injection can make it send data anywhere. Measured from the claude-code pod on 2026-12-02, every host
answered (HTTP code = the connection worked; nothing was blocked):

| Host | Code |
|---|---|
| api.anthropic.com | 404 |
| api.openai.com | 421 |
| github.com, pypi.org, v2.dataos.info, example.com | 200 |
| **webhook.site, pastebin.com** (exfiltration sites) | 200 |
| files.pythonhosted.org | 404 |
| 1.1.1.1 | 301 |

There is no egress filter, no allow list and no log of outbound calls.

## How Agent Substrate does it

1. In the sandbox, nftables redirect every TCP connection to a trusted tunnel client (`atunnel`). Other UDP and protocols are dropped.
2. The tunnel carries it over mTLS (with the agent's short-lived SPIFFE identity) to an egress gateway outside the sandbox.
3. The gateway applies the agent's policy, default deny: `https` rules (TLS opened, each request checked), `tls_passthrough` (by SNI),
   `http`. It never connects to loopback or link-local addresses, and checks the resolved IP.
4. DNS only resolves hostnames in the policy (NXDOMAIN otherwise).
5. Credentials are injected by the gateway (`replaceHeaders` with a secret URI or a short-lived JWT): the agent never holds them.

Steps 1 and 4 need the sandbox runtime (gVisor / microVM) and cluster rights we don't have.

## What we tried: Claude Code's own sandbox (2026-12-02)

Claude Code can sandbox every Bash command it runs (bubblewrap, own network namespace, a proxy that allows only listed domains),
set in `/etc/claude-code/managed-settings.json` so the pod's user can't change it. We built `dapp-claude-code:0.1.17` with it
(`sandbox.enabled`, `failIfUnavailable`, `allowUnsandboxedCommands: false`, `network.strictAllowlist`, `allowManagedDomainsOnly`,
WebFetch limited to the same domains) and tested bubblewrap in a throwaway app (`egress-probe`) first.

Result: **not possible on DataOS today.** In the pod: uid 1000, `CapEff 0`, `NoNewPrivs 1`, `Seccomp 2` (filter on); bubblewrap
fails with "No permissions to create a new namespace". `max_user_namespaces` is 257080, so the kernel allows them; the pod's
seccomp profile blocks them. With `failIfUnavailable` Claude would not start, so 0.1.17 was **not deployed** and the change was
reverted. (The image tag 0.1.17 exists in the registry; don't use it.)

## What can be done

| Layer | What | Who |
|---|---|---|
| A | Allow unprivileged user namespaces for agent pods (a seccomp profile that permits `unshare`/`clone` with new namespaces), then ship the 0.1.17 settings | Platform team (weighs the seccomp trade-off) |
| B | Egress proxy service (`dapp-egress`): CONNECT proxy with a per-user/app host allow list and a log of every call; `HTTPS_PROXY` in agent pods | Us |
| C | Claude's model traffic through the gateway (`ANTHROPIC_BASE_URL`), so pods don't need api.anthropic.com | Us (Anthropic key in the gateway) |
| D | **Default-deny egress NetworkPolicy** for agent pods: out only to the egress proxy, the gateway, DataOS services and DNS. Without it, B can be bypassed | Platform team |
| E | A short-lived, narrow DataOS identity per agent instead of the owner's full key | Platform team |

Without A, Claude-level rules can only limit WebFetch and ask before network commands; that is not a boundary (Bash deny
rules match the command text, not every spelling). D is the real lock; B and C make it usable.
