# Claude Code's own machine on DataOS: a web terminal (ttyd) and an on-demand shared desktop (Openbox + Chromium on Xvfb, seen
# through noVNC; Claude drives the browser through Playwright MCP and the whole screen through desktop_mcp.py), a home on its
# own Volume, and previews of apps it runs (/port/N/). Behind DataOS sign-in (dapp_proxy), owner only.
#   docker buildx build --platform linux/amd64 -f apps/claude-code/Dockerfile -t docker.io/tmdcio/dapp-claude-code:0.1.18 --push .
FROM node:22-bookworm-slim AS node

FROM python:3.12-slim
ARG CLAUDE_CODE_VERSION=2.1.330
ARG TTYD_VERSION=1.7.7
ARG PLAYWRIGHT_MCP_VERSION=0.0.86
ARG DPBS_VERSION=2.1.3
ARG TTYD_SHA256=8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55
RUN apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates less procps tmux ncurses-term \
       chromium xvfb x11vnc novnc fonts-liberation fonts-noto-color-emoji \
       openbox xterm pcmanfm scrot xdotool tint2 adwaita-icon-theme gh openssh-client \
    && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && npm install -g --no-fund --no-audit "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
       "@playwright/mcp@${PLAYWRIGHT_MCP_VERSION}" "dataproduct-builder-skills@${DPBS_VERSION}" \
    && curl -fsSL -o /usr/local/bin/ttyd \
       "https://github.com/tsl0922/ttyd/releases/download/${TTYD_VERSION}/ttyd.x86_64" \
    && echo "${TTYD_SHA256}  /usr/local/bin/ttyd" | sha256sum -c - && chmod 755 /usr/local/bin/ttyd
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv
# dapp itself, so Claude deploys with the same CLI people use (dapp_proxy/dapp_login/dapp_metrics come with it)
COPY pyproject.toml README.md /src/
COPY src /src/src
RUN uv pip install --system --no-cache "/src[gateway,mcp]" "aiohttp>=3.9,<4" && rm -rf /src
# Vulcan (the data product CLI the dataproduct-builder-skills use), from the wheel that ships with them, in its own virtualenv
# so its pins don't touch dapp's. Installed here because this dataplane can't reach PyPI at run time.
RUN uv venv /opt/vulcan --python /usr/local/bin/python3.12 \
    && uv pip install --python /opt/vulcan/bin/python --no-cache \
       "$(ls /usr/local/lib/node_modules/dataproduct-builder-skills/dpbs-docs/vulcan-*.whl)[postgres,snowflake,trino,duckdb]" \
    && ln -s /opt/vulcan/bin/vulcan /usr/local/bin/vulcan && vulcan --help >/dev/null
COPY apps/claude-code/start.sh apps/claude-code/session.sh apps/claude-code/claude-loop.sh apps/claude-code/tmux.conf \
     apps/claude-code/CLAUDE.md apps/claude-code/workspace-sync.py apps/claude-code/workbench.py \
     apps/claude-code/workbench.html apps/claude-code/desktop_mcp.py /opt/claude/
COPY apps/claude-code/desktop /opt/claude/desktop
RUN chmod 755 /opt/claude/*.sh /opt/claude/desktop/*.sh && chmod -R a+rX /opt/claude \
    && ln -s /opt/claude/desktop/github-login.sh /usr/local/bin/github-login && useradd --uid 10001 --create-home app
USER 10001
ENV PORT=8080 PYTHONUNBUFFERED=1 DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
EXPOSE 8080
CMD ["/opt/claude/start.sh"]
