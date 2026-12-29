#!/usr/bin/env python3
"""Shows HDR10 recordings in HDR, in a window of their own.

Steam's pages are SDR, so the player in them can only show HDR made SDR. A window that asks
gamescope for HDR10 gets it, and ffplay's does. Steam runs this for a shortcut of the
plugin's, as a game, with the recordings to step through in a file main.py writes.

ffplay hears a keyboard only: the controller is read here, the pad Steam makes of whatever is
held, and passed on as keys. Meanwhile nobody else hears the pad, or a game behind would play
along. A pauses, left and right, on the left stick too, go 5 seconds, L1 and R1 to the
recording before and after, B closes. A recording stays at its end, where A begins it anew.
Steam's performance overlay is hidden meanwhile.

A bar at the bottom tells where the recording is and what the buttons do, for a moment after
each and for as long as it is paused: a window gamescope puts over the one in front, as it does
the performance overlay. It can be touched, too: the track to go there, the buttons it names,
and the picture to bring the bar up or send it away. A mouse, or a trackpad as one, does the same
but for the picture: moving it brings the bar up, and a click there pauses. Without the bar all
else is the same.

LIST: JSON, {"folder": of the recordings, "names": theirs, "index": of the first shown,
"at": seconds to begin it at, "words": WORDS in the panel's language, "result": a file}. As this
ends, the file gets {"name": the recording shown last, "error": why none could be shown, or "",
"bar": why there was no bar, or ""}.

usage: viewer.py LIST | --check
--check: exit 0 when this system can, else 3 and why on stderr.
"""
import collections
import ctypes as C
import fcntl
import json
import math
import os
import re
import select
import signal
import struct
import subprocess
import sys
import threading
import time

UNSUPPORTED = 3
# FFmpeg 9.0's: what is asked of ffplay below was tried with that (2026-12-27).
AVCODEC_MAJOR = 63
SEEK_SECONDS = 5
# create_by_placebo: with FFmpeg's own Vulkan device it stops at the first picture. The
# recording's mastering brightness is left out, as libplacebo would darken bright parts by it.
FFPLAY = ["ffplay", "-hide_banner", "-v", "error", "-stats", "-fs",
          "-enable_vulkan", "-vulkan_params", "create_by_placebo=1", "-hwaccel", "vulkan",
          "-vf", "sidedata=mode=delete:type=MASTERING_DISPLAY_METADATA", "-seek_interval", str(SEEK_SECONDS)]
# gamescope's Vulkan layer gives HDR to windows that are told of it; Steam's overlay and
# libraries are for games.
# Without XInput, SDL takes the clicks Touch sends it, which say where to go to.
SCREEN = {"ENABLE_GAMESCOPE_WSI": "1", "SDL_VIDEODRIVER": "x11", "SDL_VIDEO_X11_XINPUT2": "0"}
NOT_FOR_IT = ("LD_PRELOAD", "LD_LIBRARY_PATH")
# ffplay's line on where it is, once it shows something: its clock is "nan" before.
PLAYING_RE = re.compile(rb"^\s*(-?\d+\.\d+)\s.*\bfd=")
# It says nothing of the end, but has nothing left to decode then: for this long, as it has
# for a moment after going elsewhere, too.
DRAINED_RE = re.compile(rb"\baq=\s*0KB\s+vq=\s*0KB")
DRAINED_SEC = 0.5
# Nor has it anything while a card or drive keeps it waiting: the end is only where its clock,
# which goes on past it, is no further than this from it.
END_SEC = 1
# The performance overlay is hidden this often: it comes back whenever Steam writes its
# settings, as for a game with its own, or in the quick menu.
HIDE_AGAIN_SEC = 0.5
SHOWN_LIMIT_SEC = 5
END_LIMIT_SEC = 1

# The pad Steam makes for games, on uinput.
PAD_ID = "Vendor=28de Product=11ff"
DEVICES = "/proc/bus/input/devices"
PADS_AGAIN_SEC = 1  # one may come, or go, meanwhile
EVENT = struct.Struct("qqHHi")
EV_KEY, EV_ABS, ABS_X, ABS_HAT0X = 1, 3, 0, 16
# The left stick, of 32767, counts from the first on, and until it is back within the second.
STICK_PUSHED, STICK_BACK = 20000, 12000
BTN_A, BTN_B, BTN_L1, BTN_R1 = 0x130, 0x131, 0x136, 0x137
# What a touch on the bar's row presses.
PLACES = {"pause": BTN_A, "previous": BTN_L1, "next": BTN_R1, "close": BTN_B}
EVIOCGRAB = 0x40044590
KEY_BYTES = 96
EVIOCGKEY = 0x80004518 | KEY_BYTES << 16
# Left or right held: again after the first, then as often as the second.
REPEAT_SEC = 0.4, 0.2
# Let go only when no button is down, and a moment later: a game would hear the B that
# closed this.
RELEASE_LIMIT_SEC, RELEASE_REST_SEC = 2, 0.1

