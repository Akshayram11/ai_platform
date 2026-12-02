#!/bin/bash
# Chromium on the desktop, with the DevTools port Claude's browser tool (Playwright MCP) connects to. The workbench starts it with
# the desktop; the Chromium icon runs this too: if Chromium is already open it just opens a new window in the same browser.
# Chromium can't send the egress proxy's credentials from a proxy URL, so the desktop browser goes out directly (it is
# not in the egress log). TODO: a credential-free per-pod listener to point --proxy-server at.
unset HTTPS_PROXY HTTP_PROXY https_proxy http_proxy ALL_PROXY all_proxy
PROFILE="$HOME/.browser"
mkdir -p "$PROFILE"
SCREEN="${BROWSER_SCREEN:-1366x860}"
W="${SCREEN%x*}"; H="${SCREEN#*x}"
# --test-type hides the "unsupported --no-sandbox flag" bar (no sandbox: the container has no user namespaces).
# The first window leaves the desktop icons on the left visible; maximize it from its title bar.
exec chromium --no-sandbox --disable-dev-shm-usage --no-first-run --no-default-browser-check --disable-gpu \
  --password-store=basic --test-type --user-data-dir="$PROFILE" \
  --window-size="$((W - 130)),$((H - 70))" --window-position=120,10 \
  --remote-debugging-address=127.0.0.1 --remote-debugging-port="${CDP_CHROME_PORT:-9223}" "$@"
