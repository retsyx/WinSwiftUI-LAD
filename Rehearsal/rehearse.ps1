# Rehearses, on the real LAD window, the whole path a request to Claude takes,
# with a stand-in program in Claude's place (ClaudeStandIn.cs): README.md.
#
#   .\Rehearsal\rehearse.ps1 [-Scenario build|permission|hold|wrapped] [-Fresh] [-WinSwiftUI <checkout>]
#                            [-Exe <LAD.exe>] [-Upstream <LAD's checkout>] [-Payload <runtime payload>]
#
# -WinSwiftUI defaults to the checkout beside this recipe; -Exe and -Upstream
# to the LAD.exe and checkout its Scripts\build-app.ps1 made, and -Payload to
# this recipe's Runtime\build\payload.
#
# It runs LAD through WinSwiftUI's Scripts\snapshot-app.ps1, in the bridge's background
# mode, and does what a person would: checks that the program LAD started for
# its model list is the stand-in and nothing else, chooses Opus 5.5 and
# Medium in LAD's own menu, types a prompt, sends it, and waits for the
# design.
#
#   build        that, and no more
#   permission   the stand-in also asks LAD's permission question, which is answered
#   hold         the stand-in waits for ever with a child of its own; the task is
#                stopped in LAD, and all of it must end
#   wrapped      `build`, with the stand-in started through AgentEnvironment.cs,
#                which gives it the user's own profile; then a second request in
#                the same design, held and stopped as in `hold`
#
# LAD lives in a box of the rehearsal's own, as snapshot-app.ps1 gives every
# app: its home and profile (CFFIXED_USER_HOME, HOME, USERPROFILE, APPDATA,
# LOCALAPPDATA, TEMP) are one folder, so nothing of the user's is read or
# written. Its environment is clean (-CleanEnvironment), so that nothing of
# the shell that runs this, an agent session's variables in particular,
# reaches what LAD starts.
#
# Everything is under -Base, %LOCALAPPDATA%\Temp\lad-rehearsal: LAD's root
# (a copy of its Engine and a junction to the runtime payload), the box
# (kept between runs, so that the CAD runtime is installed once; -Fresh
# starts it empty), the programs LAD is given and their record, and each
# run's pictures and report in out\<time>-<scenario>. Exit code 0 means every
# check passed.
#
# One more scenario contacts the real service, once:
#
#   .\Rehearsal\rehearse.ps1 -Scenario real -SpendTheOneRealPrompt -RealCli <claude.exe>
#                            [-Prompt <text>] [-Model <name>] [-Effort <name>]
#
# It is `wrapped` with the real CLI behind the wrapper and no stand-in: LAD
# boxed, the CLI given the user's profile. It sends one prompt and never a
# second: it refuses to start without the switch, and once it has written
# %LOCALAPPDATA%\Temp\lad-rehearsal\real-prompt-spent.txt, which it does
# immediately before it presses Send, it refuses to start again. It stops
# before typing anything if LAD's menu has no entry for the model or the
# effort, and it refuses a permission question.
param(
    [ValidateSet('build', 'permission', 'hold', 'wrapped', 'real')][string]$Scenario = 'build',
    [string]$WinSwiftUI = (Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 'WinSwiftUI'),
    [string]$Exe,
    [string]$Upstream,
    [string]$Payload,
    [string]$Base = (Join-Path $env:LOCALAPPDATA 'Temp\lad-rehearsal'),
    [switch]$Fresh,
    # The real scenario's.
    [string]$RealCli,
    [string]$Prompt = 'Create a 40 mm by 30 mm by 10 mm rectangular plate with a 6 mm hole through its center.',
    [string]$Model = 'Opus 5.5',
    [string]$Effort = 'Medium',
    [switch]$SpendTheOneRealPrompt
)
$ErrorActionPreference = 'Stop'
$real = $Scenario -eq 'real'
$wrapped = $Scenario -in 'wrapped', 'real'
# Where it is whatever -Base says: another base is not another prompt.
$marker = Join-Path $env:LOCALAPPDATA 'Temp\lad-rehearsal\real-prompt-spent.txt'
if ($real) {
    if (-not $SpendTheOneRealPrompt) { throw 'The real scenario sends a prompt to the real service. It runs only with -SpendTheOneRealPrompt.' }
    if (Test-Path -LiteralPath $marker) { throw "The one real prompt was spent: $marker says when. This scenario does not run a second time." }
    if (-not $RealCli -or -not (Test-Path -LiteralPath $RealCli -PathType Leaf)) { throw '-RealCli must name the installed claude.exe.' }
    $RealCli = (Resolve-Path -LiteralPath $RealCli).Path
} elseif ($RealCli -or $SpendTheOneRealPrompt) {
    throw '-RealCli and -SpendTheOneRealPrompt are the real scenario''s alone.'
} else {
    # A rehearsal's prompt and choices are its own: the stand-in lists these.
    $Prompt = 'Make a 20 mm cube with a 6 mm hole through it.'
    $Model = 'Opus 5.5'; $Effort = 'Medium'
}
$repository = (Resolve-Path $WinSwiftUI).Path
if (-not $Exe) { $Exe = Join-Path $repository 'Apps\LAD\.build\x86_64-unknown-windows-msvc\debug\LAD.exe' }
if (-not $Upstream) { $Upstream = Join-Path $repository 'Apps\LAD\Upstream' }
if (-not $Payload) { $Payload = Join-Path (Split-Path -Parent $PSScriptRoot) 'Runtime\build\payload' }
if (-not (Test-Path $Exe)) { throw "$Exe is not built (WinSwiftUI's Scripts\build-app.ps1 <this recipe>)" }
if (-not (Test-Path (Join-Path $Upstream 'Engine\worker.py'))) { throw "LAD's Engine is not at $Upstream" }
if (-not (Test-Path (Join-Path $Payload 'manifest.json'))) { throw "no runtime payload at $Payload (Runtime\build-runtime.ps1)" }

