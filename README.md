# ClipFit Free

ClipFit Free is a local video editor and MP4 compressor for Windows x64. Combine clips, mix music and choose a maximum export size. ClipFit checks the finished file against that limit before saving it. A 10 MB limit means 10,000,000 bytes.

![ClipFit Free with media on the left, a video preview, clip controls and the timeline](screenshots/ClipFit-Free.png)

## Start editing

Open **Settings** (Ctrl+, or the gear on narrow windows) for Appearance, Editing, and Export. Choose a theme, turn timeline thumbnails on or off, change the length of newly imported photos, and set the starting frame shape, fit and maximum file size for new projects. ClipFit saves these choices on this PC, separately from project files.

Choose **View → Wide preview** to hide the Media and Inspector panels, or **View → Tall timeline** to see more tracks. **Editing** restores the standard layout. Step one frame at a time with **Prev / Next** or the **Left / Right** arrow keys.

[Watch the editing walkthrough](https://github.com/uniqueopensource/clipfit/releases/download/v1.1.1/ClipFit-Editing-Demo.mp4) · [Play the exported short](https://github.com/uniqueopensource/clipfit/releases/download/v1.1.1/ClipFit-Demo-Export.mp4)

On the private [Releases](https://github.com/uniqueopensource/clipfit/releases) page, choose the Windows x64 portable ZIP for your version. Extract the whole folder and open **ClipFit.exe**. The portable build includes Python, FFmpeg and FFprobe. The MSIX is for Microsoft Partner Center. Microsoft Store certification has not been confirmed.

1. Choose **+ Add media** or drop videos, photos, and audio into the editor. To add a clip between two scenes, move the playhead and choose **Insert here**.
2. Drag a clip's edges to trim it. The timeline shows frames from the positions they represent. Drag across the ruler to scrub, or press **Space** to play or pause. Use **Split** to cut at the playhead and **Undo** to reverse the last edit.
3. Choose a shape in the top bar. **Fit** keeps the whole picture with padding. **Crop to fill** trims the edges to fill the frame.
4. Choose a maximum size in MB and select **Preview 5s** to check a short sample in your video player. If you need more detail, shorten the edit or increase the size.
5. Select **Export MP4** and choose a new filename. Check the size shown after export, then select **Open video**.

## Import formats

ClipFit reads local media by its contents, not just its filename. Use **All files** to select media with an unusual extension. It supports common video containers such as MP4, MOV, MKV, WebM, AVI, MPEG and WMV, and decodes 4K AV1 without relying on the graphics card. Photos can include JPEG, PNG, WebP, BMP, TIFF, AVIF, ICO and JPEG 2000. Animated GIFs, PNGs and WebP files remain animated; some animated images are converted locally before editing.

Drop a mixed batch to add the visual clips first and then each audio track. Audio needs a video or photo in the project. If one file cannot be opened, ClipFit keeps the imported clips and names what it skipped. Unreadable files, links, playlists, network shares, protected media and multipage images are not supported. HEIC and proprietary camera RAW are not supported import formats; use a local JPEG, PNG or MP4 copy. Exports are MP4.

### Performance and compression settings

- Playback preparation stays in the background. You can seek or edit while it works; a changed project cancels stale playback preparation.
- Preview segments are cached in the current session (up to 256 MiB). An edit can reuse unaffected clips; final export always reads original media.
- Settings → Editing → Playback preview: Fast (smaller preview, 20 fps), Smooth (up to 30 fps), or Sharp (more detail, 24 fps). Actual speed depends on your computer.
- Timeline → More → Snap layer and audio to edit points aligns either edge of a secondary clip to nearby main-clip boundaries or the playhead.
- Settings → Export → Compression quality: Fast, Balanced (default), or Detail. Higher settings may take longer. All use the same maximum-size check; very small limits still require loss of detail. Preview 5s uses the selected export quality.
- The portable and Store releases are unchanged until the candidate is tested and separately approved.

### Professional timeline, motion and output (development candidate)

- Drag the divider above the timeline to change its height; double-click it to restore the standard layout. Choose frame timecode under View (30 fps project grid, non-drop-frame).
- **Home / End** jumps to the project ends. **Alt+Left / Alt+Right** jumps between clip boundaries, other track edges and named markers.
- Timeline → More → Add or rename timeline marker (Ctrl+Shift+M). Markers are saved with the project and stay at their project times when clips change. Click a visible marker or step between edit points.
- **Ctrl+Shift+Q / W** trims the main clip to the playhead. This only changes the main sequence; separate video, audio and text tracks keep their existing project times.
- Select a video layer, open its Layer inspector, and choose **Edit motion keyframes**. Enter source seconds and X/Y positions; add or replace up to 16 points per layer. Position is interpolated through the points, including across main-track cuts. Trim, split and speed changes retain source-time keyframes. Scaling and opacity remain static. Projects with motion or markers use project format 2 so older editors cannot silently resave and erase them; use Save As to retain a copy of the original project.
- Timeline → More → **Audio mixer** opens a single panel for original-source master gain, clip and layer gain, and music tracks. Mute and restore or adjust several values, then apply together (undoable).
- Settings → Format: choose Auto, 720p, 1080p or 4K resolution ceiling, and Auto, 24, 30 or 60 fps. Exact output is constrained by source dimensions, chosen shape and size budget; 60 fps does not invent motion between source frames. Preview proxies remain independent from final output.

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
| Previous / next frame | Left / Right |
| Settings | Ctrl+, |
| Save project / export MP4 | Ctrl+S / Ctrl+Enter |

## Run from source

1. Install Python 3.12 with Tcl/Tk and the Windows Python launcher.
2. Install FFmpeg with FFprobe, libx264, AAC and software AV1 decoding (libdav1d). Put both tools on PATH or place their executables in a `bin` folder beside `launcher.py`.
3. Run `py -3 -m pip install Pillow==12.2.0 tkinterdnd2==0.4.3` and launch **Start-ClipFit.cmd**.

Run `py -3 -m unittest discover -v -s tests` with FFmpeg and FFprobe on PATH. The media tests generate local footage and examine the result. Some checks require a graphical desktop or Windows speech components. To exercise the packaged app's export check from source, run `py -3 launcher.py --self-test input.mp4 fresh-output.mp4 1000000`.

[Support](store/support.md) · [Privacy](store/privacy.md) · [Release checks](store/release.md)

### Experimental playback and compression upgrade

- For supported long timelines (24 seconds or longer, static effects, no speed/transition/fade timing dependencies), ClipFit renders an eight-second playback section near the playhead and prepares the next section in the background. Seeking/editing cancels old work. Time-dependent edits retain the full exact proxy path; section handoffs may still have a short delay.
- Settings → Format → Preserve resolution retains the source/canvas dimensions up to the selected ceiling (Auto up to 4K, even dimensions). Smaller size limits can lower image quality. The existing exact-cap adaptive resolution mode is still the default.
- Settings → Format → Hardware export (experimental) attempts Windows Media Foundation H.264 hardware encoding with a separate optional executable. ClipFit verifies the size, audio, duration and decodes the output; unsupported, failed or oversized hardware results fall back to the two-pass CPU encoder. It does not yet accelerate timeline compositing or guarantee GPU quality/performance. The base encoder does not depend on Media Foundation.
