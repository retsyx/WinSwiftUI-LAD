# Rehearsing LAD's path to Claude

A request to an agent crosses more of the shim than anything else LAD does: the launcher, the agent's command line and environment, the `lad` MCP server under LAD's runtime Python, LAD's tool bridge, the sandboxed worker, the viewport and the conversation. This folder runs that whole path on the real LAD window with a program standing in for Claude Code, so that it can be checked without an agent, an account or a prompt sent anywhere. Run it before a release, and before any run with the real CLI.

With LAD built by the WinSwiftUI checkout beside this recipe (`Scripts\build-app.ps1 <this recipe>`, which also builds the CAD runtime's payload), from this recipe's folder:

```powershell
.\Rehearsal\rehearse.ps1 -Scenario wrapped
```

For a WinSwiftUI checkout elsewhere, a git worktree for one, give `-WinSwiftUI <checkout>`. Exit code 0 means every check passed. The pictures, the lists of the window's controls, `run.txt` and `checks.txt` are in `%LOCALAPPDATA%\Temp\lad-rehearsal\out\<time>-<scenario>`; what LAD's Claude was given is in `...\lad-rehearsal\agent\record`.

| File | What it is |
| --- | --- |
| `ClaudeStandIn.cs` | The stand-in: one Windows program. It answers LAD's model-list connection, and for a task starts the `lad` MCP server exactly as its `--mcp-config` says, calls LAD's tools through it, and answers in Claude Code's stream-json. It records everything it was given and audits every path in it (`path-audit.txt`). |
| `AgentEnvironment.cs` | The wrapper: what a boxed LAD is given as its Claude. It starts the real program with the user's own profile in its environment, and nothing else changed. |
| `rehearse.ps1` | Sets LAD up in a box, drives its window through `Scripts\snapshot-app.ps1` and the automation channel, and checks the result. Both programs are built by it, with the C# compiler Windows carries. |

## Scenarios

| Scenario | What it is for |
| --- | --- |
| `build` | The path itself: model list, model and effort chosen in LAD's menu, a prompt typed and sent, the MCP server, a build, a render, a screenshot, the final response, the design in the window. |
| `permission` | The same with LAD's permission question asked and allowed. |
| `hold` | A task that does not end by itself, stopped in LAD: the agent and everything it started must end. |
| `wrapped` | `build` as the real run is set up: LAD in its box, the stand-in behind the wrapper with the user's profile. Then a second request in the same design (the session is resumed), held and stopped. This is the one to run before a real prompt. |
| `real` | The real CLI behind the wrapper, one prompt. It needs `-SpendTheOneRealPrompt -RealCli <claude.exe>`, writes `%LOCALAPPDATA%\Temp\lad-rehearsal\real-prompt-spent.txt` immediately before it presses Send, and never runs again while that file exists. It stops before typing if LAD's menu has no entry for `-Model` or `-Effort`, refuses a permission question, and sends nothing after the one prompt. |

## Facts that outlast a run

- **`-claudePath` is in LAD's form**, `/C:/Users/.../claude`. LAD takes a path without a `/` for a bare name to search for, and then reports "Model list unavailable".
- **LAD hands its agent its whole environment.** So the shell that starts LAD must be clean (`snapshot-app.ps1 -CleanEnvironment`): an agent session's own variables (`CLAUDE_CODE_SESSION_ID`, its messaging token and the rest) would otherwise reach the agent LAD starts.
- **A boxed LAD needs the wrapper.** The CLI keeps its sign-in in `%USERPROFILE%\.claude\.credentials.json` and its sessions under `%USERPROFILE%\.claude\projects`, and writes `%USERPROFILE%\.claude.json`. LAD started with the real `USERPROFILE` instead keeps its own Application Support there too (`%LOCALAPPDATA%\LAD`, the CAD runtime of 1.1 GB among it), because Windows finds those folders through `USERPROFILE` (Docs/mac-file-semantics.md, "A home directory fixed by the environment").
- **LAD starts its Claude once before any prompt**, when a window opens, for the model list (`initialize` and `get_settings`, no session kept). "Refresh models" does it again.
- **LAD finds the CLI in its home and on its `PATH`**, neither of which a boxed LAD shares with the user. Name it.

## What a rehearsal cannot show

The stand-in is not Claude Code. These are known only from its documentation:

- **Its own tools.** LAD asks for the CLI's sandbox (`sandbox.enabled`, `autoAllowBashIfSandboxed`, `allowUnsandboxedCommands: false`) and `--permission-mode acceptEdits`. Native Windows has no such sandbox: the CLI warns and runs shell commands outside one. What then runs without asking is what `acceptEdits` accepts (file edits and a few file commands inside the task's workspace) and what LAD's settings allow by name (`Read`, `Glob`, `Grep`, `WebSearch`, LAD's own tools); any other command needs an approval nobody gives, so it is refused. On a Mac the same commands would run, confined.
- **The model list.** The stand-in lists what LAD's own tests show the CLI listing. The real names are whatever the installed CLI answers; the `real` scenario prints them before it chooses.
- **How it starts the MCP server.** LAD names its Python as `...\venv\bin\python`, without `.exe`. The stand-in starts that with `CreateProcess`, which finds `python.exe`.
