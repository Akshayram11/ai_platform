#!/bin/bash
# The desktop's look, written on every start (so a new image brings its changes): the wallpaper, four icons on the left
# (Claude Code, Terminal, Chromium, Files: ~/Desktop is what PCManFM shows there), and a taskbar to bring back windows.
set -u
D=/opt/claude/desktop
mkdir -p "$HOME/Desktop" "$HOME/.config/pcmanfm/default" "$HOME/.config/libfm" "$HOME/.config/tint2" "$HOME/.config/openbox"

launcher() {   # file, name, comment, command, icon
  cat > "$HOME/Desktop/$1.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=$2
Comment=$3
Exec=$4
Icon=$5
Terminal=false
EOF
  chmod 755 "$HOME/Desktop/$1.desktop"
}
rm -f "$HOME"/Desktop/{1,2,3,4}-*.desktop
launcher 1-claude-code "Claude Code" "The Claude Code session (same as the web terminal)" "$D/terminal.sh claude" "$D/icons/claude-code.png"
launcher 2-terminal "Terminal" "A shell in ~/work" "$D/terminal.sh" "$D/icons/terminal.png"
launcher 3-chromium "Chromium" "The shared browser (Claude can use it too)" "$D/chromium.sh" chromium
launcher 4-files "Files" "Your files (~/work)" "pcmanfm $HOME/work" "$D/icons/files.png"

cat > "$HOME/.config/pcmanfm/default/desktop-items-0.conf" <<EOF
[*]
wallpaper_mode=crop
wallpaper_common=1
wallpaper=$D/wallpaper.png
desktop_bg=#241d38
desktop_fg=#ffffff
desktop_shadow=#000000
desktop_font=Liberation Sans 10
show_wm_menu=0
sort=name;ascending;
show_documents=0
show_trash=0
show_mounts=0
EOF
# Open launchers on double-click without asking "execute or open?" each time.
cat > "$HOME/.config/libfm/libfm.conf" <<'EOF'
[config]
quick_exec=1
single_click=0
terminal=xterm -e %s

[ui]
big_icon_size=48
small_icon_size=24
EOF
cp "$D/tint2rc" "$HOME/.config/tint2/tint2rc"
