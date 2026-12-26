"""Capture real 1600x900 editor screens for the Microsoft Store."""
from pathlib import Path
import os
import shutil
import tempfile
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog
from unittest.mock import patch
from PIL import Image
from record_demo import capture, fixtures, C, BASE
from clipfit.studio import Studio
from clipfit.motion_dialog import MotionDialog
from clipfit.mixer import MixerDialog

WIDTH, HEIGHT = 1600, 900
OUT = BASE / "artifacts" / "store-screenshots"

def main():
    C.windll.user32.SetProcessDPIAware()
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        a,b,music = fixtures(folder)
        ambience = folder / "Ambience.wav"
        shutil.copyfile(music, ambience)
        with patch.dict(os.environ, {"LOCALAPPDATA":str(folder)}), \
             patch.object(messagebox, "showerror", side_effect=RuntimeError("Screenshot editor error")):
            root = tk.Tk()
            root.overrideredirect(True)
            app = Studio(root)
            root.geometry(f"{WIDTH}x{HEIGHT}+0+0")
            errors = []
            root.report_callback_exception = lambda cls,exc,tb: errors.append(exc)

            def pulse():
                root.update()
                if errors: raise errors[0]

            def wait(test, limit=60):
                deadline = time.monotonic()+limit
                while True:
                    pulse()
                    if test(): return
                    if time.monotonic() > deadline:
                        raise TimeoutError(str(app.status.cget("text")))
                    time.sleep(.025)

            def ready():
                wait(lambda: not app.busy and not app.drawing and app.request == app.rendered)
                pulse()

            def shot(name):
                pulse()
                image = capture(root)
                assert image.size == (WIDTH,HEIGHT), image.size
                for child in root.winfo_children():
                    if isinstance(child, tk.Toplevel) and child.winfo_ismapped():
                        x = child.winfo_rootx()-root.winfo_rootx()
                        y = child.winfo_rooty()-root.winfo_rooty()
                        sub = capture(child)
                        # Capture the real window, not a fabricated modal or desktop.
                        assert 0 <= x and 0 <= y and x + sub.width <= WIDTH and y + sub.height <= HEIGHT
                        image.paste(sub,(x,y))
                assert image.getbbox() is not None
                assert len(image.getcolors(1000) or []) != 1
                path=OUT/f"{name}.png"
                image.save(path)
                with Image.open(path) as checked:
                    assert checked.size == (WIDTH,HEIGHT) and checked.format=="PNG"
                    checked.verify()
                print(f"Captured {name}: {WIDTH}x{HEIGHT}",flush=True)

            def modal(cls):
                wait(lambda:any(isinstance(w,cls) and w.winfo_ismapped() for w in root.winfo_children()))
                return next(w for w in root.winfo_children() if isinstance(w,cls) and w.winfo_ismapped())

            try:
                pulse()
                app.add_media((str(a),str(b),str(music)))
                ready()
                assert len(app.clips)==2 and app.music.get("music") and app.display_image
                app.select("video",0); app.seek(2.25); ready(); app.split(); ready()
                assert len(app.clips)==3
                with patch.object(simpledialog,"askstring",return_value="First cut"):
                    app.add_marker()
                app.seek(4.0); ready()
                with patch.object(simpledialog,"askstring",return_value="Title"):
                    app.add_marker()
                assert len(app.markers)==2
                app.title("Afterglow"); ready()
                app.seek(1.0); ready()
                app.add_dropped_audio([(ambience,10.)],1.0); ready()
                app.seek(3.0); ready()
                with patch.object(filedialog,"askopenfilenames",return_value=(str(b),)):
                    app.add_layer()
                ready()
                assert len(app.layers)==1 and len(app.songs)==1 and len(app.overlays)==1
                app.select("video",1); ready()
                app.view_menu.invoke("Tall timeline"); ready()
                shot("01-Multitrack-timeline")

                # Still use the genuine editor: theme switch and layered preview.
                dialog=app.show_settings()
                dialog.theme_buttons["Dark"].invoke(); dialog.apply(); ready()
                assert app.appearance.mode=="Dark"
                app.view_menu.invoke("Editing"); ready()
                app.select("layer",0); ready()
                app.seek(4.5); ready()
                shot("02-Dark-editing-workspace")
                app.layer_motion()
                dialog=modal(MotionDialog)
                for t,x,y in (("0","82","83"),("1.5","28","40"),("3","66","66")):
                    dialog.time.set(t);dialog.x.set(x);dialog.y.set(y);dialog.add()
                assert len(dialog.points)==3
                shot("03-Layer-motion-keyframes")
                dialog.apply(); ready()
                assert len(app.layers[0]["motion"])==3

                app.audio_mixer()
                dialog=modal(MixerDialog)
                assert len(dialog.vars)>=3
                shot("04-Audio-mixer")
                dialog.destroy(); ready()

                dialog=app.show_settings();dialog.select_page("Editing");pulse()
                shot("05-Playback-preview-settings")
                dialog.select_page("Format");pulse()
                dialog.resolution_buttons[True].invoke()
                shot("06-Export-resolution-and-hardware")
                dialog.apply();ready()
                assert app.prefs.preserve_resolution

                app.shape.current(2)
                app.shape.event_generate("<<ComboboxSelected>>")
                ready()
                assert app.aspect=="9:16"
                app.seek(4.5);ready()
                app.select("video",1);ready()
                app.inspector.choose_tab("Effects") if hasattr(app.inspector,"choose_tab") else None
                shot("07-Vertical-video-editing")
            finally:
                app.dirty=False
                app.close()
    assert len(list(OUT.glob("*.png")))==7

if __name__=="__main__":
    main()
