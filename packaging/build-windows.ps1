[CmdletBinding()]
param(
    [string]$IdentityName = 'uniqueoss.ClipFitFree',
    [string]$Publisher = 'CN=0AB96DFD-7EF8-4AED-8CFB-54AF5F104388',
    [string]$PublisherDisplayName = 'uniqueoss',
    [string]$Version = '1.2.0.0'
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
Set-Location (Split-Path -Parent $PSScriptRoot)
if ($Version -notmatch '^[1-9]\d*\.\d+\.\d+\.0$' -or [version]$Version -gt [version]'65535.65535.65535.0' -or
    (($Version.Split('.') | Where-Object { [int64]$_ -gt 65535 }).Count -gt 0)) {
    throw 'Use a Store package version such as 1.2.0.0 with each field at most 65535.'
}
$buildForStore = ($IdentityName -ne '' -or $Publisher -ne '' -or $PublisherDisplayName -ne '')
if ($buildForStore -and (!$IdentityName -or !$Publisher -or !$PublisherDisplayName)) {
    throw 'Store packages need identity name, publisher, and publisher display name from Product Identity.'
}
if (!(Test-Path build/windows-tools/sources/FFmpeg.tar.gz)) { throw 'Build the bundled encoder first.' }
if (!(Test-Path build/windows-tools/sources/dav1d.tar.gz) -or !(Test-Path build/windows-tools/licenses/dav1d.txt)) {
    throw 'Rebuild the bundled encoder with the AV1 decoder, source and license.'
}
$env:PATH = (Resolve-Path 'build/windows-tools/bin').Path + ';' + $env:PATH
python -m pip install -r packaging/requirements-windows.txt
python packaging/test-desktop.py
python -m PyInstaller --noconfirm --clean --onedir --windowed --collect-all tkinterdnd2 --hidden-import PIL._imagingtk --hidden-import PIL._imagingft --hidden-import PIL.WebPImagePlugin --hidden-import PIL.AvifImagePlugin --hidden-import PIL.TiffImagePlugin --hidden-import PIL.Jpeg2KImagePlugin --icon packaging/assets/icon.ico --name ClipFit launcher.py
$app = 'dist/ClipFit'
Copy-Item 'build/windows-tools/*' $app -Recurse -Force
New-Item -Type Directory -Path "$app/assets" -Force | Out-Null
Copy-Item 'packaging/assets/*.png','packaging/assets/icon.ico' "$app/assets"
$pythonRoot = python -c 'import sys; print(sys.base_prefix)'
Copy-Item "$pythonRoot/LICENSE.txt" "$app/licenses/Python.txt"
foreach ($name in @('tcl8.6','tk8.6')) {
    $license = "$pythonRoot/tcl/$name/license.terms"
    if (Test-Path $license) { Copy-Item $license "$app/licenses/$name.txt" }
}
python packaging/copy-python-notices.py "$app/licenses"
$ffmpeg = "$app/bin/ffmpeg.exe"
$ffprobe = "$app/bin/ffprobe.exe"
& $ffmpeg -version
& $ffprobe -version
$hardwareTool = "$app/bin/ffmpeg-hw.exe"
if (!(Test-Path $hardwareTool)) { throw 'Optional Media Foundation encoder was not bundled.' }
# A GPU is not guaranteed on hosted Windows runners. Validate the executable's
# encoder listing where Media Foundation is installed, and document fallback.
$hardwareInfo = Start-Process -FilePath $hardwareTool -ArgumentList @('-hide_banner','-encoders') -PassThru -WindowStyle Hidden -RedirectStandardOutput "$app/encoder-list.tmp" -RedirectStandardError "$app/encoder-errors.tmp"
if (!$hardwareInfo.WaitForExit(15000)) { Stop-Process -Id $hardwareInfo.Id -Force; throw 'Optional encoder listing timed out.' }
if ($hardwareInfo.ExitCode -eq 0) {
    if (!(Select-String -Path "$app/encoder-list.tmp" -Pattern '\bh264_mf\b' -Quiet)) { throw 'Media Foundation H.264 encoder was not compiled.' }
    Write-Host 'Optional Media Foundation H.264 encoder listed; physical GPU qualification is separate.'
} else {
    Write-Warning 'Media Foundation encoder cannot start on this runner. CPU fallback remains available.'
}
$hardwareInfo.Dispose()
Remove-Item -LiteralPath "$app/encoder-list.tmp","$app/encoder-errors.tmp" -Force
$testRoot = Join-Path ([System.IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString())
New-Item -Type Directory -Path $testRoot | Out-Null
try {
    $src = Join-Path $testRoot 'Sample clip.mp4'
    $dst = Join-Path $testRoot 'output.mp4'
    & $ffmpeg -v error -f lavfi -i testsrc2=size=640x360:rate=25 -f lavfi -i sine=frequency=660 -t 4 -c:v libx264 -preset ultrafast -crf 12 -c:a aac $src
    if ((Get-Item $src).Length -le 150000) { throw 'Test fixture must require compression.' }
    $test = Start-Process -FilePath "$app/ClipFit.exe" -ArgumentList @('--self-test',"`"$src`"","`"$dst`"",'150000') -PassThru
    if (-not $test.WaitForExit(120000)) { Stop-Process -Id $test.Id -Force; throw 'Frozen engine test timed out.' }
    if ($test.ExitCode -ne 0 -or !(Test-Path $dst) -or (Get-Item $dst).Length -gt 150000) { throw 'Frozen engine export failed.' }
    & $ffmpeg -v error -xerror -i $dst -f null -
    # The old package could read AV1 metadata but not decode a single frame.
    # Exercise the frozen executable on synthetic 4K 10-bit AV1 + AAC without
    # relying on a GPU, a system codec pack, an AV1 encoder or Internet access.
    $ivf = Join-Path $testRoot 'fixture.ivf'
    $video = Join-Path $testRoot 'Sample (2160p, av1).mp4'
    $converted = Join-Path $testRoot 'AV1 output.mp4'
    [IO.File]::WriteAllBytes($ivf, [Convert]::FromBase64String((Get-Content -Raw 'tests/fixtures/av1-4k.ivf.b64')))
    & $ffmpeg -v error -i $ivf -f lavfi -i 'sine=frequency=670:duration=1' -map 0:v -map 1:a -c:v copy -c:a aac -t 1 $video
    $test = Start-Process -FilePath "$app/ClipFit.exe" -ArgumentList @('--self-test',"`"$video`"","`"$converted`"",'250000') -PassThru
    if (!$test.WaitForExit(120000)) { Stop-Process -Id $test.Id -Force; throw 'Frozen AV1 test timed out.' }
    if ($test.ExitCode -ne 0 -or !(Test-Path $converted)) { throw 'Frozen AV1 export failed.' }
    & $ffmpeg -v error -xerror -i $converted -map 0:v:0 -map 0:a:0 -f null -
    # Exercise the image plugins inside the frozen executable, not just the
    # build's Python environment. The fixture's name is deliberately wrong.
    $photo = Join-Path $testRoot 'AVIF named JPG.jpg'
    $animation = Join-Path $testRoot 'Animated WebP.webp'
    python -c "import sys; from PIL import Image; a=Image.new('RGB',(42,32),'red'); b=Image.new('RGB',(42,32),'blue'); a.save(sys.argv[1],format='AVIF'); a.save(sys.argv[2],format='WEBP',save_all=True,append_images=[b],duration=[240,360],loop=0)" $photo $animation
    foreach ($entry in @(@{ Path=$photo; Type='photo' }, @{ Path=$animation; Type='animation' })) {
        $importTest = Start-Process -FilePath "$app/ClipFit.exe" -ArgumentList @('--self-test-import',"`"$($entry.Path)`"",$entry.Type) -PassThru -WindowStyle Hidden
        if (!$importTest.WaitForExit(120000)) { Stop-Process -Id $importTest.Id -Force; throw 'Frozen file import timed out.' }
        if ($importTest.ExitCode -ne 0) { throw "Frozen $($entry.Type) import failed." }
    }
    $scene = Join-Path $testRoot 'Sunset on the lake.mp4'
    & $ffmpeg -v error -i packaging/assets/Sample.png -vf "zoompan=z='1+on/3600':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=750:s=1280x720:fps=25" -pix_fmt yuv420p -c:v libx264 -preset ultrafast -crf 12 $scene
    # Exercise the same executable with an empty project, then with the
    # editor's example project. Never capture any other window on the host.
    foreach ($mode in @('normal', 'example')) {
        $launch = @{ FilePath = "$app/ClipFit.exe"; PassThru = $true }
        if ($mode -eq 'example') { $launch.ArgumentList = @('--example', "`"$scene`"") }
        $gui = Start-Process @launch
        try {
            $until = (Get-Date).AddSeconds(45)
            do { Start-Sleep -Milliseconds 300; $gui.Refresh() }
            until ($gui.HasExited -or ($gui.MainWindowHandle -ne 0 -and $gui.MainWindowTitle -like '*ClipFit Free*') -or (Get-Date) -gt $until)
            if ($gui.HasExited -or $gui.MainWindowHandle -eq 0 -or $gui.MainWindowTitle -notlike '*ClipFit Free*') {
                throw "The frozen editor failed to launch in $mode mode."
            }
            if ($mode -eq 'normal') {
                Start-Sleep -Seconds 2
                $gui.Refresh()
                if ($gui.HasExited -or !$gui.Responding) { throw 'The empty project window is not responding.' }
            } else {
                New-Item -Type Directory -Path artifacts -Force | Out-Null
                python packaging/capture-window.py ($gui.MainWindowHandle.ToInt64()) artifacts/ClipFit-Free-Windows.png
            }
        } finally {
            if (!$gui.HasExited) {
                # The editor can have asynchronous FFmpeg descendants. Killing
                # only its process leaves those decoders holding test files.
                python packaging/smoke-cleanup.py stop-tree $gui.Id
                if (!$gui.WaitForExit(15000)) { throw 'Frozen editor did not stop.' }
            }
            $gui.Dispose()
        }
    }
} finally {
    # Still fail if a fixture is locked; allow a bounded handle-release interval.
    python packaging/smoke-cleanup.py remove-fixtures $testRoot
}
New-Item -Type Directory -Path artifacts -Force | Out-Null
# ZIP contains the same tested app, bundled sources and license files.
tar.exe -a -cf "artifacts/ClipFit-Free-$Version-win-x64.zip" -C dist ClipFit
[xml]$manifest = Get-Content -Raw 'packaging/AppxManifest.xml'
$manifest.Package.Identity.Version = $Version
if ($buildForStore) {
    $manifest.Package.Identity.Name = $IdentityName
    $manifest.Package.Identity.Publisher = $Publisher
    $manifest.Package.Properties.PublisherDisplayName = $PublisherDisplayName
}
$manifest.Save((Join-Path (Resolve-Path $app) 'AppxManifest.xml'))
$makeappx = Get-ChildItem "${env:ProgramFiles(x86)}/Windows Kits/10/bin/*/x64/makeappx.exe" |
    Sort-Object { [version]$_.Directory.Parent.Name } -Descending | Select-Object -First 1
if (!$makeappx) { throw 'Install the Windows 10 or 11 SDK with MakeAppx.' }
$purpose = if ($buildForStore) { 'store' } else { 'dev-unsigned' }
& $makeappx.FullName pack /d $app /p "artifacts/ClipFit-Free-$Version-x64-$purpose.msix" /o
foreach ($package in Get-ChildItem artifacts -File | Where-Object { $_.Extension -in '.zip','.msix' }) {
    $digest = (Get-FileHash -Algorithm SHA256 $package.FullName).Hash.ToLowerInvariant()
    "$digest  $($package.Name)" | Set-Content -Encoding ascii "$($package.FullName).sha256"
}
