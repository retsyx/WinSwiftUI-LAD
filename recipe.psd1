# WinSwiftUI's recipe for LAD (https://github.com/retsyx/LAD). From a
# WinSwiftUI checkout:  .\Scripts\build-app.ps1 <this folder>
# The keys are described in WinSwiftUI's Scripts\app.ps1.
@{
    Source = 'https://github.com/retsyx/LAD'
    Commit = '8c6a808492813dc7d3eef46bbff41278a1b8793e'
    # It stops the build on anything but Apple Silicon.
    Exclude = @('Platform.swift')
    InfoPlist = 'Scripts\Info.plist'
    # The CAD runtime and LAD's engine beside LAD.exe, where LAD finds them.
    AfterBuild = 'Runtime\after-build.ps1'
    # LAD's engine, examples and runtime for its tests.
    TestSetup = 'Tests\setup.ps1'

    DisplayName = 'LAD'
    Icon = 'Packaging\make-icon.ps1'
    Content = 'Packaging\add-content.ps1'
    # A LAD design is a folder whose name ends in .lad.
    FolderExtensions = @('lad')
}
