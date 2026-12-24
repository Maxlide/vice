#!/usr/bin/env bash
#
# Turns the files created by "build-vice.sh --prefix /usr" into the Debian
# package of this fork. The package fits the distribution it is built on.
#
# Usage: package-linux.sh <release name, e.g. fork-3.11-1> <output folder> [build folder]

set -o errexit -o nounset -o pipefail

release=$1
mkdir -p "$2"
output=$(cd "$2" && pwd)
build=${3:-$HOME/vice-build}
repo=$(cd "$(dirname "$0")/../.." && pwd)
vice=$build/src/vice

version=${release#fork-}
if [[ ! $version =~ ^[0-9][A-Za-z0-9.+~-]*$ ]]; then
    echo "Not usable as a package version: $version" >&2
    exit 1
fi
if [ ! -x "$build/package/usr/bin/x64sc" ]; then
    echo "Nothing found in $build/package, run build-vice.sh --prefix /usr first." >&2
    exit 1
fi
. /etc/os-release
arch=$(dpkg --print-architecture)
name=VICE-$release-$ID$VERSION_ID-$arch-GTK3.deb

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
root=$work/root
cp -a "$build/package" "$root"
# The index of all info files belongs to the system, not to a package
rm -f "$root/usr/share/info/dir"

find "$root/usr/bin" -type f -exec sh -c 'file -b "$1" | grep -q ^ELF && strip --strip-unneeded "$1"' _ {} \;

for file in "$vice"/data/common/*.desktop; do
    install -Dm644 -t "$root/usr/share/applications" "$file"
done
for file in "$vice"/data/common/vice-*_{32,48,64,256}.png; do
    icon=$(basename "$file" .png)
    size=${icon##*_}
    install -Dm644 "$file" "$root/usr/share/icons/hicolor/${size}x$size/apps/${icon%_*}.png"
done

doc=$root/usr/share/doc/vice-fork
install -Dm644 "$repo/README.md" "$doc/README-FORK.md"
{
    cat "$vice/build/debian/copyright.header"
    gawk -f "$vice/build/github-actions/contributors.awk" "$vice/src/infocontrib.h"
    cat "$vice/build/debian/copyright.footer"
} > "$doc/copyright"

# Find out which packages contain the libraries. The tool insists on being
# called in a source package.
mkdir -p "$work/source/debian"
echo 'Source: vice-fork' > "$work/source/debian/control"
mapfile -t programs < <(find "$root/usr/bin" -type f -exec sh -c 'file -b "$1" | grep -q ^ELF && echo "$1"' _ {} \;)
depends=$(cd "$work/source" && dpkg-shlibdeps -O "${programs[@]}" | sed -n 's/^shlibs:Depends=//p')
[ -n "$depends" ] || { echo "The dependencies could not be determined." >&2; exit 1; }

mkdir "$root/DEBIAN"
cat > "$root/DEBIAN/control" <<EOF
Package: vice-fork
Version: $version
Architecture: $arch
Maintainer: $(git -C "$repo" log -1 --format='%an <%ae>')
Section: contrib/otherosfs
Priority: optional
Installed-Size: $(du -ks "$root" | cut -f 1)
Depends: $depends
Conflicts: vice, gtk3vice, sdl2vice, sdl1vice, headlessvice
Homepage: https://github.com/Maxlide/vice
Description: Versatile Commodore Emulator, unofficial extended fork (GTK3)
 Emulates Commodore 8-bit computers: C64, C64DTV, C128, VIC20, Plus/4, CBM-II
 and PET. This package also contains the ROM files to run the emulators.
 .
 This is not a package of the VICE team. Please do not report bugs that only
 occur in this fork to them.
EOF

chmod -R u=rwX,go=rX "$root"
rm -f "$output/$name" "$output/$name.sha256"
dpkg-deb --root-owner-group -Zxz --build "$root" "$output/$name"
(cd "$output" && sha256sum "$name" | tee "$name.sha256")
