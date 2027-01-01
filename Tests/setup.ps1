# The recipe's TestSetup, run by WinSwiftUI's Scripts\run-app-tests.ps1 before
# LAD's tests.
#
# LAD reads its engine scripts and tool catalogue from <root>\Engine, where the
# root is the working directory unless LAD_ROOT names another. Under
# `swift test` the working directory is LAD's checkout. Here it is each test's
# sandbox, so the tests get a copy of Engine, and of Examples, whose sample
# designs some engine tests read, in the run's folder, and LAD_ROOT pointing at
# it; nothing a test writes beside it can then land in the checkout.
#
# With -RuntimePayload (and an installed copy, -InstalledRuntime), the tests
# that build with LAD's real CAD worker find its runtime; they also need
# LAD_RUN_ENGINE_TESTS=1 in the environment. What runs outside a packaged app,
# as LAD's tests do, keeps its runtime beside the checkout, in
# <root>\.build\cad-runtime: the payload in the folder named by the
# architecture, the runtimes LAD installs in `installed`. A payload in
# <root>\CADRuntime would make the run a packaged app's, which installs among
# the user's files, and LAD's tests check that theirs does not. Given through
# the runner:
#
#   .\Scripts\run-app-tests.ps1 <this recipe> -Setup @{ RuntimePayload = '<payload>'; InstalledRuntime = '<installed>' }
param(
    [Parameter(Mandatory = $true)][string]$Folder,
    [Parameter(Mandatory = $true)][string]$Upstream,
    # The folder holding a built payload's manifest.json and payload.tar.gz
    # (Runtime\build\payload): LAD finds it as its checkout's payload in
    # <LAD_ROOT>\.build\cad-runtime\arm64 ("arm64" is LAD's constant for the
    # host, which the Windows payload's manifest states for that reason).
    [string]$RuntimePayload,
    # That payload already installed, the folder LAD's installer named by the
    # payload's identifier. <LAD_ROOT>\.build\cad-runtime\installed gets a
    # junction to it, so that LAD finds it installed instead of unpacking a
    # gigabyte and warming its bytecode in the run. The runner removes the
    # junction alone, before the run's folder.
    [string]$InstalledRuntime
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path (Join-Path $Upstream 'Engine\agent-tools.json'))) { throw "LAD's checkout not found at $Upstream" }
Copy-Item -LiteralPath (Join-Path $Upstream 'Engine') -Destination (Join-Path $Folder 'Engine') -Recurse
Copy-Item -LiteralPath (Join-Path $Upstream 'Examples') -Destination (Join-Path $Folder 'Examples') -Recurse

if ($InstalledRuntime -and -not $RuntimePayload) { throw '-InstalledRuntime needs -RuntimePayload, the payload it was installed from' }
if ($RuntimePayload) {
    $manifestPath = Join-Path $RuntimePayload 'manifest.json'
    $archive = Join-Path $RuntimePayload 'payload.tar.gz'
    if (-not (Test-Path $manifestPath) -or -not (Test-Path $archive)) { throw "No built payload at $RuntimePayload" }
    $manifest = Get-Content -Raw $manifestPath | ConvertFrom-Json
    $checkout = Join-Path $Folder '.build\cad-runtime'
    $bundled = Join-Path $checkout 'arm64'
    New-Item -ItemType Directory -Force $bundled | Out-Null
    Copy-Item -LiteralPath $manifestPath -Destination $bundled
    # A hard link where the volumes allow, so that the archive is not copied.
    try { New-Item -ItemType HardLink -Path (Join-Path $bundled 'payload.tar.gz') -Target $archive | Out-Null }
    catch { Copy-Item -LiteralPath $archive -Destination $bundled }
    if ($InstalledRuntime) {
        $InstalledRuntime = (Resolve-Path -LiteralPath $InstalledRuntime).Path
        if ((Split-Path -Leaf $InstalledRuntime) -ne $manifest.identifier) {
            throw "$InstalledRuntime is not named by the payload's identifier, $($manifest.identifier)"
        }
        $ready = Join-Path $InstalledRuntime '.ready'
        if (-not (Test-Path $ready) -or (Get-Content -Raw $ready).Trim() -ne $manifest.sha256) {
            throw "$InstalledRuntime is not a complete installation of the payload at $RuntimePayload"
        }
        # Where a checkout's LAD installs its runtime: installed\<identifier>.
        $installed = Join-Path $checkout 'installed'
        New-Item -ItemType Directory -Force $installed | Out-Null
        New-Item -ItemType Junction -Path (Join-Path $installed $manifest.identifier) -Target $InstalledRuntime | Out-Null
    }
}

@{ Environment = @{ LAD_ROOT = $Folder } }
