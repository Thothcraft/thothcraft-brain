#!/usr/bin/env bash
# Run interactively as the desktop owner. Never pass credentials on the command line.
set -euo pipefail
umask 077
export PATH="$HOME/.local/bin:$PATH"
data="$HOME/.local/share/thothcraft/obsidian-sync"
ob="$data/node_modules/.bin/ob"
vault="$HOME/Thothcraft/Obsidian"
unit="$HOME/.config/systemd/user/thothcraft-obsidian.service"
case "${1:-connect}" in
  status)
    "$ob" sync-list-local --json
    systemctl --user is-active thothcraft-obsidian.service || true
    exit ;;
  stop)
    systemctl --user disable --now thothcraft-obsidian.service
    exit ;;
  connect|install) ;;
  *) echo "Use install, connect, status or stop." >&2; exit 2 ;;
esac
command -v setfacl >/dev/null || { echo 'Install the acl package first.' >&2; exit 1; }
node -e 'if (Number(process.versions.node.split(".")[0]) < 22) process.exit(1)'
mkdir -p "$data"
if [[ ! -x "$ob" ]]; then
  npm install --prefix "$data" --no-audit --no-fund obsidian-headless@0.0.14
fi
(cd "$data" && node -e 'new (require("better-sqlite3"))(":memory:").close()')
mkdir -p "$(dirname "$unit")"
cat >"$unit" <<'UNIT'
[Unit]
Description=Thothcraft private Obsidian vault sync
After=network-online.target
[Service]
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=%h/.local/share/thothcraft/obsidian-sync/node_modules/.bin/ob sync --path %h/Thothcraft/Obsidian --continuous
Restart=on-failure
RestartSec=30
StandardOutput=null
StandardError=null
UMask=0077
NoNewPrivileges=true
[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
[[ "${1:-connect}" != install ]] || exit 0
[[ -t 0 ]] || { echo 'Use an interactive terminal to sign in.' >&2; exit 1; }
if [[ -L "$vault" || -L "$HOME/Thothcraft" || -e "$vault" ]]; then
  echo "Refusing to merge an existing folder. Check sync status before reconnecting." >&2; exit 1
fi
"$ob" login
"$ob" sync-list-remote
read -r -p "Existing remote vault ID or name to sync to this Brain: " remote
[[ -n "$remote" ]] || exit 2
mkdir -p "$HOME/Thothcraft"
mkdir -m 700 "$vault"
"$ob" sync-setup --vault "$remote" --path "$vault" --device-name "Thothcraft Edge Brain"
"$ob" sync-config --path "$vault" --mode bidirectional --conflict-strategy conflict --configs ""
"$ob" sync --path "$vault"
# Only the approved Brain UID can create a new root-level note. Keep auth material outside the share.
mkdir -p "$vault/.obsidian"
setfacl -m u:10001:rwx,d:u:10001:r-X,d:u:"$(id -u)":rwX,d:o:--- "$vault"
setfacl -m u:10001:--x "$vault/.obsidian"
systemctl --user enable --now thothcraft-obsidian.service
systemctl --user is-active thothcraft-obsidian.service
echo 'In Thothcraft, choose Settings → Integrations → Obsidian → Obsidian.'
