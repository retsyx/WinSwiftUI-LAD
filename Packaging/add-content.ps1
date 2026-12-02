# Adds what LAD needs besides its executable to a folder made by
# Scripts\package-app.ps1, and returns the notices for it.
#
#   .\Apps\LAD\Packaging\add-content.ps1 -Package <folder> -Upstream <LAD checkout>
#
# LAD finds its engine and runtime under ResourcePaths.root, which is
# <folder of LAD.exe>\Contents\Resources when that holds Engine\worker.py
# (Bundle.main.bundleURL of a bare executable on Windows is its folder). The
# folder is laid out as LAD's own Scripts/build-app.sh lays out LAD.app's
# Contents/Resources:
#
#   Engine\        the files build-app.sh copies: the worker, the assembly
#                  motion module, the agent server and its tool list, the
#                  sandbox profile, the requirements lock, the mesh modules
#                  and their manual
#   CADRuntime\    manifest.json and payload.tar.gz, the Windows payload built
#                  by Apps\LAD\Runtime\build-runtime.ps1, which LAD itself
#                  installs on first use under %LOCALAPPDATA%\LAD\Runtimes
#   Examples\      LAD's example designs
#   LICENSE.txt    LAD's licence
#
# Not added: LAD.icns, LADDocument.icns and LADFolder.icns, which LAD looks up
# in Bundle.main. Windows takes the app's icon from the executable, and with
# LADFolder.icns present LAD would give every design folder a custom icon
# through NSWorkspace.setIcon, which the shim does not implement.
#
# The payload is this checkout's Apps\LAD\Runtime\build\payload, or else the
# main checkout's (a git worktree has none). It is copied, never linked, and
# its SHA-256 is checked against its manifest. The licence files inside it,
# those of Python and of every distribution, are extracted into
# Licenses\CAD runtime with an index.
param(
    [Parameter(Mandatory = $true)][string]$Package,
    [string]$Upstream
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
if (-not $Upstream -or -not (Test-Path (Join-Path $Upstream 'Engine\worker.py'))) {
    throw "LAD's checkout was not found at '$Upstream'. Pass -Upstream <checkout>\Apps\LAD\Upstream to package-app.ps1."
}
$resources = Join-Path $Package 'Contents\Resources'

# MARK: Engine, examples, licence

$engine = Join-Path $resources 'Engine'
New-Item -ItemType Directory -Force $engine | Out-Null
$engineSource = Join-Path $Upstream 'Engine'
$engineFiles = @('worker.py', 'assembly_motion.py', 'agent_server.py', 'agent-tools.json', 'script.sb',
                 'requirements-lock.txt', 'mesh-api.md') +
               @(Get-ChildItem $engineSource -File -Filter 'mesh_*.py' | ForEach-Object Name)
foreach ($name in $engineFiles) { Copy-Item -LiteralPath (Join-Path $engineSource $name) (Join-Path $engine $name) }
Copy-Item -Recurse -LiteralPath (Join-Path $Upstream 'Examples') (Join-Path $resources 'Examples')
Copy-Item -LiteralPath (Join-Path $Upstream 'LICENSE') (Join-Path $resources 'LICENSE.txt')

# MARK: The CAD runtime payload

$candidates = @(Join-Path $root 'Apps\LAD\Runtime\build\payload')
$saved = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
$common = & git -C $root rev-parse --path-format=absolute --git-common-dir 2>$null
$ErrorActionPreference = $saved
if ($common) { $candidates += Join-Path (Split-Path $common -Parent) 'Apps\LAD\Runtime\build\payload' }
$payload = $candidates | Where-Object { Test-Path (Join-Path $_ 'manifest.json') } | Select-Object -First 1
if (-not $payload) {
    throw "No built CAD runtime payload in $($candidates -join ' or '). Build it with Apps\LAD\Runtime\build-runtime.ps1."
}
$manifest = Get-Content -Raw (Join-Path $payload 'manifest.json') | ConvertFrom-Json
$archive = Join-Path $payload $manifest.archive
if ((Get-FileHash -Algorithm SHA256 $archive).Hash.ToLowerInvariant() -cne $manifest.sha256) {
    throw "$archive does not have the SHA-256 its manifest states"
}
$runtime = Join-Path $resources 'CADRuntime'
New-Item -ItemType Directory -Force $runtime | Out-Null
Copy-Item -LiteralPath (Join-Path $payload 'manifest.json') (Join-Path $runtime 'manifest.json')
Copy-Item -LiteralPath $archive (Join-Path $runtime $manifest.archive)

# MARK: The runtime's own notices

# Python's licence, every file in a distribution's licenses folder, every
# licence, copying or notice file elsewhere, and each distribution's
# METADATA for the licence it declares.
$names = & tar.exe -tzf $archive
if ($LASTEXITCODE -ne 0) { throw "tar could not list $archive" }
$wanted = @($names | Where-Object {
    $_ -notmatch '/$' -and (
        $_ -match '\.dist-info/licenses/' -or $_ -match '\.dist-info/METADATA$' -or
        $_ -match '(^|/)(LICEN[CS]E|COPYING|NOTICE)[^/]*$')
})
$notices = Join-Path $Package 'Licenses\CAD runtime'
$extracted = Join-Path $notices 'files'
New-Item -ItemType Directory -Force $extracted | Out-Null
$list = Join-Path $notices 'names.txt'
try {
    [IO.File]::WriteAllLines($list, $wanted)
    & tar.exe -xzf $archive -C $extracted -T $list
    if ($LASTEXITCODE -ne 0) { throw "tar could not extract the notices from $archive" }

    $index = New-Object Collections.Generic.List[string]
    $index.Add("The licences of LAD's CAD runtime ($($manifest.identifier): Python $($manifest.pythonVersion) for Windows x64 and the")
    $index.Add("distributions LAD pins), as found inside Contents\Resources\CADRuntime\$($manifest.archive).")
    $index.Add("Each file is here at its path in the archive, under files\.")
    $index.Add('')
    $pythonLicence = 'python/bin/LICENSE.txt'
    if ($wanted -contains $pythonLicence) { $index.Add("Python $($manifest.pythonVersion): Python Software Foundation License, with the notices of what it includes: files/$pythonLicence") }
    foreach ($metadata in $wanted | Where-Object { $_ -match '/([^/]+)-([^/-]+)\.dist-info/METADATA$' } | Sort-Object) {
        [void]($metadata -match '/([^/]+)-([^/-]+)\.dist-info/METADATA$')
        $distribution = $Matches[1]; $version = $Matches[2]
        $text = [IO.File]::ReadAllLines((Join-Path $extracted $metadata))
        $declared = @()
        foreach ($line in $text) {
            if ($line -eq '') { break }  # the headers end at the first empty line
            if ($line -match '^License-Expression:\s*(.+)$') { $declared += $Matches[1] }
            elseif ($line -match '^License:\s*(.+)$' -and $Matches[1].Length -le 80) { $declared += $Matches[1] }
            elseif ($line -match '^Classifier:\s*License :: (.+)$') { $declared += $Matches[1] }
        }
        $folder = $metadata.Substring(0, $metadata.LastIndexOf('/'))
        $files = @($wanted | Where-Object { $_.StartsWith($folder + '/licenses/') -or
                                            ($_.StartsWith($folder + '/') -and $_ -match '/(LICEN[CS]E|COPYING|NOTICE)[^/]*$') })
        $statement = if ($declared) { ($declared | Select-Object -Unique) -join '; ' } else { 'no licence declared in METADATA' }
        $index.Add("$distribution $version`: $statement")
        foreach ($file in $files) { $index.Add("    files/$file") }
    }
    $others = @($wanted | Where-Object { $_ -notmatch '\.dist-info/' -and $_ -ne $pythonLicence -and $_ -notmatch 'METADATA$' })
    if ($others) {
        $index.Add('')
        $index.Add('Notices that packages carry inside their own folders (components they include):')
        foreach ($file in $others) { $index.Add("    files/$file") }
    }
    # METADATA files were read for the index; they are not notices.
    Get-ChildItem $extracted -Recurse -File -Filter 'METADATA' | Remove-Item -Force
    [IO.File]::WriteAllText((Join-Path $notices 'INDEX.txt'), (($index -join "`r`n") + "`r`n"), (New-Object Text.UTF8Encoding($false)))
} finally {
    Remove-Item -Force $list -ErrorAction SilentlyContinue
}

# MARK: What package-app.ps1 lists

# Entries of the folder's listing (Path, Description) and notices
# (Component, Files, Licence, Texts).
@{ Path = 'Contents\Resources\Engine\'; Description = "LAD's engine: the Python worker, the agent server and its tools, the sandbox profile" }
@{ Path = 'Contents\Resources\CADRuntime\'; Description = "LAD's CAD runtime ($($manifest.identifier)), which LAD installs on first use under %LOCALAPPDATA%\LAD\Runtimes" }
@{ Path = 'Contents\Resources\Examples\'; Description = "LAD's example designs" }
@{ Path = 'Contents\Resources\LICENSE.txt'; Description = "LAD's licence" }
@{ Component = 'LAD'; Files = 'LAD.exe, LAD_LAD.resources\, Contents\Resources\Engine\, Contents\Resources\Examples\'
   Licence = 'GNU Affero General Public License 3.0 (source: https://github.com/retsyx/LAD)'
   Texts = @('Contents\Resources\LICENSE.txt') }
@{ Component = "LAD's CAD runtime: Python $($manifest.pythonVersion) and the distributions LAD pins, for Windows x64"
   Files = "Contents\Resources\CADRuntime\$($manifest.archive)"
   Licence = 'each component''s own: the Python Software Foundation License for Python, and for each distribution the licence its metadata declares'
   Texts = @('Licenses\CAD runtime\INDEX.txt', 'Licenses\CAD runtime\files\') }
