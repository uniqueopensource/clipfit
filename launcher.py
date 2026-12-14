"""Start ClipFit Free or verify the frozen app against a media fixture."""
import sys


def run() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test-import":
        if len(sys.argv) != 4 or sys.argv[3] not in ("photo", "animation"):
            return 2
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Event
        from clipfit.studio import prepare_import

        with TemporaryDirectory(prefix="clipfit-import-check-") as temporary:
            clips, errors = prepare_import((sys.argv[2],), Path(temporary), Event(), photo_duration=1)
            if errors or len(clips) != 1:
                return 1
            clip, frame = clips[0]
            return int(not (clip.get("generated") and frame.size == (104, 58) and
                            bool(clip.get("photo")) == (sys.argv[3] == "photo")))
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
        if len(sys.argv) != 5:
            return 2
        from clipfit.engine import encode, probe, thumbnail

        source, destination, limit = sys.argv[2:]
        cap = int(limit)
        encoded = encode(source, destination, cap)
        return int(not (0 < encoded.size_bytes <= cap and probe(destination).duration > 0
                        and thumbnail(destination, width=64).startswith(b"\x89PNG")))
    from clipfit.studio import main

    if len(sys.argv)==3 and sys.argv[1]=="--example":
        main(sys.argv[2],example=True)
    else:
        main(sys.argv[1] if len(sys.argv)==2 else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