WORDS = {"play": "Play", "pause": "Pause", "seek": "Seek 5s", "previous": "Previous", "next": "Next", "close": "Close"}
# The bar, measured on a screen 800 high: the row at the bottom, the track along its top, how
# much above that is its own to draw on, and how far off a finger may be.
HIGH, ROW, TRACK, ABOVE, NEAR = 800, 62, 5, 9, 28
FONT = "Noto Sans CJK KR"
WHITE, GREY, DIM, BLUE = (1, 1, 1), (0.72, 0.74, 0.75), (0.45, 0.48, 0.51), (0.1, 0.62, 1)
BAR_SEC = 3
# ffplay's clock is where it was for so long after it was sent elsewhere; paused, until it goes on.
SETTLED_SEC = 0.4
# It is seldom just where it was sent: the bar makes up for that in so long, rather than leap. By
# more than the second it is no longer that.
GLIDE_SEC, GLIDE_MOST_SEC = 3, 4
SCRUB_SEC = 0.15  # a finger on the track sends it on this often
# ffplay begins at the keyframe before where it is sent, and recordings have one this often:
# half of it later is the one nearest.
KEYFRAMES_SEC = 2
# Where to is told by a place across its window, too coarse for 5 seconds in longer ones.
PLACED_SEC = 300
# A finger on the track that moved so far, of 1, or stayed so long holds the recording still. Where
# it is lifted plays on a little after ffplay was sent there: it plays a moment itself to show a
# picture while paused, and a pause just then would be the wrong way round.
DRAG_PART, HOLD_SEC, RESUME_SEC = 0.01, 0.3, 0.2
# Whether ffplay plays is looked at so long after it was told: its clock moves then, and only then.
# One told the wrong way round is told again.
CHECK_SEC, STILL_SEC = 0.8, 0.3
STEAM_APP = 769
NAME_RE = re.compile(r"Recording_(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)")


INT, UINT, LONG, ID, PTR = C.c_int, C.c_uint, C.c_long, C.c_ulong, C.c_void_p
X11 = {
    "XOpenDisplay": (PTR, [C.c_char_p]), "XSetErrorHandler": (PTR, [PTR]), "XFlush": (INT, [PTR]), "XFree": (INT, [PTR]),
    "XPending": (INT, [PTR]), "XNextEvent": (INT, [PTR, PTR]), "XConnectionNumber": (INT, [PTR]),
    "XStringToKeysym": (ID, [C.c_char_p]), "XKeysymToKeycode": (C.c_ubyte, [PTR, ID]),
    "XDefaultRootWindow": (ID, [PTR]), "XDefaultScreen": (INT, [PTR]), "XInternAtom": (ID, [PTR, C.c_char_p, INT]),
    "XQueryTree": (INT, [PTR, ID, PTR, PTR, PTR, PTR]), "XGetGeometry": (INT, [PTR, ID] + [PTR] * 7),
    "XGetWindowProperty": (INT, [PTR, ID, ID, LONG, LONG, INT, ID] + [PTR] * 5),
    "XChangeProperty": (INT, [PTR, ID, ID, ID, INT, INT, PTR, INT]),
    "XCreateWindow": (ID, [PTR, ID, INT, INT, UINT, UINT, UINT, INT, UINT, PTR, ID, PTR]),
    "XMapRaised": (INT, [PTR, ID]), "XClearWindow": (INT, [PTR, ID]), "XSendEvent": (INT, [PTR, ID, INT, LONG, PTR]),
    "XMatchVisualInfo": (INT, [PTR, INT, INT, INT, PTR]), "XCreateColormap": (ID, [PTR, ID, PTR, INT]),
    "XCreateGC": (PTR, [PTR, ID, ID, PTR]), "XCreateBitmapFromData": (ID, [PTR, ID, C.c_char_p, UINT, UINT]),
    "XCreatePixmapCursor": (ID, [PTR, ID, ID, PTR, PTR, UINT, UINT]),
    "XCreateFontCursor": (ID, [PTR, UINT]), "XDefineCursor": (INT, [PTR, ID, ID]),
    "XCreateImage": (PTR, [PTR, PTR, UINT, INT, INT, PTR, UINT, UINT, INT, INT]),
    "XPutImage": (INT, [PTR, ID, PTR, PTR, INT, INT, INT, INT, UINT, UINT]),
}
CARDINAL = 6
COVER_SIZE = 16384
INPUT_ONLY, INPUT_OUTPUT, TRUE_COLOR, Z_PIXMAP = 2, 1, 4, 2
# XCreateWindow's mask, with the attributes of the same names below.
BACK_PIXEL, BORDER_PIXEL, OVERRIDE = 1 << 1, 1 << 3, 1 << 9
EVENT_MASK, NO_PROPAGATE, COLORMAP, CURSOR = 1 << 11, 1 << 12, 1 << 13, 1 << 14
PRESS, RELEASE, MOTION = 4, 5, 6
PRESS_MASK, RELEASE_MASK, MOTION_MASK, BUTTON_1_HELD, BUTTON_3_HELD = 1 << 2, 1 << 3, 1 << 6, 1 << 8, 1 << 10
HOVER = "hover"  # of a mouse, beside those X has
LEFT_POINTER = 68  # in X's cursor font
# gamescope makes a touch a pointer's leap and a press at once: only a mouse moves twice within so
# many milliseconds without one. A leap of so much of the screen, of 1, just before a press is a
# touch again.
MOVES_MS, LEAP_MS, LEAP = 500, 10, 0.05


class Attributes(C.Structure):
    _fields_ = [("background_pixmap", ID), ("background_pixel", ID), ("border_pixmap", ID), ("border_pixel", ID),
                ("bit_gravity", INT), ("win_gravity", INT), ("backing_store", INT), ("backing_planes", ID),
                ("backing_pixel", ID), ("save_under", INT), ("event_mask", LONG), ("do_not_propagate_mask", LONG),
                ("override_redirect", INT), ("colormap", ID), ("cursor", ID)]


