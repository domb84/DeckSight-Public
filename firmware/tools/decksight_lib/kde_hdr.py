"""Test 3 (SDR vs HDR patches), in an ordinary KWin window instead of taking
over a console. No sudo: the desktop user can already write the panel's
backlight. This is `test features kde`, a window-based alternative to the
console `hdr` test - same scene and backlight trick (features.hdr_scene,
hdr_code), just painted into a tkinter window under the real compositor.

  python3 firmware/tools/decksight.py kde-hdr-check
"""
import argparse
import os
import sys
import tkinter as tk
import tkinter.font as tkfont

from . import features

GLYPH_ROWS = 7     # features.hdr_scene's text "size" is a pixel-scale against this 5x7 bitmap font


def rgb(colour):
    return "#%02x%02x%02x" % colour


class TkCanvas:
    """The same screen_rect/text interface the DRM Canvas gives features.paint()."""

    def __init__(self, widget):
        self.widget = widget

    def screen_rect(self, x, y, w, h, colour):
        self.widget.create_rectangle(x, y, x + w, y + h, fill=rgb(colour), outline="")

    def text(self, text, scale, colour, x, y):
        # Negative size = pixels, not points (Tk), so this matches the console
        # font's actual rendered height (scale pixels per bitmap-font pixel).
        font = tkfont.Font(family="sans", size=-(GLYPH_ROWS * scale), weight="bold")
        self.widget.create_text(x, y, text=text, fill=rgb(colour), font=font, anchor="nw")


ANSWER_KEYS = {"Return": "yes", "y": "yes", "Y": "yes", "KP_Enter": "yes",
               "n": "no", "N": "no", "x": "no", "X": "no",
               "Escape": "quit", "q": "quit", "Q": "quit"}


def run(out=print):
    backlight = features.Backlight()
    base = round(features.HDR_BASE * backlight.maximum)
    headroom = backlight.maximum / base
    state = {"hdr": False, "answer": None}

    root = tk.Tk()
    root.title("DeckSight: 3 HDR (kde)")
    root.attributes("-fullscreen", True)
    root.configure(cursor="none", bg="black")
    widget = tk.Canvas(root, width=features.SW, height=features.SH, highlightthickness=0)
    widget.pack(fill="both", expand=True)
    canvas = TkCanvas(widget)

    def paint():
        widget.delete("all")
        features.paint(canvas, features.hdr_scene(state["hdr"], headroom, "3  HDR" if state["hdr"] else "3  SDR"))

    def toggle():
        state["hdr"] = not state["hdr"]
        paint()
        backlight.set(backlight.maximum if state["hdr"] else base)
        root.after(round(features.HDR_PERIOD * 1000), toggle)

    def key(event):
        answer = ANSWER_KEYS.get(event.keysym)
        if answer:
            state["answer"] = None if answer == "quit" else answer
            root.quit()

    root.bind("<Key>", key)
    try:
        backlight.set(base)
        paint()
        root.after(round(features.HDR_PERIOD * 1000), toggle)
        root.after(features.ANSWER_TIMEOUT * 1000, root.quit)
        root.mainloop()
    finally:
        root.destroy()
        backlight.restore()
    answer = state["answer"]
    note = {"yes": "you saw the highlights brighter than SDR white",
            "no": "you saw no difference"}.get(answer, "no answer")
    return answer == "yes", f"SDR at {round(100 * features.HDR_BASE)}% vs HDR at full ({headroom:.1f}x headroom); {note}"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="decksight.py kde-hdr-check", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args(argv)
    if os.geteuid() == 0:
        sys.exit("Run this WITHOUT sudo.")
    ok, note = run()
    print(note)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
