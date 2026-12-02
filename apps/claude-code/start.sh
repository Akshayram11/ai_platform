#!/bin/bash
# Start the terminal (ttyd), the workbench (one page: terminal + on-demand browser) and the DataOS sign-in proxy in front.
set -euo pipefail
# Home: on the machine's own disk (a DataOS Volume mounted at DAPP_HOME_DIR) when there is one and it is writable, so
# everything survives restarts: code, .git, virtualenvs, the browser's sign-ins. Otherwise under /tmp (lost on restart).
# Either way ~/work and Claude's conversations are also copied to the owner's immortal-obj objects (workspace-sync.py).
PERSISTENT=0
if [ -n "${DAPP_HOME_DIR:-}" ] && mkdir -p "$DAPP_HOME_DIR" 2>/dev/null && [ -w "$DAPP_HOME_DIR" ]; then
  export HOME="$DAPP_HOME_DIR"; PERSISTENT=1
else
  [ -n "${DAPP_HOME_DIR:-}" ] && echo "[start] $DAPP_HOME_DIR is not writable: using /tmp (nothing outside ~/work is kept)" >&2
  export HOME=/tmp/claude-home
fi
WORK="$HOME/work"
mkdir -p "$WORK" "$HOME/.claude"
chmod 700 "$HOME"

# Ways to reach Claude:
#  - CLAUDE_CODE_OAUTH_TOKEN in the app's secret (from `claude setup-token`, valid for a year): you stay signed in
#    through restarts and pod moves;
#  - ANTHROPIC_API_KEY in the app's secret: Claude Code uses it (via apiKeyHelper, so the terminal's `env` doesn't
#    show it);
#  - neither: sign in with your Claude account inside the terminal (`/login`). That login is kept under $HOME, which
#    lives in /tmp: whenever DataOS restarts or moves the pod you sign in again.
umask 077
if [ -n "${ANTHROPIC_API_KEY:-}" ]; then
  printf '%s' "$ANTHROPIC_API_KEY" > "$HOME/.anthropic-key"
  cat > "$HOME/.claude/settings.json" <<JSON
{"apiKeyHelper": "cat $HOME/.anthropic-key", "env": {"DISABLE_AUTOUPDATER": "1"}}
JSON
else
  [ -f "$HOME/.claude/settings.json" ] || echo '{"env": {"DISABLE_AUTOUPDATER": "1"}}' > "$HOME/.claude/settings.json"
fi
unset ANTHROPIC_API_KEY
# Trust the workspace up front. With an API key or token, skip the first-run screens too; without one, keep them: they
# end with the Claude sign-in. An existing file is kept (it holds the sign-in).
ONBOARDED=false
{ [ -s "$HOME/.anthropic-key" ] || [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ]; } && ONBOARDED=true
[ -f "$HOME/.claude.json" ] || cat > "$HOME/.claude.json" <<JSON
{"hasCompletedOnboarding": $ONBOARDED, "projects": {"$WORK": {"hasTrustDialogAccepted": true}}}
JSON
# A file from an earlier start without a token still says "not onboarded", and Claude would ask for a sign-in although the app now
# has a token or key: mark it done (nothing else in the file is touched; a real login stays).
if [ "$ONBOARDED" = true ]; then
  python - "$HOME/.claude.json" <<'PY' || echo "[start] could not update ~/.claude.json" >&2
import json, sys
path = sys.argv[1]
try:
    cfg = json.load(open(path))
except ValueError:
    sys.exit(0)
if not cfg.get("hasCompletedOnboarding"):
    cfg["hasCompletedOnboarding"] = True
    json.dump(cfg, open(path, "w"))
PY
fi
umask 022

