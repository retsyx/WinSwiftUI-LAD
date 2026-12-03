# Writes LAD's application icon as a Windows .ico file: the recipe's Icon,
# which WinSwiftUI links into every LAD.exe it builds or packages.
#
# LAD keeps no picture of its icon. Its Scripts/make-icon.swift draws one when
# LAD.app is built: the SF Symbol "cube.transparent.fill" in LAD's accent gold,
# its longer side 880 of a 1024-point canvas, centred, on a clear background.
# This script reads that recipe from LAD's checkout and draws it the way the
# shim draws the symbol on Windows: as the Segoe Fluent Icons glyph that
# WinSwiftUI's Sources\SwiftUI\Runtime\SymbolNames.swift maps the symbol to. So the icon
# follows LAD's art when LAD changes it, nothing of it is committed, and a
# recipe this script does not understand stops the packaging with a message.
#
#   .\Packaging\make-icon.ps1 -Out <file.ico> -Upstream <LAD checkout> -WinSwiftUI <checkout>
param(
    [Parameter(Mandatory = $true)][string]$Out,
    [string]$Upstream,
    [Parameter(Mandatory = $true)][string]$WinSwiftUI
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$recipePath = Join-Path $Upstream 'Scripts\make-icon.swift'
if (-not $Upstream -or -not (Test-Path $recipePath)) { throw "LAD's icon recipe was not found at '$recipePath'" }
$recipe = [IO.File]::ReadAllText($recipePath)

function Read-Recipe([string]$pattern, [string]$what) {
    $match = [regex]::Match($recipe, $pattern)
    if (-not $match.Success) {
        throw "LAD's $recipePath no longer says $what the way this script reads it; update $PSCommandPath"
    }
    return $match
}
$symbol = (Read-Recipe 'systemSymbolName:\s*"([^"]+)"' 'which symbol its logo is').Groups[1].Value
$gold = Read-Recipe 'let gold = NSColor\(srgbRed:\s*([\d.]+),\s*green:\s*([\d.]+),\s*blue:\s*([\d.]+),\s*alpha:\s*([\d.]+)\)' 'the logo''s colour'
$canvas = Read-Recipe 'let canvas = NSRect\(x:\s*0,\s*y:\s*0,\s*width:\s*(\d+),\s*height:\s*(\d+)\)' 'the canvas size'
$extent = Read-Recipe 'let scale = (\d+) / max\(symbol\.size\.width, symbol\.size\.height\)' 'how large the symbol is drawn'
[void](Read-Recipe 'try writeIcon\(named: "LAD"\) \{ logo\.draw\(in: canvas\) \}' 'that the app icon is the logo alone')
$fraction = [double]$extent.Groups[1].Value / [double]$canvas.Groups[1].Value
$channel = { param($value) [int][math]::Round([double]$value * 255) }
$colour = [Drawing.Color]::FromArgb((& $channel $gold.Groups[4].Value), (& $channel $gold.Groups[1].Value),
                                    (& $channel $gold.Groups[2].Value), (& $channel $gold.Groups[3].Value))

# The glyph the shim shows for the symbol: its table's entry, or the entry of
# the name without ".fill" (SymbolNames.codePoint).
$table = [IO.File]::ReadAllText((Join-Path $WinSwiftUI 'Sources\SwiftUI\Runtime\SymbolNames.swift'))
function Find-Glyph([string]$name) {
    $match = [regex]::Match($table, '"' + [regex]::Escape($name) + '":\s*0x([0-9A-Fa-f]+)')
    if ($match.Success) { return [Convert]::ToInt32($match.Groups[1].Value, 16) }
    return $null
}
$code = Find-Glyph $symbol
if (-not $code -and $symbol.EndsWith('.fill')) { $code = Find-Glyph $symbol.Substring(0, $symbol.Length - 5) }
if (-not $code) { throw "the shim has no glyph for LAD's symbol $symbol (Sources\SwiftUI\Runtime\SymbolNames.swift)" }

$family = New-Object Drawing.FontFamily 'Segoe Fluent Icons'

# One PNG per size Windows asks an icon for.
$images = @()
foreach ($size in 16, 20, 24, 32, 40, 48, 64, 256) {
    $path = New-Object Drawing.Drawing2D.GraphicsPath
    $path.AddString([string][char]$code, $family, 0, 1000.0, (New-Object Drawing.PointF 0, 0), [Drawing.StringFormat]::GenericTypographic)
    $bounds = $path.GetBounds()
    $scale = $fraction * $size / [math]::Max($bounds.Width, $bounds.Height)
    $matrix = New-Object Drawing.Drawing2D.Matrix
    $matrix.Translate($size / 2.0, $size / 2.0)
    $matrix.Scale($scale, $scale)
    $matrix.Translate(-($bounds.X + $bounds.Width / 2.0), -($bounds.Y + $bounds.Height / 2.0))
    $path.Transform($matrix)
    $bitmap = New-Object Drawing.Bitmap $size, $size, ([Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    $graphics.SmoothingMode = [Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $graphics.PixelOffsetMode = [Drawing.Drawing2D.PixelOffsetMode]::HighQuality
    $graphics.Clear([Drawing.Color]::Transparent)
    $brush = New-Object Drawing.SolidBrush $colour
    $graphics.FillPath($brush, $path)
    $graphics.Dispose()
    $stream = New-Object IO.MemoryStream
    $bitmap.Save($stream, [Drawing.Imaging.ImageFormat]::Png)
    $images += , @{ Size = $size; Bytes = $stream.ToArray() }
    $bitmap.Dispose(); $brush.Dispose(); $path.Dispose()
}

# The .ico container: a directory of entries, each image stored as PNG.
$file = New-Object IO.MemoryStream
$writer = New-Object IO.BinaryWriter $file
$writer.Write([uint16]0); $writer.Write([uint16]1); $writer.Write([uint16]$images.Count)
$offset = 6 + 16 * $images.Count
foreach ($image in $images) {
    $side = if ($image.Size -ge 256) { 0 } else { $image.Size }
    $writer.Write([byte]$side); $writer.Write([byte]$side); $writer.Write([byte]0); $writer.Write([byte]0)
    $writer.Write([uint16]1); $writer.Write([uint16]32)
    $writer.Write([uint32]$image.Bytes.Length); $writer.Write([uint32]$offset)
    $offset += $image.Bytes.Length
}
foreach ($image in $images) { $writer.Write($image.Bytes) }
$writer.Flush()
[IO.File]::WriteAllBytes($Out, $file.ToArray())
"LAD's icon: $symbol as U+$('{0:X4}' -f $code) of Segoe Fluent Icons, $([math]::Round($fraction * 100))% of the square, -> $Out"
