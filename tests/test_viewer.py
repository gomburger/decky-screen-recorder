"""Tests of viewer.py, which shows HDR recordings in a window of their own, and of what main.py
has to do with it. Run with: python3 -m unittest tests.test_viewer

A script stands in for ffplay, and a pipe's worth of events for Steam's pad. The bar is drawn
as it is, for a screen that only counts what it is told.
"""

import asyncio
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import main  # noqa: E402
import viewer  # noqa: E402
from tests import test_recorder  # noqa: E402,F401  (its folders in place of the user's)

# Writes what it was asked for to $SAID; shows its picture after a while, as ffplay says so,
# or for "broken" in the name never does. Has nothing left soon for "short", at its end, and for a
# while for "slow", as from a card that keeps it waiting. Its clock stands
# still between two SIGUSR1, as ffplay's does between two spaces.
FFPLAY = r"""#!/usr/bin/python3
import json, os, signal, sys, time
still = False
def space(*_):
    global still
    still = not still
signal.signal(signal.SIGUSR1, space)
open(os.environ["SAID"] + ".pid", "w").write(str(os.getpid()))
open(os.environ["SAID"], "a").write(json.dumps([sys.argv[1:], {k: os.environ.get(k) for k in (
    "ENABLE_GAMESCOPE_WSI", "SDL_VIDEODRIVER", "SDL_VIDEO_X11_XINPUT2", "LD_PRELOAD")}]) + "\n")
sys.stderr.write("[Gamescope WSI] Creating swapchain\n    nan    :  0.000 fd=   0 aq=    0KB\r")
sys.stderr.flush()
if "broken" in sys.argv[-1]:
    sys.stderr.write("it is broken\n[Gamescope WSI] Destroyed swapchain\n")
    sys.exit(1)
time.sleep(0.1)
at = 99 if "short" in sys.argv[-1] else 0
for i in range(1000):
    at += 0 if still else 0.1
    if "gone" in sys.argv[-1] and i == 3:
        sys.exit(1)
    left = 0 if "short" in sys.argv[-1] and i > 3 or "slow" in sys.argv[-1] and 3 < i < 20 else 20
    sys.stderr.write(f"  {at:5.2f} A-V: -0.003 fd=   0 aq=   {left:2d}KB vq=   {left:2d}KB sq=    0B \r")
    sys.stderr.flush()
    time.sleep(0.05)
"""
A, B, L1, R1 = ((viewer.EV_KEY, code, 1) for code in (viewer.BTN_A, viewer.BTN_B, viewer.BTN_L1, viewer.BTN_R1))


def way(value):
    return viewer.EV_ABS, viewer.ABS_HAT0X, value


def stick(value, axis=viewer.ABS_X):
    return viewer.EV_ABS, axis, value


class Pad:
    """Its presses, each given the first time it is read once due: (seconds, event)."""

    def __init__(self, *presses):
        self.presses, self.since, self.calls = list(presses), None, []

    def look(self):
        self.calls.append("look")

    def read(self, timeout, touch=None):
        self.since = self.since or time.monotonic()
        time.sleep(min(timeout, 0.02))
        due = [press for press in self.presses if time.monotonic() - self.since >= press[0]]
        self.presses = [press for press in self.presses if press not in due]
        return [event for _, event in due]

    def release(self):
        self.calls.append("release")


class Screen:
    """Stands in for viewer.Display: what it was asked for, and the numbers it has."""

    def __init__(self, size=(1280, 800)):
        self.size_, self.numbers, self.calls, self.root, self.id = size, {}, [], 1, 1

    def size(self, window):
        return self.size_

    def number(self, window, name):
        return self.numbers.get(name)

    def set_number(self, window, name, value):
        self.calls.append((name, value))

    def __getattr__(self, call):
        return lambda *arguments: self.calls.append((call, *arguments)) or 7


class Finger:
    """Touches, each given once due: (seconds, kind, x, y); where ffplay was sent."""

    def __init__(self, *touches):
        self.touches, self.since, self.sent, self.covered, self.mouse = list(touches), None, [], [], False

    def cover(self, process):
        self.covered.append(process)

    def read(self):
        self.since = self.since or time.monotonic()
        due = [touch for touch in self.touches if time.monotonic() - self.since >= touch[0]]
        self.touches = [touch for touch in self.touches if touch not in due]
        self.mouse = self.mouse or any(touch[1] == viewer.HOVER for touch in due)
        return [touch[1:] for touch in due]

    def go(self, part):
        self.sent.append(round(part, 3))
        return True


def tap(at, x, y):
    return (at, viewer.PRESS, x, y), (at + 0.03, viewer.RELEASE, x, y)


def make_bar(size=(1280, 800)):
    with unittest.mock.patch.object(viewer.Bar, "steams_display", staticmethod(lambda: Screen(size))):
        return viewer.Bar()


class Keyboard:
    """What it pressed; the ffplay begun last hears the spaces but for those of deaf's numbers."""

    def __init__(self, deaf=()):
        self.pressed, self.deaf, self.all = [], deaf, []

    def press(self, name):
        self.all.append(name)
        if name == "m":  # with each space
            return
        self.pressed.append(name)
        if name == "space" and self.pressed.count(name) not in self.deaf:
            os.kill(int(pathlib.Path(os.environ["SAID"] + ".pid").read_text()), signal.SIGUSR1)


