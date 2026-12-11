# ClipFit Free

ClipFit Free is a Windows desktop app for trimming a local video and exporting an MP4 under a maximum file size. A 10 MB limit means 10,000,000 bytes. Choose a video, set the limit, optionally adjust the start and end, then pick where to save the export.

Processing runs on the computer. ClipFit checks the actual export size before it publishes the output. If an export cannot fit, it asks for a shorter clip or a larger limit. Cancelling removes temporary work and keeps a pre-existing export intact. Compatible untrimmed H.264 MP4s that already fit can be copied without re-encoding.

## Run the source on Windows

1. Install Python 3.12 for Windows with Tcl/Tk and the Python launcher.
2. Install FFmpeg with FFprobe and H.264 encoding support. Either add the tools to PATH or place ffmpeg.exe and ffprobe.exe in a bin folder beside launcher.py.
3. For drag and drop, install the pinned integration with `py -3 -m pip install tkinterdnd2==0.4.3`. The file chooser also works without that module.
4. Double-click **Start-ClipFit.cmd** in the extracted project folder.

The packaged application is intended to include Python and the media tools. Source setup is for running this project before a Windows build is available.

## Verify a build

Run `py -3 -m unittest discover -v -s tests` with FFmpeg and FFprobe on PATH. The tests generate synthetic footage, encode it, inspect the streams, and exercise trim, byte limits, safe output handling, passthrough, preview, and cancellation.

To exercise the same smoke-test entry point as the packaged application, run `py -3 launcher.py --self-test input.mp4 fresh-output.mp4 1000000`.

## Store release

The private repository can build Windows x64 distributions with GitHub Actions. Store submission requires the actual Partner Center identity values, native Windows verification, and Microsoft's certification. The Store listing, privacy policy and submission notes are in the store directory.
