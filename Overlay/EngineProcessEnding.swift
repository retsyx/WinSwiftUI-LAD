// The guard of LAD's engine processes, for Windows.
//
// LAD's own `EngineProcessGuard` (Sources/LAD/EngineProcessGuard.swift, which
// the recipe leaves out) starts every engine process as `/bin/sh -c <script>`:
// the shell appends the process's standard error to a log, leaves a watcher
// behind that kills the process when a pipe only LAD holds closes, and then
// becomes the process. So no engine process outlives LAD, however LAD ends,
// and LAD still launches, measures, signals and reaps the process itself.
//
// Windows has no `/bin/sh`, and needs none of it: a job that ends its
// processes when its last handle closes does what the watcher does, and the
// launcher makes one for the asking (`Process._wsuEndsWithApp`, WinSwiftUI's
// Docs/process-and-sandbox.md). A sandboxed process is in such a job in any
// case. This type has the interface of LAD's and starts the executable
// itself:
//
// - standard error is the log, opened as the shell's `2>>` opens it: made if
//   it is not there, and written from its end;
// - the process ends with LAD: the job is the app's alone, and is ended when
//   LAD quits, crashes or is killed. Nothing in the process can leave it or
//   reach it;
// - `end()` kills the process if it still runs, as closing the pipe does on
//   a Mac. It then reads as ended by `SIGKILL`, as there.
//
// One difference: where the log cannot be opened the shell exits with status
// 1 and nothing runs; here the process runs with nowhere for its standard
// error to go. The log is in the build folder, where the engine writes all
// it makes, so a process without one fails for that reason in any case.

import Darwin
import Foundation
import FoundationCompat

/// Ends an engine process with LAD, however LAD ends.
final class EngineProcessGuard: @unchecked Sendable {
    /// The process, which its own handler may keep this guard for.
    private weak var process: Process?

    /// Have `process` run `executable`, appending its stderr to `log`.
    init(_ process: Process, executable: URL, arguments: [String], log: URL) {
        process.executableURL = executable
        process.arguments = arguments
        process._wsuEndsWithApp = true
        let descriptor = Darwin.open(log.path, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0o644)
        if descriptor >= 0 {
            let file = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
            // The process writes where the handle stands: at the log's end.
            _ = try? file.seekToEnd()
            process.standardError = file
        } else {
            process.standardError = FileHandle.nullDevice
        }
        self.process = process
    }

    /// Kill the process if it still runs.
    func end() {
        guard let process, process.isRunning else { return }
        Darwin.kill(process.processIdentifier, SIGKILL)
    }
}