class VisualInfo(C.Structure):
    _fields_ = [("visual", PTR), ("visualid", ID), ("screen", INT), ("depth", INT), ("class", INT), ("red_mask", ID),
                ("green_mask", ID), ("blue_mask", ID), ("colormap_size", INT), ("bits_per_rgb", INT)]


class Pointer(C.Structure):
    """XButtonEvent; XMotionEvent is the same but for the button."""
    _fields_ = [("type", INT), ("serial", ID), ("send_event", INT), ("display", PTR), ("window", ID), ("root", ID),
                ("subwindow", ID), ("time", ID), ("x", INT), ("y", INT), ("x_root", INT), ("y_root", INT),
                ("state", UINT), ("button", UINT), ("same_screen", INT)]


class Event(C.Union):
    _fields_ = [("pointer", Pointer), ("room", LONG * 24)]


class Color(C.Structure):
    _fields_ = [("pixel", ID), ("red", C.c_ushort), ("green", C.c_ushort), ("blue", C.c_ushort), ("flags", C.c_byte), ("pad", C.c_byte)]


@C.CFUNCTYPE(INT, PTR, PTR)
def let_go(display, error):
    """Instead of Xlib's own, which would end this: a window may go while it is asked about."""
    return 0


class Display:
    """A connection to an X server, the one this runs on or name's. Its calls are attributes."""

    def __init__(self, name=None):
        self.x = C.CDLL("libX11.so.6")
        for call, (result, arguments) in X11.items():
            getattr(self.x, call).restype, getattr(self.x, call).argtypes = result, arguments
        self.x.XSetErrorHandler(let_go)
        self.id = self.x.XOpenDisplay(name and name.encode())
        if not self.id:
            raise OSError("no display")
        self.root = self.XDefaultRootWindow()

    def __getattr__(self, call):
        return lambda *arguments: getattr(self.x, call)(self.id, *arguments)

    def number(self, window, name):
        """The window's property of that name, a number, or None."""
        kind, form, count, rest, data = ID(), INT(), ID(), ID(), C.POINTER(ID)()
        self.XGetWindowProperty(window, self.XInternAtom(name.encode(), 0), 0, 1, 0, 0,
                                *map(C.byref, (kind, form, count, rest, data)))
        found = data[0] if count.value and form.value == 32 else None
        if data:
            self.x.XFree(data)
        return found

    def set_number(self, window, name, value):
        self.XChangeProperty(window, self.XInternAtom(name.encode(), 0), CARDINAL, 32, 0, C.byref(ID(value)), 1)

    def size(self, window):
        root, x, y, wide, high, border, depth = ID(), INT(), INT(), UINT(), UINT(), UINT(), UINT()
        self.XGetGeometry(window, *map(C.byref, (root, x, y, wide, high, border, depth)))
        return wide.value, high.value

    def window_of(self, process):
        """The top window of a process, or None."""
        root, parent, windows, count = ID(), ID(), C.POINTER(ID)(), UINT()
        self.XQueryTree(self.root, *map(C.byref, (root, parent, windows, count)))
        found = [window for window in windows[:count.value] if self.number(window, "_NET_WM_PID") == process]
        if windows:
            self.x.XFree(windows)
        return found[-1] if found else None


class Keys:
    """Presses keys in the window in front."""

    def __init__(self):
        self.display, self.test = Display(), C.CDLL("libXtst.so.6")
        self.test.XTestFakeKeyEvent.argtypes = [PTR, UINT, INT, ID]

    def press(self, name):
        code = self.display.XKeysymToKeycode(self.display.x.XStringToKeysym(name.encode()))
        for down in (1, 0):
            self.test.XTestFakeKeyEvent(self.display.id, code, down, 0)
        self.display.XFlush()