# Data product skills (npx dataproduct-builder-skills, preinstalled in the image): the skills go to ~/.claude/skills (Claude
# Code's own, in every folder) and the docs to ~/dpbs-docs, linked from ~/work. Again only when the image brings a new version.
DPBS=/usr/local/lib/node_modules/dataproduct-builder-skills
if [ -d "$DPBS" ]; then
  DPBS_VERSION=$(node -p "require('$DPBS/package.json').version" 2>/dev/null || echo "?")
  if [ "$(cat "$HOME/.dpbs-version" 2>/dev/null)" != "$DPBS_VERSION" ]; then
    if (cd "$HOME" && printf '2\n' | timeout 60 dataproduct-builder-skills >/dev/null 2>&1); then
      echo "$DPBS_VERSION" > "$HOME/.dpbs-version"
    else
      echo "[start] could not install the data product skills" >&2
    fi
  fi
  [ -e "$WORK/dpbs-docs" ] || ln -s "$HOME/dpbs-docs" "$WORK/dpbs-docs"
fi

# GitHub: `github-login` once in the terminal (kept on the disk), or a token in the app's secret (GITHUB_TOKEN, see dapp.yaml).
# Either way git push to github.com then works for you and Claude. The token is not left in the environment.
if [ -n "${GITHUB_TOKEN:-}" ]; then
  printf '%s' "$GITHUB_TOKEN" | env -u GITHUB_TOKEN -u GH_TOKEN gh auth login --hostname github.com --with-token >/dev/null 2>&1 \
    || echo "[start] the GitHub token in the app's secret was not accepted" >&2
fi
unset GITHUB_TOKEN GH_TOKEN
timeout 30 /opt/claude/desktop/github-login.sh --setup || true
# The shared browser for Claude: Playwright MCP over CDP on 127.0.0.1:9222. Nothing runs until Claude uses it: the workbench
# starts Chromium on the first connection and stops it after BROWSER_IDLE_MINUTES (default 15) unused.
# The desktop for Claude: screenshots of the whole screen, and the real mouse and keyboard (desktop_mcp.py). The page's
# "Take over" pauses it. Both are registered again on every start (the home may already have them).
for mcp in browser desktop; do claude mcp remove --scope user "$mcp" >/dev/null 2>&1 || true; done
claude mcp add --scope user browser -- playwright-mcp --cdp-endpoint http://127.0.0.1:9222 >/dev/null 2>&1 \
  || echo "[start] could not register the browser MCP for Claude" >&2
claude mcp add --scope user desktop -- python /opt/claude/desktop_mcp.py >/dev/null 2>&1 \
  || echo "[start] could not register the desktop MCP for Claude" >&2
rm -f /tmp/desktop-paused /tmp/desktop-claude-active
# The DataOS documentation (GitBook's MCP: search and read v2.dataos.info), so Claude checks the docs instead of guessing.
# DAPP_CLAUDE_DOCS_MCP="" turns it off; another URL replaces it. Public, no credentials.
DOCS_MCP="${DAPP_CLAUDE_DOCS_MCP-https://v2.dataos.info/~gitbook/mcp}"
claude mcp remove --scope user dataos-docs >/dev/null 2>&1 || true
if [ -n "$DOCS_MCP" ]; then
  claude mcp add --scope user --transport http dataos-docs "$DOCS_MCP" >/dev/null 2>&1 \
    || echo "[start] could not register the DataOS docs MCP for Claude" >&2
fi

# dapp inside the terminal: DataOS gives this pod its owner's identity (DATAOS_RUN_AS_USER/APIKEY); there's no
# dataos-ctl here, so dapp writes through the API.
export DAPP_WRITER=api DAPP_DEFAULT_COMPUTE="${DAPP_DEFAULT_COMPUTE:-ai-compute}"
export DATAOS_FQDN="${DATAOS_FQDN:?DATAOS_FQDN must be set}"
# Egress: the internet only through the gateway's egress proxy, which allows listed hosts (dashboard Egress page,
# `dapp egress allow`) and logs every connection. Claude, git, gh, pip, uv, npm and curl all use these variables. The proxy
# knows this machine by its owner's DataOS key (already in this environment). DataOS itself and services inside it go
# direct. DAPP_EGRESS_PROXY="" turns it off. Not a lock on its own: a process can unset them until the platform's
# NetworkPolicy makes the proxy the only way out (docs/egress.md).
EGRESS_PROXY="${DAPP_EGRESS_PROXY-dapp-gateway:3128}"
if [ -n "$EGRESS_PROXY" ] && [ -n "${DATAOS_RUN_AS_APIKEY:-}" ]; then
  PROXY_URL=$(EGRESS_PROXY="$EGRESS_PROXY" python - <<'PY'
import os
from urllib.parse import quote
t, k = os.environ.get("DATAOS_TENANT_ID", ""), os.environ["DATAOS_RUN_AS_APIKEY"]
print(f"http://{quote(t, safe='')}:{quote(k, safe='')}@{os.environ['EGRESS_PROXY']}")
PY
)
  NO_PROXY_LIST="localhost,127.0.0.1,::1,.svc,.cluster.local,${DATAOS_FQDN},dapp-gateway,immortal-obj,dapp-monitor,dapp-traces,demo-pg"
  export HTTPS_PROXY="$PROXY_URL" HTTP_PROXY="$PROXY_URL" https_proxy="$PROXY_URL" http_proxy="$PROXY_URL" \
         NO_PROXY="$NO_PROXY_LIST" no_proxy="$NO_PROXY_LIST"
  unset PROXY_URL
