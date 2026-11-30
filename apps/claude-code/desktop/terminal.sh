#!/bin/bash
# A terminal window on the desktop. "claude" attaches to the same Claude Code session as the web terminal (one tmux session, so
# both show the same conversation); anything else is a plain shell in ~/work.
COLORS=(-fa "Liberation Mono" -fs 11 -bg "#1b1726" -fg "#ece8f5" -cr "#b79cf0" -geometry 120x34 +sb -sl 5000)
if [ "${1:-}" = claude ]; then
  exec xterm "${COLORS[@]}" -T "Claude Code" -e /opt/claude/session.sh
fi
cd "$HOME/work" 2>/dev/null || cd "$HOME"
exec xterm "${COLORS[@]}" -T "Terminal" -e bash --rcfile /opt/claude/desktop/bashrc -i
