# ClipFit Free

ClipFit Free is a Windows desktop app for trimming a local video and exporting an MP4 under a maximum file size. A 10 MB limit means 10,000,000 bytes. Choose a video, set the limit, optionally adjust the start and end, then pick where to save the export.

Processing runs on the computer. ClipFit checks the actual export size before it publishes the output. If an export cannot fit, it asks for a shorter clip or a larger limit. Cancelling removes temporary work and keeps a pre-existing export intact. Compatible untrimmed H.264 MP4s that already fit can be copied without re-encoding.

![ClipFit Free showing a trimmed clip and 10 MB limit](screenshots/ClipFit-Free.png)

## Use ClipFit Free on Windows

Download the Windows x64 portable ZIP from the private release. Extract the entire folder, then open ClipFit.exe. The Store MSIX is for Partner Center.

1. Drop one local video into the window or click **Browse**.
2. Drag the purple handles to choose the part to keep. Click the ruler to see a frame or type exact start and end times. **Reset trim** restores the full video.
3. Choose **10 MB**, **25 MB**, **50 MB** or enter your own limit. **Preview quality** plays up to five seconds in the default video player.
4. Click **Export MP4** and choose a new filename. Wait for the checked size, then select **Open video**.

Use Ctrl+O to browse, Ctrl+Enter to export and Esc to cancel. With the timeline focused, use the arrow keys to move 0.1 seconds, Shift+arrow to move one second, Home or End to jump, and I or O to set the start or end.

## Run the source on Windows

1. Install Python 3.12 for Windows with Tcl/Tk and the Python launcher.
2. Install FFmpeg with FFprobe and H.264 encoding support. Either add the tools to PATH or place ffmpeg.exe and ffprobe.exe in a bin folder beside launcher.py.
3. For drag and drop, install the pinned integration with `py -3 -m pip install tkinterdnd2==0.4.3`. The file chooser also works without that module.
4. Double-click **Start-ClipFit.cmd** in the extracted project folder.

The packaged application includes Python and the media tools. Source setup is only needed for development.

## Verify a build

Run `py -3 -m unittest discover -v -s tests` with FFmpeg and FFprobe on PATH. The tests generate synthetic footage, encode it, inspect the streams, and exercise trim, byte limits, safe output handling, passthrough, preview, and cancellation.

To exercise the same smoke-test entry point as the packaged application, run `py -3 launcher.py --self-test input.mp4 fresh-output.mp4 1000000`.

## Store release

The private repository can build Windows x64 distributions with GitHub Actions. Store submission requires the actual Partner Center identity values, native Windows verification, and Microsoft's certification. The Store listing, privacy policy and submission notes are in the store directory.
