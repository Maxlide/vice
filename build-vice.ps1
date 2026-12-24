<#
.SYNOPSIS
    Builds VICE (GTK3, 64 bit) from the current state of this repository.

.DESCRIPTION
    The build happens in the Git worktree "build-ucrt64", the source tree stays
    clean. Uncommitted changes to tracked files are included, new files only
    after "git add". Requires MSYS2 with the UCRT64 packages listed in
    .github/workflows/build-main-on-push.yml.

.PARAMETER CommitsOnly
    Only build the last commit, leave out uncommitted changes.
.PARAMETER Rebuild
    Configure and compile everything from scratch.
.PARAMETER Start
    Start x64sc after the build.
.PARAMETER Jobs
    Number of parallel compiler processes.
.PARAMETER Msys
    Installation folder of MSYS2.

.EXAMPLE
    .\build-vice.ps1 -Start
#>
[CmdletBinding()]
param(
    [Alias('NurCommits')]
    [switch]$CommitsOnly,
    [Alias('Neu')]
    [switch]$Rebuild,
    [switch]$Start,
    [ValidateRange(1, 256)]
    [int]$Jobs = [Math]::Max(1, [Environment]::ProcessorCount - 2),
    [string]$Msys = 'G:\msys64'
)

$ErrorActionPreference = 'Stop'
$repo  = $PSScriptRoot
$build = Join-Path $repo 'build-ucrt64'
$bash  = Join-Path $Msys 'usr\bin\bash.exe'
$timer = [Diagnostics.Stopwatch]::StartNew()

function Stop-Build([string]$Text) {
    Write-Host "ERROR: $Text" -ForegroundColor Red
    exit 1
}

function Invoke-Git {
    $output = & git -C $repo @args
    if ($LASTEXITCODE -ne 0) { Stop-Build "git $args failed." }
    $output
}

if (-not (Test-Path $bash)) { Stop-Build "MSYS2 not found: $bash (set the path with -Msys)" }

# The build replaces the program folder, which is impossible while VICE is running.
$running = Get-Process | Where-Object { $_.Path -like "$build\*" }
if ($running) { Stop-Build "Please close these first: $(($running.ProcessName | Sort-Object -Unique) -join ', ')" }

# Determine what to build. "git stash create" only creates a commit object, it
# changes neither files nor the stash list.
$commit = Invoke-Git rev-parse HEAD
$suffix = ''
if (-not $CommitsOnly) {
    $pending = Invoke-Git stash create
    if ($pending) { $commit = $pending; $suffix = ' + uncommitted changes' }
}
$newFiles = @(Invoke-Git ls-files --others --exclude-standard -- vice)
if ($newFiles) {
    Write-Warning "New files are only included after 'git add': $($newFiles -join ', ')"
}
$revision = (Invoke-Git describe --tags --match 'r[0-9]*' --abbrev=0 HEAD) -replace '^r', ''
Write-Host "Source: $(Invoke-Git log -1 --format='%h %s' HEAD)$suffix (SVN r$revision)"

# Create the build folder, or bring it to the requested state.
if (Test-Path (Join-Path $build '.git')) {
    & git -C $build checkout --quiet --detach $commit
    if ($LASTEXITCODE -ne 0) { Stop-Build "Cannot update the build folder: $build" }
} else {
    $exclude = Join-Path $repo (Invoke-Git rev-parse --git-path info/exclude)
    if (-not (Select-String -Path $exclude -SimpleMatch '/build-ucrt64/' -Quiet -ErrorAction SilentlyContinue)) {
        [IO.File]::AppendAllText($exclude, "/build-ucrt64/`n")
    }
    Invoke-Git worktree add --quiet --detach $build $commit
}

$script = @'
cd "$(cygpath -u "$VICE_BUILD")/vice" || exit 1

step() {
    name=$1; log=$2; shift 2
    echo "$name ..."
    "$@" > "$log" 2>&1 && return 0
    echo; echo "$name failed, excerpt from vice/$log:"
    grep -nE 'error:|undefined reference|\*\*\*' "$log" | head -n 20
    echo '---'; tail -n 15 "$log"
    exit 1
}

if [ "$VICE_REBUILD" = 1 ] && [ -f Makefile ]; then
    step 'Cleaning the old build' clean.log make -s --no-print-directory clean
fi
if [ "$VICE_REBUILD" = 1 ] || [ ! -f configure ]; then
    step 'Running autogen' autogen.log ./autogen.sh
fi
if [ "$VICE_REBUILD" = 1 ] || ! grep -qx "SVN_REVISION_OVERRIDE = $VICE_REV" src/Makefile 2>/dev/null; then
    rm -f config.cache
    step 'Configuring (takes a few minutes)' configure.out ./configure -C \
        --enable-option-checking=fatal --enable-gtk3ui --disable-arch \
        --disable-pdf-docs --enable-catweasel --enable-cpuhistory \
        --enable-ethernet --enable-midi --with-flac --with-gif --with-lame \
        --with-libcurl --with-mpg123 --with-png --with-portaudio \
        --with-unzip-bin --with-vorbis "SVN_REVISION_OVERRIDE=$VICE_REV"
fi
step "Compiling with $VICE_JOBS processes" make.log make "-j$VICE_JOBS" -s --no-print-directory
step 'Creating the program folder' bindist.log make -s --no-print-directory bindist
'@
$file = Join-Path $build '.build-vice.sh'
[IO.File]::WriteAllText($file, $script.Replace("`r`n", "`n"))

$env:MSYSTEM = 'UCRT64'; $env:CHERE_INVOKING = '1'
$env:VICE_BUILD = $build; $env:VICE_REV = $revision
$env:VICE_JOBS = $Jobs;   $env:VICE_REBUILD = [int][bool]$Rebuild
& $bash -l $file.Replace('\', '/')
if ($LASTEXITCODE -ne 0) { Stop-Build 'The build was aborted.' }

$target = Get-ChildItem (Join-Path $build 'vice') -Directory -Filter 'GTK3VICE-*' |
    Sort-Object LastWriteTime | Select-Object -Last 1
if (-not $target) { Stop-Build 'No program folder was created.' }
Write-Host ("Finished after {0:mm\:ss} minutes: {1}" -f $timer.Elapsed, $target.FullName) -ForegroundColor Green
if ($Start) { Start-Process (Join-Path $target.FullName 'bin\x64sc.exe') }
