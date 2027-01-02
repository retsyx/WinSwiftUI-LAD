# LAD overlay

Swift files here are compiled into the LAD module only (WinSwiftUI's build
takes a recipe's `Overlay` folder by its name). LAD's own sources are never
edited.

| File | What it pins, and why |
| --- | --- |
| `AgentSearch.swift` | `URL._wsuAppendingPathComponent(_:)`, which the standard overlay's `appendingPathComponent(_:)` forwards to, for the one component LAD's Codex search appends inside the editor extension, which Windows lays out differently. Docs/process-and-sandbox.md, "Finding the agents". |
| `VirtualEnvironment.swift` | `StringProtocol._wsuWrite(to:atomically:encoding:)`, which the standard overlay's `write(to:atomically:encoding:)` forwards to, for a file named `pyvenv.cfg`: the virtual environment LAD's runtime installer configures is read by Python, so its `home` and `executable` go out in Windows' form. Docs/path-form.md, "LAD's runtime installer". |
| `AgentWorkspaceFiles.swift` | `FileManager._wsuCreateFile(atPath:contents:attributes:)`, which the standard overlay's `createFile` forwards to, for `context/images.json` and `context/geometry-inputs.json` in an agent's workspace: Codex and Claude Code open the `readPath`s in them with their own tools, so those go out in Windows' form. Docs/path-form.md, "What it does not change, and what it costs". |
| `AgentCommandLine.swift` | `Process.arguments`, for the arguments of LAD's Claude task: its instructions, one argument of about 42,000 characters, are longer than a Windows command line can be (32,767), so they go in a file that `--append-system-prompt-file` names. Found by the rehearsal (`../Rehearsal`). |
| `AgentMessages.swift` | `JSONSerialization._wsuData(withJSONObject:options:)`, which the standard overlay's `data(withJSONObject:options:)` forwards to (it writes numbers as a Mac does), and `_wsuJSONObject(with:options:)`, for the messages of LAD's agent protocols (Codex's app server, Claude Code's stream-json input, MCP over HTTP) and the summary of a built artifact (`artifacts/<id>/metadata.json` in an agent's workspace): paths go to the agents in Windows' form, and a Windows drive path they send back is read in the Mac form, and a relative one under the keys LAD takes a path from. Docs/path-form.md, "LAD's agents". |
| `EngineProcessEnding.swift` | Not a pin: `EngineProcessGuard`, in place of LAD's own, which the recipe leaves out (`Exclude`). LAD's starts every engine process through `/bin/sh`, with a watcher that kills it when LAD ends; this one starts the process itself, in a job that ends with LAD (`Process._wsuEndsWithApp`), with its standard error appended to the log. WinSwiftUI's Docs/process-and-sandbox.md, "A `Process` of the shim's own". |

Each pin is `@_disfavoredOverload`: inside the LAD module it is the only
candidate, and LAD's tests, which see it beside Foundation's through
`@testable import`, keep Foundation's.