fi
# Only the owner gets through, whatever the app's access list says: the terminal acts as them.
export DAPP_PROXY_ONLY="${DATAOS_RUN_AS_USER:?DataOS did not set DATAOS_RUN_AS_USER}"
BASE="${ROOT_PATH:-/}"

# Gateway tools Claude gets by default (DAPP_CLAUDE_TOOLS, space separated; "" for none): dapp-monitor = status and logs of
# apps and services, at any time. `dapp tool connect` registers a small stdio bridge that signs every call with this pod's
# DataOS identity, so the gateway checks and records who uses it. A tool that isn't on the gateway, or that this person may
# not use, is skipped. Before the terminal opens (so Claude starts with it), but at most 30 s each.
for t in ${DAPP_CLAUDE_TOOLS-dapp-monitor}; do
  claude mcp remove --scope user "$t" >/dev/null 2>&1 || true
  timeout 30 dapp tool connect "$t" >/dev/null 2>&1 \
    || echo "[start] gateway tool $t not added for Claude (not on the gateway, or not allowed for you)" >&2
done

# Bring back what was saved before the terminal opens; only if that worked, keep saving (a failed restore must not
# overwrite the saved copy with an empty folder).
# On the machine's own disk the restore happens once (the first start, to bring over what was saved before): after that
# the disk is newer than the saved copy, and pulling would overwrite recent work.
SYNC_PID=""
RESTORED="$HOME/.dapp-restored"
if [ "$PERSISTENT" = 1 ] && [ -f "$RESTORED" ]; then
  echo "[start] home is on the machine's disk: nothing to restore" >&2
  python /opt/claude/workspace-sync.py &
  SYNC_PID=$!
elif timeout 180 python /opt/claude/workspace-sync.py pull; then
  [ "$PERSISTENT" = 1 ] && touch "$RESTORED"
  python /opt/claude/workspace-sync.py &
  SYNC_PID=$!
else
  echo "[start] workspace not restored: changes in ~/work are NOT saved until the app restarts" >&2
fi
cp /opt/claude/CLAUDE.md "$WORK/CLAUDE.md"   # always the guide that matches this image
# DataOS stops the pod with SIGTERM: let the sync save one last time before we go.
trap '[ -n "$SYNC_PID" ] && kill -TERM "$SYNC_PID" && wait "$SYNC_PID"; exit 0' TERM INT

ttyd --interface lo --port 7681 --writable --base-path "${BASE%/}/term" \
     -t fontSize=14 -t "titleFixed=Claude Code on DataOS" -t disableLeaveAlert=true \
     /opt/claude/session.sh &
TTYD_PID=$!
python /opt/claude/workbench.py &
WORKBENCH_PID=$!
DAPP_UPSTREAM=http://127.0.0.1:7680 python -m uvicorn dapp_proxy:app --host 0.0.0.0 --port "$PORT" \
     --proxy-headers --log-level warning &
PROXY_PID=$!
# If the terminal, the workbench or the proxy stops, save and stop the container so DataOS restarts everything.
wait -n "$TTYD_PID" "$WORKBENCH_PID" "$PROXY_PID"
[ -n "$SYNC_PID" ] && kill -TERM "$SYNC_PID" && wait "$SYNC_PID"
exit 1
