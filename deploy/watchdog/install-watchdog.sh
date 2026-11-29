#!/usr/bin/env bash
# Run as the deployment owner, from the copied source folder.
set -euo pipefail
umask 077
here=$(cd -- "$(dirname -- "$0")" && pwd -P)
base=$(cd -- "${APP_DATA_DIR:?export APP_DATA_DIR to the absolute deployment directory}" && pwd -P)
[[ "$base" != / && "$base" =~ ^/[[:alnum:]_./-]+$ ]] || { echo "Unsupported deployment path: $base" >&2; exit 1; }
[[ $(stat -c %u "$base") = "$(id -u)" && -x "$base/bin/zhiwei" ]]
[[ -f "$base/.deploy/mysql-import.ok" && -f "$base/.deploy/pg-import.ok" ]]
units="$base/config/systemd-user"
mkdir -p "$units" "$base/run" "$base/logs"
if [[ "$(loginctl show-user "$(id -un)" -p Linger --value)" != yes ]]; then
    loginctl --no-ask-password enable-linger "$(id -un)"
fi
[[ "$(loginctl show-user "$(id -un)" -p Linger --value)" = yes ]]
backup=$(mktemp -d "$base/.deploy/watchdog-backup-XXXXXXXX")
copy() {
    local src="$1" path="$2" mode="$3"
    if [[ -e "$base/$path" ]]; then
        mkdir -p "$backup/$(dirname "$path")"
        cp -p "$base/$path" "$backup/$path"
    fi
    if [[ "$src" == *.service || "$src" == *.conf ]]; then
        sed "s|@APP_DATA_DIR@|$base|g" "$here/$src" > "$base/$path.next"
        chmod "$mode" "$base/$path.next"
    else
        install -m "$mode" "$here/$src" "$base/$path.next"
    fi
    mv -T "$base/$path.next" "$base/$path"
}
copy zhiwei-watchdog bin/zhiwei-watchdog 700
copy zhiwei-watchdog.py bin/zhiwei-watchdog.py 600
copy zhiwei-logs.conf config/zhiwei-logs.conf 600
for name in zhiwei-{watchdog,logrotate}.{service,timer}; do
    copy "$name" "config/systemd-user/$name" 600
    systemctl --user link "$units/$name"
done
systemctl --user daemon-reload
systemctl --user enable --now zhiwei-watchdog.timer zhiwei-logrotate.timer
systemctl --user start zhiwei-watchdog.service zhiwei-logrotate.service
systemctl --user list-timers --all 'zhiwei-*' --no-pager
echo "Previous files, if any: $backup"
