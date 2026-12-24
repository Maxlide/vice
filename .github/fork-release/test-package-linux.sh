#!/usr/bin/env bash
#
# Installs the Debian package and checks that its programs start. To be run as
# root in a fresh container, so that missing dependencies are noticed. Without an
# argument it tests what is installed already, that requires a display.
#
# Usage: test-package-linux.sh [folder that contains the package]

set -o nounset

failed=0
display=()
if [ $# -gt 0 ]; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq && apt-get install -y -qq "$(realpath "$1")"/*.deb || exit 1
fi
# Before anything else is installed that may bring the missing libraries along
if ldd /usr/bin/{x64sc,x64dtv,x128,xscpu64,xvic,xpet,xplus4,xcbm2,xcbm5x0,vsid,c1541,petcat,cartconv} | grep 'not found'; then
    echo 'The libraries above are missing in the dependencies.' >&2
    exit 1
fi
if [ $# -gt 0 ]; then
    apt-get install -y -qq xvfb xauth || exit 1
    display=(xvfb-run -a) # GTK needs a display even for -help
fi

output=$(mktemp)
for name in x64sc x64dtv x128 xscpu64 xvic xpet xplus4 xcbm2 xcbm5x0 vsid c1541; do
    option=-help
    [ $name != c1541 ] || option=-version
    timeout 60 "${display[@]}" "/usr/bin/$name" $option > "$output" 2>&1
    result=$?
    size=$(stat -c %s "$output")
    echo "$name: exit code $result, $size bytes of output"
    if [ $result -ne 0 ] || [ "$size" -eq 0 ]; then
        head -n 5 "$output"
        failed=1
    fi
done
rm -f "$output"
for file in C64/kernal-901227-03.bin C64/gtk3_sym.vkm DRIVES/dos1541ii-251968-03.bin GLSL/builtin.frag hotkeys/hotkeys.vhk; do
    [ -s "/usr/share/vice/$file" ] || { echo "Missing: /usr/share/vice/$file"; failed=1; }
done
[ $failed = 0 ] || { echo 'Not everything works.' >&2; exit 1; }
