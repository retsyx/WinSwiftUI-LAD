# The recipe's AfterBuild, run by WinSwiftUI's Scripts\build-app.ps1 after it
# builds LAD: builds the CAD runtime payload (the first time about 15 minutes
# and a 325 MB download; afterwards nothing, its inputs being unchanged) and
# puts it and LAD's Engine in Contents\Resources beside LAD.exe, where LAD
# finds them.
param(
    [Parameter(Mandatory = $true)][string]$Exe,
    [Parameter(Mandatory = $true)][string]$Upstream
)
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'build-runtime.ps1') -Upstream $Upstream | Select-Object -Last 1
& (Join-Path $PSScriptRoot 'install-runtime.ps1') -Engine -Upstream $Upstream -Root (Join-Path (Split-Path $Exe) 'Contents\Resources')
