<#
.SYNOPSIS
    Checks that the programs in the release archive start without MSYS2.
.PARAMETER Folder
    Folder that contains the archive.
#>
param([Parameter(Mandatory)][string]$Folder)

$ErrorActionPreference = 'Stop'
$archive = @(Get-ChildItem $Folder -Filter '*.zip')
if ($archive.Count -ne 1) { throw "Expected exactly one ZIP file in $Folder" }

$temp = Join-Path ([IO.Path]::GetTempPath()) "vice-package-$([Guid]::NewGuid())"
$path = $env:PATH
try {
    Expand-Archive $archive[0].FullName $temp
    # Only Windows itself, so that no library is taken from somewhere else
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"

    $failed = $false
    foreach ($name in 'x64sc', 'x64dtv', 'x128', 'xscpu64', 'xvic', 'xpet', 'xplus4', 'xcbm2', 'xcbm5x0', 'vsid', 'c1541') {
        $exe = Get-ChildItem "$temp\*\bin\$name.exe"
        $option = if ($name -eq 'c1541') { '-version' } else { '-help' }
        $process = Start-Process $exe.FullName $option -PassThru -WindowStyle Hidden -RedirectStandardOutput "$temp\$name.txt"
        $null = $process.Handle
        if (-not $process.WaitForExit(60000)) {
            Stop-Process -Id $process.Id -Force
            $result = 'timeout'
        } else {
            $result = $process.ExitCode
        }
        $size = (Get-Item "$temp\$name.txt").Length
        Write-Host "${name}: exit code $result, $size bytes of output"
        if ($result -ne 0 -or $size -eq 0) { $failed = $true }
    }
    if ($failed) { throw 'Not all programs work.' }
} finally {
    $env:PATH = $path
    Remove-Item $temp -Recurse -Force -ErrorAction SilentlyContinue
}