class Touch:
    """The touches on ffplay's window, which gamescope makes a pointer's, and those of a mouse.
    ffplay gets none of them: it would leave the full screen on two quick ones."""

    def __init__(self):
        self.display = Display()
        self.window = self.over = None
        self.wide = self.high = 1
        self.mouse = False  # whether the last of them was one's
        self.where, self.leap, self.moved = (0, 0), 0.0, None  # the pointer: at, by, when without a button
        nothing = self.display.XCreateBitmapFromData(self.display.root, b"\0", 1, 1)
        black = C.byref(Color())
        self.unseen = self.display.XCreatePixmapCursor(nothing, nothing, black, black, 0, 0)
        self.arrow = self.display.XCreateFontCursor(LEFT_POINTER)

    def fileno(self):
        return self.display.XConnectionNumber()

    def cover(self, process):
        """From now on those on this ffplay's window: a window inside it that is not seen."""
        self.window = self.display.window_of(process)
        if self.window is None:
            return
        self.measure()
        # Override redirect: for gamescope's Vulkan layer any other window in ffplay's would hide
        # it, and one that is hidden gets no HDR. Larger than any: ffplay's grows to the screen's.
        attributes = Attributes(event_mask=PRESS_MASK | RELEASE_MASK | MOTION_MASK,
                                do_not_propagate_mask=PRESS_MASK | RELEASE_MASK | MOTION_MASK,
                                cursor=self.arrow if self.mouse else self.unseen, override_redirect=1)
        self.over = self.display.XCreateWindow(self.window, 0, 0, COVER_SIZE, COVER_SIZE, 0, 0, INPUT_ONLY, None,
                                               OVERRIDE | EVENT_MASK | NO_PROPAGATE | CURSOR, C.byref(attributes))
        self.display.XMapRaised(self.over)
        self.display.XFlush()

    def measure(self):
        self.wide, self.high = (max(1, side) for side in self.display.size(self.window))

    def read(self):
        """[(PRESS, MOTION, RELEASE or HOVER, x, y)] since the last, x and y of 1."""
        touches, event = [], Event()
        while self.display.XPending():
            self.display.XNextEvent(C.byref(event))
            at = event.pointer
            if at.type == PRESS:
                self.measure()
            if at.type == MOTION and not at.state & BUTTON_1_HELD:
                if self.hovers(at):
                    touches.append((HOVER, at.x / self.wide, at.y / self.high))
            elif at.type == MOTION or at.type in (PRESS, RELEASE) and at.button == 1:
                if at.type == PRESS and self.moved is not None and at.time - self.moved <= LEAP_MS and self.leap > LEAP:
                    self.point(False)
                self.where, self.moved = (at.x, at.y), None
                touches.append((at.type, at.x / self.wide, at.y / self.high))
        return touches

    def hovers(self, at):
        """Whether this move without a button is a mouse's."""
        by = math.hypot((at.x - self.where[0]) / self.wide, (at.y - self.where[1]) / self.high)
        if not by:
            return False
        again = self.moved is not None and at.time - self.moved <= MOVES_MS
        self.where, self.leap, self.moved = (at.x, at.y), by, at.time
        if again:
            self.point(True)
        return again

    def point(self, mouse):
        """The arrow is for a mouse alone. gamescope hides it once that is still."""
        if mouse != self.mouse:
            self.mouse = mouse
            self.display.XDefineCursor(self.over, self.arrow if mouse else self.unseen)
            self.display.XFlush()

    def go(self, part):
        """Send ffplay to that part of its recording: it goes by where the right button is.
        Whether it could be told."""
        if self.window is None:
            return False
        self.measure()  # it may have grown to the screen's size only after it was covered
        x = min(self.wide - 1, max(0, round(part * self.wide)))
        for kind, button, held, mask in ((MOTION, 0, 0, MOTION_MASK), (PRESS, 3, 0, PRESS_MASK),
                                         (RELEASE, 3, BUTTON_3_HELD, RELEASE_MASK)):
            event = Event(pointer=Pointer(type=kind, display=self.display.id, window=self.window, root=self.display.root,
                                          x=x, x_root=x, state=held, button=button, same_screen=1))
            self.display.XSendEvent(self.window, 1, mask, C.byref(event))
        self.display.XFlush()
        return True


def clock(seconds):
    minutes, seconds = divmod(int(max(0, seconds)), 60)
    return f"{minutes // 60}:{minutes % 60:02d}:{seconds:02d}" if minutes >= 60 else f"{minutes}:{seconds:02d}"


def title(name):
    """When the recording was made, or its name."""
    made = NAME_RE.match(name)
    return "{}-{}-{} {}:{}:{}".format(*made.groups()) if made else os.path.splitext(name)[0][:32]


class Pen:
    """Draws the bar with cairo, in the measures of a screen 800 high and wide across."""

    def __init__(self, context, wide):
        self.c, self.wide = context, wide

    def font(self, size, bold=False):
        self.c.select_font_face(FONT, 0, int(bold))
        self.c.set_font_size(size)

    def text(self, x, y, text, size, color=WHITE, bold=False):
        """Its middle at y; where it ends."""
        self.font(size, bold)
        self.c.set_source_rgb(*color)
        self.c.move_to(x, y + size * 0.36)
        self.c.show_text(text)
        return x + self.c.text_extents(text).x_advance

    def box(self, x, y, wide, high, round_by, *color):
        c, right, low = self.c, x + wide - round_by, y + high - round_by
        c.new_path()
        for corner_x, corner_y, turn in ((right, y + round_by, -1), (right, low, 0), (x + round_by, low, 1), (x + round_by, y + round_by, 2)):
            c.arc(corner_x, corner_y, round_by, turn * math.pi / 2, (turn + 1) * math.pi / 2)
        c.close_path()
        if color:
            c.set_source_rgba(*color)
        c.fill()

    def state(self, x, y, paused):
        self.c.set_source_rgb(*WHITE)
        if paused:
            for side in (-7, 2.4):
                self.box(x + side, y - 9, 4.7, 18, 1.5)
            return
        self.c.move_to(x - 7, y - 9)
        self.c.line_to(x + 9, y)
        self.c.line_to(x - 7, y + 9)
        self.c.close_path()
        self.c.fill()

    def key(self, x, y, key):
        """A button's picture; how wide it is."""
        if key == "+":  # the cross, left and right lit
            self.box(x + 8, y - 11, 6, 22, 1.5, *DIM, 1)
            self.box(x, y - 3, 22, 6, 1.5, *GREY, 1)
            return 22
        wide = 30 if len(key) > 1 else 22
        self.box(x, y - (10 if wide > 22 else 11), wide, 20 if wide > 22 else 22, 5 if wide > 22 else 11, *GREY, 1)
        self.font(13, True)
        size = self.c.text_extents(key)
        self.c.set_source_rgb(0.05, 0.08, 0.1)
        self.c.move_to(x + wide / 2 - size.width / 2 - size.x_bearing, y - size.height / 2 - size.y_bearing)
        self.c.show_text(key)
        return wide

    def hdr(self, x, y, gradient):
        """Steam's badge, 45 wide."""
        gradient.add_color_stop_rgb(0.08, 0.506, 0.224, 0.604)
        gradient.add_color_stop_rgb(0.9, 0, 0.58, 0.635)
        self.c.set_source(gradient)
        self.box(x, y - 12, 45, 24, 4)
        self.text(x + 8.5, y, "HDR", 13, bold=True)

    def bar(self, gradient, words, name, index, count, hdr, at, length, paused):
        """The whole of it; where in its row what can be touched is: [(name, from, to)]."""
        wide, top = self.wide, HIGH - ROW
        y = top + ROW / 2 + 1
        self.box(0, top, wide, ROW, 0, 0.055, 0.078, 0.106, 0.94)
        part = min(1, max(0, at / length)) if length else 0
        self.box(0, top - TRACK, wide, TRACK, 0, *WHITE, 0.25)
        self.box(0, top - TRACK, wide * part, TRACK, 0, *BLUE, 1)
        if length:
            self.box(wide * part - ABOVE, top - TRACK / 2 - ABOVE, 2 * ABOVE, 2 * ABOVE, ABOVE, *WHITE, 1)
        self.state(36, y, paused)
        x = self.text(60, y, clock(at), 19, bold=True)
        if length:
            x = self.text(x + 8, y, f"/ {clock(length)}", 19, GREY)
        places = [("pause", 0, x + 14)]
        x = self.text(x + 28, y, title(name), 17)
        if hdr:
            self.hdr(x + 12, y, gradient(x + 12, y - 12, x + 57, y + 12))
            x += 57
        self.text(x + 13, y, f"{index + 1} / {count}", 17, GREY)
        x = wide - 28
        for place, key, word in (("close", "B", "close"), ("next", "R1", "next"), ("previous", "L1", "previous"),
                                 (None, "+", "seek"), ("pause", "A", "play" if paused else "pause")):
            self.font(16)
            end = x
            x -= self.c.text_extents(words[word]).x_advance
            self.text(x, y, words[word], 16, GREY)
            x -= 8 + (30 if len(key) > 1 else 22)
            self.key(x, y, key)
            if place:
                places.append((place, x - 9, end + 9))
            x -= 18
        return places


