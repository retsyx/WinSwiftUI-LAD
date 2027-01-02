// The configuration of the virtual environment LAD's runtime installer makes.
//
// `CADRuntimeInstaller.install` writes `venv/pyvenv.cfg` itself, with
// `String.write(to:atomically:encoding:)`, giving `home` and `executable` as
// `URL.path`, which inside LAD is a Mac app's form, `/C:/Users/me/...`
// (WinSwiftUI's Docs/path-form.md). Python reads that file: the
// environment's `python.exe`, CPython's redirector, starts
// `<home>\python.exe`, and the interpreter finds its installation from
// `home`. Neither reads the Mac form ("did not find executable at
// '/C:/.../python/bin\python.exe'"), so no runtime could be installed and no
// design built. The sandbox's launcher reads `home` too, in any form.
//
// The standard overlay pins `write(to:atomically:encoding:)` already, for a
// Mac's /tmp, and a module holds one member of a signature; that pin
// forwards to FoundationCompat's `_wsuWrite(to:atomically:encoding:)`, so
// this one is pinned instead. Inside the LAD module this member hides
// FoundationCompat's, and the standard pin reaches it, as long as both extend
// the same type (`StringProtocol`, whose member Foundation's is): one of
// `String` would be passed over without a word. A file named
// `pyvenv.cfg` gets its paths in Windows' form, as the launcher gives a
// child its arguments (`_wsuWin32Text`, a Mac's /tmp included): `home =
// C:/Users/me/...`. Every other file is written as LAD wrote it, and LAD
// keeps the Mac form everywhere else, including where it reads `home` back
// (`EngineService`), which takes either form.
//
// Disfavoured for the sake of LAD's tests, as in AgentSearch.swift: they
// see this member beside FoundationCompat's through `@testable import`, and
// with the attribute FoundationCompat's wins there. Inside the LAD module
// the attribute changes nothing.

import Foundation
import FoundationCompat

extension StringProtocol {
    @_disfavoredOverload
    func _wsuWrite(to url: URL, atomically useAuxiliaryFile: Bool, encoding: String.Encoding) throws {
        let text = url.isFileURL && url.lastPathComponent == "pyvenv.cfg"
            ? _wsuWin32Text(String(self), includingTemporaryFolder: true) : String(self)
        try text.FoundationCompat::_wsuWrite(to: url, atomically: useAuxiliaryFile, encoding: encoding)
    }
}
