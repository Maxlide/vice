#!/usr/bin/env bash
#
# Builds VICE (GTK3) for Linux from the current state of this repository. Made
# for WSL, where the repository is on a Windows drive, but works on any Linux.
# The counterpart for Windows is build-vice.ps1.

set -euo pipefail

usage() {
    cat <<'EOF'
Usage: ./build-vice.sh [options]

The build happens in a folder of its own in the Linux file system, the
repository is only read. Uncommitted changes to tracked files are included,
new files only after "git add".

  -c, --commits-only  only build the last commit, leave out uncommitted changes
  -r, --rebuild       configure and compile everything from scratch
  -s, --start         start x64sc after the build
  -j, --jobs N        number of parallel compiler processes
  -d, --dir FOLDER    build folder (default: ~/vice-build)
      --prefix PATH   build for an installation in PATH, e.g. /usr, to create a
                      package. The files are put in FOLDER/package instead.
  -h, --help          show this help

The programs are installed in FOLDER/install/bin, root is not needed.
EOF
}

fail() { echo "ERROR: $*" >&2; exit 1; }

commits_only=0 rebuild=0 start=0
jobs=$(nproc); jobs=$((jobs > 3 ? jobs - 2 : 1))
build=$HOME/vice-build prefix=''
while [ $# -gt 0 ]; do
    case $1 in
        -c|--commits-only) commits_only=1 ;;
        -r|--rebuild) rebuild=1 ;;
        -s|--start) start=1 ;;
        -j|--jobs) [ $# -ge 2 ] || fail "$1 needs a number"; jobs=$2; shift ;;
        -d|--dir) [ $# -ge 2 ] || fail "$1 needs a folder"; build=$2; shift ;;
        --prefix) [[ ${2:-} == /* ]] || fail "$1 needs an absolute path"; prefix=$2; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; fail "Unknown option: $1" ;;
    esac
    shift
done
[[ $jobs =~ ^[1-9][0-9]*$ ]] || fail "Not a valid number of processes: $jobs"
[ "$(id -u)" != 0 ] || fail "Please run this as a normal user, not as root."

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
build=$(realpath -m -- "$build")
[[ $build != *[[:space:]]* ]] || fail "The build folder must not contain spaces: $build"
case $build/ in "$repo"/*) fail "The build folder must be outside of the repository: $build" ;; esac
src=$build/src
destdir=''
if [ -n "$prefix" ]; then
    [ $start = 0 ] || fail "--start is not possible together with --prefix"
    destdir=$build/package
else
    prefix=$build/install
fi

# WSL appends the Windows PATH. Programs from there are not wanted, and
# searching those folders makes configure slow.
PATH=$(tr ':' '\n' <<<"$PATH" | grep -v '^/mnt/[a-z]/' | paste -sd:)

# --- required and optional packages ------------------------------------------

has_header() { echo "#include <$1>" | cc -E -x c - >/dev/null 2>&1; }

missing=()
while read -r program package; do
    command -v "$program" >/dev/null || missing+=("$package")
done <<'EOF'
git git
cc build-essential
c++ build-essential
make build-essential
autoconf autoconf
automake automake
pkg-config pkg-config
byacc byacc
flex flex
gawk gawk
xa xa65
makeinfo texinfo
dos2unix dos2unix
EOF
if command -v cc >/dev/null && command -v pkg-config >/dev/null; then
    pkg-config --exists gtk+-3.0 || missing+=(libgtk-3-dev)
    while read -r header package; do
        has_header "$header" || missing+=("$package")
    done <<'EOF'
GL/glew.h libglew-dev
alsa/asoundlib.h libasound2-dev
pulse/simple.h libpulse-dev
curl/curl.h libcurl4-openssl-dev
libevdev-1.0/libevdev/libevdev.h libevdev-dev
png.h libpng-dev
gif_lib.h libgif-dev
pcap.h libpcap-dev
EOF
else
    missing+=(libgtk-3-dev libglew-dev libasound2-dev libpulse-dev libcurl4-openssl-dev
              libevdev-dev libpng-dev libgif-dev libpcap-dev)
fi
if [ ${#missing[@]} -gt 0 ]; then
    echo "Please install the missing packages first:" >&2
    echo "  sudo apt install $(printf '%s\n' "${missing[@]}" | sort -u | paste -sd' ')" >&2
    exit 1
fi

options=(--enable-option-checking=fatal "--prefix=$prefix" --enable-gtk3ui
         --disable-arch --disable-html-docs --disable-pdf-docs
         --enable-catweasel --enable-cpuhistory --enable-ethernet --enable-midi
         --with-alsa --with-pulse --with-gif --with-libcurl --with-png)
optional=()
while read -r header option package; do
    if has_header "$header"; then options+=("$option"); else optional+=("$package"); fi
done <<'EOF'
FLAC/stream_decoder.h --with-flac libflac-dev
vorbis/vorbisfile.h --with-vorbis libvorbis-dev
mpg123.h --with-mpg123 libmpg123-dev
lame/lame.h --with-lame libmp3lame-dev
portaudio.h --with-portaudio portaudio19-dev
EOF
# Link LAME like the other libraries. By default VICE loads libmp3lame.so while
# running, a file that only the development package contains.
[[ " ${options[*]} " != *' --with-lame '* ]] || options+=(--with-static-lame)
if [ ${#optional[@]} -gt 0 ]; then
    echo "Note: building without some audio features. To get them: sudo apt install ${optional[*]}"
fi

# --- bring the build folder to the requested state ---------------------------

SECONDS=0
git -C "$repo" rev-parse --git-dir >/dev/null || fail "Git cannot read the repository: $repo"
# Without tags (shallow clone) VICE is built without a revision number.
revision=$(git -C "$repo" describe --tags --match 'r[0-9]*' --abbrev=0 HEAD 2>/dev/null || true)
revision=${revision#r}
[ -z "$revision" ] || options+=("SVN_REVISION_OVERRIDE=$revision")

if [ ! -e "$src/.git/vice-build" ]; then
    if [ -d "$build" ] && [ -n "$(ls -A "$build")" ]; then
        fail "The folder exists but was not created by this script: $build"
    fi
    mkdir -p "$src"
    git init --quiet "$src"
    touch "$src/.git/vice-build"
fi
exec 9>"$src/.git/vice-build"
flock -n 9 || fail "Another build is already running in $build"

# Borrow the objects of the repository instead of copying its whole history.
git -C "$repo" rev-parse --path-format=absolute --git-path objects > "$src/.git/objects/info/alternates"

suffix=''
tree=$(git -C "$repo" rev-parse 'HEAD^{tree}')
if [ $commits_only = 0 ]; then
    # Record the working tree in an index of our own. New objects go to the build
    # folder, neither files nor index of the repository are touched.
    index=$src/.git/source-index
    filemode=$(git -C "$repo" config --type=bool core.fileMode || echo true)
    source_git() {
        GIT_INDEX_FILE=$index git --git-dir="$src/.git" --work-tree="$repo" \
            -c "core.fileMode=$filemode" -c core.autocrlf=input -c core.safecrlf=false "$@"
    }
    # Start with what is staged in the repository. Our index is kept between
    # builds: it knows the time stamps as seen by Linux, with those of an index
    # written by Windows Git would have to read every file again.
    cp "$(git -C "$repo" rev-parse --path-format=absolute --git-path index)" "$index.staged"
    staged=$(GIT_INDEX_FILE=$index.staged git --git-dir="$src/.git" write-tree) ||
        fail "Cannot read the staged changes, are there merge conflicts?"
    source_git read-tree --reset "$staged"
    (cd "$repo" && source_git add -u)
    pending=$(source_git write-tree)
    if [ "$pending" != "$tree" ]; then tree=$pending; suffix=' + uncommitted changes'; fi

    new_files=$(git -C "$repo" ls-files --others --exclude-standard -- vice)
    if [ -n "$new_files" ]; then
        echo "WARNING: New files are only included after 'git add':" >&2
        head -n 10 <<<"$new_files" >&2
    fi
fi
echo "Source: $(git -C "$repo" log -1 --format='%h %s' HEAD)$suffix (SVN ${revision:+r}${revision:-revision unknown})"

# Only writes files that differ, so make compiles no more than necessary.
git -C "$src" read-tree --reset -u "$tree"

# --- build -------------------------------------------------------------------

cd "$src/vice"
configure=$rebuild

step() {
    local name=$1 log=$2; shift 2
    echo "$name ..."
    "$@" > "$log" 2>&1 9>&- && return 0
    echo; echo "$name failed, excerpt from $PWD/$log:"
    grep -nE 'error:|undefined reference|\*\*\*' "$log" | head -n 20 || true
    echo '---'; tail -n 15 "$log"
    exit 1
}

# Configure again when the options have changed, e.g. after installing packages.
# The old files have to go then, make does not notice different compiler options.
[ "$(cat .configured 2>/dev/null)" = "${options[*]}" ] || configure=1
if [ $configure = 1 ] && [ -f Makefile ]; then
    step 'Cleaning the old build' clean.log make -s --no-print-directory clean
fi
if [ $rebuild = 1 ] || [ ! -f configure ]; then
    step 'Running autogen' autogen.log ./autogen.sh
fi
if [ $configure = 1 ] || [ ! -f Makefile ]; then
    rm -f config.cache .configured
    step 'Configuring' configure.out ./configure -C "${options[@]}"
    echo "${options[*]}" > .configured
fi
step "Compiling with $jobs processes" make.log make "-j$jobs" -s --no-print-directory
[ -z "$destdir" ] || rm -rf "$destdir"
step 'Installing' install.log make -s --no-print-directory "DESTDIR=$destdir" install

printf 'Finished after %02d:%02d minutes: %s\n' $((SECONDS / 60)) $((SECONDS % 60)) "$destdir$prefix/bin"
if [ $start = 1 ]; then
    exec 9>&-
    exec "$prefix/bin/x64sc"
fi
