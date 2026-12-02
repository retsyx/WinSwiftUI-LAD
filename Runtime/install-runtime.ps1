# Puts the built CAD runtime payload where LAD.exe looks for its bundled one.
#
#   .\Runtime\install-runtime.ps1 [-Root <dir>] [-Engine] [-Upstream <LAD checkout>] [-BuildDirectory <dir>]
#
# The recipe's AfterBuild (after-build.ps1) runs it, with -Engine, after every
# build of LAD.
#
# Where LAD looks (CADRuntimeManager.bundledPayloadDirectory and
# ResourcePaths.root, in LAD's sources): <root>\CADRuntime, if it holds a
# manifest.json, and otherwise <root>\.build\cad-runtime\arm64. <root> is
#
#   1. the directory named by the environment variable LAD_ROOT, if it is set;
#   2. else <folder of LAD.exe>\Contents\Resources, if that holds
#      Engine\worker.py (Bundle.main.bundleURL of a bare executable on Windows
#      is its folder, so this is the packaged app's layout beside the .exe);
#   3. else the current directory.
#
# This script writes <Root>\CADRuntime\manifest.json and payload.tar.gz. -Root
# defaults to case 2 for the LAD.exe built in the WinSwiftUI checkout beside
# this recipe (its Apps\LAD; -Upstream defaults to its Upstream). LAD takes that
# root only when its engine is there too: -Engine also copies LAD's Engine
# folder to <Root>\Engine, which makes the folder a complete resource root.
#
# LAD itself then unpacks the payload, on first use, under
# %LOCALAPPDATA%\LAD\Runtimes\<identifier>.
param(
    [string]$Root,
    [switch]$Engine,
    [string]$Upstream,
    [string]$BuildDirectory
)
$ErrorActionPreference = 'Stop'
$runtime = $PSScriptRoot
$adapter = Join-Path (Split-Path -Parent (Split-Path -Parent $runtime)) 'WinSwiftUI\Apps\LAD'
$build = if ($BuildDirectory) { $BuildDirectory } else { Join-Path $runtime 'build' }
$payload = Join-Path $build 'payload'
$manifestPath = Join-Path $payload 'manifest.json'
$archive = Join-Path $payload 'payload.tar.gz'
if (-not (Test-Path $manifestPath) -or -not (Test-Path $archive)) {
    throw "No built payload at $payload. Run build-runtime.ps1 first."
}

# What CADRuntimePayload.load requires, so that a payload LAD would refuse is
# refused here, with the reason.
$manifest = Get-Content -Raw $manifestPath | ConvertFrom-Json
if ((Get-Item $manifestPath).Length -gt 65536) { throw 'manifest.json is larger than LAD reads.' }
if ($manifest.formatVersion -ne 1) { throw 'manifest.json: formatVersion must be 1.' }
if ($manifest.architecture -cne 'arm64') { throw 'manifest.json: architecture must be the literal "arm64" (see build_runtime.py).' }
if ($manifest.archive -cne 'payload.tar.gz') { throw 'manifest.json: archive must be payload.tar.gz.' }
if ($manifest.identifier -cnotmatch '^[A-Za-z0-9._-]{1,160}$' -or $manifest.identifier -in '.', '..') { throw 'manifest.json: the identifier is not one LAD accepts.' }
if ($manifest.sha256 -cnotmatch '^[0-9a-f]{64}$') { throw 'manifest.json: sha256 must be 64 lower-case hex digits.' }
if ((Get-FileHash -Algorithm SHA256 $archive).Hash.ToLowerInvariant() -cne $manifest.sha256) {
    throw 'payload.tar.gz does not have the SHA-256 its manifest states.'
}

if (-not $Root) {
    $executable = Get-ChildItem (Join-Path $adapter '.build') -Recurse -Filter LAD.exe -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $executable) {
        throw "No LAD.exe under $adapter\.build. Build LAD with WinSwiftUI's Scripts\build-app.ps1 first, or pass -Root."
    }
    $Root = Join-Path $executable.DirectoryName 'Contents\Resources'
}
$destination = Join-Path $Root 'CADRuntime'
New-Item -ItemType Directory -Force $destination | Out-Null

if ($Engine) {
    if (-not $Upstream) { $Upstream = Join-Path $adapter 'Upstream' }
    $source = Join-Path $Upstream 'Engine'
    if (-not (Test-Path (Join-Path $source 'worker.py'))) {
        throw "LAD's engine was not found at $source. Pass -Upstream <LAD checkout>."
    }
    $target = Join-Path $Root 'Engine'
    if (Test-Path $target) { Remove-Item -Recurse -Force $target }
    Copy-Item -Recurse -LiteralPath $source -Destination $target
}

# The archive is large: link it when the two folders share a volume, so that
# there is still one copy of it on the disk.
$installed = Join-Path $destination 'payload.tar.gz'
if (Test-Path $installed) { Remove-Item -Force $installed }
try {
    New-Item -ItemType HardLink -Path $installed -Target $archive | Out-Null
} catch {
    Copy-Item -LiteralPath $archive -Destination $installed
}
Copy-Item -LiteralPath $manifestPath -Destination (Join-Path $destination 'manifest.json') -Force

"Installed $($manifest.identifier)"
"  at $destination"
if (-not (Test-Path (Join-Path $Root 'Engine\worker.py'))) {
    "  LAD uses this root only if Engine\worker.py is in it too (pass -Engine), or if LAD_ROOT names it: $Root"
}
