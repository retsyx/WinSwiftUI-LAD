// Paths in the messages LAD exchanges with its agents.
//
// Inside LAD every absolute path is in a Mac app's form, `/C:/Users/me/...`
// (WinSwiftUI's Docs/path-form.md). Codex and Claude Code are Windows
// programs, and cannot open that form. The launcher converts what LAD passes
// them as arguments and environment; it does not see what LAD writes to an
// agent's standard input, nor the HTTP responses of LAD's MCP endpoint for
// external agents. Those are JSON messages:
//
// - Codex's app server, JSON-RPC on its standard input (`CodexAppServerJob`,
//   `CodexModelCatalog`): `cwd` and `writableRoots` of `thread/start` and
//   `turn/start`, the paths of `localImage` inputs, and the task's text, which
//   names its workspace;
// - Claude Code's stream-json input (`ClaudeCodeJob`, `ClaudeModelCatalog`):
//   the task's text;
// - MCP over HTTP (`ExternalAgentServer`): tool results, which give paths an
//   agent opens with its own tools.
//
// LAD builds and sends them in functions of its own (`frame`, private and
// static) and writes them with a qualified `Darwin.write`, which no overlay
// reaches. What every one of them goes through is the Foundation call that
// encodes them, `JSONSerialization.data(withJSONObject:options:)`. The
// standard overlay pins that member in every app module, to write numbers as
// a Mac does (Overlay/Standard/JSONPins.swift), and a second pin in this
// module would be a redeclaration; so what is pinned here is the function the
// standard pin forwards to, `JSONSerialization._wsuData(withJSONObject:options:)`,
// for those messages only, and it forwards to FoundationCompat's, which
// writes the numbers. A message of an agent protocol is recognised by its
// shape:
//
// - JSON-RPC as Codex's app server speaks it, without a version: a
//   dictionary with a string `method` and no keys but `id` and `params`
//   beside it, or exactly `id` and `result`, or exactly `id` and `error`;
// - Claude Code's stream-json input: `type` is `user`, `control_request` or
//   `control_response`;
// - JSON-RPC 2.0, MCP over HTTP: `jsonrpc` is `2.0`.
//
// In such a message every path in the Mac form in any string, the whole
// string or embedded in it, loses its first slash (`_wsuWindowsFormStrings`,
// by the launcher's rule for arguments). LAD's stored files, its tool
// responses to its own MCP adapter (which converts them itself;
// Apps/LAD/Runtime/shims) and its JSON to its CAD worker have none of those
// shapes, and are written as they were.
//
// One file LAD writes into an agent's workspace is encoded here too, and
// recognised by its shape: the summary of a built artifact
// (`artifacts/<id>/metadata.json`), whose `programPath` and `metadataPath`
// an agent that opens the file follows. (Measured with the rehearsal,
// Apps/LAD/Rehearsal: they were the only paths in the Mac form among all a
// stand-in agent was given. The two indexes LAD stages with `FileManager`
// are AgentWorkspaceFiles.swift's.)
//
// The other direction: what Codex's app server and an external MCP client
// send back is read by `JSONSerialization.jsonObject(with:options:)`, pinned
// for the same shapes. A string that is, as a whole, an absolute Windows
// drive path is read in the Mac form (`_wsuMacFormPaths`): Codex reports the
// image an `imageView` item shows as `C:\...`, and LAD reads it through
// `CADAgentWorkspace`, which takes a path as absolute only if it starts with
// `/`; an external agent hands back the paths it was given, now in Windows'
// form, as tool arguments. A relative path such an agent separates with `\`
// is read so only under the keys LAD takes a path from (`pathKeys`): a
// command, a program's text and a search hold `\` of their own. Text that
// merely mentions a path is left as the agent wrote it. Claude Code's events
// are not changed: LAD only shows the paths in them.
//
// Both pins are disfavoured for the sake of LAD's tests, as in
// AgentSearch.swift: inside the LAD module a member of the module's own
// hides an imported one, so the attribute changes nothing there; the tests
// see these members beside FoundationCompat's and Foundation's through
// `@testable import`, and with the attribute those win there.

import Foundation
import FoundationCompat

extension JSONSerialization {
    @_disfavoredOverload
    static func _wsuData(withJSONObject obj: Any, options opt: JSONSerialization.WritingOptions = []) throws -> Data {
        let forAnAgent = WSUAgentMessageShape.isAgentMessage(obj) || WSUAgentMessageShape.isArtifactSummary(obj)
        let message = forAnAgent ? _wsuWindowsFormStrings(in: obj) : obj
        return try JSONSerialization.FoundationCompat::_wsuData(withJSONObject: message, options: opt)
    }

    @_disfavoredOverload
    static func _wsuJSONObject(with data: Data, options opt: JSONSerialization.ReadingOptions = []) throws -> Any {
        let object = try JSONSerialization.FoundationCompat::_wsuJSONObject(with: data, options: opt)
        return WSUAgentMessageShape.isAgentReply(object) ? _wsuMacFormPaths(in: object, relativePathKeys: WSUAgentMessageShape.pathKeys) : object
    }
}

/// The shapes of the messages of LAD's agent protocols.
enum WSUAgentMessageShape {
    /// The keys whose values LAD takes for paths: the path arguments of its
    /// tools (`CADAgentTools`, `CADMeshSession`), and `path` in Codex's items.
    static let pathKeys: Set<String> = [
        "path", "programPath", "producerPaths", "libraryPath", "queryPath", "editPath", "constraintsPath", "policyPath",
    ]

    /// A message LAD sends an agent.
    static func isAgentMessage(_ object: Any) -> Bool {
        guard let message = object as? [String: Any] else { return false }
        if isJSONRPC(message) { return true }
        if let type = message["type"] as? String { return ["user", "control_request", "control_response"].contains(type) }
        return false
    }

    /// The summary of a built artifact: a dictionary that names the artifact,
    /// its program and its metadata file. LAD encodes it twice, as the text
    /// of its build tools' results and as `artifacts/<id>/metadata.json` in
    /// the agent's workspace, which an agent opens with its own tools and
    /// which says where the program and the file itself are. LAD never reads
    /// either back: it keeps the summary it encoded.
    static func isArtifactSummary(_ object: Any) -> Bool {
        guard let summary = object as? [String: Any] else { return false }
        return summary["artifactID"] is String && summary["programPath"] is String && summary["metadataPath"] is String
    }

    /// A message an agent sends LAD, whose paths LAD compares with its own.
    static func isAgentReply(_ object: Any) -> Bool {
        guard let message = object as? [String: Any] else { return false }
        return isJSONRPC(message)
    }

    private static func isJSONRPC(_ message: [String: Any]) -> Bool {
        if message["jsonrpc"] as? String == "2.0" { return true }
        let keys = Set(message.keys)
        if message["method"] is String { return keys.isSubset(of: ["id", "method", "params"]) }
        return keys == ["id", "result"] || keys == ["id", "error"]
    }
}
