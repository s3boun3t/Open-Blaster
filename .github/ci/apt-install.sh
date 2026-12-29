#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
set -euo pipefail

desktop=/usr/share/applications/org.openblaster.OpenBlaster.desktop
if [[ ${1:-} == demo ]]; then
    test "$(id -u)" != 0
    test ! -e /dev/snd
    test "$(command -v open-blaster)" = /usr/bin/open-blaster
    test "$(open-blaster --version)" = "Open Blaster $2"
    open-blaster --demo --releve | python3 -B -c '
import json, sys
snap = json.load(sys.stdin)
assert snap["simulated"] and snap["card"]["key"] == "ae9"
'
    # Keep the installed entry intact. Only append the explicit safe demo flag.
    grep -Fx 'Exec=open-blaster' "$desktop"
    sed 's/^Exec=open-blaster$/Exec=open-blaster --demo/' "$desktop" > "$HOME/demo.desktop"
    gio launch "$HOME/demo.desktop"
    window=$(timeout 15 xdotool search --sync --onlyvisible --limit 1 --name '^Open Blaster$')
    pid=$(xdotool getwindowpid "$window")
    test "$(tr '\0' ' ' < "/proc/$pid/cmdline")" = '/usr/bin/python3 -B /usr/lib/open-blaster/python/overview.py --demo '
    echo "Desktop demo: $window, PID $pid, version $2"
    kill -TERM "$pid"
    # shellcheck disable=SC2016
    timeout 5 bash -c 'while kill -0 "$1" 2>/dev/null; do sleep .05; done' _ "$pid"
    exit 0
fi

# This entry point is only for the disposable GitHub Actions guest.
test "${OPENBLASTER_CI_APT:-}" = 1
test -f /.dockerenv
test "$(id -u)" = 0
test ! -e /dev/snd
test ! -e /run/user
# shellcheck source=/dev/null
source /etc/os-release
test "$ID:$VERSION_ID:$(dpkg --print-architecture)" = ubuntu:26.04:amd64
test ! -e /usr/bin/open-blaster
test ! -e /usr/lib/open-blaster
test ! -e /usr/lib/python3/dist-packages/gi
test ! -e /usr/bin/meson
export DEBIAN_FRONTEND=noninteractive
cd /packages
sha256sum --strict -c SHA256SUMS
candidate=(open-blaster_*.deb)
test "${#candidate[@]}" = 1
version=$(dpkg-deb -f "${candidate[0]}" Version)
home=/tmp/demo-user
prefs=$home/.config/open-blaster/preferences.json
install -d -o nobody -g nogroup -m 700 "$home" "$home/runtime" "$home/.config" "$home/.config/open-blaster"
printf '%s\n' '{"theme":"dark","language":"fr"}' > "$prefs"
chown nobody:nogroup "$prefs"
cp "$prefs" /tmp/preferences.expected

verify_payload() {
    local package=$1 root=$2 extracted
    extracted=$(mktemp -d)
    dpkg-deb -x "$package" "$extracted"
    # Ubuntu 26.04 filters /usr/share/doc/* except copyright and changelog.*.
    # Only the duplicate is omitted. The runtime notice remains mandatory.
    (cd "$extracted" && find . -type f ! -path './usr/share/doc/open-blaster/THIRD_PARTY_NOTICES.md' \
        -exec sha256sum {} +) > /tmp/expected.sha256
    (cd "$root" && sha256sum --strict --quiet -c /tmp/expected.sha256)
}

verify_installed() {
    local package=$1 expected=$2
    test "$(dpkg-query -W -f='${db:Status-Status} ${Version}' open-blaster)" = "installed ${expected/-/\~}"
    # At equal versions, dpkg's status alone cannot prove which payload ran.
    verify_payload "$package" /
    runuser -u nobody -- env -i HOME="$home" PATH=/usr/bin:/bin LC_ALL=C.UTF-8 \
        XDG_RUNTIME_DIR="$home/runtime" GSETTINGS_BACKEND=memory GTK_A11Y=none \
        GDK_BACKEND=x11 GSK_RENDERER=cairo ALSA_CONFIG_PATH=/dev/null \
        xvfb-run -a dbus-run-session -- bash /apt-install.sh demo "$expected"
    cmp /tmp/preferences.expected "$prefs"
}

apt-get update
case "$1" in
    fresh)
        apt-get install -y --no-install-recommends "./${candidate[0]}"
        ;;
    upgrade)
        # The runner has verified the pinned release before mounting this directory.
        references=(/reference/*.deb)
        test "${#references[@]}" = 1
        reference=${references[0]}
        previous=$(dpkg-deb -f "$reference" Version)
        apt-get install -y --no-install-recommends "$reference"
        ;;
    *) exit 2 ;;
esac
# Resolve the application dependencies first, before installing the test tools.
apt-get install -y --no-install-recommends libglib2.0-bin xvfb xauth xdotool dbus-daemon fonts-dejavu-core
if [[ $1 == upgrade ]]; then
    verify_installed "$reference" "${previous/\~/-}"
    echo "Published package verified"
    if dpkg --compare-versions "$version" eq "$previous"; then
        echo "Reinstalling the candidate at the same Debian version"
        apt-get install -y --no-install-recommends --reinstall "./${candidate[0]}"
    else
        dpkg --compare-versions "$version" gt "$previous"
        apt-get install -y --no-install-recommends "./${candidate[0]}"
    fi
fi
verify_installed "${candidate[0]}" "${version/\~/-}"
apt-get remove -y open-blaster
test ! -e /usr/bin/open-blaster
test ! -e /usr/lib/open-blaster
test ! -e "$desktop"
test "$(dpkg-query -W -f='${db:Status-Status}' open-blaster 2>/dev/null || true)" != installed
cmp /tmp/preferences.expected "$prefs"
echo "Removal and user preferences verified"