class Viewer(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = pathlib.Path(self.temp.name)
        (folder / "ffplay").write_text(FFPLAY)
        (folder / "ffplay").chmod(0o755)
        # 100 seconds long, in HDR but for "sdr".
        (folder / "ffprobe").write_text(
            '#!/bin/sh\ncase "$*" in *lost*) exit 1;; *sdr*) c=bt709;; *) c=smpte2084;; esac\n'
            'echo "{\\"streams\\": [{\\"color_transfer\\": \\"$c\\"}], \\"format\\": {\\"duration\\": \\"100.0\\"}}"\n')
        (folder / "ffprobe").chmod(0o755)
        (folder / "mangohudctl").write_text('#!/bin/sh\necho "$@ in $PWD$LD_PRELOAD" >> "$SAID.overlay"\n')
        (folder / "mangohudctl").chmod(0o755)
        self.said, self.result = folder / "said", folder / "result"
        env = unittest.mock.patch.dict(os.environ, PATH=f"{folder}:{os.environ['PATH']}", SAID=str(self.said), LD_PRELOAD="")
        env.start()
        self.addCleanup(env.stop)

    def given(self, names=("a.mp4", "b.mp4", "c.mp4"), index=1, at=0):
        return {"folder": "/videos", "names": list(names), "index": index, "at": at, "result": str(self.result)}

    def asked(self):
        return [json.loads(line) for line in self.said.read_text().splitlines()]

    def overlay(self):
        """What it was told. From a folder without a file "mangoapp", or it hears nothing."""
        told = [line.split(" in ") for line in pathlib.Path(f"{self.said}.overlay").read_text().splitlines()]
        self.assertEqual({folder for _, folder in told}, {"/"})
        return [what for what, _ in told]

    def view(self, *presses, touches=(), bar=None, focused=7, deaf=(), **given):
        """viewer.view with these presses: ({"name", "error"}, the keys ffplay got, the pad)."""
        path = os.path.join(self.temp.name, "list")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(self.given(**given), handle)
        keys, pad = Keyboard(deaf), Pad(*presses)
        self.finger, self.bar, self.seen = Finger(*touches), make_bar(), []
        self.bar.display.numbers["GAMESCOPE_FOCUSED_APP"] = focused
        show, hide, began = self.bar.show, self.bar.hide, time.monotonic()

        def note(*shown):
            show(*shown)
            self.seen.append((time.monotonic() - began, *shown[1:]))

        def gone():
            if self.bar.up:
                self.seen.append((time.monotonic() - began, None))
            hide()
        self.bar.show, self.bar.hide = note, gone
        with unittest.mock.patch.multiple(viewer, Keys=lambda: keys, Pads=lambda: pad, Touch=lambda: self.finger,
                                          Bar=bar or (lambda: self.bar)), unittest.mock.patch.object(viewer.signal, "signal"):
            viewer.view(path)
        self.keys = keys
        told = json.loads(self.result.read_text())
        self.no_bar = told.pop("bar")
        return told, keys.pressed, pad

    def test_it_begins_where_the_player_was_and_b_closes_it(self):
        told, keys, pad = self.view((0.1, A), (0.15, A), (0.3, B), at=12.5)
        self.assertEqual((told, keys), ({"name": "b.mp4", "error": ""}, ["space", "space"]))
        (args, env), = self.asked()
        self.assertEqual(args[-4:], ["-ss", "12.500", "-i", "/videos/b.mp4"])
        self.assertIn("create_by_placebo=1", args)
        self.assertEqual(env, {"ENABLE_GAMESCOPE_WSI": "1", "SDL_VIDEODRIVER": "x11", "SDL_VIDEO_X11_XINPUT2": "0", "LD_PRELOAD": None})
        # Heard before anything is up, and until it is gone.
        self.assertEqual(pad.calls, ["look", "release"])
        told = self.overlay()
        self.assertEqual(told, ["set no_display 1"] * (len(told) - 1) + ["set reload_config 1"])

    def test_left_and_right_seek_and_go_on_while_held(self):
        lost = {"names": ("lost.mp4",), "index": 0}  # of a length not known: by ffplay's own keys
        _, keys, _ = self.view((0.05, way(1)), (0.15, way(0)), (0.2, way(-1)), (1.05, way(0)), (1.5, B), **lost)
        self.assertEqual((keys[:4], set(keys[4:]) - {"Left"}), (["Right", "Left", "Left", "Left"], set()))
        self.assertLess(len(keys), 7)

    def test_the_overlay_is_kept_hidden(self):
        """Once is not enough: it comes back as Steam writes its settings."""
        self.view((1.2, B))
        self.assertIn(self.overlay().count("set no_display 1"), (3, 4))  # as it began, and every half second
        self.assertEqual(self.overlay()[-1], "set reload_config 1")

    def test_the_left_stick_is_as_left_and_right(self):
        _, keys, _ = self.view(
            (0.05, stick(9000)), (0.08, stick(-32767, axis=1)),  # not far enough, and up
            (0.1, stick(25000)), (0.13, stick(32767)), (0.16, stick(15000)), (0.19, stick(21000)),  # one push
            (0.22, stick(3000)), (0.25, stick(-32767)), (0.75, stick(0)),
            # The cross held is not let go by a stick that is not still.
            (0.8, way(1)), (0.85, stick(500)), (1.3, way(0)), (1.4, B), names=("lost.mp4",), index=0)
        self.assertEqual(keys, ["Right", "Left", "Left", "Right", "Right"])

    def test_l1_and_r1_step_and_the_last_shown_is_told(self):
        """The one shown is silent until the next is up; none past either end."""
        told, keys, _ = self.view((0.05, R1), (0.4, R1), (0.5, B))
        self.assertEqual((told["name"], keys), ("c.mp4", ["space"]))
        self.assertEqual([args[-1] for args, _ in self.asked()], ["/videos/b.mp4", "/videos/c.mp4"])
        self.assertEqual([args[-3] for args, _ in self.asked()], ["0.000", "0.000"])
        # Paused already: it stays so, as the next begins playing.
        told, keys, _ = self.view((0.05, A), (0.1, L1), (0.5, A), (0.6, B))
        self.assertEqual((told["name"], keys), ("a.mp4", ["space", "space"]))

    def test_one_that_cannot_be_shown_is_stepped_past_by_none(self):
        told, _, _ = self.view((0.05, R1), (0.4, B), names=("a.mp4", "b.mp4", "broken.mp4"))
        self.assertEqual(told, {"name": "b.mp4", "error": ""})

    def test_a_recording_stays_at_its_end(self):
        short = {"names": ("short.mp4",), "index": 0, "at": 9}
        # Paused there, as its clock would go on; right does nothing, left goes on from before.
        # One gone by itself closes this, as before.
        for presses, keys, begun, sent in (
                (((1.4, way(1)), (1.45, way(0)), (1.5, B)), ["space"], ["9.000"], []),
                (((1.4, way(-1)), (1.45, way(0)), (1.7, B)), ["space", "space"], ["9.000"], [0.96]),
                (((1.4, A), (1.9, B)), ["space"], ["9.000", "0.000"], [])):
            with self.subTest(presses=presses):
                self.said.write_text("")
                told, pressed, _ = self.view(*presses, **short)
                self.assertEqual((told, pressed), ({"name": "short.mp4", "error": ""}, keys))
                self.assertEqual(([args[-3] for args, _ in self.asked()], self.finger.sent), (begun, sent))
        # Not one paused by hand before.
        self.assertEqual(self.view((0.1, A), (1.2, A), (1.3, B), **short)[1], ["space", "space"])
        self.assertEqual(self.view(names=("gone.mp4",), index=0)[0], {"name": "gone.mp4", "error": ""})

    def test_a_drive_that_keeps_it_waiting_is_no_end(self):
        told, keys, _ = self.view((1.1, way(1)), (1.15, way(0)), (1.3, B), names=("slow.mp4",), index=0)
        self.assertEqual((told["error"], keys, len(self.finger.sent)), ("", [], 1))
        self.assertLess(self.finger.sent[0], 0.2)

    def test_the_overlay_is_back_where_the_end_cannot_be_told(self):
        """The plugin removed while it is watched, with its folder, or a full drive."""
        path, pad = os.path.join(self.temp.name, "list"), Pad((0.1, B))
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({**self.given(), "result": os.path.join(self.temp.name, "gone", "result")}, handle)
        with unittest.mock.patch.multiple(viewer, Keys=Keyboard, Pads=lambda: pad, Touch=Finger, Bar=make_bar), \
                unittest.mock.patch.object(viewer.signal, "signal"), unittest.mock.patch.object(sys, "stderr"):
            viewer.view(path)
        self.assertEqual((self.overlay()[-1], pad.calls[-1]), ("set reload_config 1", "release"))

    def test_what_kept_the_first_from_being_shown_is_told(self):
        told, _, pad = self.view(names=("broken.mp4",), index=0)
        self.assertEqual(told, {"name": "broken.mp4", "error": "it is broken"})
        self.assertEqual(pad.calls[-1], "release")
        with unittest.mock.patch.dict(os.environ, PATH="/nowhere"):
            self.assertIn("setpriv", self.view()[0]["error"])

    def test_the_bar_is_there_for_a_moment_and_while_paused(self):
        with unittest.mock.patch.object(viewer, "BAR_SEC", 0.3):
            self.view((0.8, A), (1.5, A), (2.2, way(1)), (2.25, way(0)), (2.8, B), names=("a.mp4", "sdr.mp4"), index=1)
        gone = [at for at, what, *_ in self.seen if what is None]
        shown = [seen for seen in self.seen if seen[1]]
        # As it began, from A to 0.3 s after the other, and after going on.
        self.assertEqual(len(gone), 3)
        for since, until in ((gone[0], 0.75), (gone[1], 2.15)):
            self.assertFalse([at for at, *_ in shown if since < at < until], (since, until))
        self.assertTrue([at for at, *_ in shown if 1.2 < at < 1.5])
        self.assertEqual(shown[-1][1:5], ("sdr.mp4", 1, 2, False))
        self.assertEqual([paused for at, *_, paused in shown if 0.95 < at < 1.45 or at > 2.2], [True] * sum(
            0.95 < at < 1.45 for at, *_ in shown) + [False] * sum(at > 2.2 for at, *_ in shown))
        self.assertEqual({length for *_, length, _ in shown[2:]}, {100})
        # Not over Steam's own pages, which come over this one.
        self.view((0.2, A), (0.5, B), focused=viewer.STEAM_APP)
        self.assertEqual(self.seen, [])

    def test_the_bar_tells_where_it_was_sent(self):
        """ffplay's clock stays where it was for a moment, and while it is paused."""
        self.view((0.3, way(1)), (0.35, way(0)), (0.9, A), (1.0, way(1)), (1.05, way(0)), (1.1, way(1)), (1.15, way(0)), (1.4, B))
        playing = [seen[-3] for seen in self.seen if seen[1] and not seen[-1]]
        paused = [seen[-3] for seen in self.seen if seen[1] and seen[-1]]
        self.assertGreater(max(playing), 5)
        self.assertLess(playing[-1], 4)  # ffplay's own again: this one stays where it is
        self.assertLess(paused[0], 4)
        self.assertAlmostEqual(paused[-1], paused[0] + 10, delta=0.01)

    def test_a_touch_brings_the_bar_up_and_it_does_what_it_says(self):
        center = {name: ((start + end) / 2 / 1280, 0.965) for name, start, end in self.places()}
        with unittest.mock.patch.object(viewer, "BAR_SEC", 0.3):
            # Up only, however often; then the picture sends it away.
            _, keys, _ = self.view((1.5, B), touches=(*tap(0.7, *center["pause"]), *tap(0.85, 0.5, 0.5)))
            self.assertEqual((keys, self.finger.sent), ([], []))
            self.assertEqual(sum(what is None for _, what, *_ in self.seen), 2)
            self.assertLess(self.seen[-1][0], 1.1)
        for name, keys, last in (("pause", ["space"], "b.mp4"), ("next", ["space"], "c.mp4"), ("previous", ["space"], "a.mp4")):
            with self.subTest(name):
                told, pressed, _ = self.view((1, B), touches=tap(0.2, *center[name]))
                self.assertEqual((pressed, told["name"]), (keys, last))
        self.assertEqual(len(self.finger.covered), 2)  # the other's window, too
        began = time.monotonic()
        self.view(touches=tap(0.2, *center["close"]))
        self.assertLess(time.monotonic() - began, 1.5)
        # Lifted elsewhere: thought better of it.
        _, keys, _ = self.view((0.6, B), touches=((0.2, viewer.PRESS, *center["pause"]), (0.3, viewer.RELEASE, *center["next"])))
        self.assertEqual((keys, len(self.asked()) > 0), ([], True))

    def test_a_mouse_brings_the_bar_up_and_pauses_on_the_picture(self):
        with unittest.mock.patch.object(viewer, "BAR_SEC", 0.3):
            _, keys, _ = self.view((1.6, B), touches=[(0.6 + i / 50, viewer.HOVER, 0.5, 0.5 + i / 100) for i in range(10)])
            up = [when for when, what, *_ in self.seen if what]
            self.assertEqual((keys, any(0.45 < when < 0.55 for when in up)), ([], False))
            self.assertTrue(any(0.7 < when < 1 for when in up))
            self.assertLess(max(up), 1.3)
            # Clicks there, and one after the bar is gone.
            clicks = *tap(0.2, 0.5, 0.5), *tap(0.5, 0.5, 0.5), *tap(1.2, 0.5, 0.5)
            _, keys, _ = self.view((1.6, B), touches=[(0.1, viewer.HOVER, 0.5, 0.5), *clicks])
            self.assertEqual(keys, ["space"] * 3)
            self.assertTrue(any(what is None and 0.8 < when < 1.2 for when, what, *_ in self.seen))

    @staticmethod
    def places():
        bar = make_bar()
        bar.show(viewer.WORDS, "b.mp4", 1, 3, True, 1, 100, False)
        return [place for place in bar.places if place[1] > 600]

    def test_a_finger_on_the_track_goes_there(self):
        high = 1 - viewer.ROW / viewer.HIGH
        drag = [(0.2, viewer.PRESS, 0.3, high - 0.03), *((0.2 + i / 50, viewer.MOTION, 0.3 + i / 50, high - 0.2) for i in range(1, 21)),
                (0.65, viewer.RELEASE, 0.8, high)]
        _, keys, _ = self.view((0.8, B), touches=drag)
        # Not each of the 20, and the last one always; a second more, for the nearest keyframe.
        self.assertEqual((self.finger.sent[0], self.finger.sent[-1], keys), (0.31, 0.81, ["space", "space"]))
        self.assertIn(len(self.finger.sent), (4, 5))
        self.assertAlmostEqual(next(seen for seen in reversed(self.seen) if seen[1])[-3], 80, delta=0.1)
        # It stood still meanwhile, which is not told as a pause.
        self.assertFalse(any(seen[-1] for seen in self.seen if seen[1]))
        # At its end it plays on from there; without its length there is nowhere to go.
        _, keys, _ = self.view((2, B), touches=tap(1.6, 0.5, high), names=("short.mp4",), index=0)
        self.assertEqual((self.finger.sent, keys), ([0.51], ["space", "space"]))
        self.view((0.6, B), touches=tap(0.3, 0.5, high), names=("lost.mp4",), index=0)
        self.assertEqual(self.finger.sent, [])

    def test_a_recording_stands_still_under_a_finger(self):
        high = 1 - viewer.ROW / viewer.HIGH
        drag = (0.2, viewer.PRESS, 0.3, high), (0.25, viewer.MOTION, 0.32, high), (0.3, viewer.RELEASE, 0.33, high)
        for what, presses, touches, keys in (
                ("a tap", ((0.7, B),), tap(0.2, 0.3, high), []),
                ("a finger that does not stay as still", ((0.7, B),), ((0.2, viewer.PRESS, 0.3, high), (0.25, viewer.MOTION, 0.305, high),
                                                                      (0.3, viewer.RELEASE, 0.305, high)), []),
                ("one that stays", ((0.6, B),), ((0.1, viewer.PRESS, 0.3, high), (2, viewer.RELEASE, 0.3, high)), ["space"]),
                ("closed before it plays on", ((0.35, B),), drag, ["space", "space"]),
                ("on again and paused by A", ((0.35, A), (0.8, B)), drag, ["space"] * 3),
                ("on again and left", ((0.35, way(-1)), (0.4, way(0)), (0.8, B)), drag, ["space", "space"]),
                ("paused before, and still", ((0.1, A), (0.8, B)), drag, ["space"])):
            with self.subTest(what):
                self.assertEqual(self.view(*presses, touches=touches)[1], keys)
        # A moment after, not as it is lifted.
        times = []
        with unittest.mock.patch.object(Keyboard, "press", lambda _, name: name == "space" and times.append(time.monotonic())), \
                unittest.mock.patch.object(Finger, "go", lambda *_: times.append(time.monotonic())):
            self.view((0.8, B), touches=drag)
        self.assertGreater(times[-1] - times[-2], 0.19)
        # By itself, not only as it is closed: ffplay's clock is told again, which went on.
        self.view((1.3, B), touches=drag)
        self.assertNotAlmostEqual([seen[-3] for seen in self.seen if seen[1]][-1], 33, delta=0.1)

    def test_a_pause_is_silent_throughout(self):
        """ffplay plays a moment for each picture of where it is sent while paused."""
        self.view((0.1, A), (0.2, way(1)), (0.25, way(0)), (0.4, A), (0.5, B))
        self.assertEqual(self.keys.all, ["m", "space", "space", "m"])

    def test_five_seconds_are_to_the_nearest_keyframe(self):
        """And by keys where a place across the window is too coarse, or cannot be told."""
        self.view((0.1, A), (0.2, way(1)), (0.25, way(0)), (0.3, way(-1)), (0.35, way(0)), (0.5, B))
        self.assertEqual(self.keys.pressed, ["space"])
        first, second = self.finger.sent
        self.assertAlmostEqual(first, 0.06, delta=0.01)  # 5 and half of 2 seconds on, of 100
        self.assertAlmostEqual(first - second, 0.05, delta=0.001)
        with unittest.mock.patch.object(viewer, "PLACED_SEC", 99):
            self.assertEqual(self.view((0.2, way(1)), (0.25, way(0)), (0.5, B))[1], ["Right"])
        with unittest.mock.patch.object(Finger, "go", lambda *_: False):
            self.assertEqual(self.view((0.2, way(1)), (0.25, way(0)), (0.5, B))[1], ["Right"])

    def test_ffplay_told_the_wrong_way_round_is_told_again(self):
        """It takes a pause for the opposite while it shows a picture of where it was sent."""
        for deaf, presses, keys in (((), ((1.9, B),), 0), ((1,), ((0.1, A), (1.9, B)), 2), ((2,), ((0.1, A), (0.2, A), (1.9, B)), 3)):
            with self.subTest(deaf=deaf):
                self.assertEqual(self.view(*presses, deaf=deaf)[1], ["space"] * keys)
        # The key would go to what is in front.
        self.assertEqual(self.view((0.1, A), (1.5, B), deaf=(1,), focused=viewer.STEAM_APP)[1], ["space"])

    def test_without_the_bar_all_else_is_the_same(self):
        def bar():
            raise ImportError("no cairo")
        told, keys, _ = self.view((0.1, A), (0.2, B), touches=tap(0.15, 0.5, 0.95), bar=bar)
        self.assertEqual((told, keys, self.no_bar, self.finger.sent), ({"name": "b.mp4", "error": ""}, ["space"], "no cairo", []))

    def test_steams_exit_game_ends_ffplay_too(self):
        path = os.path.join(self.temp.name, "list")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(self.given(), handle)
        script = ("import sys; sys.path.insert(0, sys.argv[1]); import viewer\n"
                  "class Pads(viewer.Pads):\n    def look(self): pass\n"
                  "def none(): raise OSError\n"
                  "viewer.Keys, viewer.Pads, viewer.Touch = (lambda: None), Pads, none\nviewer.view(sys.argv[2])\n")
        for way_out, told in ((signal.SIGTERM, True), (signal.SIGKILL, False)):
            with self.subTest(way_out), subprocess.Popen([sys.executable, "-c", script, str(ROOT), path]) as process:
                self.said.write_text("")
                end = time.monotonic() + 5
                while not self.said.read_text() and time.monotonic() < end:
                    time.sleep(0.02)
                time.sleep(0.3)
                process.send_signal(way_out)
                process.wait(5)
                time.sleep(0.2)
                self.assertEqual(subprocess.run(["pgrep", "-f", f"{self.temp.name}/ffplay"], stdout=subprocess.DEVNULL).returncode, 1)
                self.assertEqual(self.result.exists(), told)
                self.assertEqual(self.overlay()[-1], f"set {'reload_config' if told else 'no_display'} 1")
                if told:
                    self.assertEqual(json.loads(self.result.read_text()), {"name": "b.mp4", "error": "", "bar": "OSError"})
                    self.result.unlink()

    def test_steams_pad_alone_is_heard(self):
        listing = "\n\n".join(f'I: Bus=0003 {ids} Version=1\nN: Name="Microsoft X-Box 360 pad"\nH: Handlers={handlers}'
                              for ids, handlers in (("Vendor=045e Product=028e", "event3 js1"), (viewer.PAD_ID, "event10 js0 "),
                                                    (viewer.PAD_ID, "js2 event12")))
        self.assertEqual(viewer.pads(listing), ["/dev/input/event10", "/dev/input/event12"])

    def test_a_pad_that_goes_lets_go_of_what_it_held(self):
        pads, (reads, writes) = viewer.Pads(), os.pipe()
        os.close(writes)
        pads.open = {"/dev/input/event10": reads}
        with unittest.mock.patch.object(viewer, "DEVICES", "/nowhere"), \
                unittest.mock.patch.object(viewer.os, "read", side_effect=OSError(19, "No such device")):
            pads.look = lambda: None
            events = pads.read(1)
        self.assertEqual((pads.open, events), ({}, [(viewer.EV_ABS, viewer.ABS_HAT0X, 0), (viewer.EV_ABS, viewer.ABS_X, 0)]))

    def test_a_touch_is_not_waited_out(self):
        pads, (reads, writes) = viewer.Pads(), os.pipe()
        self.addCleanup(os.close, reads)
        self.addCleanup(os.close, writes)
        with unittest.mock.patch.object(viewer, "DEVICES", "/nowhere"):
            began = time.monotonic()
            self.assertEqual(pads.read(0.05, reads), [])
            self.assertGreater(time.monotonic() - began, 0.04)
            os.write(writes, b"x")
            began = time.monotonic()
            self.assertEqual(pads.read(1, reads), [])
            self.assertLess(time.monotonic() - began, 0.5)

    def test_only_an_ffplay_it_was_tried_with(self):
        for major, options, fits in ((63, "--enable-libplacebo --enable-vulkan", True), (62, "--enable-libplacebo --enable-vulkan", False),
                                     (64, "--enable-vulkan", False)):
            with self.subTest(major=major):
                pathlib.Path(self.temp.name, "ffplay").write_text(
                    f"#!/bin/sh\necho 'ffplay version n9 Copyright'\necho 'configuration: {options}'\necho 'libavcodec     {major}.  1.102 / {major}.  1.102'\n")
                self.assertEqual(viewer.check() == "", fits)


class Position(unittest.TestCase):
    """Where the bar says it is, with ffplay's clock as it is after it was sent somewhere."""

    def setUp(self):
        self.now = 1000.0
        clock = unittest.mock.patch.object(viewer.time, "monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.play = unittest.mock.Mock(at=10.0, length=100.0)
        self.viewer = viewer.Viewer({"folder": "", "names": ["a.mp4"], "index": 0}, Keyboard(deaf=range(9)), Pad(), lambda *_: self.play)

    def steps(self, seconds, playing=True):
        """How far it goes in each 20th of a second."""
        was, steps = self.viewer.position(), []
        for _ in range(round(seconds * 20)):
            self.now += 0.05
            self.play.at += 0.05 if playing else 0
            steps.append(self.viewer.position() - was)
            was += steps[-1]
        return steps

    def test_it_does_not_leap_to_where_ffplay_went(self):
        for landed in (-1, -0.4, 1, -2):
            with self.subTest(landed):
                self.steps(1)
                self.viewer.go_to(50)
                self.assertEqual(self.viewer.position(), 50)
                self.steps(0.1)  # as it was before still
                self.play.at = 50 + landed
                steps = self.steps(viewer.SETTLED_SEC + viewer.GLIDE_SEC + 0.2)
                self.assertGreater(min(steps), 0)
                self.assertLess(max(steps), 0.1)
                self.assertEqual(self.viewer.position(), self.play.at)

    def test_a_pause_meanwhile_does_not_either(self):
        self.viewer.go_to(50)
        self.play.at = 49
        self.steps(1)
        at = self.viewer.position()
        self.viewer.pause()
        self.assertEqual(self.steps(1, playing=False), [0] * 20)
        self.viewer.pause()
        self.assertAlmostEqual(self.viewer.position(), at)
        self.assertLess(max(map(abs, self.steps(4))), 0.1)
        self.assertEqual(self.viewer.position(), self.play.at)

    def test_ffplay_that_went_elsewhere_is_believed(self):
        self.viewer.go_to(50)
        self.steps(viewer.SETTLED_SEC + 0.1)
        self.assertEqual(self.viewer.position(), self.play.at)


class Drawing(unittest.TestCase):
    KOREAN = {"play": "재생", "pause": "일시정지", "seek": "5초 이동", "previous": "이전", "next": "다음", "close": "닫기"}

    def test_all_of_it_has_room(self):
        long = "Recording_20261226-013520_kms.mp4", 8387, 8388, True, 3700, 7300
        for size in ((1280, 800), (1920, 1080), (3840, 2160)):
            for words in (viewer.WORDS, self.KOREAN):
                with self.subTest(size, words=words["close"]):
                    bar = make_bar(size)
                    ends = []
                    text = viewer.Pen.text
                    with unittest.mock.patch.object(viewer.Pen, "text", lambda *a, **k: ends.append(text(*a, **k)) or ends[-1]):
                        bar.show(words, *long, True)
                    (pause, *hints) = sorted(bar.places, key=lambda place: place[1])
                    self.assertEqual([name for name, *_ in hints], ["pause", "previous", "next", "close"])
                    left = max(end for end in ends if end < hints[0][1] + 9)
                    self.assertLess(left + 20, hints[0][1])
                    self.assertLess(max(ends), bar.wide)
                    for one, other in zip(hints, hints[1:]):
                        self.assertLessEqual(one[2], other[1])
                    self.assertEqual(bar.high + bar.top, size[1])

    def test_it_is_drawn_only_when_it_changes_and_cleared_to_hide_it(self):
        bar = make_bar()
        calls = bar.display.calls
        self.assertIn(("GAMESCOPE_EXTERNAL_OVERLAY", 1), calls)
        self.assertIn(("GAMESCOPE_NO_FOCUS", 1), calls)
        calls.clear()
        for at in (1, 1.01, 2):
            bar.show(viewer.WORDS, "b.mp4", 1, 3, True, at, 100, False)
        bar.hide()
        bar.hide()
        bar.show(viewer.WORDS, "b.mp4", 1, 3, True, 2, 100, False)
        self.assertEqual([call for call, *_ in calls if call != "XFlush"], ["XPutImage", "XPutImage", "XClearWindow", "XPutImage"])

    def test_the_track_is_as_long_as_what_was_played(self):
        bar = make_bar()
        row = (bar.high - round(viewer.ROW + viewer.TRACK / 2)) * bar.surface.get_stride()

        def blue():
            pixels = [bar.pixels[row + x * 4:row + x * 4 + 3] for x in range(1280)]
            return sum(pixel[0] > 200 and pixel[2] < 60 for pixel in pixels)
        for at, part in ((0, 0), (25, 0.25), (250, 1)):
            bar.show(viewer.WORDS, "b.mp4", 1, 3, True, at, 100, False)
            self.assertAlmostEqual(blue() / 1280, part, delta=0.02)
        # Its length is not known yet: no track, and no more than the clock.
        bar.show(viewer.WORDS, "b.mp4", 1, 3, True, 25, 0, False)
        self.assertEqual(blue(), 0)

    def test_where_a_finger_is(self):
        bar = make_bar((1920, 1080))
        bar.show(viewer.WORDS, "b.mp4", 1, 3, True, 25, 100, False)
        top = 1 - viewer.ROW / viewer.HIGH
        for x, y, there in ((0.5, 0.5, None), (0.5, top - 0.05, None), (0.5, top - 0.03, "track"), (0.5, top, "track"),
                            (0.02, 0.97, "pause"), (0.45, 0.97, "bar"), (0.99, 0.97, "bar"), (0.97, 0.97, "close")):
            self.assertEqual(bar.touched(x, y), there, (x, y))

    def test_the_cover_does_not_take_the_hdr(self):
        """gamescope's layer gives none to a window with another in it, but for these."""
        made = []

        class Covered(Screen):
            def XCreateWindow(self, *arguments):  # noqa: N802
                made.append(arguments)
                return 9

            def window_of(self, process):
                return {42: 5}.get(process)
        with unittest.mock.patch.object(viewer, "Display", Covered):
            touch = viewer.Touch()
            touch.cover(1)
            self.assertEqual((made, touch.go(0.5)), ([], False))
            touch.cover(42)
        (window, _, _, wide, high, _, _, kind, _, mask, attributes), = made
        self.assertEqual((window, kind, attributes._obj.override_redirect, bool(mask & viewer.OVERRIDE)), (5, viewer.INPUT_ONLY, 1, True))
        self.assertGreater(min(wide, high), 4096)
        touch.display.calls.clear()
        touch.go(1.2)
        sent = [(call[3], call[4]._obj.pointer) for call in touch.display.calls if call[0] == "XSendEvent"]
        self.assertEqual([(mask, at.type, at.button, at.x) for mask, at in sent],
                         [(viewer.MOTION_MASK, viewer.MOTION, 0, 1279), (viewer.PRESS_MASK, viewer.PRESS, 3, 1279),
                          (viewer.RELEASE_MASK, viewer.RELEASE, 3, 1279)])

    def test_the_window_may_grow_after_it_is_covered(self):
        """ffplay's is 640 wide at first, and half as far is where it would go."""
        with unittest.mock.patch.object(viewer, "Display", lambda: Screen((640, 480))):
            touch = viewer.Touch()
        with unittest.mock.patch.object(Screen, "window_of", lambda *_: 5, create=True):
            touch.cover(42)
        touch.display.size_ = (1280, 800)
        touch.display.calls.clear()
        touch.go(0.5)
        self.assertEqual({call[4]._obj.pointer.x for call in touch.display.calls if call[0] == "XSendEvent"}, {640})

    def test_a_mouse_is_told_from_a_finger(self):
        came = []

        class Pointed(Screen):
            def window_of(self, process):
                return 5

            def XCreateFontCursor(self, shape):  # noqa: N802
                return "arrow"

            def XPending(self):  # noqa: N802
                return len(came)

            def XNextEvent(self, event):  # noqa: N802
                kind, at, x, y, state = came.pop(0)
                event._obj.pointer = viewer.Pointer(type=kind, time=at, x=x, y=y, state=state, button=kind != viewer.MOTION)

        def finger(at, x, y):  # as gamescope 3.17.2 tells it
            return ((viewer.MOTION, at, x, y, 0), (viewer.PRESS, at, x, y, 0), (viewer.MOTION, at + 30, x + 9, y, viewer.BUTTON_1_HELD),
                    (viewer.RELEASE, at + 60, x + 9, y, viewer.BUTTON_1_HELD), (viewer.MOTION, at + 60, x + 9, y, 0))

        def moves(at, x, y):
            return [(viewer.MOTION, at + 8 * i, x + 4 * i, y, 0) for i in range(4)]
        with unittest.mock.patch.object(viewer, "Display", Pointed):
            touch = viewer.Touch()
            touch.cover(42)

        def read(*events):
            came.extend(events)
            touch.display.calls.clear()
            kinds = [kind for kind, _, _ in touch.read()]
            return kinds, touch.mouse, [call[2] for call in touch.display.calls if call[0] == "XDefineCursor"]
        tapped = [viewer.PRESS, viewer.MOTION, viewer.RELEASE]
        self.assertEqual(read(*finger(1000, 600, 400), *finger(1150, 640, 420), *finger(1300, 100, 700)), (tapped * 3, False, []))
        self.assertEqual(read(*moves(2000, 200, 200)), ([viewer.HOVER] * 3, True, ["arrow"]))
        click = (viewer.PRESS, 2100, 212, 200, 0), (viewer.RELEASE, 2160, 212, 200, viewer.BUTTON_1_HELD)
        self.assertEqual(read(*click, *moves(2165, 216, 200)), ([viewer.PRESS, viewer.RELEASE, *[viewer.HOVER] * 3], True, []))
        moving = *moves(3000, 200, 200), (viewer.PRESS, 3025, 212, 200, 0), (viewer.RELEASE, 3060, 212, 200, viewer.BUTTON_1_HELD)
        self.assertEqual(read(*moving)[1:], (True, []))
        self.assertEqual(read(*finger(5000, 900, 400)), (tapped, False, [7]))
        # The pointer put somewhere now and then is no mouse.
        self.assertEqual(read((viewer.MOTION, 7000, 640, 400, 0), (viewer.MOTION, 9000, 1279, 799, 0)), ([], False, []))

    def test_clock_and_title(self):
        self.assertEqual([viewer.clock(at) for at in (-1, 0, 59.9, 61, 3599, 3661)], ["0:00", "0:00", "0:59", "1:01", "59:59", "1:01:01"])
        self.assertEqual(viewer.title("Recording_20261226-013520_kms_replay.mp4"), "2026-12-26 01:35:20")
        self.assertEqual(viewer.title("mine.mp4"), "mine")


class Backend(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.props = {name: "1" for name in main.HDR_DISPLAY_PROPS}
        self.checks = []

        async def read(name):
            value = self.props.get(name)
            return value.pop(0) if isinstance(value, list) else value

        async def run_user(command, timeout=10):
            self.checks.append(command[-1])
            return self.code, "why"
        self.code = 0
        mangohudctl = unittest.mock.patch.dict(os.environ, PATH=f"{self.temp.name}/bin:{os.environ['PATH']}")
        os.mkdir(os.path.join(self.temp.name, "bin"))
        os.symlink("/usr/bin/true", os.path.join(self.temp.name, "bin", "mangohudctl"))
        mangohudctl.start()
        self.addCleanup(mangohudctl.stop)
        cache = os.path.join(self.temp.name, "cache")
        patch = unittest.mock.patch.multiple(
            main, OUTPUT_DIR=self.temp.name, read_root_prop=read, run_user=run_user, _viewer_ok=None,
            VIEWER_LIST=os.path.join(cache, "viewer.json"), VIEWER_RESULT=os.path.join(cache, "viewer-result.json"),
            make_user_dir=lambda folder: os.makedirs(folder, exist_ok=True) or True, state=main.State())
        patch.start()
        self.addCleanup(patch.stop)
        for name in ("Recording_20260101-000000_kms.mp4", "Recording_20260102-000000_kms.mp4"):
            pathlib.Path(self.temp.name, name).write_bytes(b"x")
            os.utime(os.path.join(self.temp.name, name), (int(name[10:18]),) * 2)

    def test_the_overlay_comes_back_where_the_viewer_was_killed(self):
        asked = []

        def run(command, **_):
            asked.append(command)
            return 0, ""
        with unittest.mock.patch.object(main, "run_user_sync", run), self.assertLogs(main.log, "WARNING"):
            main.viewer_result()
        self.assertIn(["env", "-C", "/", "mangohudctl", "set", "reload_config", "1"], asked)

    def test_it_is_offered_where_the_system_and_the_display_can(self):
        usable = lambda: asyncio.run(main.Plugin().viewer_usable())  # noqa: E731
        self.assertIs(usable(), True)
        for name in main.HDR_DISPLAY_PROPS:
            for value in ("0", None):
                with self.subTest(name, value=value), unittest.mock.patch.dict(self.props, {name: value}):
                    self.assertIs(usable(), False)
        self.assertEqual(self.checks, ["--check"])  # found out once
        # Not one that was cut short.
        for code, asked in ((-1, 2), (main.VIEWER_UNSUPPORTED, 1)):
            main._viewer_ok, self.code = None, code
            self.checks.clear()
            with self.subTest(code):
                self.assertEqual((usable(), usable(), len(self.checks)), (False, False, asked))
        self.assertEqual(main.VIEWER_UNSUPPORTED, viewer.UNSUPPORTED)

    def test_the_viewer_gets_the_list_and_tells_how_it_ended(self):
        plugin = main.Plugin()

        async def whole():
            self.assertIsNone(await plugin.start_viewer("Recording_20200101-000000_kms.mp4", 0, 7))
            self.assertIsNone(main.state.viewer_app)
            command = await plugin.start_viewer("Recording_20260101-000000_kms.mp4", 1.5, 2572286323, {"close": "닫기"})
            self.assertEqual(command, {"exe": "/usr/bin/python3", "options": f'-I "{ROOT}/viewer.py" "{main.VIEWER_LIST}"'})
            with open(main.VIEWER_LIST, encoding="utf-8") as handle:
                given = json.load(handle)
            self.assertEqual(given, {"folder": self.temp.name, "index": 1, "at": 1.5, "words": {"close": "닫기"}, "result": main.VIEWER_RESULT,
                                     "names": ["Recording_20260102-000000_kms.mp4", "Recording_20260101-000000_kms.mp4"]})
            viewer.write_result(main.VIEWER_RESULT, given["names"][0], "")
            self.assertEqual(await plugin.viewer_ended(), {"name": given["names"][0], "error": ""})
            self.assertEqual(os.listdir(os.path.dirname(main.VIEWER_LIST)), [])
            viewer.write_result(main.VIEWER_RESULT, given["names"][0], "", "no cairo")
            with self.assertLogs(main.log, "WARNING") as logs:
                self.assertEqual((await plugin.viewer_ended())["error"], "")
            self.assertIn("no cairo", logs.output[0])
            # It never ran: nothing of the last one is taken for its.
            with self.assertLogs(main.log, "WARNING"):
                self.assertTrue((await plugin.viewer_ended())["error"])
            self.props[main.HDR_DISPLAY_PROPS[0]] = "0"
            self.assertIsNone(await plugin.start_viewer("Recording_20260101-000000_kms.mp4", 1.5, 8))
        asyncio.run(whole())

    def test_the_viewer_is_no_game(self):
        async def lines():
            for apps in ("769, 7", "769, 7, 42", "769, 7", "769"):
                yield f"GAMESCOPE_FOCUSABLE_APPS(CARDINAL) = {apps}\n".encode()
                await asyncio.sleep(0.05)
                seen.append(main.state.game)

        async def whole():
            main.state = main.State()
            main.state.viewer_app = 7
            await main.read_games(lines())
        seen = []
        with unittest.mock.patch.object(main, "GAME_GONE_SEC", 0.01):
            asyncio.run(whole())
        self.assertEqual(seen, [False, True, False, False])

    def test_the_viewers_hdr_is_not_the_games(self):
        """The replay does not begin anew, without what it has, for a recording shown in HDR."""
        for viewer_app, hdr, focused, wants in ((7, "1", "42", True), (7, "1", "7", False), (7, "0", "42", False), (None, "1", "42", True),
                                                (7, ["1", "0"], "42", False)):  # just closed
            with self.subTest(viewer=viewer_app, hdr=hdr, focused=focused):
                main.state.viewer_app = viewer_app
                self.props.update({main.HDR_APP_PROP: hdr, main.FOCUSED_APP_PROP: focused})
                self.assertIs(asyncio.run(main.game_wants_hdr()), wants)


if __name__ == "__main__":
    unittest.main()