class Bar:
    """The bar's window. gamescope looks for one like it on its first X server only, Steam's."""

    def __init__(self):
        import cairo  # its absence leaves out the bar alone
        self.cairo = cairo
        self.display = self.steams_display()
        across, down = self.display.size(self.display.root)
        self.scale = down / HIGH
        self.wide = across / self.scale
        self.across, self.high = across, min(down, math.ceil((ROW + TRACK / 2 + ABOVE + 1) * self.scale))
        self.top = down - self.high
        looks = VisualInfo()
        if not self.display.XMatchVisualInfo(self.display.XDefaultScreen(), 32, TRUE_COLOR, C.byref(looks)):
            raise OSError("no transparent windows")
        # Override redirect: it is there to be drawn on as soon as it is mapped.
        attributes = Attributes(colormap=self.display.XCreateColormap(self.display.root, looks.visual, 0), override_redirect=1)
        self.window = self.display.XCreateWindow(
            self.display.root, 0, 0, across, down, 0, 32, INPUT_OUTPUT, looks.visual,
            BACK_PIXEL | BORDER_PIXEL | OVERRIDE | COLORMAP, C.byref(attributes))
        for name in ("GAMESCOPE_EXTERNAL_OVERLAY", "GAMESCOPE_NO_FOCUS"):
            self.display.set_number(self.window, name, 1)
        self.surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, across, self.high)
        self.pixels = (C.c_char * (self.surface.get_stride() * self.high)).from_buffer(self.surface.get_data())
        self.image = self.display.XCreateImage(looks.visual, 32, Z_PIXMAP, 0, C.cast(self.pixels, PTR), across, self.high,
                                               32, self.surface.get_stride())
        self.gc = self.display.XCreateGC(self.window, 0, None)
        self.up, self.drawn, self.places = False, None, []
        self.display.XMapRaised(self.window)

    @staticmethod
    def steams_display():
        for name in (None, *sorted(f":{name[1:]}" for name in os.listdir("/tmp/.X11-unix") if name[1:].isdigit())):
            try:
                display = Display(name)
            except OSError:
                continue
            if display.number(display.root, "GAMESCOPE_XWAYLAND_SERVER_ID") == 0:
                return display
        raise OSError("no gamescope")

    def steam_in_front(self):
        return self.display.number(self.display.root, "GAMESCOPE_FOCUSED_APP") == STEAM_APP

    def show(self, words, name, index, count, hdr, at, length, paused):
        seen = (name, index, hdr, int(at), round(at / length * self.across) if length else 0, length, paused)
        if seen != self.drawn:
            context = self.cairo.Context(self.surface)
            context.set_operator(self.cairo.OPERATOR_CLEAR)
            context.paint()
            context.set_operator(self.cairo.OPERATOR_OVER)
            context.scale(self.scale, self.scale)
            context.translate(0, -self.top / self.scale)
            self.places = Pen(context, self.wide).bar(self.cairo.LinearGradient, words, name, index, count, hdr, at, length, paused)
            self.surface.flush()
        if seen != self.drawn or not self.up:
            self.display.XPutImage(self.window, self.gc, self.image, 0, 0, 0, self.top, self.across, self.high)
            self.display.XFlush()
        self.up, self.drawn = True, seen

    def hide(self):
        if self.up:
            # Not unmapped: gamescope goes on showing what was there last.
            self.up = False
            self.display.XClearWindow(self.window)
            self.display.XFlush()

    def touched(self, x, y):
        """What is there, x and y of 1: "track", a place's name, "bar", or None for the picture."""
        x, y = x * self.wide, y * HIGH - (HIGH - ROW)
        if y < -TRACK - NEAR:
            return None
        if y < NEAR / 4:
            return "track"
        return next((name for name, start, end in self.places if start <= x < end), "bar")


