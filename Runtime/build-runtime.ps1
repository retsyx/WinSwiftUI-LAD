# Builds LAD's CAD runtime payload for Windows x64.
#
#   .\Runtime\build-runtime.ps1 [-Upstream <LAD checkout>] [-BuildDirectory <dir>] [-KeepExpanded] [-FetchOnly]
#
# The recipe's AfterBuild (after-build.ps1) runs it after every build of LAD.
#
# Downloads the standalone Python that runtime-source.json names, checks it
# against the committed SHA-256, unpacks a copy to drive the build, and runs
# build_runtime.py with it. The machine's own Python is not used, nothing is
# installed outside the build directory, and no setting of the machine changes.
#
# The result is <build>\payload\manifest.json and payload.tar.gz. Everything
# under the build directory is ignored by git.
param(
    # LAD's checkout, read only. Defaults to the one WinSwiftUI's build made,
    # Apps\LAD\Upstream in the WinSwiftUI checkout beside this recipe.
    [string]$Upstream = (Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 'WinSwiftUI\Apps\LAD\Upstream'),
    [string]$BuildDirectory,
    [switch]$KeepExpanded,
    [switch]$FetchOnly
)
$ErrorActionPreference = 'Stop'
$runtime = $PSScriptRoot
if (-not (Test-Path (Join-Path $Upstream 'Engine\requirements-lock.txt'))) {
    throw "LAD's checkout was not found at $Upstream. Build LAD with WinSwiftUI first, or pass -Upstream <LAD checkout>."
}
$build = if ($BuildDirectory) { $BuildDirectory } else { Join-Path $runtime 'build' }
$downloads = Join-Path $build 'downloads'
New-Item -ItemType Directory -Force $downloads | Out-Null

$source = (Get-Content -Raw (Join-Path $runtime 'runtime-source.json') | ConvertFrom-Json).'x86_64-pc-windows-msvc'
if (-not $source.url.StartsWith('https://github.com/astral-sh/python-build-standalone/releases/download/')) {
    throw "runtime-source.json names a URL outside the standalone Python project's releases: $($source.url)"
}
function Test-Archive([string]$path) {
    (Test-Path $path) -and ((Get-FileHash -Algorithm SHA256 $path).Hash.ToLowerInvariant() -eq $source.sha256)
}
$archive = Join-Path $downloads "$($source.sha256).tar.gz"
if (-not (Test-Archive $archive)) {
    $partial = "$archive.partial"
    & "$env:SystemRoot\System32\curl.exe" --fail --location --silent --show-error --retry 3 `
        --proto '=https' --proto-redir '=https' --user-agent 'curl' --output $partial $source.url
    if ($LASTEXITCODE -ne 0) { throw 'The standalone Python could not be downloaded.' }
    if (-not (Test-Archive $partial)) {
        Remove-Item -Force $partial
        throw 'The downloaded standalone Python does not have the committed SHA-256.'
    }
    Move-Item -Force $partial $archive
}

# A copy of that Python, only to run the build. The payload's own copy is
# unpacked afresh by build_runtime.py and never runs anything but pip and checks.
$driver = Join-Path $build "driver-$($source.sha256.Substring(0, 16))"
if (-not (Test-Path (Join-Path $driver 'python\python.exe'))) {
    $staging = "$driver.partial"
    if (Test-Path $staging) { Remove-Item -Recurse -Force $staging }
    New-Item -ItemType Directory -Force $staging | Out-Null
    & "$env:SystemRoot\System32\tar.exe" -xzf $archive -C $staging
    if ($LASTEXITCODE -ne 0) { throw 'The standalone Python could not be unpacked.' }
    if (Test-Path $driver) { Remove-Item -Recurse -Force $driver }
    Move-Item $staging $driver
}

$arguments = @('-I', '-B', (Join-Path $runtime 'build_runtime.py'), '--lad', $Upstream, '--build', $build, '--archive', $archive)
if ($KeepExpanded) { $arguments += '--keep-expanded' }
if ($FetchOnly) { $arguments += '--fetch-only' }
# The build reports its progress on standard error. Windows PowerShell turns
# that into errors when the caller redirects it; they are not failures.
$ErrorActionPreference = 'Continue'
& (Join-Path $driver 'python\python.exe') @arguments
if ($LASTEXITCODE -ne 0) { throw "build_runtime.py failed with exit code $LASTEXITCODE" }
