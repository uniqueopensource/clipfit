<div align="center">

<h1><img src="packaging/assets/Square150x150Logo.png" width="34" alt=""> ClipFit Free</h1>

**Free video editor for Windows.**

Trim, add captions and music, and export under a size limit, all on your PC.

[Website](https://uniqueoss.com) · [Releases](https://github.com/uniqueopensource/clipfit/releases) · [Issues](https://github.com/uniqueopensource/clipfit/issues)

[![Tests](https://github.com/uniqueopensource/clipfit/actions/workflows/windows.yml/badge.svg?branch=main)](https://github.com/uniqueopensource/clipfit/actions/workflows/windows.yml)
[![GitHub stars](https://img.shields.io/github/stars/uniqueopensource/clipfit?logo=github&label=stars&color=F5B301)](https://github.com/uniqueopensource/clipfit/stargazers)
[![License](https://img.shields.io/badge/license-MIT-2EA44F)](LICENSE)

</div>

**Windows (PowerShell or Command Prompt)**

```powershell
winget install --id 9PF359P96KNV --source msstore
```

<a href="https://get.microsoft.com/installer/download/9pf359p96knv?referrer=appbadge" target="_self" >
	<img src="https://get.microsoft.com/images/en-us%20dark.svg" width="200"/>
</a>

ClipFit Free is a local video editor and MP4 compressor for Windows x64. Combine clips, mix music and choose a maximum export size. ClipFit checks the finished file against that limit before saving it. A 10 MB limit means 10,000,000 bytes.

![ClipFit Free with media on the left, a video preview, clip controls and the timeline](screenshots/ClipFit-Free.png)

## Start editing

Use **Settings → System, Light or Dark** to choose your theme. System follows the Windows app color mode. ClipFit saves the preference on this PC and keeps it separate from your projects. On narrow windows, use the gear beside Project.

[Watch the editing walkthrough](https://github.com/uniqueopensource/clipfit/releases/download/v1.1.1/ClipFit-Editing-Demo.mp4) · [Play the exported short](https://github.com/uniqueopensource/clipfit/releases/download/v1.1.1/ClipFit-Demo-Export.mp4)

Install ClipFit Free from the [Microsoft Store](https://apps.microsoft.com/detail/9PF359P96KNV). For a portable copy, open [Releases](https://github.com/uniqueopensource/clipfit/releases), choose the Windows x64 portable ZIP for your version, extract the whole folder and open **ClipFit.exe**. The portable build includes Python, FFmpeg and FFprobe. The MSIX file is the Microsoft Store package.

1. Choose **+ Add videos** or drop videos and photos into the editor. To add a clip between two scenes, move the playhead and choose **Insert here**.
2. Drag a clip's edges to trim it. Drag the middle to rearrange clips. Select **Split** to cut at the playhead or **Undo** to reverse your last edit.
3. Choose a shape in the top bar. **Fit** keeps the whole picture with padding. **Crop to fill** trims the edges to fill the frame.
4. Choose a maximum size in MB and select **Preview 5s** to check a short sample in your video player. If you need more detail, shorten the edit or increase the size.
5. Select **Export MP4** and choose a new filename. Check the size shown after export, then select **Open video**.

## Add layers and sound

- Choose **+ Video track** to place another clip over the main video. Adjust the layer's position, size and opacity for picture-in-picture. The main sequence sets the project duration. Anything past its end is cut off.
- Choose **+ Music track** for each song. Drag the middle to reposition it and the edges to trim. Set the volumes separately to keep voices audible. **Audio** also lets you mute the original sound, detach it as a WAV or record a voice-over with the default microphone.
- **Text**, **Stickers** and **Watermark** add titles, symbols or your own logo. Select a layer to change its timing and appearance.
- **Captions** accepts SRT and VTT files. **Transcribe on this PC** uses the original main clips and an installed Windows desktop speech recognizer. Check the words and timing. You can save subtitles as SRT or a transcript as text.
- **Effects** provides filter previews and an intensity control. **Adjust** changes rotation, flip, zoom, brightness and contrast. **Transition** sets how the selected clip enters.

![Vertical video preview with Crop to fill selected and a grid of effect thumbnails](screenshots/Social-Effects.png)

| Preset | Aspect ratio |
| --- | --- |
| YouTube video | 16:9 |
| YouTube Shorts, Instagram Reels and Story | 9:16 |
| Instagram feed | 4:5 |
| Square post | 1:1 |
| Portrait | 2:3 |

These presets set the shape. The final resolution depends on the source, duration and file-size limit. ClipFit saves the video locally. You choose where to share it.

## Keep a project

Use **Project → Save project** to keep an editable `.clipfit` file. Keep the original media in place and any generated `.media` folder beside the project. Export an MP4 to send someone the finished video. The project file can contain local paths and caption text.

There is no preset track count. Preview and export times depend on the computer, source resolution, effects and number of overlapping tracks. Edited projects may take a moment to prepare a lower-resolution playback copy. The final export uses the original media. Leave enough space for temporary files and the finished MP4.

| Action | Keyboard shortcut |
| --- | --- |
| Add files / insert here | Ctrl+O / Ctrl+I |
| Split / duplicate | Ctrl+B / Ctrl+D |
| Undo / redo | Ctrl+Z / Ctrl+Y |
| Play or pause / full screen | Space / F11 |
| Save project / export MP4 | Ctrl+S / Ctrl+Enter |

## Run from source

1. Install Python 3.12 with Tcl/Tk and the Windows Python launcher.
2. Install FFmpeg with FFprobe, libx264 and AAC support. Put both tools on PATH or place their executables in a `bin` folder beside `launcher.py`.
3. Run `py -3 -m pip install Pillow==13.0.0 tkinterdnd2==0.4.3` and launch **Start-ClipFit.cmd**.

Run `py -3 -m unittest discover -v -s tests` with FFmpeg and FFprobe on PATH. The media tests generate local footage and examine the result. Some checks require a graphical desktop or Windows speech components. To exercise the packaged app's export check from source, run `py -3 launcher.py --self-test input.mp4 fresh-output.mp4 1000000`.

[Support](store/support.md) · [Privacy](store/privacy.md) · [Release checks](store/release.md)

## License

ClipFit Free is released under the [MIT License](LICENSE). The bundled FFmpeg and x264 builds are licensed under the GPL version 2. Their source code and license texts ship with each Windows build.

<!-- CONTRIBUTORS:START -->
<h2>Contributors <a href="https://github.com/uniqueopensource/clipfit/graphs/contributors"><img src="https://raw.githubusercontent.com/uniqueopensource/clipfit/main/.github/contributors/count.svg" alt="3" height="20" align="top"/></a></h2>
<p>
  <a href="https://github.com/claude" title="claude"><img src="https://raw.githubusercontent.com/uniqueopensource/clipfit/main/.github/contributors/claude.svg" width="40" height="40" alt="claude"/></a>
  <a href="https://github.com/KPhanindraReddy" title="KPhanindraReddy"><img src="https://raw.githubusercontent.com/uniqueopensource/clipfit/main/.github/contributors/kphanindrareddy.svg" width="40" height="40" alt="KPhanindraReddy"/></a>
  <a href="https://github.com/durgeshmatam" title="durgeshmatam"><img src="https://raw.githubusercontent.com/uniqueopensource/clipfit/main/.github/contributors/durgeshmatam.svg" width="40" height="40" alt="durgeshmatam"/></a>
</p>
<!-- CONTRIBUTORS:END -->