# MARK: The run's own folders

$root = Join-Path $Base 'root'
$box = Join-Path $Base 'box'
$agent = Join-Path $Base 'agent'
$records = Join-Path $agent 'record'
$out = Join-Path $Base ("out\{0}-{1}" -f (Get-Date -Format 'yyyyMMdd-HHmmss'), $Scenario)
if ($Fresh -and (Test-Path $box)) { [IO.Directory]::Delete('\\?\' + $box, $true) }
# Every run starts as a first launch does, with no design of an earlier run's
# to restore. All that is kept of the box is the installed CAD runtime.
if (Test-Path $box) {
    $kept = Join-Path $box 'AppData\Local\LAD\Runtimes'
    foreach ($item in Get-ChildItem -LiteralPath $box -Force -Recurse -Depth 3) {
        if (-not (Test-Path -LiteralPath $item.FullName)) { continue }
        $path = $item.FullName
        if ($path -eq $kept -or $kept.StartsWith($path + '\', [StringComparison]::OrdinalIgnoreCase)) { continue }
        if ($path.StartsWith($kept + '\', [StringComparison]::OrdinalIgnoreCase)) { continue }
        if ($item.PSIsContainer) { [IO.Directory]::Delete('\\?\' + $path, $true) } else { [IO.File]::Delete('\\?\' + $path) }
    }
}
if (Test-Path $agent) { Remove-Item -Recurse -Force $agent }
foreach ($folder in $root, $box, $agent, $records, $out) {
    New-Item -ItemType Directory -Force $folder | Out-Null
}
# LAD's root: its Engine as it is now, and the payload where LAD looks for it.
$engine = Join-Path $root 'Engine'
if (Test-Path $engine) { Remove-Item -Recurse -Force $engine }
Copy-Item (Join-Path $Upstream 'Engine') $engine -Recurse
$runtime = Join-Path $root 'CADRuntime'
if (Test-Path $runtime) { [IO.Directory]::Delete($runtime) }    # the junction, not what it points at
cmd /c mklink /J "$runtime" "$Payload" | Out-Null
if (-not (Test-Path (Join-Path $runtime 'manifest.json'))) { throw "the junction to the payload could not be made at $runtime" }

# The programs LAD is given, built with the C# compiler Windows carries.
$compiler = Join-Path ([Runtime.InteropServices.RuntimeEnvironment]::GetRuntimeDirectory()) 'csc.exe'
function Build-Program([string]$source, [string]$program, [string[]]$references) {
    New-Item -ItemType Directory -Force (Split-Path $program) | Out-Null
    $options = @('/nologo', '/warnaserror', '/warn:4', '/optimize', '/target:exe', '/platform:x64', "/out:$program") +
        @($references | ForEach-Object { "/reference:$_" }) + @((Join-Path $PSScriptRoot $source))
    & $compiler @options
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $program)) { throw "$source did not compile" }
}
$standIn = Join-Path $agent 'claude.exe'
$wrapper = Join-Path $agent 'wrapper\claude.exe'
if (-not $real) { Build-Program 'ClaudeStandIn.cs' $standIn @('System.Web.Extensions.dll', 'System.Core.dll') }
if ($wrapped) { Build-Program 'AgentEnvironment.cs' $wrapper @('System.Core.dll') }
# What LAD starts as its Claude, and what answers behind it.
$given = if ($wrapped) { $wrapper } else { $standIn }
$answering = if ($real) { $RealCli } else { $standIn }
# The profile a user's own LAD would hand its agent: what the wrapper puts back.
$userProfile = [ordered]@{}
foreach ($name in 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'HOMEDRIVE', 'HOMEPATH') { $userProfile[$name] = [Environment]::GetEnvironmentVariable($name) }

# MARK: State, checks and helpers

# One object, changed in place: the steps below run inside snapshot-app.ps1,
# where this script's variables can be read but not assigned.
$state = @{ Checks = (New-Object Collections.Generic.List[string]); Failed = 0; Task = $null; Abort = $null; Sent = $false; Seen = @() }
function Check([bool]$passed, [string]$what) {
    if (-not $passed) { $state.Failed += 1 }
    $line = ('{0}  {1}' -f $(if ($passed) { 'ok  ' } else { 'FAIL' }), $what)
    $state.Checks.Add($line)
    $line
}
# Nothing more is done to LAD once a step has said why not.
function Stop-Here([string]$why) {
    $state.Abort = $why
    "STOPPED: $why"
}

# The stand-in's record of an invocation of a kind that was not there before, once it is.
function Wait-Record([string]$kind, [int]$seconds) {
    $watch = [Diagnostics.Stopwatch]::StartNew()
    while ($watch.Elapsed.TotalSeconds -lt $seconds) {
        $found = Get-ChildItem $records -Directory -Filter "*-$kind" -ErrorAction SilentlyContinue |
            Where-Object { $state.Seen -notcontains $_.FullName -and (Test-Path (Join-Path $_.FullName 'started-by.txt')) } |
            Sort-Object Name | Select-Object -First 1
        if ($found) { $state.Seen += $found.FullName; return $found.FullName }
        Start-Sleep -Milliseconds 300
    }
    return $null
}

# The wrapper's records, oldest first, each as its lines.
function Get-WrapperRecords {
    @(Get-ChildItem $records -File -Filter 'wrapper-*.txt' -ErrorAction SilentlyContinue | Sort-Object Name |
        ForEach-Object { , @(Get-Content -LiteralPath $_.FullName) })
}
function Get-RecordedProcess([string[]]$lines, [string]$pattern) {
    $line = $lines | Where-Object { $_ -match $pattern } | Select-Object -First 1
    if ($line -and $line -match $pattern) { return [int]$Matches[1] }
    return 0
}

# Every process below one, by its parent's identifier: what LAD started, and what those started.
function Get-Descendants([int]$identifier) {
    $all = Get-CimInstance Win32_Process -Property ProcessId, ParentProcessId, ExecutablePath, Name
    $found = @()
    $pending = @($identifier)
    while ($pending.Count -gt 0) {
        $next = @()
        foreach ($process in $all) {
            if ($pending -contains [int]$process.ParentProcessId -and [int]$process.ProcessId -ne $identifier) {
                $found += $process
                $next += [int]$process.ProcessId
            }
        }
        $pending = $next
    }
    return $found
}

function Save-Controls($process, [string]$label) {
    $lines = Invoke-Action $process 'list'
    [IO.File]::WriteAllLines((Join-Path $out "controls-$label.txt"), [string[]]@($lines))
    return @($lines)
}

# Chooses an item of an open menu by its name, however the item takes a
# choice: a plain item is invoked, one of a group is selected, a checked one
# is toggled.
function Select-MenuItem($process, [string]$name) {
    $item = Find-OwnControl $process $name
    if (-not $item) { throw "no menu item named `"$name`" in the app's windows" }
    $pattern = $null
    if ($item.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) { $pattern.Invoke() }
    elseif ($item.TryGetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) { $pattern.Select() }
    elseif ($item.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern, [ref]$pattern)) { $pattern.Toggle() }
    else { throw "the menu item `"$name`" takes no choice" }
    "chose the menu item `"$name`""
}

# What the prompt editor holds, read back through UI Automation, or $null if it cannot be read.
function Get-PromptText($process) {
    $group = Find-OwnControl $process 'Design prompt'
    if (-not $group) { return $null }
    $edits = @($group) + @($group.FindAll([Windows.Automation.TreeScope]::Descendants, [Windows.Automation.Condition]::TrueCondition))
    foreach ($edit in $edits) {
        $pattern = $null
        if ($edit.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) { return $pattern.Current.Value }
        if ($edit.TryGetCurrentPattern([Windows.Automation.TextPattern]::Pattern, [ref]$pattern)) { return $pattern.DocumentRange.GetText(-1) }
    }
    return $null
}

function Test-Running([int]$identifier) {
    return $identifier -gt 0 -and [bool](Get-Process -Id $identifier -ErrorAction SilentlyContinue)
}

# What is at the top of the real profile's folders: what a leak from the box
# would add to. (An app's defaults file is one such: Windows Foundation names
# it after the app's bundle identifier or its program.)
function Get-RealProfileEntries {
    foreach ($folder in $env:LOCALAPPDATA, $env:APPDATA, $env:USERPROFILE) {
        Get-ChildItem -LiteralPath $folder -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName }
    }
}

# MARK: The steps, run by snapshot-app.ps1 between its pictures

$middleDot = [string][char]0xB7
$agentMenu = 'press:@Agent, model and reasoning level'

$proveTheAgent = {
    param($process)
    # LAD asks its agent for the model list when a window opens. That is the
    # first thing it starts, and nothing has been typed yet.
    if ($wrapped) {
        $watch = [Diagnostics.Stopwatch]::StartNew()
        while ($watch.Elapsed.TotalSeconds -lt 40 -and @(Get-WrapperRecords).Count -eq 0) { Start-Sleep -Milliseconds 300 }
        $first = @(Get-WrapperRecords | Select-Object -First 1)
        $lines = if ($first.Count) { $first[0] } else { @() }
        Check ($lines.Count -gt 0) 'LAD started its Claude for the model list: the wrapper'
        Check ([bool]($lines -match "^started by process $($process.Id) ")) "the wrapper was started by LAD itself (process $($process.Id))"
        Check ($lines -contains "program $answering") "and it started $answering"
        # The list has come, or not, when that connection is over.
        $connection = Get-RecordedProcess $lines '^as process (\d+) '
        while ($watch.Elapsed.TotalSeconds -lt 60 -and (Test-Running $connection)) { Start-Sleep -Milliseconds 300 }
    }
    if (-not $real) {
        $control = Wait-Record 'control' 40
        Check ([bool]$control) 'the stand-in answered for the model list'
        if ($control) {
            $startedBy = Get-Content (Join-Path $control 'started-by.txt')
            $parent = if ($wrapped) { $wrapper } else { $Exe }
            Check ($startedBy[3] -eq $standIn -and $startedBy[1] -eq $parent) "what answered is the stand-in ($($startedBy[3])), started by $($startedBy[1])"
            if (-not $wrapped) { Check ($startedBy[0] -eq "process $($process.Id)") "by LAD itself ($($startedBy[0]))" }
        }
    }
    $expected = @($standIn, $wrapper, $answering)
    $others = @(Get-Descendants $process.Id | Where-Object { $expected -notcontains $_.ExecutablePath -and $_.Name -match 'claude|codex' })
    Check ($others.Count -eq 0) "no other agent program runs below LAD$(if ($others.Count) { ': ' + (($others | ForEach-Object ExecutablePath) -join ', ') })"
    if (-not $real) {
        $elsewhere = @(Get-CimInstance Win32_Process -Property ProcessId, ParentProcessId, ExecutablePath, CreationDate |
            Where-Object { $_.ExecutablePath -and $expected -notcontains $_.ExecutablePath -and $_.ExecutablePath -match '\\(claude|codex)(\.exe)?$' -and
                           $_.CreationDate -gt $process.StartTime })
        Check ($elsewhere.Count -eq 0) "no Claude or Codex program anywhere was started since LAD was$(if ($elsewhere.Count) { ': ' + (($elsewhere | ForEach-Object { "$($_.ExecutablePath) by $($_.ParentProcessId)" }) -join ', ') })"
    }
    if ($state.Failed -gt 0) { Stop-Here 'what LAD started for its model list is not what this run gave it' }
}

$chooseTheModel = {
    param($process)
    if ($state.Abort) { return }
    Invoke-Action $process 'until:Agent, model and reasoning level,20000'
    Invoke-Action $process $agentMenu
    Invoke-Action $process "until:$Model,15000"
    $entries = Save-Controls $process 'model-menu' | Where-Object { $_ -match '^\s+MenuItem ' }
    'the model menu:'
    $entries | ForEach-Object { $_ -replace ' at \(.*$', '' }
    Invoke-Action $process 'shot:model-menu'
    if (-not (Find-OwnControl $process $Model)) { Stop-Here "LAD's model menu has no entry named `"$Model`"; nothing was typed"; return }
    Select-MenuItem $process $Model
    Invoke-Action $process 'idle'
    Invoke-Action $process $agentMenu
    Invoke-Action $process "until:$Effort,10000"
    $entries = Save-Controls $process 'effort-menu' | Where-Object { $_ -match '^\s+MenuItem ' }
    if ($real) { "the menu with $Model chosen:"; $entries | ForEach-Object { $_ -replace ' at \(.*$', '' } }
    if (-not (Find-OwnControl $process $Effort)) { Stop-Here "LAD's menu has no reasoning level named `"$Effort`" for $Model; nothing was typed"; return }
    Select-MenuItem $process $Effort
    Invoke-Action $process 'idle'
    # A press while a menu is open would only close the menu.
    Invoke-Action $process 'gone:Refresh models,5000'
    $button = "Claude $middleDot $Model $middleDot $Effort"
    $chosen = [bool](Find-OwnControl $process $button)
    Check $chosen "the model button reads Claude, $Model, $Effort after choosing them in the menu"
    if (-not $chosen) { Stop-Here "the model button does not read `"$button`"; nothing was typed" }
}

# Types a prompt and sends it. In the real scenario this runs once, and the marker is written first.
function Send-Prompt($process, [string]$text, [string]$label) {
    Invoke-Action $process 'press:@Design prompt'
    Invoke-Action $process "type:$text"
    Invoke-Action $process 'idle'
    Invoke-Action $process "shot:$label-typed"
    $typed = Get-PromptText $process
    if ($null -eq $typed) { 'the prompt editor could not be read back; the picture shows what it holds' }
    else {
        $same = $typed.Trim() -ceq $text
        Check $same "the prompt editor holds the prompt as typed ($($typed.Trim().Length) characters)"
        if (-not $same) { Stop-Here "the prompt editor holds `"$($typed.Trim())`", not the prompt; nothing was sent"; return }
    }
    $send = 'Generate design', 'Send reply' | Where-Object { Find-OwnControl $process $_ } | Select-Object -First 1
    if (-not $send -or ($real -and $send -ne 'Generate design')) { Stop-Here 'LAD shows no button to send the first request; nothing was sent'; return }
    if ($real) {
        # First the marker, then the press: a prompt is never sent without it.
        try {
            New-Item -ItemType Directory -Force (Split-Path $marker) | Out-Null
            [IO.File]::WriteAllText($marker, "The one real prompt was sent by rehearse.ps1 at $(Get-Date -Format o).`r`nOutput: $out`r`n")
        } catch { Stop-Here "the marker could not be written ($($_.Exception.Message)); nothing was sent"; return }
        "the marker is written: $marker"
    }
    $state.Sent = $true
    Invoke-Action $process "press:@$send"
    Start-Sleep -Seconds 3
    Invoke-Action $process "shot:$label-sent"
}

# Waits for the task to end as LAD shows it: its Stop control comes and goes.
# A permission question is answered on the way: allowed in the scenario that
# rehearses it, refused in every other.
function Wait-Task($process, [int]$startSeconds, [int]$taskSeconds, [string]$label) {
    $answer = if ($Scenario -eq 'permission') { 'Allow' } else { 'Deny' }
    $asked = 0
    $watch = [Diagnostics.Stopwatch]::StartNew()
    # LAD installs its CAD runtime before the first task: minutes, the first time.
    while ($watch.Elapsed.TotalSeconds -lt $startSeconds -and -not (Find-OwnControl $process 'Stop') -and
           -not (Find-OwnControl $process 'Needs attention') -and -not (Find-OwnControl $process 'COMPLETE')) { Start-Sleep -Milliseconds 500 }
    "the task started, or failed to, after $([int]$watch.Elapsed.TotalSeconds) s"
    Invoke-Action $process "shot:$label-working"
    $watch.Restart()
    while ($watch.Elapsed.TotalSeconds -lt $taskSeconds -and (Find-OwnControl $process 'Stop')) {
        if ((Find-OwnControl $process 'Allow') -and (Find-OwnControl $process 'Deny')) {
            $asked += 1
            Save-Controls $process "$label-permission-$asked" | Out-Null
            Invoke-Action $process "shot:$label-permission-$asked"
            Invoke-Action $process "invoke:$answer"
            "LAD asked a permission question; the answer given was $answer"
            Start-Sleep -Seconds 1
        }
        Start-Sleep -Milliseconds 500
    }
    $ended = -not (Find-OwnControl $process 'Stop')
    "the task $(if ($ended) { 'ended' } else { 'had not ended' }) after $([int]$watch.Elapsed.TotalSeconds) s"
    # LAD then builds the design it was given, and closes the conversation.
    $watch.Restart()
    while ($ended -and $watch.Elapsed.TotalSeconds -lt 60 -and -not (Find-OwnControl $process 'COMPLETE') -and
           -not (Find-OwnControl $process 'Needs attention')) { Start-Sleep -Milliseconds 500 }
    Invoke-Action $process 'idle'
    Start-Sleep -Seconds 4
    Invoke-Action $process 'idle'
    Invoke-Action $process "shot:$label-end"
    return $asked
}

$firstRequest = {
    param($process)
    if ($state.Abort) { return }
    $text = $Prompt
    # The word that tells the stand-in what to do: letters only.
    if ($Scenario -in 'permission', 'hold') { $text += " REHEARSAL$($Scenario.ToUpperInvariant())" }
    Send-Prompt $process $text 'first'
    if ($state.Abort) { return }
    if ($real) {
        $asked = Wait-Task $process 900 1200 'first'
        $asked | Where-Object { $_ -is [string] }
        $controls = Save-Controls $process 'first-end'
        'the conversation, the design and its parts, as the window lists them:'
        $controls | Where-Object { $_ -match '^\s+Text "' } | ForEach-Object { ($_ -replace ' at \(.*$', '') -replace ' nowhere on screen$', '' }
        return
    }
    $state.Task = Wait-Record 'task' 900
    Check ([bool]$state.Task) 'LAD started the stand-in for the task'
    if (-not $state.Task) { Save-Controls $process 'no-task' | Out-Null; Stop-Here 'no task was started'; return }
    if ($Scenario -eq 'hold') { return }
    $result = Wait-Task $process 60 900 'first'
    $result | Where-Object { $_ -is [string] }
    $asked = [int]($result | Where-Object { $_ -is [int] } | Select-Object -Last 1)
    if ($Scenario -eq 'permission') { Check ($asked -ge 1) 'LAD asked its permission question, and it was answered' }
    else { Check ($asked -eq 0) 'LAD asked no permission question' }
    $controls = Save-Controls $process 'first-end'
    Check ([bool]($controls -match 'I will model a 20 mm cube')) "the conversation shows the stand-in's commentary"
    Check ([bool]($controls -match 'Text "COMPLETE"') -and [bool]($controls -match 'A 20 mm cube with a 6 mm hole through it')) `
        "the conversation closes with COMPLETE and the design's summary"
    Check ([bool]($controls -match 'Text "Rehearsal cube"')) "the design has the title the response gave it"
    Check ([bool]($controls -match 'Text "Part 1"') -and [bool]($controls -match 'Text "Volume"')) "the built design is shown: its part and its measurements"
    Check (-not ($controls -match 'Needs attention')) "LAD reports no failure"
}

# A task that does not end by itself, stopped in LAD: in `hold` the first request, in `wrapped` a second.
$heldRequest = {
    param($process)
    if ($state.Abort -or $Scenario -notin 'hold', 'wrapped') { return }
    $first = $state.Task
    if ($Scenario -eq 'wrapped') {
        Send-Prompt $process 'Now hold. REHEARSALHOLD' 'second'
        if ($state.Abort) { return }
        $state.Task = Wait-Record 'task' 120
        Check ([bool]$state.Task -and $state.Task -ne $first) 'LAD started the stand-in again for a second request in the same design'
        if (-not $state.Task) { return }
        $resumed = Get-Content (Join-Path $state.Task 'arguments.json') -Raw | ConvertFrom-Json
        Check ($resumed -contains '--resume') 'and asked it to resume the first request''s session'
    }
    $children = Join-Path $state.Task 'children.txt'
    $watch = [Diagnostics.Stopwatch]::StartNew()
    while ($watch.Elapsed.TotalSeconds -lt 120 -and @(Get-Content $children -ErrorAction SilentlyContinue).Count -lt 2) { Start-Sleep -Milliseconds 300 }
    $identifiers = @(Get-Content $children -ErrorAction SilentlyContinue | ForEach-Object { [int]$_ })
    $own = Get-RecordedProcess (Get-Content (Join-Path $state.Task 'started-by.txt')) '^as process (\d+)$'
    $between = if ($wrapped) { Get-RecordedProcess (Get-Content (Join-Path $state.Task 'started-by.txt')) '^process (\d+)$' } else { 0 }
    Check ($identifiers.Count -eq 2 -and (Test-Running $own)) "the stand-in holds, with the lad server and a child of its own ($($identifiers -join ', '))"
    Invoke-Action $process 'idle'
    Invoke-Action $process 'shot:holding'
    Save-Controls $process 'holding' | Out-Null
    Invoke-Action $process 'press:@Stop'
    $watch.Restart()
    $all = @($own) + $identifiers + @($between | Where-Object { $_ -gt 0 })
    while ($watch.Elapsed.TotalSeconds -lt 20 -and ($all | Where-Object { Test-Running $_ })) { Start-Sleep -Milliseconds 250 }
    Check (-not (Test-Running $own)) "stopping the task in LAD ended the stand-in (within $([int]$watch.Elapsed.TotalSeconds + 1) s)"
    foreach ($identifier in $identifiers) { Check (-not (Test-Running $identifier)) "and its child, process $identifier" }
    if ($wrapped) { Check ($between -gt 0 -and -not (Test-Running $between)) "and the wrapper before it, process $between" }
    Invoke-Action $process 'idle'
    Invoke-Action $process 'shot:stopped'
    $controls = Save-Controls $process 'stopped'
    Check ([bool]($controls -match 'Generation canceled')) 'LAD says the generation was canceled'
    # Whatever is left would outlive LAD too: it is this script's to end, by the identifiers the stand-in recorded.
    foreach ($identifier in $all) { if (Test-Running $identifier) { Stop-Process -Id $identifier -Force -ErrorAction SilentlyContinue } }
}

$lastLook = {
    param($process)
    $below = Get-Descendants $process.Id | ForEach-Object { "$($_.ProcessId)`t$($_.ParentProcessId)`t$($_.ExecutablePath)" }
    [IO.File]::WriteAllLines((Join-Path $out 'processes-below-lad-at-the-end.txt'), [string[]]@($below))
    if ($state.Abort) { "nothing more was done: $($state.Abort)" }
}

$actions = @($proveTheAgent, 'shot:start', $chooseTheModel, 'shot:model', $firstRequest, $heldRequest, $lastLook)

# MARK: The run

$profileBefore = @(Get-RealProfileEntries)

# As LAD writes a path: a Mac app's form. An explicit path is LAD's only
# Claude, whatever else is installed (ClaudeExecutable.configuredPath).
$claudePath = '/' + ($given -replace '\.exe$', '').Replace('\', '/')
$arguments = @('-codexPath', '/C:/none/codex', '-claudePath', $claudePath, '-agentVendor', 'claude')
$environment = @{ LAD_ROOT = $root }
if ($wrapped) {
    $environment['LAD_AGENT_PROGRAM'] = $answering
    $environment['LAD_AGENT_RECORD'] = $records
    foreach ($name in $userProfile.Keys) { if ($userProfile[$name]) { $environment["LAD_AGENT_ENV_$name"] = $userProfile[$name] } }
}
$transcript = Join-Path $out 'run.txt'
& (Join-Path $repository 'Scripts\snapshot-app.ps1') -Exe $Exe -Out $out -Seconds 8 -Profile $box -CleanEnvironment `
    -Environment $environment -Arguments $arguments -Actions $actions | Tee-Object -FilePath $transcript

# MARK: The report

& {
    ''
    # Nothing new at the top of the real profile's folders. Another program
    # may have put something there meanwhile: what is new is named.
    $new = @(Get-RealProfileEntries | Where-Object { $profileBefore -notcontains $_ })
    Check ($new.Count -eq 0) "nothing is new at the top of the real %LOCALAPPDATA%, %APPDATA% and %USERPROFILE% ($($profileBefore.Count) entries before)"
    $new | ForEach-Object { "  new: $_" }

    if ($wrapped) {
        '--- the wrapper''s records'
        foreach ($lines in @(Get-WrapperRecords)) { $lines | ForEach-Object { "  $_" }; '' }
    }
    if ($real) {
        if ($state.Sent) { "The one real prompt was sent. $marker says when; this scenario will not run again." }
        else { "No prompt was sent, and no marker was written: $($state.Abort)" }
    } elseif ($state.Task) {
        '--- the stand-in''s record'
        $task = if ($Scenario -eq 'wrapped') { $state.Seen | Where-Object { $_ -like '*-task' } | Select-Object -First 1 } else { $state.Task }
        $taskArguments = Get-Content (Join-Path $task 'arguments.json') -Raw | ConvertFrom-Json
        function Option([string]$name) { $index = [Array]::IndexOf($taskArguments, $name); if ($index -ge 0) { $taskArguments[$index + 1] } }
        Check ((Option '--model') -eq 'opus' -and (Option '--effort') -eq 'medium') "the task was started with --model $(Option '--model') --effort $(Option '--effort')"
        $instructions = Join-Path $task 'append-system-prompt.txt'
        $expected = [IO.File]::ReadAllText((Join-Path $Upstream 'Sources\LAD\Resources\model-instructions.md'))
        Check ((Test-Path $instructions) -and [IO.File]::ReadAllText($instructions) -ceq $expected) "LAD's design instructions reached the stand-in whole ($($expected.Length) characters)"
        $log = Get-Content (Join-Path $task 'log.txt') -ErrorAction SilentlyContinue
        Check ([bool]($log -match 'the lad server answered initialize and lists \d+ tools')) "the lad MCP server started as the configuration says and lists its tools"
        if ($Scenario -ne 'hold') {
            Check ([bool]($log -match '^\S+ lad_build: artifact \S+') -and -not ($log -match 'lad_build: ERROR')) 'lad_build built the program the stand-in wrote'
            Check ([bool]($log -match 'lad_render returned an image')) 'lad_render returned a picture'
            Check ([bool]($log -match 'lad_screenshot returned an image')) 'lad_screenshot returned a picture'
            $sent = Get-Content (Join-Path $task 'frames-to-lad.jsonl') -ErrorAction SilentlyContinue
            Check ([bool]($sent -match '"type":"result","subtype":"success"')) 'the stand-in sent its final response'
        }
        $audit = @(Get-Content (Join-Path $task 'path-audit.txt') -ErrorAction SilentlyContinue | Select-Object -Skip 1)
        $foreign = @($audit | Where-Object { $_ -match '^(MAC-FORM|POSIX-DRIVE-FORM)\t' })
        Check ($audit.Count -gt 0 -and $foreign.Count -eq 0) "every path the stand-in was given, the workspace's files included, is in a form a Windows program opens ($($audit.Count) paths)"
        $audit | Where-Object { $_ -notmatch '^ok\t' } | ForEach-Object { "  $_" }
        if ($wrapped) {
            # What the stand-in saw is what the real CLI will see.
            $seen = Get-Content (Join-Path $task 'environment.json') -Raw | ConvertFrom-Json
            $names = @($seen.PSObject.Properties.Name)
            foreach ($name in $userProfile.Keys) {
                Check ($seen.$name -eq $userProfile[$name]) "behind the wrapper $name is the user's own ($($seen.$name))"
            }
            Check (@($names | Where-Object { $_ -in 'HOME', 'CFFIXED_USER_HOME' }).Count -eq 0) 'and there is no HOME and no CFFIXED_USER_HOME'
            $session = @($names | Where-Object { $_ -match '^(CLAUDE|ANTHROPIC|LAD_AGENT_)' -and $_ -ne 'CLAUDE_CODE_DISABLE_AUTO_MEMORY' })
            Check ($session.Count -eq 0) "none of the session's CLAUDE variables, and none of the wrapper's own$(if ($session.Count) { ': ' + ($session -join ', ') })"
        }
        'its log:'
        $log | ForEach-Object { "  $_" }
    } else {
        Check $false 'there is a record of the task'
    }

    ''
    '--- checks'
    $state.Checks
    "pictures, lists of controls and this report: $out"
    "what LAD's Claude was given: $records"
} | Tee-Object -FilePath $transcript -Append
[IO.File]::WriteAllLines((Join-Path $out 'checks.txt'), [string[]]$state.Checks)
exit $(if ($state.Failed -eq 0 -and -not $state.Abort) { 0 } elseif ($state.Abort) { 2 } else { 1 })
