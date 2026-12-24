<#
.SYNOPSIS
    Baut VICE (GTK3, 64 Bit) aus dem aktuellen Stand dieses Repositorys.

.DESCRIPTION
    Gebaut wird im Git-Worktree "build-ucrt64", der Quellbaum bleibt sauber.
    Nicht committete Änderungen an versionierten Dateien werden mitgebaut,
    neue Dateien erst nach "git add". Benötigt MSYS2 mit den UCRT64-Paketen
    aus .github/workflows/build-main-on-push.yml.

.PARAMETER NurCommits
    Nur den letzten Commit bauen, nicht committete Änderungen weglassen.
.PARAMETER Neu
    Alles neu konfigurieren und kompilieren.
.PARAMETER Start
    Nach dem Build x64sc starten.
.PARAMETER Jobs
    Anzahl paralleler Compiler-Prozesse.
.PARAMETER Msys
    Installationsordner von MSYS2.

.EXAMPLE
    .\build-vice.ps1 -Start
#>
[CmdletBinding()]
param(
    [switch]$NurCommits,
    [switch]$Neu,
    [switch]$Start,
    [ValidateRange(1, 256)]
    [int]$Jobs = [Math]::Max(1, [Environment]::ProcessorCount - 2),
    [string]$Msys = 'G:\msys64'
)

$ErrorActionPreference = 'Stop'
$repo  = $PSScriptRoot
$build = Join-Path $repo 'build-ucrt64'
$bash  = Join-Path $Msys 'usr\bin\bash.exe'
$uhr   = [Diagnostics.Stopwatch]::StartNew()

function Stop-Build([string]$Text) {
    Write-Host "FEHLER: $Text" -ForegroundColor Red
    exit 1
}

function Invoke-Git {
    $ausgabe = & git -C $repo @args
    if ($LASTEXITCODE -ne 0) { Stop-Build "git $args ist fehlgeschlagen." }
    $ausgabe
}

if (-not (Test-Path $bash)) { Stop-Build "MSYS2 nicht gefunden: $bash (Pfad mit -Msys angeben)" }

# Der Build ersetzt den Programmordner, das geht nicht bei laufendem VICE.
$aktiv = Get-Process | Where-Object { $_.Path -like "$build\*" }
if ($aktiv) { Stop-Build "Bitte zuerst beenden: $(($aktiv.ProcessName | Sort-Object -Unique) -join ', ')" }

# Stand bestimmen. "git stash create" erzeugt nur ein Commit-Objekt und
# verändert weder Dateien noch die Stash-Liste.
$commit = Invoke-Git rev-parse HEAD
$zusatz = ''
if (-not $NurCommits) {
    $offen = Invoke-Git stash create
    if ($offen) { $commit = $offen; $zusatz = ' + nicht committete Änderungen' }
}
$neueDateien = @(Invoke-Git ls-files --others --exclude-standard -- vice)
if ($neueDateien) {
    Write-Warning "Neue Dateien werden erst nach 'git add' mitgebaut: $($neueDateien -join ', ')"
}
$revision = (Invoke-Git describe --tags --match 'r[0-9]*' --abbrev=0 HEAD) -replace '^r', ''
Write-Host "Stand:  $(Invoke-Git log -1 --format='%h %s' HEAD)$zusatz (SVN r$revision)"

# Build-Ordner anlegen oder auf den gewünschten Stand bringen.
if (Test-Path (Join-Path $build '.git')) {
    & git -C $build checkout --quiet --detach $commit
    if ($LASTEXITCODE -ne 0) { Stop-Build "Build-Ordner lässt sich nicht aktualisieren: $build" }
} else {
    $exclude = Join-Path $repo (Invoke-Git rev-parse --git-path info/exclude)
    if (-not (Select-String -Path $exclude -SimpleMatch '/build-ucrt64/' -Quiet -ErrorAction SilentlyContinue)) {
        [IO.File]::AppendAllText($exclude, "/build-ucrt64/`n")
    }
    Invoke-Git worktree add --quiet --detach $build $commit
}

$skript = @'
cd "$(cygpath -u "$VICE_BUILD")/vice" || exit 1

schritt() {
    name=$1; log=$2; shift 2
    echo "$name ..."
    "$@" > "$log" 2>&1 && return 0
    echo; echo "$name fehlgeschlagen, Auszug aus vice/$log:"
    grep -nE 'error:|undefined reference|\*\*\*' "$log" | head -n 20
    echo '---'; tail -n 15 "$log"
    exit 1
}

if [ "$VICE_NEU" = 1 ] && [ -f Makefile ]; then
    schritt 'Alten Build aufräumen' clean.log make -s --no-print-directory clean
fi
if [ "$VICE_NEU" = 1 ] || [ ! -f configure ]; then
    schritt 'autogen' autogen.log ./autogen.sh
fi
if [ "$VICE_NEU" = 1 ] || ! grep -qx "SVN_REVISION_OVERRIDE = $VICE_REV" src/Makefile 2>/dev/null; then
    rm -f config.cache
    schritt 'Konfigurieren (dauert einige Minuten)' configure.out ./configure -C \
        --enable-option-checking=fatal --enable-gtk3ui --disable-arch \
        --disable-pdf-docs --enable-catweasel --enable-cpuhistory \
        --enable-ethernet --enable-midi --with-flac --with-gif --with-lame \
        --with-libcurl --with-mpg123 --with-png --with-portaudio \
        --with-unzip-bin --with-vorbis "SVN_REVISION_OVERRIDE=$VICE_REV"
fi
schritt "Kompilieren mit $VICE_JOBS Prozessen" make.log make "-j$VICE_JOBS" -s --no-print-directory
schritt 'Programmordner erstellen' bindist.log make -s --no-print-directory bindist
'@
$datei = Join-Path $build '.build-vice.sh'
[IO.File]::WriteAllText($datei, $skript.Replace("`r`n", "`n"))

$env:MSYSTEM = 'UCRT64'; $env:CHERE_INVOKING = '1'
$env:VICE_BUILD = $build; $env:VICE_REV = $revision
$env:VICE_JOBS = $Jobs;   $env:VICE_NEU = [int][bool]$Neu
& $bash -l $datei.Replace('\', '/')
if ($LASTEXITCODE -ne 0) { Stop-Build 'Der Build wurde abgebrochen.' }

$ziel = Get-ChildItem (Join-Path $build 'vice') -Directory -Filter 'GTK3VICE-*' |
    Sort-Object LastWriteTime | Select-Object -Last 1
if (-not $ziel) { Stop-Build 'Es wurde kein Programmordner erzeugt.' }
Write-Host ("Fertig nach {0:mm\:ss} Minuten: {1}" -f $uhr.Elapsed, $ziel.FullName) -ForegroundColor Green
if ($Start) { Start-Process (Join-Path $ziel.FullName 'bin\x64sc.exe') }
