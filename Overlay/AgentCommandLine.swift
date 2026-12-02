// Claude Code's instructions, when they are too long for a Windows command line.
//
// LAD starts Claude Code with its design instructions as one argument,
// `--append-system-prompt <text>` (ClaudeCodeJob.arguments). The text is
// LAD's `model-instructions.md`, about 42,000 characters. A Mac takes about a
// megabyte of arguments. Windows takes a command line of 32,767 UTF-16 units
// and no more, so the task could never start: "Could not start the design
// task" (measured in the rehearsal, Apps/LAD/Rehearsal; the general layer
// reports it as a Mac's "argument list too long").
//
// Claude Code takes the same text from a file, `--append-system-prompt-file
// <path>`, which its documentation recommends for long prompts for this
// reason. So inside the LAD module `Process.arguments` is pinned: when the
// arguments are those of LAD's Claude task (they begin as
// `ClaudeCodeJob.streamArguments` does) and the instructions are longer than
// a command line can be relied on to carry, the text is written to a file in
// the temporary directory and the argument pair names that file instead.
// Nothing else about any launch changes; Codex takes its instructions over
// its protocol, not its command line.
//
// The file is named after its text and written again whenever it does not
// hold exactly that text, so a task is never given instructions another
// program left there. It is not removed: it is one small file per version of
// LAD's instructions.
//
// Disfavoured for the sake of LAD's tests, as in AgentSearch.swift.

import Foundation
import FoundationCompat

extension FoundationCompat.Process {
    @_disfavoredOverload
    var arguments: [String]? {
        get { self.FoundationCompat::arguments }
        set { self.FoundationCompat::arguments = newValue.map(WSUAgentCommandLine.fitting) }
    }
}

enum WSUAgentCommandLine {
    /// An argument longer than this goes by file. The whole command line,
    /// with every argument quoted, has to stay under 32,767 UTF-16 units, and
    /// the task's other arguments (its MCP configuration, settings and
    /// response schema) take a few thousand.
    static let longestInline = 8_000

    /// The arguments, with a long `--append-system-prompt` text of a Claude
    /// task handed over in a file. Any other arguments are returned as they are.
    static func fitting(_ arguments: [String]) -> [String] {
        guard arguments.starts(with: ["-p", "--input-format", "stream-json", "--output-format", "stream-json"]),
              let flag = arguments.firstIndex(of: "--append-system-prompt"), flag + 1 < arguments.count,
              arguments[flag + 1].utf16.count > longestInline,
              let file = instructionsFile(holding: arguments[flag + 1])
        else { return arguments }
        var fitted = arguments
        fitted[flag] = "--append-system-prompt-file"
        fitted[flag + 1] = file
        return fitted
    }

    /// The path of a file in the temporary directory that holds exactly
    /// `text`, or nil if it could not be written; the launch then fails as it
    /// would have, and says why.
    static func instructionsFile(holding text: String) -> String? {
        let data = Data(text.utf8)
        // FNV-1a, 64 bits: a name for the text, not a defence. The text is checked below.
        var hash: UInt64 = 0xcbf2_9ce4_8422_2325
        for byte in data { hash = (hash ^ UInt64(byte)) &* 0x0000_0100_0000_01b3 }
        let file = FileManager.default.temporaryDirectory
            .appendingPathComponent("LAD-agent-instructions-" + String(hash, radix: 16) + ".md")
        if (try? Data(contentsOf: file)) != data {
            do { try data.write(to: file, options: .atomic) } catch { return nil }
        }
        return file.path
    }
}
