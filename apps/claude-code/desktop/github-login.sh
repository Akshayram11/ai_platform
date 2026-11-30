#!/bin/bash
# Connect this machine to your GitHub account so you and Claude can push: `github-login` (once; it is kept on the machine's disk).
# GitHub shows a one-time code: open https://github.com/login/device on any device, enter it, approve. No password is typed here.
#   github-login            sign in (if needed), then set up git
#   github-login --setup    only set up git for an account already signed in (start.sh runs this)
set -uo pipefail
if [ "${1:-}" != --setup ]; then
  if gh auth status --hostname github.com >/dev/null 2>&1; then
    echo "Already connected to GitHub: $(gh api user --jq .login 2>/dev/null). 'gh auth logout' to disconnect."
  else
    BROWSER=true gh auth login --hostname github.com --git-protocol https --web --scopes repo,workflow || exit 1
  fi
fi
gh auth status --hostname github.com >/dev/null 2>&1 || exit 0
gh auth setup-git --hostname github.com >/dev/null 2>&1      # git push/pull to github.com use this account
if [ -z "$(git config --global user.email)" ]; then               # commits are attributed to the GitHub account
  user=$(timeout 15 gh api user --jq '"\(.id) \(.login) \(.name // .login)"' 2>/dev/null) || exit 0
  read -r id login name <<<"$user"
  git config --global user.name "${name:-$login}"
  git config --global user.email "${id}+${login}@users.noreply.github.com"
fi
git config --global init.defaultBranch main
[ "${1:-}" = --setup ] || echo "git is set up as $(git config --global user.name) <$(git config --global user.email)>."
