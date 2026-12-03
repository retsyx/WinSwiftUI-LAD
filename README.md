# LAD recipe for WinSwiftUI

Builds [LAD](https://github.com/retsyx/LAD), unmodified, for Windows with WinSwiftUI. Clone this beside your WinSwiftUI checkout, then from WinSwiftUI:

```powershell
.\Scripts\build-app.ps1 ..\WinSwiftUI-LAD      # LAD.exe, with its CAD runtime beside it
.\Scripts\test-app.ps1 ..\WinSwiftUI-LAD       # LAD's own tests
.\Scripts\package-app.ps1 ..\WinSwiftUI-LAD    # a folder that runs LAD with nothing installed
```

The first build also builds LAD's CAD runtime: about 15 minutes and a 325 MB download, once.

| Here | Why LAD needs it |
| --- | --- |
| `recipe.psd1` | The LAD commit built; `Platform.swift` left out (it stops the build on anything but Apple Silicon); LAD's `Info.plist`; the scripts below |
| `Overlay\` | Pins compiled into LAD's module ([Overlay/README.md](Overlay/README.md)) |
| `Runtime\` | LAD's CAD runtime for Windows, built and installed after each build ([Runtime/README.md](Runtime/README.md)) |
| `Tests\setup.ps1`, `test-exclusions.txt` | What LAD's tests need, and the tests that are not run |
| `Packaging\` | LAD.exe's icon, and the contents of a packaged LAD |
| `Rehearsal\` | LAD's path to Claude, rehearsed with a stand-in ([Rehearsal/README.md](Rehearsal/README.md)) |