def pads(listing):
    """The event devices of Steam's pads, from what the kernel lists."""
    found = []
    for block in listing.split("\n\n"):
        handlers = re.search(r"^H: Handlers=(.*)$", block, re.M)
        if PAD_ID in block and handlers:
            found += [f"/dev/input/{name}" for name in handlers[1].split() if name.startswith("event")]
    return found


class Pads:
    """Steam's pads, heard by nobody else until released."""

    def __init__(self):
        self.open = {}  # path -> fd
        self.looked = 0

    def look(self):
        if time.monotonic() - self.looked < PADS_AGAIN_SEC:
            return
        self.looked = time.monotonic()
        try:
            with open(DEVICES, encoding="utf-8", errors="replace") as listing:
                there = pads(listing.read())
        except OSError:
            return
        for path in there:
            if path in self.open:
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            except OSError:
                continue
            try:
                fcntl.ioctl(fd, EVIOCGRAB, 1)
            except OSError:
                os.close(fd)  # another has it, as the one before this may for a moment
                continue
            self.open[path] = fd

    def read(self, timeout, touch=None):
        """[(type, code, value)] within timeout, or as soon as there is a touch."""
        self.look()
        events = []
        for fd in select.select([*self.open.values(), *([touch] if touch else [])], [], [], timeout)[0]:
            if fd is touch:
                continue
            try:
                data = os.read(fd, EVENT.size * 64)
            except BlockingIOError:
                continue
            except OSError:  # unplugged
                self.open = {path: other for path, other in self.open.items() if other != fd}
                os.close(fd)
                events += [(EV_ABS, ABS_HAT0X, 0), (EV_ABS, ABS_X, 0)]  # what it held is let go of
                continue
            events += [event[2:] for event in EVENT.iter_unpack(data[:len(data) // EVENT.size * EVENT.size])]
        return events

    def release(self):
        end = time.monotonic() + RELEASE_LIMIT_SEC
        while self.held() and time.monotonic() < end:
            time.sleep(0.01)
        time.sleep(RELEASE_REST_SEC)
        for fd in self.open.values():
            os.close(fd)
        self.open = {}

    def held(self):
        for fd in self.open.values():
            down = bytearray(KEY_BYTES)
            try:
                fcntl.ioctl(fd, EVIOCGKEY, down)
            except OSError:
                continue
            if any(down):
                return True
        return False


def own_env():
    return {key: value for key, value in os.environ.items() if key not in NOT_FOR_IT}


def overlay(shown):
    """Hide the performance overlay, or have it be what its settings say again."""
    # Not from /usr/bin, where Steam starts this: mangohudctl and the overlay find each other
    # by a file "mangoapp" in the folder they run in, and by none where there is none.
    try:
        subprocess.run(["mangohudctl", "set", *(("reload_config", "1") if shown else ("no_display", "1"))],
                       cwd="/", env=own_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        pass  # it only stays as it is


class Play:
    """One recording in ffplay."""

    def __init__(self, path, at=0.0):
        # Killed with this, however this ends.
        self.process = subprocess.Popen(
            ["setpriv", "--pdeathsig", "KILL", *FFPLAY, "-ss", f"{at:.3f}", "-i", path],
            env={**own_env(), **SCREEN}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.said = collections.deque(maxlen=5)
        self.playing = threading.Event()
        self.drained = None  # since when it has nothing left to decode
        self.at, self.length, self.hdr = at, 0.0, False
        self.moved = 0.0  # when its clock last did
        self.empty = True  # nothing left to decode, or nothing yet
        self.reader = threading.Thread(target=self.listen, daemon=True)
        self.reader.start()
        threading.Thread(target=self.look_up, args=(path,), daemon=True).start()

    def look_up(self, path):
        """Its length and whether it is in HDR, for the bar: neither is waited for."""
        try:
            told = json.loads(subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=color_transfer:format=duration",
                 "-of", "json", path], env=own_env(), stdin=subprocess.DEVNULL, capture_output=True, timeout=10).stdout)
            self.hdr = told["streams"][0].get("color_transfer") == "smpte2084"
            self.length = float(told["format"]["duration"])
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, IndexError):
            pass

    def listen(self):
        rest = b""
        while data := os.read(self.process.stderr.fileno(), 4096):
            *lines, rest = re.split(rb"[\r\n]+", rest + data)
            for line in lines:
                if b"fd=" in line:
                    self.empty = bool(DRAINED_RE.search(line))
                if playing := PLAYING_RE.match(line):
                    if self.at != float(playing[1]):
                        self.at, self.moved = float(playing[1]), time.monotonic()
                    self.playing.set()
                    self.drained = (self.drained or time.monotonic()) if self.empty else None
                elif line.strip() and b"fd=" not in line and b"[Gamescope WSI]" not in line:
                    self.said.append(line.decode("utf-8", "replace").strip())
        self.process.stderr.close()

    def shown(self):
        """Whether it shows something within SHOWN_LIMIT_SEC."""
        end = time.monotonic() + SHOWN_LIMIT_SEC
        while not self.playing.wait(0.02):
            if self.process.poll() is not None or time.monotonic() > end:
                return self.playing.is_set()
        return True

    def why(self):
        self.reader.join(1)
        return self.said[-1] if self.said else "nothing was shown"

    def at_end(self):
        since = self.drained
        return since is not None and time.monotonic() - since >= DRAINED_SEC and self.at >= self.length - END_SEC

    def over(self):
        return self.process.poll() is not None

    def end(self):
        self.process.terminate()
        try:
            self.process.wait(END_LIMIT_SEC)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


class Viewer:
    def __init__(self, given, keys, controller, play=Play, touch=None, bar=None):
        self.folder, self.names, self.index = given["folder"], given["names"], given["index"]
        self.words = {**WORDS, **(given.get("words") or {})}
        self.keys, self.pads, self.play, self.touch, self.bar = keys, controller, play, touch, bar
        controller.look()  # before anything is up: a press meanwhile is for this, too
        self.at = given.get("at") or 0.0
        self.now = play(self.path(), self.at)
        self.paused = self.ended = False  # ended: paused by this, at the end
        self.since = 0.0  # when it went on from at
        self.settled = 0.0  # when ffplay's own clock counts, instead of at
        self.off = 0.0  # how far from that at was then
        self.bar_until = 0.0
        self.finger = None  # what it came down on
        self.came = 0.0, 0.0  # when, and where along the screen
        self.held = False  # paused for a finger on the track, not by a button
        self.resume = None  # when it plays on after that
        self.check = 0.0
        self.sent = 0.0, None  # when a finger on the track last sent ffplay on, and where to
        self.ways = {ABS_HAT0X: 0, ABS_X: 0}  # what each of the two says
        self.way, self.again = 0, 0.0  # left or right held, and when it counts anew

    def path(self):
        return os.path.join(self.folder, self.names[self.index])

    def run(self):
        """Until it is closed; why nothing was shown, or ""."""
        try:
            if not self.now.shown():
                return self.now.why()
            self.begun()
            hidden = 0.0
            while not self.now.over():
                if time.monotonic() - hidden >= HIDE_AGAIN_SEC:
                    overlay(False)
                    hidden = time.monotonic()
                self.show_bar()
                due = [when for when in (self.again if self.way else None, self.resume) if when]
                wait = min([0.1, *(max(0.0, when - time.monotonic()) for when in due)])
                for kind, code, value in self.pads.read(wait, self.touch):
                    if kind == EV_KEY and value == 1 and self.pressed(code):
                        return ""
                    if kind == EV_ABS:
                        self.moved(code, value)
                for touch in self.touch.read() if self.touch else ():
                    if self.touched(*touch):
                        return ""
                if self.way and time.monotonic() >= self.again:
                    self.again = time.monotonic() + REPEAT_SEC[1]
                    self.seek()
                self.mind()
                if not self.paused and self.finger != "track" and self.now.at_end():
                    # Its clock would go on, and left go back from there.
                    self.pause()
                    self.ended, self.at = True, self.now.length or self.at
            return ""
        finally:
            if self.bar:
                self.bar.hide()
            self.now.end()

    def begun(self):
        """Another recording is up."""
        if self.touch:
            self.touch.cover(self.now.process.pid)
        self.bar_until = time.monotonic() + BAR_SEC
        self.check = time.monotonic() + CHECK_SEC

    def mind(self):
        """What is due by itself."""
        now = time.monotonic()
        if self.finger == "track" and not self.paused and now - self.came[0] >= HOLD_SEC:
            self.hold()
        if self.resume and now >= self.resume:
            self.play_on()
        if now >= self.check and not self.now.empty and (now - self.now.moved < STILL_SEC) == self.paused \
                and not (self.bar and self.bar.steam_in_front()):  # it would get the key
            self.keys.press("space")
            self.check = now + CHECK_SEC

    def hold(self):
        if not self.paused and self.now.length:
            self.pause()
            self.held = True

    def play_on(self):
        """After a finger on the track, if it was playing before."""
        self.resume = None
        if self.paused:
            self.pause()

    def position(self):
        at, now = self.at, time.monotonic()
        if not self.paused and self.finger != "track":
            if now < self.settled:
                at += now - self.since
            else:
                if self.off is None:
                    self.off = at + now - self.since - self.now.at
                    if abs(self.off) > GLIDE_MOST_SEC:
                        self.off = 0.0
                at = self.now.at + self.off * max(0.0, 1 - (now - self.settled) / GLIDE_SEC)
        return max(0.0, min(at, self.now.length or at))

    def from_here(self, at):
        """It goes on from at, whatever ffplay's clock says first."""
        self.at, self.since = max(0.0, min(at, self.now.length or at)), time.monotonic()
        self.settled, self.off = self.since + SETTLED_SEC, None

    def go_to(self, at):
        """at is where ffplay was sent."""
        self.from_here(at)
        self.check = time.monotonic() + CHECK_SEC
        self.now.drained = None

    def show_bar(self):
        if not self.bar:
            return
        if (self.paused or self.finger or time.monotonic() < self.bar_until) and not self.bar.steam_in_front():
            self.bar.show(self.words, self.names[self.index], self.index, len(self.names), self.now.hdr, self.position(),
                          self.now.length, self.paused and not self.held)
        else:
            self.bar.hide()

    def touched(self, kind, x, y):
        """A finger, or a mouse, came down, moved or was lifted; True when that closes this."""
        if not self.bar:
            return False
        if kind == PRESS:
            # The touch that brings the bar up does no more than that.
            self.finger = (self.bar.touched(x, y) or "picture") if self.bar.up else "picture" if self.touch.mouse else "nothing"
            self.sent, self.came = (0.0, None), (time.monotonic(), x)
        self.bar_until = time.monotonic() + BAR_SEC
        if kind == HOVER:
            return False
        if self.finger == "track":
            self.scrub(x, kind == RELEASE)
        if kind != RELEASE:
            return False
        lifted_from, self.finger = self.finger, None
        if lifted_from == "picture" and self.touch.mouse:
            return self.pressed(BTN_A)
        if lifted_from == "picture":
            self.bar_until = 0.0
        elif lifted_from in PLACES and lifted_from == self.bar.touched(x, y):
            return self.pressed(PLACES[lifted_from])
        return False

    def send(self, at):
        return self.touch.go((at + KEYFRAMES_SEC / 2) / self.now.length)

    def scrub(self, part, last):
        if not self.now.length:
            return
        if abs(part - self.came[1]) >= DRAG_PART:
            self.hold()
        self.go_to(part * self.now.length)
        if part != self.sent[1] and (last or time.monotonic() - self.sent[0] >= SCRUB_SEC):
            self.sent = time.monotonic(), part
            self.send(part * self.now.length)
        if last and (self.held or self.ended):  # it played up to here
            self.resume = time.monotonic() + RESUME_SEC

    def pressed(self, button):
        """What a button does; True when it closes this."""
        self.bar_until = time.monotonic() + BAR_SEC
        if self.resume:
            self.play_on()
        if button == BTN_A and self.ended:
            self.step(0)
        elif button == BTN_A:
            self.pause()
        elif button in (BTN_L1, BTN_R1):
            self.step(1 if button == BTN_R1 else -1)
        return button == BTN_B

    def pause(self):
        """Or go on. Without its sound while paused: it plays a moment for each picture then."""
        self.from_here(self.position())
        for key in ("space", "m") if self.paused else ("m", "space"):
            self.keys.press(key)
        self.paused, self.ended, self.held, self.resume = not self.paused, False, False, None
        self.check = time.monotonic() + CHECK_SEC
        self.now.drained = None  # known of before

    def moved(self, axis, value):
        if axis not in self.ways:
            return
        if axis == ABS_X:
            least = STICK_BACK if self.ways[axis] else STICK_PUSHED
            value = 0 if abs(value) < least else 1 if value > 0 else -1
        self.ways[axis] = value
        way = self.ways[ABS_HAT0X] or self.ways[ABS_X]
        if way != self.way:
            self.way, self.again = way, time.monotonic() + REPEAT_SEC[0]
            self.seek()

    def seek(self):
        if self.resume:
            self.play_on()
        if self.ended and self.way > 0:
            return
        if self.way:
            self.bar_until = time.monotonic() + BAR_SEC
            self.go_to(self.position() + self.way * SEEK_SECONDS)
            if not (self.touch and 0 < self.now.length <= PLACED_SEC and self.send(self.at)):
                self.keys.press("Right" if self.way > 0 else "Left")
        if self.ended and self.way:
            self.resume = time.monotonic() + RESUME_SEC  # it played up to here

    def step(self, by):
        """To the recording before or after, or this one anew: the one shown stays, silent,
        until that is up, or for good where it cannot be."""
        if not 0 <= self.index + by < len(self.names):
            return
        if not self.paused:
            self.pause()
        self.index += by
        following = self.play(self.path())
        if not following.shown():
            following.end()
            self.index -= by
            return
        self.now.end()
        self.now, self.paused, self.ended, self.settled, self.off = following, False, False, 0.0, 0.0
        self.begun()


def ended(signum, frame):
    raise SystemExit(0)


def write_result(path, name, error, no_bar=""):
    with open(path + ".new", "w", encoding="utf-8") as handle:
        json.dump({"name": name, "error": error, "bar": no_bar}, handle)
    os.replace(path + ".new", path)


def view(path):
    with open(path, encoding="utf-8") as handle:
        given = json.load(handle)
    signal.signal(signal.SIGTERM, ended)  # Steam's Exit Game
    signal.signal(signal.SIGINT, ended)
    viewer, error, touch, bar, no_bar = None, "ended before anything was shown", None, None, ""
    controller = Pads()
    overlay(False)
    try:
        touch, bar = Touch(), Bar()
    except (ImportError, OSError, AttributeError) as problem:
        no_bar = str(problem) or type(problem).__name__
    try:
        viewer = Viewer(given, Keys(), controller, touch=touch, bar=bar)
        error = ""  # whatever ends it from here on: closed from outside is no failure
        error = viewer.run()
    except (OSError, ValueError, KeyError, IndexError) as problem:
        error = str(problem) or type(problem).__name__
    finally:
        try:
            write_result(given["result"], viewer.names[viewer.index] if viewer else "", error, no_bar)
        except OSError as problem:  # a full drive, or the plugin removed meanwhile, with its folder
            print(f"how it ended is not told: {problem}", file=sys.stderr)
        overlay(True)
        controller.release()


def check():
    """Why this system cannot, or ""."""
    try:
        for name in ("libX11.so.6", "libXtst.so.6"):
            C.CDLL(name)
        said = subprocess.run(["ffplay", "-version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired) as problem:
        return str(problem)
    major = re.search(r"^libavcodec\s+(\d+)\.", said, re.M)
    if not major or int(major[1]) < AVCODEC_MAJOR:
        return f"needs FFmpeg 9, this is {said.split(' Copyright')[0] or 'none'}"
    return "" if "--enable-libplacebo" in said and "--enable-vulkan" in said else "ffplay has no libplacebo"


def main():
    if sys.argv[1:] == ["--check"]:
        problem = check()
        if problem:
            print(problem, file=sys.stderr)
        sys.exit(UNSUPPORTED if problem else 0)
    view(sys.argv[1])


if __name__ == "__main__":
    main()
