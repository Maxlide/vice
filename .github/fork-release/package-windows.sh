#!/usr/bin/env bash
#
# Turns the program folder created by build-vice.ps1 into the release archive of
# this fork. Runs in an MSYS2 UCRT64 shell.
#
# Usage: package-windows.sh <release name, e.g. fork-3.11-1> <output folder>

set -o errexit -o nounset -o pipefail

release=$1
mkdir -p "$2"
output=$(cd "$2" && pwd)
repo=$(cd "$(dirname "$0")/../.." && pwd)
name=VICE-$release-win64-GTK3

programs=("$repo"/build-ucrt64/vice/GTK3VICE-*-win64*/)
if [ ${#programs[@]} -ne 1 ] || [ ! -e "${programs[0]}bin/x64sc.exe" ]; then
    echo "Expected exactly one program folder in build-ucrt64/vice, run build-vice.ps1 first." >&2
    exit 1
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
folder=$work/$name
cp -r "${programs[0]}" "$folder"
cp "$repo/README.md" "$folder/README-FORK.md"

# Licenses of everything that comes from MSYS2. The files are looked up by name,
# our own programs are not owned by any package.
owners() {
    local file path
    while read -r file; do
        for path in "$MINGW_PREFIX/bin/$file" "/usr/bin/$file" "$MINGW_PREFIX/lib/gdk-pixbuf-2.0/2.10.0/loaders/$file"; do
            if [ -e "$path" ]; then
                pacman -Qqo "$path"
                continue 2
            fi
        done
        echo "$file" >> "$work/unowned"
    done < <(find "$folder" -name '*.dll' -printf '%f\n' -o -path '*/bin/*.exe' -printf '%f\n')
    # icons are data files, so they are not found above
    pacman -Qqo "$MINGW_PREFIX/share/icons/Adwaita/index.theme" "$MINGW_PREFIX/share/icons/hicolor/index.theme"
}
touch "$work/unowned"
owners | sort -u > "$work/packages"

# Some packages come without their license
license_text() {
    case $1 in
        giflib|libvorbis|portaudio) echo "$repo/.github/fork-release/licenses/$1.txt" ;;
        libbz2) echo "$MINGW_PREFIX/share/licenses/bzip2/LICENSE" ;;
        atk|lame) echo "$MINGW_PREFIX/share/licenses/libiconv/COPYING.LIB" ;; # LGPL 2.1
        libidn2) echo "$repo/vice/COPYING" ;; # GPL 2 or later
        msys2-runtime) echo "$MINGW_PREFIX/share/licenses/libiconv/COPYING" ;; # GPL 3
        *) echo "No license known for the package $1, please add it to $0" >&2; return 1 ;;
    esac
}

licenses=$folder/licenses
mkdir "$licenses"
{
    echo "This package contains files of the following MSYS2 packages. Their sources are"
    echo "available at https://packages.msys2.org and https://repo.msys2.org/mingw/sources"
    echo
    while read -r package; do
        LC_ALL=C pacman -Qi "$package" | sed -n 's/^\(Name\|Version\|URL\|Licenses\) *: /\1: /p'
        base=${package#mingw-w64-ucrt-x86_64-}
        found=no
        for source in "$MINGW_PREFIX/share/licenses/$base" "/usr/share/licenses/$base"; do
            if [ -d "$source" ]; then
                cp -rL "$source" "$licenses/$base"
                found=yes
                break
            fi
        done
        if [ $found = no ]; then
            text=$(license_text "$base")
            mkdir "$licenses/$base"
            cp "$text" "$licenses/$base/"
        fi
        echo
    done < "$work/packages"
} > "$licenses/THIRD-PARTY.txt"

# A library that nobody owns would be missing from the list
if grep -i '\.dll$' "$work/unowned"; then
    echo "The libraries above don't belong to any MSYS2 package." >&2
    exit 1
fi

rm -f "$output/$name.zip" "$output/$name.zip.sha256"
(cd "$work" && zip -r -9 -q "$output/$name.zip" "$name")
(cd "$output" && sha256sum "$name.zip" | tee "$name.zip.sha256")
