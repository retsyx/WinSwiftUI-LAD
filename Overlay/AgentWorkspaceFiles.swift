// Paths in the two indexes LAD stages for an agent with FileManager.
//
// Before each task `CodexFileContext.prepare` writes, into the design's
// agent workspace (`<temporary>/LAD-Codex-<UUID>` or `LAD-Claude-<UUID>`),
// `context/images.json` and `context/geometry-inputs.json`: indexes of the
// files it staged there, each with an absolute `readPath` from `URL.path`,
// so in a Mac app's form, `/C:/Users/me/...` (WinSwiftUI's
// Docs/path-form.md). Codex and Claude Code read them and open those paths
// with their own tools, and as Windows programs cannot open that form (Node
// reads `/C:/x` as `C:\C:\x`). The images attached to the current request
// also reach the agent as message inputs, converted already
// (AgentMessages.swift); earlier images and the geometry inputs reach it only
// through these files. LAD never reads them back.
//
// LAD writes them with `FileManager.createFile(atPath:contents:attributes:)`,
// which the standard overlay pins, for permissions, and forwards to
// FoundationCompat's `_wsuCreateFile(atPath:contents:attributes:)`; so that
// is pinned here, as VirtualEnvironment.swift does for `pyvenv.cfg`. A file
// of one of those two names, in a folder named `context` directly inside an
// agent workspace, is written with every path in the Mac form in its JSON in
// Windows' form (`_wsuWin32Text`, as for the agents' messages; JSON's escaped
// slash counts as a slash). Everything else is written as LAD wrote it.
//
// The other workspace files with absolute paths (the selections, and the
// versions' and artifacts' metadata) LAD writes through a descriptor, where
// no Foundation call sees both a file's name and its text: Docs/path-form.md,
// "What it does not change, and what it costs".
//
// Disfavoured for the sake of LAD's tests, as in AgentSearch.swift.

import Foundation
import FoundationCompat

extension FileManager {
    @_disfavoredOverload
    func _wsuCreateFile(atPath path: String, contents data: Data?, attributes: [FileAttributeKey: Any]?) -> Bool {
        var contents = data
        if WSUAgentWorkspaceIndex.isIndex(atPath: path), let data, let text = String(data: data, encoding: .utf8) {
            contents = Data(_wsuWin32Text(text).utf8)
        }
        return self.FoundationCompat::_wsuCreateFile(atPath: path, contents: contents, attributes: attributes)
    }
}

/// The indexes `CodexFileContext.prepare` stages in an agent's workspace.
enum WSUAgentWorkspaceIndex {
    static func isIndex(atPath path: String) -> Bool {
        let components = path.split(whereSeparator: { $0 == "/" || $0 == "\\" })
        guard components.count >= 3 else { return false }
        let workspace = components[components.count - 3]
        return ["images.json", "geometry-inputs.json"].contains(String(components[components.count - 1]))
            && components[components.count - 2] == "context"
            && (workspace.hasPrefix("LAD-Codex-") || workspace.hasPrefix("LAD-Claude-"))
    }
}
