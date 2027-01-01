// Where LAD looks for Codex inside the editor extension.
//
// `CodexExecutable.find` looks in each `openai.chatgpt-*` folder of the
// editor's extensions for `bin/macos-aarch64/codex`. The Windows build of
// the extension has the same program at `bin\windows-x86_64\codex.exe` (or
// `windows-aarch64`), so the search as written can never find it.
//
// The function that searches is LAD's own, and a module cannot declare a
// second function of the same name beside it. What can be pinned is the one
// Foundation call it makes with that path: inside the LAD module, appending
// exactly that component appends the Windows folder's name instead, when
// that is what the extension folder holds. Every other use of
// `appendingPathComponent(_:)` in LAD goes on unchanged. The `.exe` is found
// by the general layer's rule for a program named without its extension
// (Docs/process-and-sandbox.md).
//
// The standard overlay pins `appendingPathComponent(_:)` itself, for a name
// with a `\` in it, and forwards it to the general layer's
// `_wsuAppendingPathComponent(_:)`; two pins of one member in a module are a
// redeclaration, so this one pins the member it forwards to, and forwards to
// the general layer's by module selector.
//
// The other places LAD looks for the agents need no pin; what a Windows
// installation looks like for each is in Docs/process-and-sandbox.md,
// "Finding the agents".

import Foundation
import FoundationCompat

extension URL {
    // Disfavoured for the sake of LAD's tests. Inside the LAD module this
    // member is the only candidate, because a module's own declaration hides
    // an imported one, so the attribute changes nothing there. The tests
    // reach the module with `@testable import`, which shows them this member
    // beside the general layer's; without the attribute every
    // `appendingPathComponent` in the tests would be ambiguous, and with it
    // the general layer's wins there.
    @_disfavoredOverload
    func _wsuAppendingPathComponent(_ pathComponent: String) -> URL {
        guard pathComponent == "bin/macos-aarch64/codex" else { return self.FoundationCompat::_wsuAppendingPathComponent(pathComponent) }
        #if arch(arm64)
        let windows = self.FoundationCompat::_wsuAppendingPathComponent("bin/windows-aarch64/codex")
        #else
        let windows = self.FoundationCompat::_wsuAppendingPathComponent("bin/windows-x86_64/codex")
        #endif
        // An extension folder that has the Mac layout after all keeps it.
        return FileManager.default._wsuFileExists(atPath: windows.path) ? windows : self.FoundationCompat::_wsuAppendingPathComponent(pathComponent)
    }
}
