"""Tests of zerocopy.py, the capture without copies. Run with:
python3 -m unittest tests.test_zerocopy

A test buffer stands in for the screen: a GBM buffer laid out as gamescope's
framebuffer on Deck OLED (XR30, compressed), handed over the way the plugin will.
They need this system's GPU, VAAPI and FFmpeg 8.1 or 9.0.
"""

import array
import asyncio
import contextlib
import ctypes as C
import importlib.util
import io
import itertools
import json
import marshal
import os
import pathlib
import random
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
from fractions import Fraction

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import main  # noqa: E402
import sound  # noqa: E402
import zerocopy  # noqa: E402
import tests.test_recorder as recorder  # noqa: E402

XR30 = zerocopy.fourcc("XR30")
AR30 = zerocopy.fourcc("AR30")
# gamescope's framebuffer on Deck OLED (2026-12-11): AMD tiling with DCC, 3 planes.
SCREEN_MODIFIER = 0x200000008567B03
WIDTH, HEIGHT = 1280, 800
BARS = 16
# Values in the screen's buffer (10 bits): colors within BT.709 once converted, then
# ones near and past its edge (clipped on both paths), then grays.
BAR_COLORS = [(700, 700, 700), (700, 690, 420), (520, 690, 700), (560, 690, 450), (690, 560, 700), (700, 520, 430),
              (480, 560, 700), (0, 0, 0), (1000, 1000, 1000), (900, 880, 600), (600, 880, 560), (1000, 300, 200),
              (300, 900, 250), (900, 300, 900), (560, 640, 900), (300, 300, 300)]


def words():
    """The test picture as x2rgb10 words (red in the high bits): bars above, a gray ramp below."""
    bars = [(r << 20) | (g << 10) | b for r, g, b in (BAR_COLORS[x * BARS // WIDTH] for x in range(WIDTH))]
    ramp = [(v << 20) | (v << 10) | v for v in (x * 1024 // WIDTH for x in range(WIDTH))]
    return bars * (HEIGHT // 2) + ramp * (HEIGHT - HEIGHT // 2)


def null_sink(name):
    """A PulseAudio sink no one hears; the module to unload."""
    module = subprocess.run(["pactl", "load-module", "module-null-sink", f"sink_name={name}", "rate=48000",
                             "channels=2"], capture_output=True, text=True, check=True).stdout.strip()
    limit = time.monotonic() + 5
    while name not in subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True).stdout:
        if time.monotonic() > limit:
            raise RuntimeError("no test sink")
        time.sleep(0.05)
    return module


class ScreenBuffer:
    """A GBM buffer like the screen's, filled with the test picture through GLES."""

    @staticmethod
    def declare(gbm):
        for name, res, args in [
            ("gbm_bo_create_with_modifiers2", C.c_void_p,
             [C.c_void_p, C.c_uint32, C.c_uint32, C.c_uint32, C.POINTER(C.c_uint64), C.c_uint, C.c_uint32]),
            ("gbm_bo_create", C.c_void_p, [C.c_void_p] + [C.c_uint32] * 4),
            ("gbm_bo_get_plane_count", C.c_int, [C.c_void_p]), ("gbm_bo_get_fd", C.c_int, [C.c_void_p]),
            ("gbm_bo_get_offset", C.c_uint32, [C.c_void_p, C.c_int]),
            ("gbm_bo_get_stride_for_plane", C.c_uint32, [C.c_void_p, C.c_int]),
            ("gbm_bo_get_modifier", C.c_uint64, [C.c_void_p]),
        ]:
            function = getattr(gbm, name)
            function.restype, function.argtypes = res, args

    def __init__(self, gles, modifier=SCREEN_MODIFIER):
        gbm = gles.gbm
        self.declare(gbm)
        modifiers = (C.c_uint64 * 1)(modifier)
        # GBM_BO_USE_SCANOUT | GBM_BO_USE_RENDERING
        self.bo = gbm.gbm_bo_create_with_modifiers2(gles.device, WIDTH, HEIGHT, XR30, modifiers, 1, 1 | 4)
        assert self.bo, "GBM made no buffer with the screen's modifier"
        self.gbm, self.gles = gbm, gles
        self.planes = gbm.gbm_bo_get_plane_count(self.bo)
        self.offsets = [gbm.gbm_bo_get_offset(self.bo, i) for i in range(self.planes)]
        self.pitches = [gbm.gbm_bo_get_stride_for_plane(self.bo, i) for i in range(self.planes)]
        self.modifier = gbm.gbm_bo_get_modifier(self.bo)
        self.fill(words())

    def fds(self):
        return [self.gbm.gbm_bo_get_fd(self.bo) for _ in range(self.planes)]

    def fill(self, picture):
        gles, gl = self.gles, self.gles.gl
        fds = self.fds()
        try:
            # XR30 cannot be drawn into in GLES: the same memory as AR30 can.
            image = gles.image(fds, AR30, WIDTH, HEIGHT, self.offsets, self.pitches, self.modifier)
        finally:
            for fd in fds:
                os.close(fd)
        target = gles.framebuffer(gles.texture(image))
        upload = C.c_uint()
        gl.glGenTextures(1, C.byref(upload))
        gl.glBindTexture(zerocopy.GL_TEXTURE_2D, upload)
        # GL_UNSIGNED_INT_2_10_10_10_REV keeps red in the low bits.
        swapped = [((w & 0x3FF) << 20) | (w & 0xFFC00) | ((w >> 20) & 0x3FF) | (3 << 30) for w in picture]
        data = (C.c_uint32 * len(swapped))(*swapped)
        gl.glTexImage2D(zerocopy.GL_TEXTURE_2D, 0, 0x8059, WIDTH, HEIGHT, 0, 0x1908, 0x8368, data)  # RGB10_A2
        for name in (0x2801, 0x2800):
            gl.glTexParameteri(zerocopy.GL_TEXTURE_2D, name, 0x2600)
        copy = gles.program(zerocopy.VERTEX, """#version 300 es
precision highp float;
uniform sampler2D src;
out vec4 frag;
void main() { frag = texelFetch(src, ivec2(gl_FragCoord.xy), 0); }
""")
        gl.glUseProgram(copy)
        gl.glBindFramebuffer(zerocopy.GL_FRAMEBUFFER, target)
        gl.glViewport(0, 0, WIDTH, HEIGHT)
        gl.glDrawArrays(4, 0, 3)
        gl.glFinish()


def reply_for(screen, fb_id=7):
    """(main.PLANE_REPLY's fields from the fb id on, fds) for the screen's buffer."""
    pad = [0] * (4 - screen.planes)
    return ((fb_id, WIDTH, HEIGHT, XR30, screen.modifier, screen.planes, *screen.offsets, *pad, *screen.pitches, *pad),
            screen.fds())


def fd_path(handle):
    """A path to an open file, for the Encoder to write it (an unnamed temporary one)."""
    return f"/proc/self/fd/{handle.fileno()}"


def record(screen, shader="", frames=30, kbps=50000, fps=60, sig=signal.SIGINT):
    """Run zerocopy.py --planes on a screen that shows this ScreenBuffer, until it has encoded that many
    frames: (exit code, Matroska, stderr). shader: the plugin's for an HDR game, which it then shows."""
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)

    def grab_planes():
        fields, fds = reply_for(screen)
        return main.PLANES_COUNT.pack(1) + main.PLANE_REPLY.pack(GAME, CRTC, *fields), fds
    hook = main.shader_memfd(shader) if shader else None
    child = "fake_hdr_main" if shader else "fake_planes_main"
    errors, enough = [], threading.Event()

    def read():
        for line in process.stderr:
            errors.append(line)
            count = main.PROGRESS_FRAME_RE.match(line.strip())
            if count and int(count.group(1)) >= frames:
                enough.set()
        enough.set()
    with tempfile.TemporaryDirectory() as folder:
        video = os.path.join(folder, "video.mkv")
        command = main.zerocopy_planes_cmd(video, theirs.fileno(), "/dev/null", kbps, fps, zerocopy.RENDER_NODE,
                                           [("game-hdr", hook, zerocopy.IN_PQ)] if shader else [], bool(shader))
        process = subprocess.Popen(
            [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r}); import tests.test_zerocopy as t; t.{child}()",
             *command[len(main.ZEROCOPY_RUN):]],
            stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, pass_fds=(theirs.fileno(), *([hook] if shader else [])))
        theirs.close()
        if shader:
            os.close(hook)
        plugin = threading.Thread(target=main.serve_screen, args=(ours, grab_planes), daemon=True)
        plugin.start()
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        enough.wait(20)
        if process.poll() is None:
            process.send_signal(sig)
        code = process.wait(10)
        reader.join(5)
        plugin.join(5)
        process.stderr.close()
        output = pathlib.Path(video).read_bytes() if os.path.exists(video) else b""
    return code, output, "".join(errors)


def decoded_rgb(video, index=10):
    """Frame index of a Matroska file's H.264 as full-range RGB24 bytes."""
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "matroska", "-i", "-", "-vf",
         f"select=eq(n\\,{index}),scale=in_range=tv:in_color_matrix=bt709:out_range=pc,format=rgb24",
         "-frames:v", "1", "-f", "rawvideo", "-"], input=video, capture_output=True, check=True).stdout


def decoded_pq(video, index=10):
    """Frame index of a Matroska file's HDR10: pixel(x, y) gives its R, G and B as PQ, 0 to 1,
    worked out here with BT.2020's matrix."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "matroska", "-i", "-", "-vf", f"select=eq(n\\,{index})", "-frames:v", "1",
         "-pix_fmt", "yuv420p10le", "-f", "rawvideo", "-"], input=video, capture_output=True, check=True).stdout
    values = struct.unpack(f"<{len(raw) // 2}H", raw)

    def pixel(x, y):
        chroma = WIDTH * HEIGHT + y // 2 * (WIDTH // 2) + x // 2
        luma = (values[y * WIDTH + x] - 64) / 876
        blue = luma + (values[chroma] - 512) / 896 * 1.8814
        red = luma + (values[chroma + WIDTH * HEIGHT // 4] - 512) / 896 * 1.4746
        return red, (luma - 0.2627 * red - 0.0593 * blue) / 0.678, blue
    return pixel


def bar_colors(rgb, row=HEIGHT // 4):
    width = WIDTH // BARS
    return [tuple(rgb[(row * WIDTH + bar * width + width // 2) * 3:][:3]) for bar in range(BARS)]


def pq(nits):
    """ST 2084, worked out here: nits as 0 to 1."""
    y = (nits / 10000) ** (2610 / 16384)
    return ((3424 / 4096 + 2413 / 128 * y) / (1 + 2392 / 128 * y)) ** (2523 / 32)


def light(e):
    """And back: the nits of a PQ value."""
    p = max(e, 0) ** (32 / 2523)
    return 10000 * (max(p - 3424 / 4096, 0) / (2413 / 128 - 2392 / 128 * p)) ** (16384 / 2610)


def rolled_off(nits, peak, white, kept=False):
    """BT.2390's curve from peak nits to white; kept: beginning at 203 nits, as far as its knee offset may go."""
    top, e = pq(peak), pq(min(nits, peak)) / pq(peak)
    target = pq(white) / top
    knee = max(2 * target - 1, min(1.5 * target - 0.5, pq(203) / top)) if kept else 1.5 * target - 0.5
    if e > knee:
        t = (e - knee) / (1 - knee)
        e = (2 * t ** 3 - 3 * t ** 2 + 1) * knee + (t ** 3 - 2 * t ** 2 + t) * (1 - knee) + (3 * t ** 2 - 2 * t ** 3) * target
    return light(e * top)


def converted(shader, colors, in_mode=zerocopy.IN_PQ):
    """What a shader makes of colors (R, G, B, 0 to 1, as the screen's 10 bits), as 8 bits each:
    drawn as zerocopy.py draws every picture (color_shader), without a video's encoding."""
    width, around = 16 * len(colors), zerocopy.color_shader
    planes = b"".join(struct.pack(f"<{width}H", *(round(color[channel] * 1023) for color in colors for _ in range(16))) * 16
                      for channel in (1, 2, 0))
    with tempfile.TemporaryDirectory() as folder:
        picture, target = os.path.join(folder, "in.mkv"), os.path.join(folder, "out.png")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pixel_format", "gbrp10le", "-video_size", f"{width}x16",
                        "-i", "-", "-c:v", "ffv1", picture], input=planes, check=True)
        with unittest.mock.patch.object(zerocopy, "color_shader", lambda hook, _: around(hook, in_mode)):
            zerocopy.convert_picture(picture, (width, 16), target, shader)
        rgb = subprocess.run(["ffmpeg", "-v", "error", "-i", target, "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
                             capture_output=True, check=True).stdout
    return [tuple(rgb[(8 * width + 16 * n + 8) * 3:][:3]) for n in range(len(colors))]


class Colors(unittest.TestCase):
    """The shaders main.py writes, as every recording without copies draws them."""

    def near(self, color, wanted, within, what=None):
        self.assertLessEqual(max(abs(a - b) for a, b in zip(color, wanted)), within, (what, color, wanted))

    def near_or_as_dark(self, color, wanted, within):
        """near, or for a channel further off, no more than 0.3 % of white in light: next to
        black gamma 2.2 makes ten steps and more of what the screen's 10 bits round off and
        shaders' pow() is out by (0 as 15 in a recording of 2026-12-11)."""
        for got, value in zip(color, wanted):
            if abs(got - value) > within:
                self.assertLessEqual(abs((got / 255) ** 2.2 - (value / 255) ** 2.2), 0.003, (color, wanted))

    def test_colors_are_as_worked_out_here(self):
        """The test picture's colors through each shader, in and out of BT.709, against the same
        steps in Python: into BT.709 by whose matrix it is, then the curve on the brightest."""
        peak, white = 1000, main.hdr_white_nits(1000, 300)
        panel = main.panel_gamut_matrix(((0.6797, 0.3193), (0.2373, 0.7227), (0.1377, 0.0498)), (0.3125, 0.3291))
        to_709 = main.matrix_product(main.matrix_inverse(main.xyz_from_rgb(main.SRGB_PRIMARIES, main.D65_WHITE)),
                                     main.xyz_from_rgb(main.BT2020_PRIMARIES, main.D65_WHITE))
        colors = [tuple(value / 1023 for value in color) for color in BAR_COLORS]
        for kept in (False, True):
            knee = main.KEPT_HIGHLIGHTS_KNEE if kept else None
            for name, shader, in_mode, nits_of, matrix in (
                    ("deck", main.deck_shader(peak, white, panel_nits=1000, knee_nits=knee), zerocopy.IN_GAMMA22, lambda value: 1000 * value ** 2.2, to_709),
                    ("deck, its own", main.deck_shader(peak, white, panel_nits=1000, gamut=panel, knee_nits=knee), zerocopy.IN_NONE,
                     lambda value: 1000 * value ** 2.2, panel),
                    ("external", main.pq_shader(white, peak_nits=peak, knee_nits=knee), zerocopy.IN_PQ, light, to_709)):
                for color, got in zip(colors, converted(shader, colors, in_mode)):
                    nits = [nits_of(value) for value in color]
                    nits = [min(max(sum(row[k] * nits[k] for k in range(3)), 0), peak) for row in matrix]
                    by = rolled_off(max(nits), peak, white, kept) / max(nits) if max(nits) else 0
                    self.near(got, [255 * min(value * by / white, 1) ** (1 / 2.2) for value in nits], 1.5, (name, kept, color))

    def test_external_hdr_matches_gamescope(self):
        """PQ gray in nits comes out as gamma 2.2 with a 480-nit white, like gamescope's SDR."""
        for nits, expected in ((10, 44), (100, 125), (203, 173), (400, 234), (1000, 255)):
            value = round(pq(nits) * 255) / 255
            # within the 8-bit PQ input steps
            self.assertLessEqual(abs(converted(main.pq_shader(480), [(value,) * 3])[0][1] - expected), 4, nits)

    def test_narrow_gamut_sdr_on_hdr_restores_colors(self):
        """SDR colors as gamescope sends them on an HDR output to a narrow display at vibrancy 0
        (the game's RGB as the display's own primaries, in BT.2020 PQ): the gamut matrix brings
        the game's colors back; without it they come out paler (green 255 as about 123, 220, 0)."""
        edid = recorder.narrow_edid()
        gamut = main.sdr_gamut_matrix(main.edid_primaries(edid), main.edid_white(edid))
        forward = main.matrix_inverse(gamut)
        colors = [(0, 255, 0), (255, 0, 0), (0, 0, 255), (255, 160, 32), (128, 128, 128), (40, 200, 220)]
        sent = []
        for color in colors:
            linear = [(value / 255) ** 2.2 * 203 for value in color]
            sent.append([pq(max(sum(row[k] * linear[k] for k in range(3)), 0)) for row in forward])
        for color, got in zip(colors, converted(main.pq_shader(203.0, gamut=gamut), sent, zerocopy.IN_NONE)):
            self.near_or_as_dark(got, color, 6)
        self.assertGreater(converted(main.pq_shader(203.0), sent)[0][0], 60)

    def test_sdr_lut_top_is_undone(self):
        """SDR on an HDR output through gamescope's color LUTs as it builds them
        (gamescope_sdr_pq): its brightest values squeezed under the white (255 as
        about 241 at 202.6 nits, as recorded) come back with the shader's lut_top."""
        white, edid = 202.64, recorder.narrow_edid()
        gamut = main.sdr_gamut_matrix(main.edid_primaries(edid), main.edid_white(edid))
        forward = main.matrix_inverse(gamut)
        colors = [(236, 236, 236), (240, 240, 240), (246, 246, 246), (250, 250, 250), (255, 255, 255),
                  (0, 255, 0), (255, 0, 0), (0, 0, 255), (255, 255, 0), (200, 200, 200), (0, 191, 0)]
        sent = [recorder.gamescope_sdr_pq(color, white, forward) for color in colors]
        squeezed, fixed = (converted(main.pq_shader(white, gamut=gamut, lut_top=top), sent, zerocopy.IN_NONE)
                           for top in (None, main.sdr_lut_top(white)))
        self.assertLessEqual(squeezed[4][1], 243, squeezed[4])
        for color, got in zip(colors, fixed):
            # The squeezed cell holds about five 10-bit steps from 236 to 255 here, so
            # the capture's rounding comes back about 3.5 times as large up there.
            self.near_or_as_dark(got, color, 8)
        self.assertGreaterEqual(min(fixed[4]), 250, fixed[4])

    def test_external_hdr_game_rolls_off_highlights(self):
        """External HDR10 with the brightness settings: white at 1.5 x paper white, rolled off to the peak."""
        shader = main.pq_shader(main.hdr_white_nits(1000, 203), peak_nits=1000)
        grays = [color[1] for color in converted(shader, [(round(pq(nits) * 255) / 255,) * 3 for nits in (100, 203, 400, 600, 1000)])]
        self.assertEqual(grays, sorted(grays))
        # 203 nits near 84 % (214), within the 8-bit PQ input steps; 1000 at white.
        self.assertLessEqual(abs(grays[1] - 214), 6)
        self.assertGreaterEqual(grays[-1], 250)
        self.assertGreater(grays[-1], grays[-2])

    def test_deck_hdr_rolls_off_highlights(self):
        """Gamma 2.2 up to 1000 nits: white at 1.5 x paper white, highlights rolled off to the peak, hue kept."""
        def convert(peak, paper_white, *colors):
            sent = [tuple(round((nits / 1000) ** (1 / 2.2) * 255) / 255 for nits in color) for color in colors]
            return converted(main.deck_shader(peak, main.hdr_white_nits(peak, paper_white)), sent, zerocopy.IN_GAMMA22)

        def grays(peak, paper_white, *levels):
            return [color[1] for color in convert(peak, paper_white, *((nits,) * 3 for nits in levels))]
        # The defaults: peak 1000, paper white 203, so white at 304.5 nits.
        # Gamma 2.2 below the knee (~160 nits), measured 2026-11-21 with a 300-nit white.
        for got, expected in zip(grays(1000, main.DEFAULT_PAPER_WHITE, 10, 50, 100, 150), (52, 110, 153, 185)):
            self.assertLessEqual(abs(got - expected), 3, expected)
        # Above it brighter still comes out brighter, up to white at 1000 nits.
        highs = grays(1000, main.DEFAULT_PAPER_WHITE, 400, 600, 1000)
        self.assertEqual(highs, sorted(highs))
        self.assertGreaterEqual(highs[-1], 250)
        # Orange at 900 nits stays orange; clipping per channel made it yellow (224).
        (red, green, _), = convert(1000, main.DEFAULT_PAPER_WHITE, (900, 400, 0))
        self.assertGreaterEqual(red, 250)
        self.assertLess(green, 185)
        # A game set to a 600-nit peak: 600 already reaches white, brighter is cut there.
        below, at_peak, above = grays(600, 203, 400, 600, 1000)
        self.assertGreaterEqual(at_peak, 252)
        self.assertLess(below, at_peak)
        self.assertEqual(above, at_peak)
        # A brighter paper white records the same gray darker.
        self.assertLess(grays(1000, 300, 100)[0], 140)


class Basics(unittest.TestCase):
    def test_to_709_is_mains_matrix(self):
        expected = main.matrix_product(main.matrix_inverse(main.xyz_from_rgb(main.SRGB_PRIMARIES, main.D65_WHITE)),
                                       main.xyz_from_rgb(main.BT2020_PRIMARIES, main.D65_WHITE))
        for row, want in zip(zerocopy.TO_709, expected):
            for value, wanted in zip(row, want):
                self.assertAlmostEqual(value, wanted, places=9)

    def test_this_ffmpeg_is_known(self):
        self.assertEqual(zerocopy.check(), "")

    def test_the_installed_ffmpeg_of_those_known_is_opened(self):
        def libraries(installed):
            def cdll(name):
                if name not in installed:
                    raise OSError(f"{name}: cannot open shared object file")
                return name
            return unittest.mock.patch.object(zerocopy.C, "CDLL", cdll)

        nine = ("libavutil.so.61", "libavcodec.so.63", "libavformat.so.63")
        eight = ("libavutil.so.60", "libavcodec.so.62", "libavformat.so.62")
        for installed, opened in ((nine, nine), (eight, eight),
                                  # Only a whole set: not 9.0's libavutil with 8.1's libavcodec
                                  (("libavutil.so.61", "libavcodec.so.62", "libavutil.so.60", "libavformat.so.62"),
                                   eight),
                                  # nor 9.0's libavformat with 8.1's others
                                  (("libavformat.so.63", *eight), eight)):
            with self.subTest(installed), libraries(installed):
                self.assertEqual(zerocopy.open_ffmpeg(), opened)
        with libraries(("libavutil.so.61", "libavcodec.so.63", "libavformat.so.62")):
            self.assertRaises(OSError, zerocopy.open_ffmpeg)
        with libraries(("libavutil.so.62", "libavcodec.so.64", "libavformat.so.64")):
            self.assertRaises(OSError, zerocopy.open_ffmpeg)
            self.assertTrue(zerocopy.check().startswith("no FFmpeg libraries of libavcodec 63, 62 ("))

    def test_an_ffmpeg_of_another_major_is_not_used(self):
        with unittest.mock.patch.object(zerocopy.AV, "majors", lambda self: (64, 62, 64)):
            self.assertEqual(zerocopy.check(), "FFmpeg is libavcodec 64, libavutil 62, libavformat 64")

    def test_reply_layout(self):
        self.assertEqual(zerocopy.PLANE_REPLY.size, 4 * 6 + 8 + 4 + 16 + 16)

    def test_what_is_said_on_the_socket_is_zerocopys(self):
        self.assertEqual(main.PLANES_REQUEST, zerocopy.PLANES_REQUEST)
        self.assertEqual(main.PLANES_TOLD, {zerocopy.COMPOSITED: True, zerocopy.APART: False})
        self.assertEqual(main.PLANES_SCREEN_CHANGED, zerocopy.SCREEN_CHANGED)
        self.assertEqual(main.SCREEN_MODE.format, zerocopy.SCREEN_MODE.format)
        self.assertEqual(main.PLANES_COUNT.format, zerocopy.PLANES_COUNT.format)
        self.assertEqual(main.PLANE_REPLY.format, zerocopy.PLANE_REPLY.format)

    def test_only_a_definite_check_is_kept(self):
        answers = []

        async def run_user(command, timeout=10):
            return answers.pop(0)

        original = main.run_user, main._zerocopy_ok
        main.run_user = run_user
        try:
            # A timeout (-1) or crash says nothing of FFmpeg: asked again next time.
            main._zerocopy_ok = None
            answers[:] = [(-1, ""), (1, "Traceback"), (0, "")]
            with self.assertLogs(main.log, "WARNING"):
                self.assertFalse(asyncio.run(main.zerocopy_supported()))
                self.assertFalse(asyncio.run(main.zerocopy_supported()))
            self.assertTrue(asyncio.run(main.zerocopy_supported()))
            self.assertTrue(asyncio.run(main.zerocopy_supported()))  # kept: nothing left to answer
            main._zerocopy_ok = None
            answers[:] = [(main.ZEROCOPY_UNSUPPORTED, "FFmpeg is libavcodec 63")]
            with self.assertLogs(main.log, "WARNING"):
                self.assertFalse(asyncio.run(main.zerocopy_supported()))
            self.assertFalse(asyncio.run(main.zerocopy_supported()))
            self.assertEqual(main.ZEROCOPY_UNSUPPORTED, zerocopy.EXIT_UNSUPPORTED)
        finally:
            main.run_user, main._zerocopy_ok = original

    def test_the_check_tells_of_the_sound_apart(self):
        """Without sound.py's needs the video is still recorded without copies."""
        def checked(command):
            async def run_user(_command, timeout=10):
                done = subprocess.run(command, capture_output=True, text=True)
                return done.returncode, done.stdout + done.stderr
            with (unittest.mock.patch.object(main, "run_user", run_user),
                  unittest.mock.patch.object(main, "_zerocopy_ok", None),
                  unittest.mock.patch.object(main, "_zerocopy_sound_ok", None)):
                return asyncio.run(main.zerocopy_supported()), main._zerocopy_sound_ok

        self.assertEqual(checked([*main.ZEROCOPY_RUN, "--check"]), (True, True))
        # As a script, isolated: it does not find sound.py.
        with self.assertLogs(main.log, "WARNING") as logs:
            self.assertEqual(checked([main.ZEROCOPY_PYTHON, "-I", main.ZEROCOPY_SCRIPT, "--check"]), (True, False))
        self.assertIn("the sound is recorded by ffmpeg: ModuleNotFoundError", logs.output[0])

    def test_sound_arguments(self):
        with unittest.mock.patch.object(main, "state", main.State()):
            main.state.prefs.update(audio_codec="opus", audio_kbps=256)
            # What a microphone turned on later is recorded with (switch_mic).
            self.assertEqual(main.sound_args("/x", "", "", True), ["--mic-mono", "--audio-codec", "opus", "--audio-kbps", "256"])
            self.assertEqual(main.sound_args("/x", "out", "", False),
                             ["--sound", "out.monitor", "/x/audio.mka", "--audio-codec", "opus", "--audio-kbps", "256"])
            self.assertEqual(main.sound_args("/x", "out", "in", True)[3:7], ["--mic", "in", "/x/mic.mka", "--mic-mono"])
            self.assertNotIn("--mic-mono", main.sound_args("/x", "", "in", False))

    @unittest.skipIf(os.geteuid() == 0, "root gets the handles")
    def test_grabber_reads_the_screen_without_root(self):
        card = main.display_devices()[0]
        if not os.path.exists(card):
            self.skipTest("no KMS device")
        grabber = main.ScreenGrabber(card)
        try:
            shown = []
            for plane_id in grabber.planes():
                plane = grabber.drm.drmModeGetPlane(grabber.fd, plane_id)
                shown.append(plane.contents.fb_id)
                grabber.drm.drmModeFreePlane(plane)
            fb_id = next(filter(None, shown), None)
            if fb_id is None:
                self.skipTest("nothing on screen")
            info = grabber.drm.drmModeGetFB2(grabber.fd, fb_id)
            fb = info.contents
            self.assertEqual(fb.fb_id, fb_id)
            self.assertTrue(fb.width and fb.height)
            self.assertIn(fb.pixel_format.to_bytes(4, "little")[:2], (b"AR", b"XR", b"AB", b"XB"))
            grabber.drm.drmModeFreeFB2(info)
            # Without root the framebuffer comes with no handles: nothing to hand on.
            self.assertIsNone(grabber.export(fb_id))
            self.assertEqual(grabber.grab_planes(), (main.PLANES_COUNT.pack(0), []))
        finally:
            grabber.close()

    def test_display_reads_the_screens_planes(self):
        card = main.display_devices()[0]
        if not os.path.exists(card):
            self.skipTest("no KMS device")
        try:
            display = zerocopy.Display(card)
        except RuntimeError as error:
            self.skipTest(str(error))
        try:
            self.assertTrue(display.size[0] >= 640 and display.size[1] >= 360, display.size)
            lit = display.lit()
            game = display.game(lit)
            place = display.place(game)
            self.assertTrue(place.primary and not place.skip)
            # On the screen, the right way round: Deck's panel is portrait.
            self.assertGreater(place.dst[2], place.dst[3])
            width, height, format_, _ = display.shape(lit[game])
            self.assertTrue(width >= place.src[2] and height >= place.src[3])
            self.assertIn(format_.to_bytes(4, "little")[:2], (b"AR", b"XR", b"AB", b"XB"))
            display.wait()
            begun = time.monotonic()
            for _ in range(10):
                display.wait()
            self.assertTrue(0.03 < time.monotonic() - begun < 0.5)  # 20 to 330 Hz
            # Just after a sleep the screen has no mode for a moment.
            display.read_mode = lambda: (0, 0)
            for _ in range(2):
                self.assertFalse(display.same_size())
                self.assertFalse(display.find())
            del display.read_mode
            self.assertTrue(display.find() and display.same_size() and all(display.size))
            # The plane goes off right after it was seen: nothing is found, or what was.
            real, seen = display.shown, []

            def shown(plane):
                seen.append(plane)
                return real(plane) if seen.count(plane) == 1 else (0, 0)
            display.shown = shown
            self.assertTrue(display.find())
            self.assertFalse(display.find())
            del display.shown
        finally:
            display.close()

    def test_planes_that_do_not_say_what_they_hold_are_not_read(self):
        """Another maker's driver, or a kernel without AMD's color properties: gamescope's
        HDR picture would be taken for SDR, so PipeWire records instead."""
        card = main.display_devices()[0]
        if not os.path.exists(card):
            self.skipTest("no KMS device")
        try:
            zerocopy.Display(card).close()
        except RuntimeError as error:
            self.skipTest(str(error))
        real = zerocopy.Display.properties
        for missing in zerocopy.COLOR_PROPS:
            def properties(display, plane, strict=False, kind=zerocopy.OBJECT_PLANE, missing=missing):
                return {name: value for name, value in real(display, plane, strict, kind).items() if name != missing}
            with (self.subTest(missing), unittest.mock.patch.object(zerocopy.Display, "properties", properties),
                  self.assertRaisesRegex(RuntimeError, "does not tell what its planes hold")):
                zerocopy.Display(card)

    def test_hdr_output_is_told_by_the_connectors_metadata(self):
        """PQ in HDR_OUTPUT_METADATA, as an external display with HDR on has; none on Deck's panel.
        Kept as it was while the connector cannot be read or no longer shows the screen."""
        card = main.display_devices()[0]
        if not os.path.exists(card):
            self.skipTest("no KMS device")
        try:
            display = zerocopy.Display(card)
        except RuntimeError as error:
            self.skipTest(str(error))
        try:
            self.assertIsNotNone(display.connector)
            self.assertFalse(display.output_changed())
            real, blobs = display.properties, {}
            connector = {}  # what the connector says, or None for a look that fails

            def properties(obj, strict=False, kind=zerocopy.OBJECT_PLANE):
                if kind != zerocopy.OBJECT_CONNECTOR:
                    return real(obj, strict, kind)
                return {} if connector["blob"] is None else {"CRTC_ID": connector["crtc"],
                                                             "HDR_OUTPUT_METADATA": connector["blob"]}

            def blob(fd, blob_id):
                if blob_id not in blobs:
                    return None  # the driver did not give it
                data = C.create_string_buffer(bytes([0, 0, 0, 0, blobs[blob_id], 0]) + bytes(24))
                kept.append(data)
                return C.pointer(zerocopy.DrmBlob(blob_id, len(data), C.cast(data, C.c_void_p)))
            kept, freed = [], []
            display.properties, display.drm.drmModeGetPropertyBlob = properties, blob
            display.drm.drmModeFreePropertyBlob = freed.append
            blobs.update({162: zerocopy.EOTF_PQ, 168: 0})  # as gamescope sent them (2026-12-17)
            crtc = display.crtc
            for blob_id, on, hdr, changed in (
                    (168, crtc, False, False), (162, crtc, True, True), (162, crtc, True, False),
                    (None, crtc, True, False),  # a look that failed
                    (0, 0, True, False),        # unplugged: cleared, and on no CRTC
                    (170, crtc, True, False),   # a blob that could not be read...
                    (168, crtc, False, True), (0, crtc, False, False)):
                connector.update(blob=blob_id, crtc=on)
                self.assertEqual(display.output_changed(), changed, connector)
                self.assertEqual(display.output_hdr, hdr, connector)
            blobs[170] = zerocopy.EOTF_PQ  # ...is read again at the next look
            connector.update(blob=170, crtc=crtc)
            self.assertTrue(display.output_changed())
            self.assertEqual(len(freed), 4)  # each blob read once it is another
        finally:
            display.close()

    def test_properties_that_cannot_be_read_are_not_a_drivers_lack(self):
        """A look at the planes that fails says so, and is not kept as a driver without the colors."""
        card = main.display_devices()[0]
        if not os.path.exists(card):
            self.skipTest("no KMS device")
        try:
            zerocopy.Display(card).close()
        except RuntimeError as error:
            self.skipTest(str(error))
        real = zerocopy.Display.properties

        def properties(display, plane, strict=False, kind=zerocopy.OBJECT_PLANE):
            if strict:
                raise RuntimeError("the planes' properties could not be read: Device or resource busy")
            return real(display, plane, kind=kind)
        with (unittest.mock.patch.object(zerocopy.Display, "properties", properties),
              self.assertRaisesRegex(RuntimeError, "could not be read") as raised):
            zerocopy.Display(card)
        self.assertFalse(any(words in str(raised.exception) for words in main.PLANES_DRIVER_ERRORS))
        display = zerocopy.Display(card)
        try:
            game = display.game(display.lit())
            self.assertEqual(display.properties(game, strict=True), real(display, game))
            display.drm.drmModeObjectGetProperties = lambda *_: None
            self.assertEqual(display.properties(game), {})
            with self.assertRaisesRegex(RuntimeError, "could not be read"):
                display.properties(game, strict=True)
        finally:
            display.close()

    def test_turned_places(self):
        # Deck's 800x1280 panel: what is at the top left of the picture is at its top right.
        self.assertEqual(zerocopy.turned_place((0, 0, 800, 1280), (800, 1280), zerocopy.ROTATE_270), (0, 0, 1280, 800))
        self.assertEqual(zerocopy.turned_place((770, 10, 30, 40), (800, 1280), zerocopy.ROTATE_270), (10, 0, 40, 30))
        self.assertEqual(zerocopy.turned_place((0, 1230, 30, 40), (800, 1280), zerocopy.ROTATE_90), (10, 0, 40, 30))
        self.assertEqual(zerocopy.turned_place((10, 20, 30, 40), (1280, 800), zerocopy.ROTATE_180), (1240, 740, 30, 40))
        self.assertEqual(zerocopy.turned_place((10, 20, 30, 40), (1280, 800), 1), (10, 20, 30, 40))

    def test_server_says_none_when_drm_fails(self):
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)

        def failing():
            raise OSError(13, "permission denied")

        server = threading.Thread(target=main.serve_screen, args=(theirs, failing), daemon=True)
        with self.assertLogs(main.log, "WARNING"):
            server.start()
            ours.send(zerocopy.PLANES_REQUEST)
            message, fds, _, _ = socket.recv_fds(ours, 65536, 4)
        self.assertEqual(message, zerocopy.PLANES_COUNT.pack(0))
        self.assertEqual(fds, [])
        ours.close()
        server.join(5)
        self.assertFalse(server.is_alive())

    def test_in_mode_is_by_what_the_screen_holds(self):
        self.assertEqual(main.zerocopy_in_mode("deck", False), zerocopy.IN_GAMMA22)
        self.assertEqual(main.zerocopy_in_mode("external", False), zerocopy.IN_PQ)
        self.assertEqual(main.zerocopy_in_mode("external_sdr", False), zerocopy.IN_PQ)
        # A narrow display's SDR stays in BT.2020 for the shader's matrix.
        self.assertEqual(main.zerocopy_in_mode("external_sdr", True), zerocopy.IN_NONE)
        # Deck OLED's panel primaries are left to the shader too.
        self.assertEqual(main.zerocopy_in_mode("deck", True), zerocopy.IN_NONE)

    def test_it_starts_from_its_bytecode(self):
        """The plugin's command reads zerocopy.py's bytecode beside it while that is this
        source's, and the source otherwise. Its arguments, words and exit code are as a
        script's."""
        with tempfile.TemporaryDirectory() as folder:
            script = os.path.join(folder, "zerocopy.py")
            text = "import sys\ndef main():\n    print({!r}, *sys.argv)\n    sys.exit(3)\n"
            with open(script, "w") as file:
                file.write(text.format("source"))
            compiled = importlib.util.cache_from_source(script)
            os.mkdir(os.path.dirname(compiled))
            with open(script, "rb") as file, open(compiled, "wb") as out:  # as build.bytecode's: checked by hash
                out.write(importlib.util.MAGIC_NUMBER + (0b11).to_bytes(4, "little")
                          + importlib.util.source_hash(file.read())
                          + marshal.dumps(compile(text.format("bytecode"), script, "exec")))

            def started():
                done = subprocess.run([*main.ZEROCOPY_RUN[:-1], script, "--fps", "60"], capture_output=True, text=True)
                return done.returncode, done.stdout
            self.assertEqual(started(), (3, f"bytecode {script} --fps 60\n"))
            with open(script, "a") as file:
                file.write("# another version\n")
            self.assertEqual(started(), (3, f"source {script} --fps 60\n"))
        for args in (["--check"], ["--nonsense"], ["--socket-fd", "9"]):
            ours, as_script = (subprocess.run([*command, *args], capture_output=True, text=True) for command in
                               (main.ZEROCOPY_RUN, [main.ZEROCOPY_PYTHON, main.ZEROCOPY_SCRIPT]))  # finds sound.py too
            self.assertEqual((ours.returncode, ours.stdout, ours.stderr),
                             (as_script.returncode, as_script.stdout, as_script.stderr))

    def test_commands(self):
        self.assertTrue(os.path.samefile(main.ZEROCOPY_SCRIPT, ROOT / "zerocopy.py"))
        command = main.zerocopy_pw_cmd("/x/video.mkv", 1920, 1080, 24000, 30, "/dev/dri/renderD129")
        self.assertEqual(command[:len(main.ZEROCOPY_RUN)], main.ZEROCOPY_RUN)
        for flag, value in (("--output", "/x/video.mkv"), ("--pipewire", "1920x1080"), ("--kbps", "24000"), ("--fps", "30"),
                            ("--render-node", "/dev/dri/renderD129")):
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertNotIn("--socket-fd", command)
        command = main.zerocopy_planes_cmd("/x/video.mkv", 5, "/dev/dri/card1", 24000, 30, "/dev/dri/renderD129")
        self.assertEqual(command[:len(main.ZEROCOPY_RUN)], main.ZEROCOPY_RUN)
        for flag, value in (("--output", "/x/video.mkv"), ("--socket-fd", "5"), ("--planes", "/dev/dri/card1"), ("--kbps", "24000"), ("--fps", "30"),
                            ("--render-node", "/dev/dri/renderD129")):
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertFalse({"--hook", "--hdr", "--size"} & set(command))
        command = main.zerocopy_planes_cmd("/x/video.mkv", 5, "/dev/dri/card0", 1000, 60, "/dev/dri/renderD128",
                                           size=(1152, 720))
        self.assertEqual(command[command.index("--size") + 1], "1152x720")
        command = main.zerocopy_planes_cmd("/x/video.mkv", 5, "/dev/dri/card1", 24000, 30, "/dev/dri/renderD129",
                                           [("game-hdr", 7, zerocopy.IN_PQ), ("screen-hdr", 6, zerocopy.IN_GAMMA22)], True)
        self.assertEqual(command[-9:], ["--hook", "game-hdr", "7", "2", "--hook", "screen-hdr", "6", "1", "--hdr"])
        for args in ([], ["--socket-fd", "9"], ["--planes", "/dev/null"]):  # nothing to record
            done = subprocess.run([*main.ZEROCOPY_RUN, "--output", "/x/video.mkv", *args], capture_output=True, text=True)
            self.assertEqual(done.returncode, 2, args)
            self.assertIn("--planes with --socket-fd, or --pipewire, is needed", done.stderr)

    def test_plugin_shaders_compile(self):
        gles = zerocopy.Gles()
        for hook in ("", main.deck_shader(1000, 450, panel_nits=1000), main.pq_shader(450, peak_nits=1000),
                     main.pq_shader(203, lut_top=main.sdr_lut_top(203))):
            for in_mode in (zerocopy.IN_NONE, zerocopy.IN_GAMMA22, zerocopy.IN_PQ, zerocopy.IN_SCRGB):
                zerocopy.Converter(gles, hook, in_mode)
                if hook:
                    zerocopy.Compositor(gles, {zerocopy.GAME_HDR: (hook, in_mode)})

    def test_what_is_asked_of_the_view(self):
        """All of the screen before a recording begins, and until after its end; one that is
        refused leaves it as it was."""
        class Replay:
            def asked(self, command):
                done.append((command, view.recorded))
                if command.get("record") == "refused":
                    raise ValueError("a recording is being made")
        done, asked, told = [], os.pipe(), io.StringIO()
        view, whole = zerocopy.View("game"), []
        with unittest.mock.patch.object(zerocopy, "open", lambda *_, **__: open(asked[0], "rb", buffering=0), create=True), \
                unittest.mock.patch.object(view.whole, "wait", lambda seconds: whole.append(view.recorded)), contextlib.redirect_stderr(told):
            zerocopy.listen(None, Replay(), view)
            lines = ({"view": "hold"}, {"record": "refused"}, {"save": "a"}, {"record": "b"}, {"view": "game"}, {"record": "refused"},
                     {"save": "c"}, {"record": None}, {"view": "menu"}, {"view": "all"}, {"record": "d"})
            with open(asked[1], "wb", buffering=0) as pipe:
                for line in lines:
                    pipe.write(json.dumps(line).encode() + b"\n")
            for thread in threading.enumerate():
                if thread.name == "commands":
                    thread.join(5)
        self.assertEqual(done, [({"record": "refused"}, True), ({"save": "a"}, False), ({"record": "b"}, True), ({"record": "refused"}, True),
                                ({"save": "c"}, True), ({"record": None}, True), ({"record": "d"}, True)])
        self.assertEqual((view.asked[0], view.recorded, whole), ("all", True, [True] * 3))  # not where it is all shown already
        self.assertEqual(told.getvalue().count("not done"), 3)


class Capture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gles = zerocopy.Gles()
        cls.screen = ScreenBuffer(cls.gles)

    def test_screen_buffer_is_the_screens_kind(self):
        # The case EGL first refused: a compressed buffer comes in three planes.
        self.assertEqual(self.screen.modifier, SCREEN_MODIFIER)
        self.assertEqual(self.screen.planes, 3)

    def test_texture_cache_keeps_the_latest(self):
        """Framebuffers seen again keep their texture; past PLANE_TEXTURES new ones, the
        least recently asked for is deleted (gamescope making new buffers)."""
        planes = zerocopy.Planes(self.gles, None, FakeScreen({}, {}))
        deleted, made = [], []
        delete, make = self.gles.delete_texture, self.gles.texture
        self.gles.delete_texture = lambda texture: (deleted.append(texture), delete(texture))
        self.gles.texture = lambda image: made.append(make(image)) or made[-1]

        def ask(fb_id):
            (_, *buffer), fds = reply_for(self.screen, fb_id)
            try:
                return planes.texture(fb_id, buffer, fds)
            finally:
                for fd in fds:
                    os.close(fd)
        try:
            first = [ask(fb_id) for fb_id in [7, 8, 9] * 3]
            self.assertEqual(first[:3], first[3:6])  # 7, 8, 9 again: the same textures
            self.assertEqual((len(made), deleted), (3, []))
            for n in range(zerocopy.PLANE_TEXTURES):
                ask(20 + n)
            self.assertEqual(len(planes.textures), zerocopy.PLANE_TEXTURES)
            # 7, 8 and 9 were asked for longest ago: those went first, in that order.
            self.assertEqual(deleted, first[:3])
            ask(9)  # comes back: made again (GL may give it a freed name)
            self.assertEqual(len(made), 3 + zerocopy.PLANE_TEXTURES + 1)
            self.assertEqual(len(planes.textures), zerocopy.PLANE_TEXTURES)
        finally:
            del self.gles.delete_texture, self.gles.texture

    def test_records_at_a_steady_rate_and_says_when(self):
        code, h264, errors = record(self.screen, frames=30)
        self.assertEqual(code, 0, errors)
        lines = errors.splitlines()
        starts = [main.INPUT_START_RE.search(line) for line in lines if main.INFO_LINE_RE.search(line)]
        self.assertTrue(any(starts), errors)
        counts = [int(m.group(1)) for m in map(main.PROGRESS_FRAME_RE.match, lines) if m]
        self.assertGreaterEqual(counts[-1], 30)
        probe = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries",
                                "stream=codec_name,width,height,nb_read_frames,color_range,color_primaries",
                                "-of", "default=nw=1", "-f", "matroska", "-"], input=h264, capture_output=True,
                               check=True).stdout.decode()
        self.assertIn("codec_name=h264", probe)
        self.assertIn(f"width={WIDTH}", probe)
        self.assertIn("color_range=tv", probe)
        self.assertIn("color_primaries=bt709", probe)
        self.assertIn(f"nb_read_frames={counts[-1]}", probe)

    def test_where_the_highlights_roll_off(self):
        """Grays through both shaders against BT.2390's curve worked out here: as it always was,
        and with the highlights kept, from 203 nits up as far as its knee offset may go."""
        levels = [40 * n for n in range(2, 26)] + [1200, 1600, 2000]

        def grays(shader, codes):
            return [color[1] for color in converted(shader, [(code / 1023,) * 3 for code in codes])]

        for peak, paper, kept in ((1000, 203, False), (1000, 300, False), (400, 300, True), (500, 300, True), (600, 300, True), (1000, 300, True), (2000, 300, True)):
            white, knee = main.hdr_white_nits(peak, paper), main.KEPT_HIGHLIGHTS_KNEE if kept else None
            shown = [nits for nits in levels if nits <= peak]
            # The panel's shader reads gamma 2.2 of its peak, and is given the same codes.
            for shader, codes, nits_of in (
                    (main.pq_shader(white, peak_nits=peak, knee_nits=knee), [round(1023 * pq(nits)) for nits in shown],
                     lambda code: light(code / 1023)),
                    (main.deck_shader(peak, white, panel_nits=peak, knee_nits=knee),
                     [round(1023 * (nits / peak) ** (1 / 2.2)) for nits in shown], lambda code: peak * (code / 1023) ** 2.2)):
                with self.subTest(peak=peak, paper=paper, kept=kept, panel="panel_nits" in shader):
                    got = grays(shader, codes)
                    for nits, code, value in zip(shown, codes, got):
                        wanted = 255 * min(rolled_off(nits_of(code), peak, white, kept) / white, 1) ** (1 / 2.2)
                        self.assertLessEqual(abs(value - wanted), 0.75, f"{nits} nits")
                    self.assertEqual(got, sorted(got))
        # What it is for, and what it leaves alone.
        codes = [round(1023 * pq(nits)) for nits in (100, 203, 600, 1000)]
        now, kept = (grays(main.pq_shader(450, peak_nits=1000, knee_nits=knee), codes) for knee in (None, main.KEPT_HIGHLIGHTS_KNEE))
        self.assertEqual(now[:2], kept[:2])
        self.assertGreater(kept[3] - kept[2], now[3] - now[2] + 4)

    def test_a_screenshots_colors_are_the_recordings(self):
        """An HDR10 picture converted by itself (--picture), and as the game's in a video."""
        shader = main.pq_shader(main.hdr_white_nits(1000, 300), peak_nits=1000)
        code, video, errors = record(self.screen, shader=shader, frames=12)
        self.assertEqual(code, 0, errors)
        with tempfile.TemporaryDirectory() as folder:
            picture, converted = os.path.join(folder, "in.avif"), os.path.join(folder, "out.png")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pixel_format", "x2rgb10le", "-video_size", f"{WIDTH}x{HEIGHT}",
                            "-i", "-", "-vf", "format=gbrp10le", "-c:v", "libaom-av1", "-aom-params", "lossless=1", "-cpu-used", "8",
                            "-still-picture", "1", picture], input=struct.pack(f"<{WIDTH * HEIGHT}I", *words()), check=True)

            def convert(size, text=shader):
                fd = main.shader_memfd(text)
                try:
                    return subprocess.run([*main.ZEROCOPY_RUN, "--picture", picture, size, converted, "--shader-fd", str(fd)],
                                          pass_fds=(fd,), capture_output=True, text=True)
                finally:
                    os.close(fd)
            for size, text, why in (("640x400", shader, "is not 640x400"), (f"{WIDTH}x{HEIGHT}", "nonsense", "shader")):
                done = convert(size, text)
                self.assertEqual((done.returncode, os.path.exists(converted)), (1, False))
                self.assertIn(why, done.stderr)
            done = convert(f"{WIDTH}x{HEIGHT}")
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            rgb = subprocess.run(["ffmpeg", "-v", "error", "-i", converted, "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
                                 capture_output=True, check=True).stdout
        self.assertEqual(len(rgb), WIDTH * HEIGHT * 3)
        for bar, (a, b) in enumerate(zip(bar_colors(rgb), bar_colors(decoded_rgb(video)))):
            self.assertLessEqual(max(abs(x - y) for x, y in zip(a, b)), 4, f"bar {bar}: {a} vs {b}")
        # The ramp below, on its side of the picture: neither upside down nor mirrored.
        self.assertLess(rgb[(HEIGHT - 10) * WIDTH * 3 + 30], rgb[(HEIGHT - 10) * WIDTH * 3 + (WIDTH - 10) * 3])


def probe(path, entries, *extra):
    return subprocess.run(["ffprobe", "-v", "error", *extra, "-show_entries", entries, "-of", "csv=p=0", path],
                          capture_output=True, text=True, check=True).stdout.splitlines()


def decode_errors(path):
    return subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "null", "-"],
                          capture_output=True, text=True).stderr.strip()


def hevc_reads():
    """Whether this system's FFmpeg reads what its encoder makes of HEVC, as main.py finds out."""
    with unittest.mock.patch.multiple(main, _hevc_ok=None, _hdr10_ok=False):
        asyncio.run(main.find_video_codecs())
        return main._hevc_ok


def avcc_parameter_sets(path):
    """The SPS and PPS in a Matroska file's codec private data (avcC), without trailing zeros."""
    text = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=extradata", "-show_data", "-of",
                           "default=nw=1", path], capture_output=True, text=True, check=True).stdout
    data = bytes.fromhex("".join(line[10:49].replace(" ", "") for line in text.splitlines() if line[:8].isalnum()
                                 and line[8:10] == ": "))
    sps_size = int.from_bytes(data[6:8], "big")
    sps, rest = data[8:8 + sps_size], data[8 + sps_size:]
    pps = rest[3:3 + int.from_bytes(rest[1:3], "big")]
    return sps, pps.rstrip(b"\x00")


class Matroska(unittest.TestCase):
    """zerocopy.py writes its Matroska file itself (Muxer), as an ffmpeg did from its H.264."""

    @classmethod
    def setUpClass(cls):
        cls.gles = zerocopy.Gles()
        cls.texture = rgb_texture(cls.gles, WIDTH, HEIGHT, stream_picture())
        cls.converter = zerocopy.Converter(cls.gles, "", zerocopy.IN_NONE)

    def encode(self, output, frames, encoder=None):
        encoder = encoder or zerocopy.Encoder(self.gles, WIDTH, HEIGHT, 60, 12000, output)
        for n in range(frames):
            # Moving, so that frames differ.
            encoder.encode(lambda target: self.converter.draw(self.texture, target, (WIDTH - n * 4, HEIGHT)))
        return encoder

    def test_mux_options_are_the_other_captures(self):
        self.assertEqual([arg for name, value in zerocopy.MUX_OPTIONS for arg in ("-" + name.decode(), value.decode())],
                         main.FLUSH_ARGS)

    def test_parameter_sets(self):
        sps, pps, sei, idr = b"\x67\x64\x00\x28", b"\x68\xee\x38\x30", b"\x06\x05\x01", b"\x65\x88\x84"
        packet = b"\x00\x00\x00\x01" + sps + b"\x00\x00\x00\x01" + pps + b"\x00\x00\x01" + sei + b"\x00\x00\x01" + idr
        self.assertEqual(zerocopy.parameter_sets(packet), b"\x00\x00\x00\x01" + sps + b"\x00\x00\x00\x01" + pps)
        self.assertEqual(zerocopy.parameter_sets(b"\x00\x00\x00\x01" + sps + b"\x00\x00\x01" + idr), b"")
        self.assertEqual(zerocopy.parameter_sets(b"\x00\x00\x01" + idr), b"")

    def test_parameter_sets_of_hevc(self):
        vps, sps, pps, idr = b"\x40\x01\x0c", b"\x42\x01\x01", b"\x44\x01\xc0", b"\x26\x01\xaf"
        sets = b"".join(b"\x00\x00\x00\x01" + unit for unit in (vps, sps, pps))
        self.assertEqual(zerocopy.parameter_sets(sets + b"\x00\x00\x01" + idr, "hevc"), sets)
        self.assertEqual(zerocopy.parameter_sets(sets[7:] + b"\x00\x00\x01" + idr, "hevc"), b"")
        self.assertEqual(zerocopy.parameter_sets(sets), b"")  # not H.264's

    def test_the_file_is_as_ffmpeg_wrote_it(self):
        self.as_ffmpeg("h264")

    def test_an_hevc_file_is_as_ffmpeg_wrote_it(self):
        self.as_ffmpeg("hevc")

    def as_ffmpeg(self, codec):
        """The same packets and frames, frame rate and colors as when ffmpeg made the
        file of zerocopy.py's stream (-f h264 -framerate, -c copy, FLUSH_ARGS), and so the
        same MP4; the codec's private data is the stream's own parameter sets."""
        sent = []
        real = zerocopy.Muxer.put

        def put(muxer, packet):
            sent.append(C.string_at(zerocopy.at(packet, zerocopy.PACKET_DATA, C.c_void_p).value,
                                    zerocopy.at(packet, zerocopy.PACKET_SIZE, C.c_int).value))
            real(muxer, packet)

        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch.object(zerocopy.Muxer, "put", put):
            ours, theirs, raw = (os.path.join(folder, name) for name in ("ours.mkv", "theirs.mkv", "raw"))
            self.encode(ours, 150, zerocopy.Encoder(self.gles, WIDTH, HEIGHT, 60, 12000, ours, codec=codec)).finish()
            pathlib.Path(raw).write_bytes(b"".join(sent))
            subprocess.run(["ffmpeg", "-v", "error", "-f", codec, "-framerate", "60", "-i", raw, "-c", "copy",
                            "-f", "matroska", *main.FLUSH_ARGS, theirs], check=True)
            stream = "stream=codec_name,profile,width,height,pix_fmt,color_range,color_space,color_transfer," \
                     "color_primaries,r_frame_rate,avg_frame_rate,time_base"
            self.assertEqual(probe(ours, stream), probe(theirs, stream))
            self.assertIn("60/1", probe(ours, "stream=avg_frame_rate")[0])
            self.assertEqual(probe(ours, "stream=codec_name,profile"), [{"h264": "h264,High", "hevc": "hevc,Main"}[codec]])
            packets = probe(ours, "packet=pts,dts,duration,flags,size")
            self.assertEqual(len(packets), 150)
            self.assertEqual(packets, probe(theirs, "packet=pts,dts,duration,flags,size"))
            if codec == "h264":
                first = zerocopy.parameter_sets(sent[0]).split(b"\x00\x00\x00\x01")[1:]
                self.assertEqual(avcc_parameter_sets(ours), tuple(first))
                self.assertEqual(avcc_parameter_sets(ours), avcc_parameter_sets(theirs))
            else:
                self.assertEqual(*(probe(path, "stream=extradata_size") for path in (ours, theirs)))
                if not hevc_reads():
                    return  # where main.py does not offer it
            self.assertEqual(decode_errors(ours), "")
            frames = []
            for name in (ours, theirs):
                mp4 = name + ".mp4"
                subprocess.run(["ffmpeg", "-v", "error", "-i", name, "-c", "copy", mp4], check=True)
                frames.append(subprocess.run(["ffmpeg", "-v", "error", "-i", mp4, "-f", "framemd5", "-"],
                                             capture_output=True, text=True, check=True).stdout.splitlines()[-150:])
            self.assertEqual(frames[0], frames[1])

    def test_a_capture_killed_leaves_what_it_wrote(self):
        """Killed, zerocopy.py leaves a file that plays up to the last closed cluster
        (a second at most), as the ffmpeg that wrote it did."""
        screen = ScreenBuffer(self.gles)
        code, video, errors = record(screen, frames=150, sig=signal.SIGKILL)
        self.assertEqual(code, -signal.SIGKILL, errors)
        with tempfile.NamedTemporaryFile(suffix=".mkv") as handle:
            handle.write(video)
            handle.flush()
            self.assertEqual(decode_errors(handle.name), "")
            count = len(probe(handle.name, "packet=pts"))
            self.assertGreaterEqual(count, 60)
            self.assertLessEqual(count, 150)

    def test_a_full_drive_is_told(self):
        """A write that fails ends the recording with why, in the words the log view
        knows (main.LOG_REASONS)."""
        encoder = zerocopy.Encoder(self.gles, WIDTH, HEIGHT, 60, 12000, "/dev/full")
        with self.assertRaises(RuntimeError) as caught:
            self.encode(None, 60, encoder).finish()
        self.assertIn("No space left on device", str(caught.exception))
        self.assertEqual(main.log_reason(f"zerocopy: {caught.exception}")["code"], "space")
        told = io.StringIO()
        with contextlib.redirect_stderr(told):
            encoder.close()  # already told: not again
        self.assertEqual(told.getvalue(), "")

    def test_a_drive_that_does_not_keep_up_ends_it(self):
        """Past MUX_QUEUE_BYTES waiting, the recording ends; what was written stays a file."""
        held = threading.Event()
        real = zerocopy.Muxer.write

        def write(muxer, packet):
            held.wait(10)
            real(muxer, packet)

        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch.object(zerocopy.Muxer, "write", write), \
                unittest.mock.patch.object(zerocopy, "MUX_QUEUE_BYTES", 100_000):
            output = os.path.join(folder, "video.mkv")
            encoder = zerocopy.Encoder(self.gles, WIDTH, HEIGHT, 60, 12000, output)
            with self.assertRaises(RuntimeError) as caught:
                self.encode(None, 300, encoder)
            self.assertIn("does not take the video as fast as it is recorded", str(caught.exception))
            held.set()
            told = io.StringIO()
            with contextlib.redirect_stderr(told):
                encoder.close()
            self.assertEqual(told.getvalue(), "")
            self.assertEqual(decode_errors(output), "")
            self.assertGreater(len(probe(output, "packet=pts")), 0)

    def test_an_error_elsewhere_still_ends_the_file(self):
        """The screen gone, say: what was encoded is written and the file ended (close)."""
        with tempfile.TemporaryDirectory() as folder:
            output = os.path.join(folder, "video.mkv")
            self.encode(output, 30).close()
            self.assertEqual(decode_errors(output), "")
            self.assertGreaterEqual(len(probe(output, "packet=pts")), 25)  # but those the encoder still holds
            self.assertTrue(probe(output, "stream_tags=DURATION")[0])  # in the trailer

    def test_nothing_encoded_leaves_no_file(self):
        with tempfile.TemporaryDirectory() as folder:
            output = os.path.join(folder, "video.mkv")
            zerocopy.Encoder(self.gles, WIDTH, HEIGHT, 60, 12000, output).finish()
            self.assertFalse(os.path.exists(output))

    def test_libavformats_fields_are_checked(self):
        for name, offset, reason in (("FORMAT_OFORMAT", 24, "AVFormatContext is not laid out as expected (oformat)"),
                                     ("FORMAT_PB", 16, "AVFormatContext is not laid out as expected (pb)"),
                                     ("STREAM_CODECPAR", 24, "AVStream is not laid out as expected"),
                                     ("STREAM_INDEX", 0, "AVStream is not laid out as expected"),
                                     # pos: what is written there frees nothing
                                     ("PACKET_DTS", 72, "AVPacket is not laid out as expected"),
                                     ("PACKET_DURATION", 72, "AVPacket is not laid out as expected")):
            with self.subTest(name), unittest.mock.patch.object(zerocopy, name, offset):
                self.assertEqual(zerocopy.check(), "FFmpeg's " + reason)
                self.assertEqual(main.log_reason(f"zerocopy: FFmpeg's {reason}")["code"], "ffmpeg")


class Over(unittest.TestCase):
    def test_it_is_told_before_the_file_is_closed(self):
        """That nothing more is recorded: closing it takes a slow card long. Then why, by main()."""
        encoder = unittest.mock.Mock(frames_sent=5, close=lambda: zerocopy.say("closed"))
        ways = (("record_pictures", lambda: zerocopy.record_stream(None, None, unittest.mock.Mock(pipewire=(8, 8)), [])),
                ("record_planes", lambda: zerocopy.run_planes(unittest.mock.Mock(hook=[]))))
        made = {name: unittest.mock.Mock() for name in ("Converter", "Display", "Gles", "Compositor", "stop_signals")}
        planes = unittest.mock.Mock(return_value=unittest.mock.Mock(frame=(8, 8)))
        for name, run in ways:
            for error in (RuntimeError("writing the video: File too large"), OSError("gone"), None):
                with self.subTest(name, error=error), contextlib.redirect_stderr(io.StringIO()) as told, unittest.mock.patch.multiple(
                        zerocopy, Encoder=lambda *_: encoder, Planes=planes, socket=unittest.mock.Mock(), **made,
                        **{name: unittest.mock.Mock(side_effect=error)}):
                    if error:
                        self.assertRaises(type(error), run)
                    else:
                        run()
                    said = told.getvalue().splitlines()
                    self.assertEqual(said[:2] if error else said[:1], ["progress=end", "closed"] if error else ["closed"])

    def test_a_plugin_that_is_gone_does_not_keep_the_file_open(self):
        with unittest.mock.patch.object(zerocopy, "say", side_effect=BrokenPipeError):
            zerocopy.say_over()


class Tee:
    """A replay's track, and a file of all it is given."""

    def __init__(self, track, muxer):
        self.track, self.muxer = track, muxer

    @property
    def key_wanted(self):
        return self.track.key_wanted

    @key_wanted.setter
    def key_wanted(self, wanted):
        self.track.key_wanted = wanted

    def put(self, packet):
        self.muxer.put(packet)
        self.track.put(packet)

    def close(self):
        self.muxer.close()
        self.track.close()


class InstantReplay(unittest.TestCase):
    """The last seconds kept, and what is saved of them (zerocopy.Replay)."""

    @classmethod
    def setUpClass(cls):
        cls.av, cls.gles = zerocopy.AV(), zerocopy.Gles()
        cls.texture = rgb_texture(cls.gles, WIDTH, HEIGHT, stream_picture())
        cls.converter = zerocopy.Converter(cls.gles, "", zerocopy.IN_NONE)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.kept_in = os.path.join(self.folder, "kept")

    def replay(self, seconds=4, limit=1 << 30):
        replay = zerocopy.Replay(seconds, limit, self.kept_in)
        self.addCleanup(replay.close)
        return replay

    def bare_track(self, replay, name="video", rate=60, padding=0):
        """A track without an encoder at work, for packets of feed()."""
        encoder = {"video": b"h264_vaapi", "audio": b"aac"}[name]
        context = C.c_void_p(self.av.codec.avcodec_alloc_context3(self.av.codec.avcodec_find_encoder_by_name(encoder)))
        track = replay.into(name, name)(self.av, context, rate, padding, name)
        self.av.codec.avcodec_free_context(C.byref(context))
        track.start = 1000.0
        return track

    def feed(self, track, times, size=1000, key=lambda n: n % 120 == 0, duration=1):
        packet = C.c_void_p(self.av.codec.av_packet_alloc())
        for n in times:
            self.av.codec.av_new_packet(packet, size)
            for offset, value in ((zerocopy.PACKET_PTS, n), (zerocopy.PACKET_DTS, n),
                                  (zerocopy.PACKET_DURATION, duration)):
                C.c_int64.from_address(packet.value + offset).value = value
            C.c_int.from_address(packet.value + zerocopy.PACKET_FLAGS).value = int(key(n))
            track.put(packet)
            self.av.codec.av_packet_unref(packet)
        self.av.codec.av_packet_free(C.byref(packet))
        self.settle(track.replay)

    def settle(self, replay):
        limit = time.monotonic() + 5
        while replay.queue or replay.queued:
            self.assertLess(time.monotonic(), limit)
            time.sleep(0.002)

    def files(self):
        """How many files of groups this process has open; not the folders it has locked."""
        count = 0
        for fd in os.listdir("/proc/self/fd"):
            with contextlib.suppress(OSError):
                path = os.readlink(f"/proc/self/fd/{fd}")
                count += path.startswith(self.folder) and not os.path.isdir(path)
        return count

    def saved(self, replay, *folders):
        """Has the folders' saves written; what was said of them."""
        told = io.StringIO()
        with contextlib.redirect_stderr(told):
            for folder in folders:
                os.mkdir(folder)
                replay.save(folder)
            limit = time.monotonic() + 20
            while told.getvalue().count("\n") < len(folders):
                self.assertLess(time.monotonic(), limit)
                time.sleep(0.01)
        return told.getvalue()

    def test_whole_groups_of_the_last_seconds_are_kept(self):
        """From the keyframe before the time asked for: never less than it, up to 2 s more."""
        replay = self.replay(seconds=4)
        track = self.bare_track(replay)
        for end, first in ((240, 0), (359, 0), (360, 120), (479, 120), (480, 240), (1000, 720)):
            self.feed(track, range(track.kept, end))
            self.assertEqual(replay.groups[0].first, first, end)
            self.assertEqual(self.files(), len(replay.groups))
        self.assertEqual(replay.size, (1000 - 720) * 1000)
        self.assertEqual(os.listdir(self.kept_in), [])  # without names: nothing is left, killed or not

    def test_saves_leave_no_more_memory_taken(self):
        """What a save has used is given back after it: it was 20 MiB more after three."""
        def anon():
            with open("/proc/self/status") as status:
                return next(int(line.split()[1]) / 1024 for line in status if line.startswith("RssAnon:"))

        noise = rgb_texture(self.gles, 1400, 900, os.urandom(1400 * 900 * 4))  # as large as video gets
        replay = self.replay(seconds=300)
        encoder = zerocopy.Encoder(self.gles, WIDTH, HEIGHT, 60, 24000, replay.into("video", "video.mkv"))
        self.addCleanup(encoder.close)
        replay.tracks["video"].start = 1000.0
        frames = itertools.count()

        def record(seconds):
            for n in itertools.islice(frames, seconds * 60):
                encoder.encode(lambda target: self.converter.draw(noise, target, (1400 - n * 7 % 600, 900 - n * 3 % 300)))
            self.settle(replay)

        record(10)
        before = anon()
        for n in range(3):
            folder = os.path.join(self.folder, str(n))
            os.mkdir(folder)
            told = io.StringIO()
            with contextlib.redirect_stderr(told):
                replay.save(folder)
                record(10)
                limit = time.monotonic() + 20
                while "\n" not in told.getvalue():
                    self.assertLess(time.monotonic(), limit)
                    time.sleep(0.01)
            self.assertIn("zerocopy: saved", told.getvalue())
            self.assertGreater(os.path.getsize(os.path.join(folder, "video.mkv")), 20 << 20)
        limit = time.monotonic() + 2
        while anon() > before + 6 and time.monotonic() < limit:  # it is told before that
            time.sleep(0.01)
        self.assertLess(anon() - before, 6)

    def test_a_long_replay_has_the_files_it_needs(self):
        """One for each group: more than the 1024 a program may open unless it asks."""
        soft, hard = zerocopy.resource.getrlimit(zerocopy.resource.RLIMIT_NOFILE)
        self.addCleanup(zerocopy.resource.setrlimit, zerocopy.resource.RLIMIT_NOFILE, (soft, hard))
        few = len(os.listdir("/proc/self/fd")) + 20
        zerocopy.resource.setrlimit(zerocopy.resource.RLIMIT_NOFILE, (few, hard))
        replay = self.replay(seconds=200)
        self.feed(self.bare_track(replay), range(50 * 120))
        self.assertIsNone(replay.error)
        self.assertEqual(len(replay.groups), 50)
        self.assertGreater(self.files(), few - 20)

    def test_no_more_bytes_than_allowed_are_kept(self):
        replay = self.replay(seconds=300, limit=500_000)
        track = self.bare_track(replay)
        self.feed(track, range(1200))
        self.assertLessEqual(replay.size, 500_000)
        self.assertEqual(replay.groups[0].first, 720)
        # One group larger than that is kept all the same.
        self.feed(track, range(1200, 1320), size=10_000)
        self.assertEqual([group.first for group in replay.groups], [1200])

    def test_what_is_from_before_is_forgotten(self):
        """Groups with anything from before it go at once, the one being filled with the next
        keyframe; those a save has taken stay its own."""
        replay = self.replay(seconds=60)
        track = self.bare_track(replay)
        self.feed(track, range(600))
        replay.forget(999.0)
        self.assertEqual((len(replay.groups), replay.forgotten), (5, None))
        replay.forget(1002.5)  # frame 150
        self.assertEqual([group.first for group in replay.groups], [240, 360, 480])
        self.assertEqual((replay.size, self.files(), track.key_wanted), (360 * 1000, 3, False))
        replay.forget(1009.0)
        self.assertTrue(track.key_wanted)
        self.feed(track, range(600, 603), key=lambda n: False)
        # Nothing of it is for a save that is asked for before that keyframe.
        self.assertIn("nothing is kept yet", self.saved(replay, os.path.join(self.folder, "early")))
        self.feed(track, range(603, 660), key=lambda n: n == 603)
        self.assertEqual([group.first for group in replay.groups], [603])
        self.assertEqual((replay.size, self.files(), replay.forgotten), (57 * 1000, 1, None))
        # A save takes them first.
        taken = []
        with unittest.mock.patch.object(replay, "write_save", lambda save: taken.append(save) or 0), \
                contextlib.redirect_stderr(io.StringIO()):
            replay.save(os.path.join(self.folder, "clip"))
            replay.forget(1011.0)
            replay.save(os.path.join(self.folder, "after"))
            self.feed(track, range(660, 720), key=lambda n: n == 662)
            limit = time.monotonic() + 5
            while len(taken) < 2 and time.monotonic() < limit:
                time.sleep(0.01)
        self.assertEqual(([group.first for group in taken[0].groups], taken[0].end), ([603], 662))
        self.assertEqual(taken[1].groups, [])
        self.assertEqual((replay.forgotten, [group.first for group in replay.groups]), (None, [662]))

    def test_a_save_after_another_game_is_of_it_alone(self):
        """Asked for on stdin, while the recording goes on: picture and sound from then on."""
        child = self.child(20)
        time.sleep(2.5)
        folder = os.path.join(self.folder, "clip")
        os.mkdir(folder)
        before = time.time()
        child.stdin.write(json.dumps({"forget": before}) + "\n")
        time.sleep(1)
        child.stdin.write(json.dumps({"save": folder}) + "\n")
        for line in child.stderr:
            self.assertNotIn("not ", line)
            if "saved" in line:
                break
        starts = main.read_starts(folder)
        self.assertGreaterEqual(starts["video"], before - 0.02)
        self.assertLess(starts["video"], before + 0.2)
        self.assertLess(abs(starts["video"] - starts["audio"]), 0.03)
        for name in ("video.mkv", "audio.mka"):
            self.assertEqual(decode_errors(os.path.join(folder, name)), "")

    def test_sound_from_before_the_video_is_not_kept(self):
        replay = self.replay()
        video, audio = self.bare_track(replay), self.bare_track(replay, "audio", 48000, 1024)
        self.feed(audio, range(0, 48000, 1024), duration=1024)
        self.assertEqual((len(replay.groups), replay.size), (0, 0))
        self.feed(video, range(1))
        self.feed(audio, range(48128, 96000, 1024), duration=1024)
        self.assertEqual(len(replay.groups), 1)

    def test_a_full_drive_is_told(self):
        replay = self.replay()
        track = self.bare_track(replay)
        with unittest.mock.patch.object(zerocopy.os, "pwrite", side_effect=OSError(28, "No space left on device")):
            self.feed(track, range(1))
        with self.assertRaises(RuntimeError) as caught:
            self.feed(track, range(1, 2))
        self.assertEqual(main.log_reason(f"zerocopy: {caught.exception}")["code"], "space")

    def test_nothing_kept_is_told(self):
        replay = self.replay()
        self.bare_track(replay)
        folder = os.path.join(self.folder, "save")
        self.assertEqual(self.saved(replay, folder), "[warning] zerocopy: not saved "
                         + json.dumps({"folder": folder, "error": "nothing is kept yet"}) + "\n")

    def encoder(self, replay, full=None, codec="h264"):
        def output(av, context, rate, padding, what):
            track = replay.into("video", "video.mkv")(av, context, rate, padding, what)
            return Tee(track, zerocopy.VideoMuxer(av, context, full, rate)) if full else track
        return zerocopy.Encoder(self.gles, WIDTH, HEIGHT, 60, 12000, output, codec=codec)

    def draw(self, encoder, frames):
        for _ in range(frames):
            n = encoder.frames_sent
            encoder.encode(lambda target: self.converter.draw(self.texture, target, (WIDTH - n % 200 * 4, HEIGHT)))

    def both(self, codec, video_codec="h264"):
        """7.4 s of video and sound, kept for 3 s and moved to another folder on the way,
        saved three times: against files of all of it."""
        replay = self.replay(seconds=3)
        full = {name: os.path.join(self.folder, "full-" + name) for name in ("video.mkv", "audio.mka")}
        encoder = self.encoder(replay, full["video.mkv"], video_codec)

        def output(av, context, rate, padding, what):
            track = replay.into("audio", "audio.mka")(av, context, rate, padding, what)
            return Tee(track, zerocopy.Muxer(av, context, full["audio.mka"], rate, what))
        heard = sound.SoundEncoder(self.av, output, codec, 160)
        video, audio = replay.tracks["video"], replay.tracks["audio"]
        video.start, audio.start = 5000.0, 4999.9  # sound begins first, and comes 0.5 s late
        rng, piece = random.Random(3), 0
        saves = [os.path.join(self.folder, name) for name in ("one", "two", "three")]

        def play(until):
            nonlocal piece
            while piece * sound.PIECE / 48000 < until:
                samples = [rng.uniform(-.3, .3) for _ in range(sound.PIECE)]
                heard.put(array.array("f", [v for v in samples for _ in "LR"]).tobytes(),
                          piece * sound.PIECE * 1e6 / 48000)
                piece += 1

        def record(until):
            while encoder.frames_sent < until * 60:
                self.draw(encoder, 6)
                play(encoder.frames_sent / 60 + 0.1 - 0.5)
        record(3.5)
        moved = os.path.join(self.folder, "moved")
        replay.keep_in(moved, 1 << 30)
        record(5.3)
        self.settle(replay)
        with contextlib.redirect_stderr(io.StringIO()) as told:
            for folder in saves:
                os.mkdir(folder)
            sent = [encoder.frames_sent]
            replay.save(saves[0])  # asked for while the sound is 0.5 s behind
            record(5.4)
            self.settle(replay)
            time.sleep(0.1)
            self.assertFalse(os.path.exists(os.path.join(saves[0], "video.mkv")))  # it is waited for
            sent.append(encoder.frames_sent)
            replay.save(saves[1])  # and still is when what it is in goes from the replay
            record(6.5)
            self.settle(replay)
            self.assertEqual([group.first for group in replay.groups], [324])
            record(7.4)
            replay.save(saves[2])
            encoder.finish()
            play(7.5)
            heard.finish()
            heard.close()  # its encoder is gone when the last is written
            replay.close()
        self.assertEqual(told.getvalue().count("[info] zerocopy: saved"), 3, told.getvalue())
        self.assertEqual((os.listdir(self.kept_in), os.listdir(moved)), ([], []))
        self.assertEqual(sent, [318, 324])
        return saves, full, video, audio

    def check_save(self, folder, full, video, audio, first, end):
        """The very packets of the video from first to before end, and of the sound with them, in place."""
        starts = main.read_starts(folder)
        self.assertEqual(set(starts), {"video", "audio"})
        self.assertAlmostEqual(starts["video"], video.start + first / 60, places=5)
        for name, track, rate in (("video.mkv", video, 60), ("audio.mka", audio, 48000)):
            path = os.path.join(folder, name)
            self.assertEqual(decode_errors(path), "")
            mine, all_ = ([line.strip(",").split(",") for line in probe(
                file, "packet=pts_time,data_hash", "-show_data_hash", "md5")] for file in (path, full[name]))
            # Where the save's first packet is among all of them, by the times told.
            at_ = (starts[track.name] - track.start) + float(mine[0][0])
            index = min(range(len(all_)), key=lambda n: abs(float(all_[n][0]) - at_))
            self.assertAlmostEqual(float(all_[index][0]), at_, delta=0.0015)
            self.assertEqual([line[-1] for line in mine], [line[-1] for line in all_[index:index + len(mine)]], name)
            if name == "video.mkv":
                self.assertEqual((index, len(mine)), (first, end - first))
                self.assertEqual(probe(path, "stream=avg_frame_rate"), ["60/1"])
            else:
                # From the first picture to the last one's end, within a packet.
                last = float(mine[-1][0]) + starts["audio"]
                self.assertLessEqual(starts["audio"], starts["video"] + 1e-4)
                self.assertGreater(starts["audio"], starts["video"] - 0.022)
                self.assertAlmostEqual(last, video.start + end / 60, delta=0.03)

    def check_saves(self, saves, full, video, audio):
        """Each goes on where the one before it ended: no frame is in two, or in none. The
        last has up to the recording's end, which came before its next frame."""
        for folder, first, end in zip(saves, (120, 318, 324), (318, 324, 444)):
            self.check_save(folder, full, video, audio, first, end)

    def test_saves_are_the_recordings_own_packets(self):
        saves, full, video, audio = self.both("aac")
        self.check_saves(saves, full, video, audio)
        self.check_mp4(saves)

    def test_hevc_saves_are_the_recordings_own_packets(self):
        if not hevc_reads():
            # Not offered here (main.video_codecs): the packets cannot be compared as decoded.
            with unittest.mock.patch.object(main, "_hevc_ok", False):
                return self.assertEqual(main.video_codecs(), ["h264"])
        saves, full, video, audio = self.both("aac", "hevc")
        self.check_saves(saves, full, video, audio)
        self.check_mp4(saves, hevc=True)

    def check_mp4(self, saves, hevc=False):
        """They make an MP4 as a recording's files do."""
        starts, mp4 = main.read_starts(saves[2]), os.path.join(self.folder, "replay.mp4")
        paths = [os.path.join(saves[2], name) for name in ("video.mkv", "audio.mka")]
        offset = main.track_offset(0.0, starts["video"], starts["audio"], False)
        subprocess.run(main.mux_cmd(*paths, mp4, None, "mix", offsets=(offset, 0.0), length=120 / 60, hevc=hevc),
                       check=True, capture_output=True)
        self.assertEqual(decode_errors(mp4), "")
        self.assertEqual(len(probe(mp4, "packet=pts", "-select_streams", "v")), 120)

    def test_opus_saves_are_the_recordings_own_packets(self):
        self.check_saves(*self.both("opus"))

    def test_a_slow_save_holds_up_no_recording(self):
        """Its files stay whole, though what they hold is dropped meanwhile, and go after."""
        held, begun = threading.Event(), threading.Event()
        self.addCleanup(held.set)
        replay = self.replay(seconds=2)
        encoder = self.encoder(replay)
        replay.tracks["video"].start = 1000.0
        self.draw(encoder, 200)
        real = zerocopy.Muxer.write

        def write(muxer, packet):
            begun.set()
            held.wait(20)
            real(muxer, packet)
        folder = os.path.join(self.folder, "save")
        os.mkdir(folder)
        with unittest.mock.patch.object(zerocopy.Muxer, "write", write), contextlib.redirect_stderr(io.StringIO()):
            replay.save(folder)
            self.draw(encoder, 1)
            self.assertTrue(begun.wait(5))
            self.assertTrue(main.being_written(folder))
            longest = 0
            for _ in range(399):
                before = time.monotonic()
                self.draw(encoder, 1)
                longest = max(longest, time.monotonic() - before)
            self.settle(replay)
            self.assertGreater(replay.groups[0].first, 200)
            self.assertGreater(self.files(), len(replay.groups))
            held.set()
            encoder.finish()
            replay.close()
        self.assertLess(longest, 0.25)
        self.assertFalse(main.being_written(folder))
        video = os.path.join(folder, "video.mkv")
        self.assertEqual(len(probe(video, "packet=pts")), 200)
        self.assertEqual(decode_errors(video), "")
        self.assertEqual(self.files(), len(replay.groups))  # the save's are gone

    def test_what_is_encoded_is_waited_for_on_a_drive_that_stands_still(self):
        """The replay's thread is held up as a recording made of it ends and a clip is asked
        for, for longer than sound is waited for: both have all of it."""
        replay = self.replay(seconds=30)
        encoder = self.encoder(replay)
        replay.tracks["video"].start = 1000.0
        clip, made = (os.path.join(self.folder, name) for name in ("clip", "made"))
        os.mkdir(clip)
        os.mkdir(made)
        real, stands, told = zerocopy.Group.write, threading.Event(), io.StringIO()
        self.addCleanup(stands.set)
        stands.set()

        def write(group, data):
            stands.wait(20)
            return real(group, data)
        with unittest.mock.patch.object(zerocopy.Group, "write", write), contextlib.redirect_stderr(told), \
                unittest.mock.patch.multiple(zerocopy, SOUND_WAIT_SEC=0.2, CUT_WAIT_SEC=0.1):
            self.draw(encoder, 10)
            replay.record(made)
            self.draw(encoder, 40)
            self.settle(replay)
            stands.clear()
            self.draw(encoder, 60)
            replay.record(None)
            replay.save(clip)
            self.draw(encoder, 2)
            time.sleep(1)
            self.assertNotIn("recorded", told.getvalue())
            self.assertTrue(main.being_written(made))
            stands.set()
            encoder.finish()
            replay.close()
        given = {name: len(probe(os.path.join(self.folder, name, "video.mkv"), "packet=pts")) for name in ("clip", "made")}
        self.assertGreaterEqual(given["clip"], 109)  # the encoder has the last one still
        self.assertGreaterEqual(given["made"], 98)
        self.assertFalse(main.being_written(made))
        self.assertNotIn("error", told.getvalue())

    def test_a_save_waits_for_no_frame_that_does_not_come(self):
        """As while the display changes: it has what there is, and the replay begins anew
        with the frame that comes after all."""
        replay = self.replay()
        encoder = self.encoder(replay)
        replay.tracks["video"].start = 1000.0
        self.draw(encoder, 30)
        folder = os.path.join(self.folder, "save")
        self.assertIn('"seconds": 0.483', self.saved(replay, folder))  # the encoder has the last one still
        self.draw(encoder, 20)
        self.settle(replay)
        self.assertEqual([group.first for group in replay.groups], [30])
        self.assertEqual((replay.size, self.files()), (replay.groups[0].size, 1))
        encoder.finish()

    def test_a_save_that_fails_ends_nothing(self):
        replay = self.replay()
        encoder = self.encoder(replay)
        replay.tracks["video"].start = 1000.0
        self.draw(encoder, 30)
        gone, folder = os.path.join(self.folder, "gone"), os.path.join(self.folder, "save")
        with contextlib.redirect_stderr(io.StringIO()) as told:
            replay.save(gone)
            os.mkdir(folder)
            os.symlink("/dev/full", os.path.join(folder, "video.mkv"))
            replay.save(folder)
            self.draw(encoder, 30)
            encoder.finish()
            replay.close()
        lines = told.getvalue().splitlines()
        self.assertEqual([line.startswith("[warning] zerocopy: not saved {") for line in lines], [True, True], lines)
        self.assertIn("No such file or directory", lines[0])
        self.assertIn("No space left on device", lines[1])
        self.assertIsNone(replay.error)

    # A recording made of the replay (zerocopy.Recorded).

    def stage(self, seconds=2, codec="aac", video_codec="h264", mic=False):
        """A replay with an encoder and sound, each also writing all of it to a file: play(until)
        goes on to that second, the sound late by as much."""
        replay = self.replay(seconds)
        full = {name: os.path.join(self.folder, "full-" + name) for name in ("video.mkv", "audio.mka", "mic.mka")}
        encoder = self.encoder(replay, full["video.mkv"], video_codec)
        replay.tracks["video"].start = 5000.0
        rng, heard = random.Random(3), {}

        def listen(name, start):
            def output(av, context, rate, padding, what):
                track = replay.into(name, name + ".mka")(av, context, rate, padding, what)
                return Tee(track, zerocopy.Muxer(av, context, full[name + ".mka"], rate, what))
            heard[name] = [sound.SoundEncoder(self.av, output, codec, 160), 0, start]
            replay.tracks[name].start = start
            self.addCleanup(heard[name][0].close)

        def hear(until):
            """The sounds of up to there, in the video's seconds."""
            for each in heard.values():
                while each[2] - 5000 + each[1] * sound.PIECE / 48000 < until:
                    samples = [rng.uniform(-.3, .3) for _ in range(sound.PIECE)]
                    each[0].put(array.array("f", [v for v in samples for _ in "LR"]).tobytes(),
                                each[1] * sound.PIECE * 1e6 / 48000)
                    each[1] += 1

        def play(until, late=0.5):
            while encoder.frames_sent < round(until * 60):
                self.draw(encoder, 1)
                hear(encoder.frames_sent / 60 - late)
            self.settle(replay)

        def end():
            encoder.finish()
            hear(encoder.frames_sent / 60 + 0.1)
            for each in heard.values():
                each[0].finish()
            replay.close()
        listen("audio", 4999.9)
        return types.SimpleNamespace(replay=replay, full=full, encoder=encoder, listen=listen, play=play, hear=hear,
                                     end=end, tracks=replay.tracks)

    def begin(self, replay, name="rec"):
        folder = os.path.join(self.folder, name)
        os.mkdir(folder)
        replay.record(folder)
        return folder

    def until_told(self, told, what):
        limit = time.monotonic() + 10
        while what not in told.getvalue():
            self.assertLess(time.monotonic(), limit, told.getvalue())
            time.sleep(0.01)
        return json.loads(told.getvalue().split(what)[-1].splitlines()[0])

    def check_recording(self, codec, video_codec="h264"):
        """It has every packet from the frame after it was asked for to the last one before
        its end, though the replay keeps less, and is saved and let go of meanwhile."""
        on = self.stage(codec=codec, video_codec=video_codec)
        with contextlib.redirect_stderr(io.StringIO()) as told:
            on.play(1.5)
            folder, first = self.begin(on.replay), on.encoder.frames_sent
            self.assertRaises(ValueError, on.replay.record, folder)
            on.play(1.7)
            self.assertEqual(self.until_told(told, "zerocopy: recording "),
                             {"folder": folder, "start": 5000 + first / 60})
            on.play(3)
            clip = os.path.join(self.folder, "clip")
            os.mkdir(clip)
            on.replay.save(clip)
            on.play(4)
            on.replay.forget(5003.5)
            on.play(6)
            on.replay.record(None)
            end = on.tracks["video"].given
            on.play(6.3)
            time.sleep(0.1)
            self.assertNotIn("zerocopy: recorded ", told.getvalue())  # the sound up to there is to come
            on.play(6.7)
            said = self.until_told(told, "zerocopy: recorded ")
            self.assertEqual(said, {"folder": folder, "frames": end - first, "seconds": round((end - first) / 60, 3)})
            on.end()
        self.assertNotIn("warning", told.getvalue())
        self.check_save(folder, on.full, on.tracks["video"], on.tracks["audio"], first, end)
        kept = main.read_starts(clip)
        self.assertLess(kept["video"], 5000 + first / 60)
        self.assertEqual(decode_errors(os.path.join(clip, "video.mkv")), "")

    def test_a_recording_is_the_replays_own_packets(self):
        self.check_recording("aac")

    def test_an_opus_recording_is_the_replays_own_packets(self):
        self.check_recording("opus")

    def test_an_hevc_recording_is_the_replays_own_packets(self):
        if hevc_reads():
            self.check_recording("aac", "hevc")

    def test_a_recording_has_the_sound_that_came_before_its_picture(self):
        """As when the display changes, and the picture stands still for a while."""
        on = self.stage()
        with contextlib.redirect_stderr(io.StringIO()) as told:
            on.play(1.95)
            on.hear(3)
            self.settle(on.replay)
            folder, first = self.begin(on.replay), on.encoder.frames_sent
            on.play(3.5)
            on.replay.record(None)
            end = on.tracks["video"].given
            on.play(4.2)
            self.until_told(told, "zerocopy: recorded ")
            on.end()
        self.check_save(folder, on.full, on.tracks["video"], on.tracks["audio"], first, end)

    def test_a_recording_is_from_when_it_was_asked_for_to_its_end(self):
        """However late the replay gets to it: a keyframe from before is not its first, and
        no sound from after its end is in it, waited for or not."""
        on, held, write = self.stage(), threading.Event(), zerocopy.Group.write
        self.addCleanup(held.set)

        def slow(group, data):
            held.wait(10)
            return write(group, data)
        with contextlib.redirect_stderr(io.StringIO()) as told:
            on.play(1.95)
            with unittest.mock.patch.object(zerocopy.Group, "write", slow):
                self.draw(on.encoder, 6)  # with the keyframe there is every 2 s
                folder, first = self.begin(on.replay), on.encoder.frames_sent
                held.set()
                on.play(3)
            with unittest.mock.patch.object(zerocopy.Recorded, "whole", lambda recording: False):
                on.replay.record(None)
                end = on.tracks["video"].given
                on.play(4)
                self.assertNotIn("zerocopy: recorded ", told.getvalue())
                self.until_told(told, "zerocopy: recorded ")
            on.end()
        self.check_save(folder, on.full, on.tracks["video"], on.tracks["audio"], first, end)

    def test_a_recordings_microphone_begins_where_it_is_turned_on(self):
        on = self.stage()
        with contextlib.redirect_stderr(io.StringIO()) as told:
            on.play(1)
            on.listen("mic", 5000.6)
            on.play(1.5)
            on.replay.turned("mic", False)
            folder = self.begin(on.replay)
            on.play(2.5)
            self.assertEqual(set(main.read_starts(folder)), {"video", "audio"})
            on.replay.turned("mic", True)
            on.play(3)
            on.replay.turned("mic", False)  # silence from here, in the same file
            on.play(4)
            on.replay.record(None)
            on.play(4.7)
            self.until_told(told, "zerocopy: recorded ")
            other = self.begin(on.replay, "other")  # and none in one that is off throughout
            on.play(5.5)
            on.end()
        starts, mic = main.read_starts(folder), os.path.join(folder, "mic.mka")
        self.assertAlmostEqual(starts["mic"], 5002.0, delta=0.05)
        self.assertAlmostEqual(float(probe(mic, "packet=pts_time")[-1].strip(",")) + starts["mic"], 5004.0, delta=0.05)
        self.assertEqual(decode_errors(mic), "")
        self.assertEqual((set(main.read_starts(other)), sorted(os.listdir(other))),
                         ({"video", "audio"}, ["audio.mka", "starts.json", "video.mkv"]))

    def test_a_recording_that_cannot_be_written_ends_alone(self):
        for name in ("video.mkv", "audio.mka"):
            with self.subTest(name), contextlib.redirect_stderr(io.StringIO()) as told:
                on = self.stage()
                on.play(1)
                folder = os.path.join(self.folder, "full-" + name[:5])
                os.mkdir(folder)
                os.symlink("/dev/full", os.path.join(folder, name))
                on.replay.record(folder)
                on.play(4)
                said = self.until_told(told, "[warning] zerocopy: recorded ")
                self.assertEqual(main.log_reason(f"zerocopy: {said['error']}")["code"], "space")
                self.assertEqual((on.replay.recordings, on.replay.error), ([], None))
                clip = os.path.join(self.folder, "after-" + name[:5])
                self.assertIn("zerocopy: saved", self.saved(on.replay, clip))
                self.assertEqual(decode_errors(os.path.join(clip, "video.mkv")), "")
                on.end()

    def test_a_recordings_end_is_told_before_its_files_are_closed(self):
        """Of one that ends by itself, met something or the video is over; one that is asked to end needs none."""
        real = zerocopy.Muxer.close

        def close(muxer):
            if b"/rec-" in muxer.url:
                zerocopy.say("closing")
            real(muxer)
        for how, first in (("full", "ending"), ("over", "ending"), ("asked", "closing")):
            with self.subTest(how), contextlib.redirect_stderr(io.StringIO()) as told, unittest.mock.patch.object(zerocopy.Muxer, "close", close):
                on = self.stage()
                on.play(1)
                folder = os.path.join(self.folder, "rec-" + how)
                os.mkdir(folder)
                if how == "full":
                    os.symlink("/dev/full", os.path.join(folder, "video.mkv"))
                on.replay.record(folder)
                on.play(2)
                if how == "asked":
                    on.replay.record(None)
                if how == "over":
                    on.end()
                else:
                    on.play(4)
                self.until_told(told, "zerocopy: recorded ")
                said = [line for line in told.getvalue().splitlines() if line == "closing" or " ending " in line]
                self.assertIn(first, said[0])
                self.assertEqual(sum(" ending " in line for line in said), how != "asked", said)
                if how != "asked":
                    self.assertEqual(json.loads(said[0].split(" ending ")[1]), {"folder": folder})
                if how != "over":
                    on.end()

    def test_a_recording_goes_on_where_the_replays_drive_is_full(self):
        """What the replay kept goes, for its room, and it ends once the recording has."""
        on = self.stage()
        with contextlib.redirect_stderr(io.StringIO()) as told:
            on.play(1)
            folder, first = self.begin(on.replay), on.encoder.frames_sent
            on.play(2)

            def full(*args):
                raise OSError(28, "No space left on device")
            with unittest.mock.patch.object(zerocopy.os, "pwrite", full):
                on.play(2.2)
            # The recording's own, and the two that all of it goes to here.
            self.assertEqual((len(on.replay.groups), self.files()), (0, 4))
            self.assertIn("keeping the replay: No space left on device, the recording goes on", told.getvalue())
            on.play(4)
            on.replay.record(None)
            end = on.tracks["video"].given
            with self.assertRaisesRegex(RuntimeError, "keeping the replay: No space"):
                on.play(5)
            self.assertEqual(self.until_told(told, "[info] zerocopy: recorded ")["frames"], end - first)
            on.encoder.muxer.muxer.close()
        full = probe(on.full["video.mkv"], "packet=pts,data_hash", "-show_data_hash", "md5")
        mine = probe(os.path.join(folder, "video.mkv"), "packet=pts,data_hash", "-show_data_hash", "md5")
        hashes = lambda lines: [line.strip(",").split(",")[-1] for line in lines]
        self.assertEqual(hashes(mine), hashes(full)[first:end])
        self.assertEqual(decode_errors(os.path.join(folder, "audio.mka")), "")

    def test_a_slow_drive_of_a_recording_holds_up_no_replay(self):
        held = threading.Event()
        self.addCleanup(held.set)
        on = self.stage()
        real = zerocopy.Muxer.write

        def write(muxer, packet):
            if b"/rec/" in muxer.url:
                held.wait(20)
            real(muxer, packet)
        with unittest.mock.patch.object(zerocopy.Muxer, "write", write), contextlib.redirect_stderr(io.StringIO()) as told:
            on.play(1)
            folder = self.begin(on.replay)
            longest = 0
            for frame in range(61, 180):
                before = time.monotonic()
                on.play(frame / 60)
                longest = max(longest, time.monotonic() - before)
            clip = os.path.join(self.folder, "clip")
            os.mkdir(clip)
            on.replay.save(clip)
            on.replay.record(None)
            on.play(3.7)
            self.until_told(told, "zerocopy: saved ")
            time.sleep(0.1)
            self.assertNotIn("recorded", told.getvalue())
            held.set()
            self.assertGreater(self.until_told(told, "zerocopy: recorded ")["frames"], 110)
            on.end()
        self.assertLess(longest, 0.25)
        self.assertEqual(decode_errors(os.path.join(folder, "video.mkv")), "")

    def test_recordings_leave_nothing_behind(self):
        on = self.stage(seconds=1)
        on.play(1)
        before = threading.active_count()
        with contextlib.redirect_stderr(io.StringIO()) as told:
            for n in range(12):
                folder, at_ = self.begin(on.replay, f"rec{n}"), on.encoder.frames_sent
                on.play(at_ / 60 + 0.1)
                on.replay.record(None)
                on.play(at_ / 60 + 0.7)
                self.assertEqual(self.until_told(told, "zerocopy: recorded ")["folder"], folder)
            self.begin(on.replay, "empty")
            on.replay.record(None)  # before there is a frame of it
            on.play(on.encoder.frames_sent / 60 + 0.1)
            self.assertEqual(self.until_told(told, "[warning] zerocopy: recorded ")["error"], "nothing was recorded")
            self.assertEqual((threading.active_count(), self.files() - len(on.replay.groups) - 2), (before, 0))
            self.begin(on.replay, "short")
            recording = on.replay.recordings[0]
            on.play(on.encoder.frames_sent / 60 + 0.1)
            self.assertEqual(set(recording.held), {"audio"})
            on.encoder.finish()  # before the sound of its first frame has come
            on.replay.close()
            self.assertEqual((recording.held, set(recording.files), on.replay.recordings), ({}, {"video"}, []))

    def test_recordings_are_asked_for_on_stdin(self):
        """One is ended, the next one ends whole with the recorder, and one killed is readable."""
        def told(what):
            for line in child.stderr:
                self.assertNotIn("warning", line)
                if what in line:
                    return json.loads(line.split(what)[1])
            self.fail(f"not told: {what}")
        for how in (signal.SIGINT, signal.SIGKILL):
            child = self.child(2)
            folders = [os.path.join(self.folder, f"{name}{int(how)}") for name in ("one", "two")]
            for folder in folders:
                os.mkdir(folder)
            time.sleep(0.7)
            before = time.time()
            child.stdin.write(json.dumps({"record": folders[0]}) + "\n")
            self.assertAlmostEqual(told("zerocopy: recording ")["start"], before, delta=0.15)
            time.sleep(1.5)
            child.stdin.write(json.dumps({"record": None}) + "\n")
            self.assertAlmostEqual(told("zerocopy: recorded ")["seconds"], 1.5, delta=0.2)
            child.stdin.write(json.dumps({"record": folders[1]}) + "\n")
            told("zerocopy: recording ")
            time.sleep(2.5)
            child.send_signal(how)
            said = child.stderr.read()
            self.assertEqual((child.wait(10), "zerocopy: recorded " in said),
                             (0, True) if how == signal.SIGINT else (-how, False), said)
            for folder in folders:
                for name in ("video.mkv", "audio.mka"):
                    self.assertEqual(decode_errors(os.path.join(folder, name)), "", (how, folder, name))
                starts = main.read_starts(folder)
                self.assertLess(abs(starts["video"] - starts["audio"]), 0.03)
            self.assertGreater(len(probe(os.path.join(folders[1], "video.mkv"), "packet=pts")), 60)

    def child(self, seconds, *arguments):
        """zerocopy.py keeping a replay of a test picture and a sink's sound."""
        sink = f"zerocopy_replay_{os.getpid()}"
        self.addCleanup(subprocess.run, ["pactl", "unload-module", null_sink(sink)], check=False)
        child = subprocess.Popen(
            [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
             "import tests.test_zerocopy as t; t.fake_pipewire_main()", "--output", "video.mkv", "--pipewire",
             f"{WIDTH}x{HEIGHT}", "--sound", f"{sink}.monitor", "audio.mka", "--replay", str(seconds), str(1 << 30),
             self.kept_in, *arguments], stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        self.addCleanup(child.stderr.close)
        self.addCleanup(child.stdin.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        for line in child.stderr:
            if "Input #0" in line:
                return child
        self.fail("it did not start")

    def test_the_last_seconds_alone_are_saved_and_nothing_goes(self):
        """The groups that has, up to the last frame given; what is kept stays for others."""
        replay = self.replay(seconds=60)
        track = self.bare_track(replay)
        self.feed(track, range(650))
        taken = []
        with unittest.mock.patch.object(replay, "write_save", lambda save: taken.append(save) or 0), \
                contextlib.redirect_stderr(io.StringIO()):
            for back in (2.7, 2.9, 100, 0.1):  # 650 - 480 is 2.83 s
                replay.save(os.path.join(self.folder, "clip"), back)
            limit = time.monotonic() + 5
            while len(taken) < 4 and time.monotonic() < limit:
                time.sleep(0.01)
        self.assertEqual([[group.first for group in save.groups] for save in taken],
                         [[480, 600], [360, 480, 600], [0, 120, 240, 360, 480, 600], [600]])
        self.assertEqual({save.end for save in taken}, {650})
        self.assertFalse(track.key_wanted)
        self.feed(track, range(650, 700))
        self.assertEqual((len(replay.groups), replay.size), (6, 700 * 1000))
        self.assertIn("nothing is kept yet", self.saved(self.replay(), os.path.join(self.folder, "none")))
        taken[0].hold(replay.groups)
        self.assertEqual([group.first for group in taken[0].groups], [480, 600])  # none from before it

    def test_a_save_of_the_last_seconds_is_in_the_one_after_it(self):
        """Asked for on stdin: its picture and sound, packet for packet."""
        child = self.child(30)
        folders = {name: os.path.join(self.folder, name) for name in ("last", "all")}
        packets, starts = {}, {}
        for name, wait in (("last", 7), ("all", 1)):
            os.mkdir(folders[name])
            time.sleep(wait)
            asked = time.time()
            child.stdin.write(json.dumps({"save": folders[name], **({"back": 2} if name == "last" else {})}) + "\n")
            for line in child.stderr:
                self.assertNotIn("not ", line)
                if "saved" in line:
                    break
            starts[name] = main.read_starts(folders[name])
            for file in ("video.mkv", "audio.mka"):
                path = os.path.join(folders[name], file)
                self.assertEqual(decode_errors(path), "")
                packets[name, file] = [line.strip(",").split(",") for line in probe(
                    path, "packet=pts_time,data_hash", "-show_data_hash", "md5")]
            if name == "last":
                began, ended = starts[name]["video"], starts[name]["video"] + len(packets[name, "video.mkv"]) / 60
                self.assertAlmostEqual(ended, asked, delta=0.1)
                self.assertTrue(asked - 4.1 < began <= asked - 1.9, asked - began)
        for track, file in (("video", "video.mkv"), ("audio", "audio.mka")):
            last, every = ([line[-1] for line in packets[name, file]] for name in ("last", "all"))
            # Where it begins there by the times: the picture and the silence come again.
            due = starts["last"][track] + float(packets["last", file][0][0]) - starts["all"][track]
            times = [float(line[0]) for line in packets["all", file]]
            index = min(range(len(times)), key=lambda n: abs(times[n] - due))
            self.assertAlmostEqual(times[index], due, delta=0.0015)
            self.assertGreater(index, 0)
            self.assertEqual(every[index:index + len(last)], last, file)

    def test_saves_are_asked_for_on_stdin(self):
        child = self.child(2)
        folders = [os.path.join(self.folder, name) for name in ("one", "two")]
        for folder in folders:
            os.mkdir(folder)
        time.sleep(3)
        other = {"keep": os.path.join(self.folder, "other"), "bytes": 1 << 30}
        child.stdin.write(f"nonsense\n{json.dumps(other)}\n{json.dumps({'save': folders[0]})}\n")
        said = []
        for line in child.stderr:
            said.append(line)
            if "saved" in line:
                break
        self.assertTrue(any("[warning] zerocopy: not done" in line for line in said))
        self.assertTrue(os.path.isdir(os.path.join(self.folder, "other")))
        time.sleep(0.5)
        child.stdin.write(json.dumps({"save": folders[1]}) + "\n")
        time.sleep(0.05)
        child.send_signal(signal.SIGINT)  # what was asked for is written all the same
        said += child.stderr.read().splitlines()
        self.assertEqual(child.wait(10), 0, said)
        self.assertEqual([json.loads(line.split("saved ")[1])["folder"] for line in said if "zerocopy: saved" in line],
                         folders)
        for folder in folders:
            starts = main.read_starts(folder)
            self.assertEqual(set(starts), {"video", "audio"})
            self.assertLess(abs(starts["video"] - starts["audio"]), 0.03)
            for name in ("video.mkv", "audio.mka"):
                self.assertEqual(decode_errors(os.path.join(folder, name)), "")
        one, two = (main.read_starts(folder)["video"] for folder in folders)
        frames = [len(probe(os.path.join(folder, "video.mkv"), "packet=pts")) for folder in folders]
        self.assertTrue(120 <= frames[0] <= 250 and 30 <= frames[1] < 120, frames)
        self.assertAlmostEqual(two - one, frames[0] / 60, places=3)  # from where the first ended
        self.assertEqual(os.listdir(self.kept_in), [])

    def test_a_killed_plugins_clips_are_written(self):
        """All that were asked for, with nobody left to tell; locked for the next plugin
        until each is whole."""
        child = self.child(4)
        folders = [os.path.join(self.folder, name) for name in ("one", "two")]
        time.sleep(3)
        for folder in folders:
            os.mkdir(folder)
            child.stdin.write(json.dumps({"save": folder}) + "\n")
            time.sleep(0.3)
            if folder == folders[0]:
                # Stopped, as if it were still at work on a long one.
                child.send_signal(signal.SIGSTOP)
        child.stdin.close()
        child.stderr.close()
        child.send_signal(signal.SIGINT)  # as setpriv has the kernel do (main.spawn)
        child.send_signal(signal.SIGCONT)
        child.wait(20)
        for folder in folders:
            self.assertFalse(main.being_written(folder))
            self.assertEqual(set(os.listdir(folder)), {"video.mkv", "audio.mka", zerocopy.STARTS_FILE})
            self.assertEqual(decode_errors(os.path.join(folder, "video.mkv")), "")

    def test_the_microphone_is_turned_on_and_off_as_it_keeps(self):
        """What is kept stays, and only a save that heard the microphone has a track of it."""
        child = self.child(30)
        source = child.args[child.args.index("--sound") + 1]
        folders = [os.path.join(self.folder, name) for name in ("on", "off", "silent", "again")]

        def ask(**command):
            child.stdin.write(json.dumps(command) + "\n")

        def save(folder):
            os.mkdir(folder)
            ask(save=folder)
            for line in child.stderr:
                if "saved" in line:
                    return self.assertIn("zerocopy: saved", line)
                self.assertNotIn("[error]", line)
            self.fail("it ended")
        time.sleep(1)
        ask(mic=[source, "mic.mka"])
        time.sleep(1.5)
        save(folders[0])
        time.sleep(0.5)
        ask(mic=None)
        time.sleep(1)
        save(folders[1])
        time.sleep(1)
        save(folders[2])
        time.sleep(0.5)
        ask(mic=[source, "mic.mka"])
        time.sleep(1)
        save(folders[3])
        starts = [main.read_starts(folder) for folder in folders]
        self.assertEqual(["mic" in start for start in starts], [True, True, False, True])
        self.assertEqual([os.path.exists(os.path.join(folder, "mic.mka")) for folder in folders], [True, True, False, True])
        # Turned on after what was kept before it, which is all there.
        self.assertGreater(starts[0]["mic"] - starts[0]["video"], 0.9)
        for folder, start in zip(folders, starts):
            frames = len(probe(os.path.join(folder, "video.mkv"), "packet=pts"))
            if folder == folders[0]:
                self.assertGreater(frames, 140)
            if "mic" in start:
                mic = os.path.join(folder, "mic.mka")
                self.assertEqual(decode_errors(mic), "")
                self.assertAlmostEqual(start["mic"] + float(probe(mic, "format=duration")[0]),
                                       start["video"] + frames / 60, delta=0.1)


def rgb_texture(gles, width, height, pixels):
    """A texture of RGBA bytes, as Screenshot makes one."""
    gl, texture = gles.gl, C.c_uint()
    gl.glGenTextures(1, C.byref(texture))
    gl.glBindTexture(zerocopy.GL_TEXTURE_2D, texture)
    gl.glTexImage2D(zerocopy.GL_TEXTURE_2D, 0, 0x8058, width, height, 0, 0x1908, 0x1401, bytes(pixels))
    for name in (0x2802, 0x2803):
        gl.glTexParameteri(zerocopy.GL_TEXTURE_2D, name, 0x812F)
    return texture.value


# 8-bit colors as gamescope's stream holds them.
STREAM_COLORS = [(255, 255, 255), (191, 191, 191), (191, 191, 0), (0, 191, 191), (0, 191, 0), (191, 0, 191),
                 (191, 0, 0), (0, 0, 191), (0, 0, 0), (60, 60, 60), (200, 120, 60), (60, 120, 200), (230, 180, 150),
                 (30, 90, 40), (128, 128, 128), (255, 220, 40)]


def stream_picture(width=WIDTH, height=HEIGHT, colors=STREAM_COLORS):
    row = b"".join(bytes((*colors[x * len(colors) // width], 255)) for x in range(width))
    return row * height


class FakeStream:
    """zerocopy.Stream, with pictures at the times (seconds from the first pull) given:
    [(time, (texture, size))]. Like gamescope, it sends nothing in between; past
    its last one with ends set, the stream has ended. With views, {app: picture}, it
    sends that of the one asked for in place of each, and one at once as that changes."""

    def __init__(self, pictures, ends=False, views=None, app=0, shared=False):
        self.pictures, self.ends, self.begun = list(pictures), ends, None
        self.views, self.asked, self.shared, self.at_once = views, app, shared, None
        self.focused = []

    def focus(self, app):
        self.focused.append(app)
        if not self.shared:
            self.asked, self.at_once = app, time.monotonic() + 0.02 if self.views else None

    def pull(self, timeout):
        now = time.monotonic()
        self.begun = self.begun or now
        while self.at_once and self.pictures and self.begun + self.pictures[0][0] < self.at_once:
            self.pictures.pop(0)  # of what was shown before
        if not self.pictures and self.ends:
            raise RuntimeError("the PipeWire stream ended")
        due = self.begun + self.pictures[0][0] if self.pictures else now + 60
        if self.at_once and self.at_once <= max(due, now) and self.at_once <= now + timeout:
            time.sleep(max(self.at_once - now, 0))
            self.at_once = None
            return self.views[self.asked]
        if due > now + timeout:
            time.sleep(max(timeout, 0))
            return None
        time.sleep(max(due - now, 0))
        picture = self.pictures.pop(0)[1]
        return self.views[self.asked] if self.views else picture

    def close(self):
        pass


class FakePipeWire:
    """What zerocopy.Stream calls of libpipewire, without its thread: the test tells the format
    and hands over the frames, as that thread would."""
    refuses = False

    def __init__(self):
        self.lock, self.calls, self.formats, self.queued, self.waiting = threading.RLock(), [], [], [], []
        self.buffers, self.pitch, self.file = {}, 5120, tempfile.TemporaryFile()
        self.file.truncate(5120 * 800)

    def close(self):
        self.file.close()

    def __getattr__(self, name):
        if not name.startswith("pw_"):
            raise AttributeError(name)
        return lambda *_: self.calls.append(name) or (-1 if self.refuses and name == "pw_stream_connect" else 1)

    def pw_thread_loop_lock(self, _):
        self.lock.acquire()

    def pw_thread_loop_unlock(self, _):
        self.lock.release()

    @property
    def asked(self):
        return struct.unpack("=q", self.formats[-1][0x70001])[0]

    def note(self, pods, count):
        for address in pods[:count]:
            told = zerocopy.pod_properties(address)
            if 0x70001 in told:
                self.formats.append(told)

    def pw_stream_connect(self, _stream, _direction, _target, _flags, pods, count):
        self.note(pods, count)
        return -1 if self.refuses else 0

    def pw_stream_update_params(self, _stream, pods, count):
        self.note(pods, count)
        return 0

    def pw_stream_dequeue_buffer(self, _):
        return self.waiting.pop(0) if self.waiting else None

    def pw_stream_queue_buffer(self, _, buffer):
        self.queued.append(buffer)
        return 0

    def tell(self, stream, size, app, form=8, linear=True):
        """form: BGRx as SPA numbers it, unless another's. linear: with a modifier, as for DMA-BUFs."""
        self.file.truncate(max(5120 * 800, size[0] * 4 * size[1] if size[0] == 1920 and size[1] == 1200 else 0))
        told = zerocopy.pod_object(0x40003, 4, (0x20001, 0, zerocopy.pod(3, struct.pack("=I", form))), *[(0x20002, 0, zerocopy.pod(5, bytes(8)))] * linear, (0x20003, 0, zerocopy.pod(10, struct.pack("=II", *size))), (0x70001, 0, zerocopy.pod(5, struct.pack("=q", app))))
        kept = C.create_string_buffer(told, len(told))
        with self.lock:
            stream.events.param_changed(None, 4, C.addressof(kept))

    def frame(self, stream, flags=0):
        chunk = zerocopy.PwChunk(0, 0, self.pitch, flags)
        data = zerocopy.PwData(type=3, fd=self.file.fileno(), chunk=C.pointer(chunk))
        inner = zerocopy.SpaBuffer(0, 1, None, C.pointer(data))
        buffer = zerocopy.PwBuffer(C.pointer(inner))
        address = C.addressof(buffer)
        self.buffers[address] = buffer, inner, data, chunk
        with self.lock:
            self.waiting.append(address)
            stream.events.process(None)
        return address


class FakeShot:
    """zerocopy.Screenshot: its picture after a few looks, none, or an error."""

    def __init__(self, answer, looks=3):
        self.answer, self.looks, self.closed = answer, looks, False

    def picture(self):
        self.looks -= 1
        if self.looks > 0:
            return None
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def close(self):
        self.closed = True


def fake_pipewire_main():
    """zerocopy.py --pipewire in a process of its own, gamescope's stream being a test
    picture at 60 a second (Recording)."""
    def stream(gles, app=0):
        print("[warning] the stream is asked for", app, file=sys.stderr, flush=True)
        texture = rgb_texture(gles, WIDTH, HEIGHT, stream_picture())
        return FakeStream([(n / 60, (texture, (WIDTH, HEIGHT))) for n in range(6000)], app=app)
    zerocopy.Stream = stream
    zerocopy.main()


class Pacing(unittest.TestCase):
    """zerocopy.Pacer with made-up times."""

    @staticmethod
    def record(arrivals, seconds, fps=60):
        """The picture (number) in each frame of the video."""
        pacer, video, shown = zerocopy.Pacer(fps, 0.0), [], 0
        arrivals, now = [(at, n) for n, at in enumerate(arrivals, 1)], 0.0
        video += [shown] * pacer.due(now)
        while now < seconds:
            wake = now + pacer.wait(now) + 1e-6
            if arrivals and arrivals[0][0] <= wake:
                now, shown = arrivals.pop(0)
                pacer.new = True
            else:
                now = wake
            video += [shown] * pacer.due(now)
        return video

    @staticmethod
    def vblanks(source_fps, refresh=90, seconds=12, offset=0.004):
        """When a source's pictures reach the stream: at the display's next refresh."""
        return [(int((n / source_fps + offset) * refresh) + 1) / refresh for n in range(1, int(source_fps * seconds))]

    def steps(self, source_fps, fps=60, **more):
        video = self.record(self.vblanks(source_fps, **more), 10, fps)
        self.assertAlmostEqual(len(video), 10 * fps, delta=2)  # the rate is constant
        self.assertEqual(video, sorted(video))
        return [b - a for a, b in zip(video, video[1:])][fps // 2:]

    def test_a_60_fps_game_keeps_every_frame(self):
        # On a 90 Hz screen its frames come 1 and 2 refreshes apart: a plain 60 Hz
        # timer repeats and skips up to half of them.
        for offset in (0.0, 0.002, 0.004, 0.006, 0.008, 0.01):
            with self.subTest(offset=offset):
                steps = self.steps(60, offset=offset)
                self.assertEqual(set(steps), {1})

    def test_other_rates(self):
        for source, repeats, skips in ((47, 13 / 60, 0), (72, 0, 12 / 60), (90, 0, 30 / 60), (30, 0.5, 0)):
            with self.subTest(source=source):
                steps = self.steps(source)
                self.assertAlmostEqual(steps.count(0) / len(steps), repeats, delta=0.02)
                self.assertAlmostEqual(sum(step > 1 for step in steps) / len(steps), skips, delta=0.02)
                self.assertLessEqual(max(steps), 2)

    def test_recording_rates(self):
        self.assertEqual(set(self.steps(60, fps=30)), {2})
        self.assertEqual(set(self.steps(90, fps=90)), {1})

    def test_a_still_screen_repeats_the_last_picture(self):
        video = self.record([0.5, 0.517], 3)
        self.assertAlmostEqual(len(video), 180, delta=2)
        self.assertEqual(video[-1], 2)
        self.assertEqual(video.count(1), 1)

    def test_late_frames_are_caught_up(self):
        pacer = zerocopy.Pacer(60, 0.0)
        self.assertEqual(pacer.due(0.0), 1)
        self.assertAlmostEqual(pacer.due(0.5), 30, delta=1)  # the encoder was held up
        self.assertEqual(pacer.due(0.5), 0)


class PipeWire(unittest.TestCase):
    """zerocopy's PipeWire side with a stream given here."""

    @classmethod
    def setUpClass(cls):
        cls.gles = zerocopy.Gles()
        cls.picture = rgb_texture(cls.gles, WIDTH, HEIGHT, stream_picture()), (WIDTH, HEIGHT)

    def capture(self, stream, seconds=0.6, shot=None, size=(WIDTH, HEIGHT), view=None):
        """(Matroska, what it printed). shot: a stand-in for zerocopy's own, or False for that itself."""
        stop, shots = [], []

        def screenshot():
            shots.append(shot or FakeShot(OSError("no gamescope")))
            return shots[-1]

        timer = threading.Timer(seconds, stop.append, [True])
        read_err, write_err = os.pipe()
        with tempfile.TemporaryFile() as out, os.fdopen(read_err) as reader:
            args = types.SimpleNamespace(pipewire=size, fps=60, kbps=50000, video_codec="h264",
                                         render_node=zerocopy.RENDER_NODE, output=fd_path(out))
            stderr, sys.stderr = sys.stderr, os.fdopen(write_err, "w")
            timer.start()
            try:
                encoder = zerocopy.Encoder
                with unittest.mock.patch.object(zerocopy, "Encoder", lambda *args: self.__dict__.setdefault("encoders", []).append(encoder(*args)) or self.encoders[-1]):
                    zerocopy.record_stream(self.gles, stream, args, stop, None if shot is False else screenshot, *([view] if view else []))
            finally:
                sys.stderr.close()
                sys.stderr = stderr
                timer.cancel()
            out.seek(0)
            self.shots = shots
            return out.read(), reader.read()

    @staticmethod
    def frames(text):
        return int(main.PROGRESS_FRAME_RE.match(text.split("\n")[-3]).group(1))

    def test_fit(self):
        self.assertEqual(zerocopy.fit((1280, 800), (1280, 800)), (0, 0, 1280, 800))
        self.assertEqual(zerocopy.fit((1920, 1080), (1280, 800)), (0, 40, 1280, 720))
        self.assertEqual(zerocopy.fit((640, 800), (1280, 800)), (320, 0, 640, 800))

    def test_colors_are_the_streams(self):
        h264, text = self.capture(FakeStream([(n / 60, self.picture) for n in range(60)]))
        self.assertEqual(self.shots, [])
        self.assertAlmostEqual(self.frames(text), 36, delta=6)
        self.assertEqual(len(main.INPUT_START_RE.findall(text)), 1)
        for got, want in zip(bar_colors(decoded_rgb(h264)), STREAM_COLORS):
            self.assertLessEqual(max(abs(a - b) for a, b in zip(got, want)), 4, f"{got} vs {want}")

    def test_drawing_held_up_by_the_game_keeps_the_time(self):
        """50 ms a picture, as beside a game at 20 fps: a second of it is a second of video,
        ended at once (of the planes: PlaneTimes)."""
        draw = zerocopy.Converter.draw

        def slowly(*args):
            draw(*args)
            time.sleep(0.05)

        with unittest.mock.patch.object(zerocopy.Converter, "draw", slowly):
            begun = time.monotonic()
            h264, text = self.capture(FakeStream([(n / 20, self.picture) for n in range(60)]), seconds=1)
            self.assertLess(time.monotonic() - begun, 1.6)
        self.assertAlmostEqual(self.frames(text), 60, delta=8)
        for got, want in zip(bar_colors(decoded_rgb(h264, 40)), STREAM_COLORS):
            self.assertLessEqual(max(abs(a - b) for a, b in zip(got, want)), 4, f"{got} vs {want}")

    def test_a_still_screen_starts_with_a_screenshot(self):
        shot = FakeShot(self.picture)
        begun = time.time()
        h264, text = self.capture(FakeStream([]), seconds=1.2, shot=shot)
        started = float(main.INPUT_START_RE.search(text).group(1)) - begun
        self.assertGreater(started, zerocopy.FIRST_FRAME_SEC)
        self.assertLess(started, 1.0)
        self.assertTrue(shot.closed)
        self.assertGreater(self.frames(text), 20)
        self.assertLessEqual(max(abs(a - b) for a, b in zip(bar_colors(decoded_rgb(h264))[6], STREAM_COLORS[6])), 4)

    def test_no_screenshot_waits_for_the_stream(self):
        for answer in (OSError("no file"), RuntimeError("the screenshot could not be read")):
            with self.subTest(answer=answer):
                begun = time.time()
                _, text = self.capture(FakeStream([(0.8, self.picture)]), seconds=1.4, shot=FakeShot(answer))
                self.assertIn("no screenshot for the first picture", text)
                # 0 s of the video is that picture's, not the capture's start: the sound is cut to it.
                self.assertGreater(float(main.INPUT_START_RE.search(text).group(1)) - begun, 0.8)
                self.assertTrue(self.shots[0].closed)

    def test_stopped_before_any_picture(self):
        h264, text = self.capture(FakeStream([]), seconds=0.6)
        self.assertEqual((h264, self.frames(text)), (b"", 0))
        self.assertIsNone(main.INPUT_START_RE.search(text))

    def test_another_size_is_fitted(self):
        """The screen changes size while recording: scaled, its shape kept."""
        wide = rgb_texture(self.gles, 1920, 1080, stream_picture(1920, 1080)), (1920, 1080)
        h264, _ = self.capture(FakeStream([(0, self.picture)] + [(n / 60, wide) for n in range(6, 40)]))
        rgb = decoded_rgb(h264, 25)
        self.assertEqual(len(rgb), WIDTH * HEIGHT * 3)
        for got, want in zip(bar_colors(rgb), STREAM_COLORS):
            self.assertLessEqual(max(abs(a - b) for a, b in zip(got, want)), 4, f"{got} vs {want}")
        for row in (10, HEIGHT - 10):
            self.assertLessEqual(max(max(color) for color in bar_colors(rgb, row)), 2)

    def test_buffer_fits(self):
        self.assertTrue(zerocopy.buffer_fits(5120 * 800, 1280, 800, 0, 5120))
        self.assertTrue(zerocopy.buffer_fits(3584 * 534, 854, 534, 0, 3584))  # rows padded
        self.assertFalse(zerocopy.buffer_fits(5120 * 800, 1920, 1080, 0, 5120))
        self.assertFalse(zerocopy.buffer_fits(7680 * 1080, 1280, 800, 0, 7680))
        self.assertFalse(zerocopy.buffer_fits(5120 * 720, 1280, 800, 0, 5120))

    def stream(self, app=0, given=None):
        """zerocopy.Stream on a stand-in of libpipewire (FakePipeWire), showing given."""
        pipewire = FakePipeWire()
        self.addCleanup(pipewire.close)
        gles = types.SimpleNamespace(image=lambda fds, code, width, height, *_: (width, height), texture=lambda image: image,
                                     destroy_image=lambda *_: None, delete_texture=lambda texture: None, display=None)
        with unittest.mock.patch.object(zerocopy, "libpipewire", lambda: pipewire):
            made = zerocopy.Stream(gles, app)
        made.told = lambda size=(1280, 800), app=None: pipewire.tell(made, size, pipewire.asked if app is None else app)
        made.frame = lambda flags=0: pipewire.frame(made, flags)
        made.told((1280, 800), given)
        return made

    def test_what_the_stream_is_asked_for(self):
        def properties(pod):
            kept = C.create_string_buffer(pod, len(pod))
            return zerocopy.pod_properties(C.addressof(kept))
        asked = zerocopy.stream_format(1091500)
        self.assertEqual(len(asked) % 8, 0)
        told = properties(asked)
        self.assertEqual({key: int.from_bytes(value, "little") for key, value in told.items()},
                         {1: 2, 2: 1, 0x20001: 8, 0x20002: 0, 0x70001: 1091500})
        self.assertEqual(struct.unpack("=i", properties(zerocopy.stream_buffers())[6]), (8,))
        # As gamescope answers: a choice with one value, and two of them for a range.
        choice = zerocopy.pod(19, struct.pack("=IIII", 0, 0, 8, 5) + struct.pack("=q", 769))
        ranged = zerocopy.pod(19, struct.pack("=IIII", 1, 0, 8, 10) + struct.pack("=IIIIII", 1280, 800, 1, 1, 4096, 4096))
        told = properties(zerocopy.pod_object(0x40003, 4, (0x70001, 0, choice), (0x20003, 0, ranged), (1, 0, zerocopy.pod(3, bytes(4)))))
        self.assertEqual((struct.unpack("=q", told[0x70001]), struct.unpack("=II", told[0x20003]), told[1]), ((769,), (1280, 800), bytes(4)))

    def test_the_streams_buffers_go_back(self):
        """All but the one that is drawn from, and a newer one that waits."""
        stream = self.stream()
        pipewire = stream.pw
        self.assertIsNone(stream.pull(0))
        first, second = stream.frame(), stream.frame()
        self.assertEqual(pipewire.queued, [first])
        self.assertEqual(stream.pull(0), ((1280, 800), (1280, 800)))
        third, broken = stream.frame(), stream.frame(flags=1)
        self.assertEqual(pipewire.queued, [first, broken])
        stream.pull(0)
        self.assertEqual(pipewire.queued, [first, broken, second])
        # The screen changes size: gamescope takes them all back.
        fourth = stream.frame()
        for buffer in (third, fourth):
            stream.events.remove_buffer(None, buffer)
        self.assertIsNone(stream.pull(0))
        self.assertEqual(pipewire.queued, [first, broken, second])
        stream.told((1920, 1200))
        pipewire.pitch = 7680
        stream.frame()
        self.assertEqual(stream.pull(0)[1], (1920, 1200))
        self.assertEqual(pipewire.queued, [first, broken, second])
        stream.close()
        self.assertEqual(pipewire.calls[-3:], ["pw_stream_destroy", "pw_thread_loop_stop", "pw_thread_loop_destroy"])

    def test_another_app_of_the_stream(self):
        """Nothing of the one before is pulled once another is asked for."""
        stream = self.stream(1091500)
        pipewire = stream.pw
        self.assertEqual((pipewire.asked, stream.app, stream.shared), (1091500, 1091500, False))
        before = stream.frame()
        stream.focus(0)
        self.assertEqual((pipewire.asked, pipewire.queued), (0, [before]))
        stream.told(app=1091500)  # on its way already, as the frame
        late = stream.frame()
        self.assertEqual(pipewire.queued, [before, late])
        self.assertIsNone(stream.pull(0))
        stream.told()
        stream.frame()
        self.assertIsNotNone(stream.pull(0))
        asked = len(pipewire.formats)
        stream.focus(0)
        self.assertEqual((len(pipewire.formats), stream.shared), (asked, False))
        # Another has changed it since, which is told with the next change of the screen's size only.
        with contextlib.redirect_stderr(io.StringIO()):
            stream.told(app=1091500)
        stream.frame()
        self.assertTrue(stream.shared)
        self.assertIsNotNone(stream.pull(0))

    def test_apps_asked_for_one_right_after_another(self):
        """Each is told of, one after another: none of them is another's doing."""
        stream = self.stream(1091500)
        for app in (0, 42, 0, 7):
            stream.focus(app)
        for app in (0, 42, 0):
            stream.told(app=app)
            stream.frame()
            self.assertEqual((stream.shared, stream.pull(0)), (False, None), app)
        stream.told()
        stream.frame()
        self.assertEqual((stream.app, stream.shared), (7, False))
        self.assertIsNotNone(stream.pull(0))
        # All told: one of them now is another's.
        with contextlib.redirect_stderr(io.StringIO()):
            stream.told(app=42)
        self.assertTrue(stream.shared)

    def test_a_stream_of_anothers_is_left_as_it_is(self):
        """Steam's own recording was there first: what it asked for is what is sent."""
        told = io.StringIO()
        with contextlib.redirect_stderr(told):
            stream = self.stream(0, given=769)
        self.assertIn("shows app 769 for it", told.getvalue())
        stream.frame()
        self.assertIsNotNone(stream.pull(0))
        asked = len(stream.pw.formats)
        stream.focus(1091500)
        self.assertEqual((stream.shared, len(stream.pw.formats)), (True, asked))
        stream.frame()
        self.assertIsNotNone(stream.pull(0))

    def test_a_stream_in_anothers_format_is_an_error_at_once(self):
        """Steam's own recording was there first, in NV12 and not in DMA-BUFs: frames of it cannot
        be read, or none come, and a recording would stand still."""
        for form, linear in ((23, False), (23, True), (8, False)):
            stream = self.stream(1091500)
            asked = stream.pw.calls[:], len(stream.pw.formats)
            timer = threading.Timer(0.1, stream.pw.tell, (stream, (1280, 800), 1091500, form, linear))  # while it is waited for
            timer.start()
            self.addCleanup(timer.join)
            began = time.monotonic()
            with self.assertRaisesRegex(RuntimeError, "^the PipeWire stream is in another's format$"):
                stream.pull(5)
            self.assertLess(time.monotonic() - began, 1)
            self.assertEqual((stream.pw.calls, len(stream.pw.formats)), asked)
        self.assertEqual(main.STREAM_TAKEN_ERROR, "the PipeWire stream is in another's format")

    def test_what_ends_the_stream(self):
        for states, error in ((((0, 1, None), (1, 2, None), (2, 3, None), (3, 2, None), (2, 0, None)), "the PipeWire stream ended"),
                              (((3, -1, b"no more buffers"), (-1, 0, None)), "PipeWire: no more buffers")):
            stream = self.stream()
            timer = threading.Timer(0.1, lambda: [stream.events.state_changed(None, *state) for state in states])
            timer.start()
            with self.subTest(error), self.assertRaisesRegex(RuntimeError, error):
                stream.pull(5)
            timer.join()
        with unittest.mock.patch.object(FakePipeWire, "refuses", True), self.assertRaisesRegex(RuntimeError, "cannot be connected to"):
            self.stream()
        with unittest.mock.patch.object(zerocopy.C, "CDLL", side_effect=OSError("cannot open shared object file")), \
                self.assertRaisesRegex(RuntimeError, "no libpipewire: cannot open"):
            zerocopy.libpipewire()

    def views(self, *apps):
        """{app: a picture of one color}, and the colors."""
        colors = dict(zip(apps, ((250, 250, 0), (200, 30, 30), (30, 60, 200))))
        return {app: (rgb_texture(self.gles, WIDTH, HEIGHT, bytes((*color, 255)) * (WIDTH * HEIGHT)), (WIDTH, HEIGHT)) for app, color in colors.items()}, colors

    def shown(self, video, colors):
        """The app in each frame of the video."""
        rgb = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-vf", "crop=8:8:640:400,scale=1:1:flags=area,format=rgb24", "-f", "rawvideo", "-"],
                             input=video, capture_output=True, check=True).stdout
        return [min(colors, key=lambda app: sum(abs(a - b) for a, b in zip(colors[app], rgb[i:i + 3]))) for i in range(0, len(rgb), 3)]

    def test_the_game_alone(self):
        """The stream is asked for each view, and its last picture stays until the first of it."""
        views, colors = self.views(0, 7, 42)
        for name, pictures in (("a game at 60", [(n / 60, None) for n in range(200)]), ("a still one", [(0, None)])):
            stream, view = FakeStream(pictures, views=views, app=7), zerocopy.StreamView(7)
            timers = [threading.Timer(at, view.show, [app]) for at, app in ((0.3, 42), (0.6, "all"), (0.9, 7))]
            with self.subTest(name):
                for timer in timers:
                    timer.start()
                video, _ = self.capture(stream, seconds=1.2, view=view)
                self.assertEqual(stream.focused, [42, 0, 7])
                runs = [(app, len(list(run))) for app, run in itertools.groupby(self.shown(video, colors))]
                self.assertEqual([app for app, _ in runs], [7, 42, 0, 7])
                for (_, frames), want in zip(runs, (19, 18, 18, 17)):
                    self.assertAlmostEqual(frames, want, delta=5)
        # Another one in front before the first frame is encoded.
        stream = FakeStream([(0, None)], views=views, app=7)
        video, _ = self.capture(stream, seconds=0.3, view=zerocopy.StreamView(42))
        self.assertEqual([app for app, _ in itertools.groupby(self.shown(video, colors))][-1], 42)
        for what in ("game", 0, -7, True, "7", None):
            self.assertRaises(ValueError, view.show, what)

    def test_the_game_alone_begins_with_the_game(self):
        """gamescope sends nothing of a still game it has shown before, but as it is asked for
        anew. A screenshot would be of what is in front, a menu of Steam's say."""
        views, colors = self.views(0, 7)
        stream = FakeStream([], views=views, app=7)
        with unittest.mock.patch.object(zerocopy, "Screenshot", side_effect=AssertionError):
            video, text = self.capture(stream, seconds=1.2, view=zerocopy.StreamView(7), shot=False)
            self.assertEqual(stream.focused, [0, 7])
            self.assertGreater(self.frames(text), 30)
            self.assertEqual(set(self.shown(video, colors)), {7})
            # Not even then: black until there is one.
            stream = FakeStream([(1.4, views[7])], app=7)
            video, _ = self.capture(stream, seconds=2, view=zerocopy.StreamView(7), shot=False)
        colors["black"] = 0, 0, 0
        runs = [(app, len(list(run))) for app, run in itertools.groupby(self.shown(video, colors))]
        self.assertEqual([app for app, _ in runs], ["black", 7])
        self.assertGreater(runs[1][1], 25)

    def test_a_recording_of_the_game_alone_has_all_of_the_screen(self):
        """From its first frame on, whether pictures wait for their frame or none comes by itself."""
        views, colors = self.views(0, 7)
        for name, pictures in (("a game at 90", [(n / 90, None) for n in range(300)]), ("a still one", [(0, None)])):
            stream, view, spans = FakeStream(pictures, views=views, app=7), zerocopy.StreamView(7), []

            def recordings():
                time.sleep(0.3)
                for n in range(7):
                    time.sleep(0.09 + n * 0.003)
                    asked = time.monotonic()
                    view.record(True)
                    took, first = time.monotonic() - asked, self.encoders[-1].frames_sent
                    time.sleep(0.06)
                    spans.append((first, self.encoders[-1].frames_sent, took))
                    view.record(False)
            with self.subTest(name):
                thread = threading.Thread(target=recordings)
                thread.start()
                video, _ = self.capture(stream, seconds=2, view=view)
                thread.join()
                shown = self.shown(video, colors)
                for first, last, took in spans:
                    self.assertGreater(last, first)
                    self.assertEqual(shown[first:last], [0] * (last - first), (first, last, shown))
                    self.assertLess(took, 0.15)
                self.assertTrue(all(7 in shown[last + 3:first] for (_, last, _), (first, _, _) in zip(spans, spans[1:])), shown)
                self.assertEqual(set(shown[spans[-1][1] + 4:]), {7})
        # Asked for with a picture that waits for its frame, which is not shown for it any more.
        view, noted = zerocopy.StreamView(7), []

        class Asking(FakeStream):
            def pull(self, timeout):
                picture = super().pull(timeout)
                self.count = getattr(self, "count", 0) + bool(picture)
                if picture and self.asked == 7 and self.count % 5 == 0:
                    view.recorded = True
                return picture

        def is_whole():
            noted.append(self.encoders[-1].frames_sent - 1)
            view.recorded = False
        view.whole.set = is_whole
        video, _ = self.capture(Asking([(n / 90, None) for n in range(300)], views=views, app=7), seconds=1.8, view=view)
        self.assertGreater(len(noted), 8)
        shown = self.shown(video, colors)
        self.assertEqual([shown[frame] for frame in noted], [0] * len(noted), (noted, shown))
        # Where the stream is another's, a recording waits for nothing that will not come.
        stream, view = FakeStream([(n / 60, None) for n in range(100)], views=views, app=7, shared=True), zerocopy.StreamView(7)
        took = []
        timer = threading.Timer(0.3, lambda: took.append((time.monotonic(), view.record(True), time.monotonic())))
        timer.start()
        self.capture(stream, seconds=0.8, view=view)
        self.assertLess(took[0][2] - took[0][0], 0.15)

    def test_frames_told_in_another_size_are_left_out(self):
        """The first frame after the screen changed size: told 1920x1080, its buffer
        1280x800. The next good one is used; nothing but such frames is an error."""
        def stream(told):
            made = self.stream()
            frames = iter(told)

            def come():
                while not done.wait(0.01) and (size := next(frames, None)):
                    made.told(size)
                    made.frame()
            done = threading.Event()
            thread = threading.Thread(target=come, daemon=True)
            self.addCleanup(thread.join)
            self.addCleanup(done.set)
            thread.start()
            return made

        old, new = (1920, 1080), (1280, 800)
        self.assertEqual(stream([old, old, new]).pull(0.5), (new, new))
        # None after it, as from a still screen: the caller takes a screenshot.
        self.assertIsNone(stream([old]).pull(0.5))
        with self.assertRaisesRegex(RuntimeError, "size is not its buffers'"):
            stream([old] * 100).pull(5)
        # Few at a time are no reason to end.
        told = stream([old, new] * 20)
        self.assertEqual({told.pull(0.5) for _ in range(20)}, {(new, new)})

    def test_the_streams_end_ends_the_capture(self):
        with self.assertRaisesRegex(RuntimeError, "stream ended"):
            self.capture(FakeStream([(0, self.picture)], ends=True))

    def test_screenshot_is_read_whole_or_not_at_all(self):
        class Asked:
            def __init__(self, command, **_):
                self.command = command

            def kill(self):
                pass

            wait = kill

        original = zerocopy.subprocess.Popen
        zerocopy.subprocess.Popen = Asked
        try:
            shot = zerocopy.Screenshot(self.gles)
        finally:
            zerocopy.subprocess.Popen = original
        self.assertEqual(shot.asked.command, ["gamescopectl", "screenshot", shot.path])
        self.assertIsNone(shot.picture())
        png = subprocess.run(["ffmpeg", "-v", "error", "-f", "rawvideo", "-pixel_format", "rgba", "-video_size",
                              f"{WIDTH}x{HEIGHT}", "-i", "-", "-f", "image2pipe", "-c:v", "png", "-"],
                             input=stream_picture(), capture_output=True, check=True).stdout
        with open(shot.path, "wb") as file:
            file.write(png[:-20])
        self.assertIsNone(shot.picture())  # still being written
        with open(shot.path, "wb") as file:
            file.write(png)
        texture, size = shot.picture()
        self.assertTrue(texture)
        self.assertEqual(size, (WIDTH, HEIGHT))
        shot.close()
        self.assertFalse(os.path.exists(shot.folder))


GAME, OVERLAY, CURSOR, MURA, CRTC = 80, 87, 96, 105, 118
XR24, AR24 = zerocopy.fourcc("XR24"), zerocopy.fourcc("AR24")


class PlaneBuffer:
    """A linear GBM buffer of rectangles (x, y, width, height, (r, g, b, a) of 255), over clear black."""

    def __init__(self, gles, rects, size=(WIDTH, HEIGHT), format_=AR24, paint=AR24, one=255):
        """paint: the same layout in a format GLES draws into. one: a color's 1.0."""
        ScreenBuffer.declare(gles.gbm)
        self.gbm, self.size, self.format, self.claims = gles.gbm, size, format_, format_
        # GBM_BO_USE_RENDERING | GBM_BO_USE_LINEAR
        self.bo = C.c_void_p(gles.gbm.gbm_bo_create(gles.device, *size, format_, 4 | 16))
        assert self.bo, "GBM made no linear buffer"
        self.pitch = gles.gbm.gbm_bo_get_stride_for_plane(self.bo, 0)
        fd = gles.gbm.gbm_bo_get_fd(self.bo)
        try:
            image = gles.image([fd], paint, *size, [0], [self.pitch], 0)
        finally:
            os.close(fd)
        gl = gles.gl
        gl.glClearColor.argtypes = [C.c_float] * 4
        gl.glBindFramebuffer(zerocopy.GL_FRAMEBUFFER, gles.framebuffer(gles.texture(image)))
        gl.glEnable(0x0C11)  # SCISSOR_TEST
        for x, y, width, height, color in [(0, 0, *size, (0, 0, 0, 0))] + rects:
            gl.glScissor(x, y, width, height)
            gl.glClearColor(*[value / one for value in color])
            gl.glClear(0x4000)
        gl.glDisable(0x0C11)
        gl.glFinish()

    def reply(self, plane, fb_id):
        """(main.PLANE_REPLY's bytes, fds), as the plugin sends them."""
        return (main.PLANE_REPLY.pack(plane, CRTC, fb_id, *self.size, self.claims, 0, 1, 0, 0, 0, 0,
                                      self.pitch, 0, 0, 0), [self.gbm.gbm_bo_get_fd(self.bo)])


def full_place(**changes):
    place = zerocopy.Place(src=(0, 0, WIDTH, HEIGHT), dst=(0, 0, WIDTH, HEIGHT), alpha=1.0, blend="Pre-multiplied",
                           zpos=3, primary=False, skip=False, hdr=False, composited=False)
    return place._replace(**changes)


class FakeScreen:
    """zerocopy.Display, and the plugin's side of its buffers (grab_planes).
    planes: {plane: (fb id, Place)} as they are on now; buffers: {fb id: PlaneBuffer}."""
    size, crtc, refresh = (WIDTH, HEIGHT), CRTC, 90

    def __init__(self, planes, buffers):
        self.planes, self.buffers, self.asked, self.waits = dict(planes), dict(buffers), 0, 0
        self.becomes = None  # the size of another screen, until find() sees it
        self.output_hdr, self.hdr_becomes = False, None  # HDR turned on or off, until output_changed() sees it
        self.each = lambda screen: None  # called at every refresh

    @property
    def mode(self):
        return self.size

    def lit(self):
        return {plane: fb_id for plane, (fb_id, _) in self.planes.items()}

    def shown(self, plane):
        return (self.planes[plane][0], CRTC) if plane in self.planes else (0, 0)

    def game(self, lit):
        return next((plane for plane in lit if self.planes[plane][1].primary), None)

    def shape(self, fb_id):
        buffer = self.buffers[fb_id]
        return *buffer.size, buffer.claims, 0

    def place(self, plane):
        """With the fb id, as one look at the plane gives both."""
        return self.planes[plane][1]._replace(fb=self.planes[plane][0]) if plane in self.planes else None

    def same_size(self):
        return self.becomes is None

    def output_changed(self):
        if self.hdr_becomes is None:
            return False
        self.output_hdr, self.hdr_becomes = self.hdr_becomes, None
        return True

    def find(self):
        if not self.planes:
            return False
        self.size, self.becomes = self.becomes, None
        return True

    def wait(self):
        time.sleep(1 / self.refresh - time.monotonic() % (1 / self.refresh))
        self.waits += 1
        self.each(self)

    def close(self):
        pass

    def grab_planes(self):
        self.asked += 1
        replies = [self.buffers[fb_id].reply(plane, fb_id) for plane, (fb_id, _) in self.planes.items()]
        return (main.PLANES_COUNT.pack(len(replies)) + b"".join(reply for reply, _ in replies),
                [fd for _, fds in replies for fd in fds])


class ScreenPlanes(unittest.TestCase):
    """KMS: the screen's planes blended by zerocopy."""

    @classmethod
    def setUpClass(cls):
        cls.gles = zerocopy.Gles()
        step = WIDTH // BARS
        cls.game = PlaneBuffer(cls.gles, [(i * step, 0, step, HEIGHT, (*color, 0))  # its alpha says nothing
                                          for i, color in enumerate(STREAM_COLORS)], format_=XR24)

    def capture(self, screen, seconds=0.5, forced=None, told=None, hooks=None, hdr=False, changed=None, size=None,
                codec="h264", game_hdr=None, view=None):
        """(frames recorded, Matroska)"""
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        server = threading.Thread(target=main.serve_screen, args=(theirs, screen.grab_planes, told, changed, game_hdr),
                                  daemon=True)
        server.start()
        stop = []
        timer = threading.Timer(seconds, stop.append, [True])
        stderr, sys.stderr = sys.stderr, open(os.devnull, "w", encoding="utf-8")
        try:
            with tempfile.TemporaryFile() as out:
                self.encoder = encoder = zerocopy.Encoder(self.gles, *(size or screen.size), 60, 50000, fd_path(out), codec=codec)
                self.planes = zerocopy.Planes(self.gles, ours, screen, force=(forced if forced is not None else []).append,
                                              hdr=hdr, use=(compositor := zerocopy.Compositor(self.gles, hooks, codec == "hdr10")).use,
                                              frame=size)
                timer.start()
                zerocopy.record_planes(screen, self.planes, compositor, encoder, 60, stop, *([view] if view else []))
                out.seek(0)
                return encoder.frames_sent, out.read()
        finally:
            sys.stderr.close()
            sys.stderr = stderr
            timer.cancel()
            ours.close()
            server.join(5)

    def assertColor(self, rgb, at, want, near=4):
        got = tuple(rgb[(at[1] * WIDTH + at[0]) * 3:][:3])
        self.assertLessEqual(max(abs(a - b) for a, b in zip(got, want)), near, f"{got} vs {want} at {at}")

    def test_planes_are_blended_as_the_display_does(self):
        overlay = PlaneBuffer(self.gles, [(0, 0, WIDTH, 100, (0, 0, 0, 128)), (0, 100, WIDTH, 100, (100, 0, 0, 255))])
        straight = PlaneBuffer(self.gles, [(0, 0, 64, 64, (255, 255, 255, 128))], size=(64, 64))
        white = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (255, 255, 255, 255))])
        screen = FakeScreen({
            # Not in their order from bottom to top: zpos says it.
            MURA: (4, full_place(zpos=10, skip=True)),
            OVERLAY: (2, full_place(zpos=8)),
            CURSOR: (3, full_place(zpos=9, src=(0, 0, 64, 64), dst=(600, 500, 128, 32), alpha=0.5, blend="Coverage")),
            GAME: (1, full_place(primary=True)),
        }, {1: self.game, 2: overlay, 3: straight, 4: white})
        frames, h264 = self.capture(screen)
        self.assertAlmostEqual(frames, 30, delta=4)
        rgb = decoded_rgb(h264)
        for bar, color in enumerate(STREAM_COLORS):
            x = bar * 80 + 40
            self.assertColor(rgb, (x, 700), color)  # the game alone, no mura
            self.assertColor(rgb, (x, 50), [value * 127 / 255 for value in color])  # half black over it
            self.assertColor(rgb, (x, 150), (100, 0, 0))  # covered
        # Twice as wide and half as high as its buffer, a quarter white.
        under = STREAM_COLORS[8]
        self.assertColor(rgb, (660, 516), [value * 0.75 + 64 for value in under], near=5)
        self.assertColor(rgb, (660, 540), under)

    def test_drawing_held_up_by_the_game_keeps_the_time(self):
        """As PipeWire's, the game's picture changing 20 times a second."""
        colors = {n: (n * 60, 200 - n * 60, 90) for n in (1, 2, 3)}
        screen = FakeScreen({GAME: (1, full_place(primary=True))}, {n: PlaneBuffer(
            self.gles, [(0, 0, WIDTH, HEIGHT, (*color, 0))], format_=XR24) for n, color in colors.items()})
        begun = time.monotonic()

        def change(screen):
            screen.planes[GAME] = 1 + int((time.monotonic() - begun) * 20) % 3, full_place(primary=True)
        screen.each = change
        draw = zerocopy.Compositor.draw

        def slowly(*args):
            draw(*args)
            time.sleep(0.05)
        with unittest.mock.patch.object(zerocopy.Compositor, "draw", slowly):
            frames, h264 = self.capture(screen, seconds=1)
        self.assertLess(time.monotonic() - begun, 2)
        self.assertAlmostEqual(frames, 60, delta=8)
        got = decoded_rgb(h264, 40)[(400 * WIDTH + 640) * 3:][:3]
        self.assertLessEqual(min(max(abs(a - b) for a, b in zip(got, color)) for color in colors.values()), 4, tuple(got))

    def test_a_smaller_game_is_scaled_to_its_place(self):
        small = PlaneBuffer(self.gles, [(0, 0, 640, 360, (60, 120, 200, 0))], size=(640, 360), format_=XR24)
        screen = FakeScreen({GAME: (1, full_place(primary=True, src=(0, 0, 640, 360), dst=(0, 40, 1280, 720)))},
                            {1: small})
        rgb = decoded_rgb(self.capture(screen)[1])
        self.assertColor(rgb, (640, 400), (60, 120, 200))
        self.assertColor(rgb, (640, 45), (60, 120, 200))
        self.assertColor(rgb, (640, 20), (0, 0, 0))
        self.assertColor(rgb, (640, 780), (0, 0, 0))

    def test_a_cursor_moves_without_asking_the_plugin(self):
        cursor = PlaneBuffer(self.gles, [(0, 0, 64, 64, (255, 255, 255, 255))], size=(64, 64))
        screen = FakeScreen({GAME: (1, full_place(primary=True)),
                             CURSOR: (3, full_place(zpos=9, src=(0, 0, 64, 64), dst=(0, 400, 64, 64)))},
                            {1: self.game, 3: cursor})

        def move(screen):  # over a still game, one 64 px step a refresh
            screen.planes[CURSOR] = 3, full_place(zpos=9, src=(0, 0, 64, 64), dst=(screen.waits % 20 * 64, 400, 64, 64))
        screen.each = move
        _, h264 = self.capture(screen, seconds=0.45)
        self.assertLessEqual(screen.asked, 2)
        spots = set()
        for index in range(5, 15):
            rgb = decoded_rgb(h264, index)
            spots |= {x // 64 for x in range(32, WIDTH, 64) if min(rgb[(430 * WIDTH + x) * 3:][:3]) > 240
                      and min(STREAM_COLORS[x // 80]) < 200}
        self.assertGreater(len(spots), 5)

    def test_a_buffer_back_under_an_old_id_is_read_anew(self):
        colors = {1: (200, 30, 30), 2: (30, 200, 30), 3: (30, 30, 200)}
        buffers = {n: PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (*color, 0))], format_=XR24)
                   for n, color in colors.items()}
        screen = FakeScreen({GAME: (1, full_place(primary=True))}, {1: buffers[1], 2: buffers[2]})

        def change(screen):
            if screen.waits == 10:
                screen.planes[GAME] = 2, full_place(primary=True)
            elif screen.waits == 40:  # 0.33 s later fb 1 is another buffer
                screen.buffers[1] = buffers[3]
                screen.planes[GAME] = 1, full_place(primary=True)
        screen.each = change
        frames, h264 = self.capture(screen, seconds=0.6)
        self.assertColor(decoded_rgb(h264, 2), (640, 400), colors[1])
        self.assertColor(decoded_rgb(h264, 15), (640, 400), colors[2])
        # Drawn at once, before the half-second look at everything would find it.
        self.assertColor(decoded_rgb(h264, 28), (640, 400), colors[3])

    def test_new_buffers_under_ids_just_in_use_are_read(self):
        """A launcher gives way to its game: gamescope gives the ids of the black pictures
        between them to the game's own buffers at once, of the same shape."""
        black, white = [[PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (level,) * 3 + (0,))], format_=XR24) for _ in range(count)]
                        for level, count in ((0, 2), (200, 4))]
        for ids in (1, 2, 3, 4), (1, 5, 3, 4):
            screen = FakeScreen({GAME: (1, full_place(primary=True))}, dict(enumerate(black, 1)))

            def change(screen):
                step = screen.waits - 40
                if step == 0:
                    screen.buffers.update(zip(ids, white))
                fb_id = 1 + screen.waits // 2 % 2 if step < 0 else ids[step // 2 % 4]
                screen.planes[GAME] = fb_id, full_place(primary=True)
            screen.each = change
            _, h264 = self.capture(screen, seconds=1.2)
            gray = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-vf", "scale=1:1:flags=area,format=gray",
                                   "-f", "rawvideo", "-"], input=h264, capture_output=True, check=True).stdout
            first = next(at for at, level in enumerate(gray) if level > 100)
            self.assertGreater(len(gray) - first, 30)
            self.assertEqual([at for at in range(first, len(gray)) if gray[at] < 100], [], ids)
            self.assertLess(screen.asked, 25)  # not for every picture

    def test_buffers_no_longer_shown_are_let_go(self):
        """A still overlay over a game that makes a new buffer every tenth of a second, one
        under the first one's fb id: a texture would pin each in memory."""
        overlay = PlaneBuffer(self.gles, [(0, 0, WIDTH, 100, (0, 0, 0, 255))])
        buffers = [PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (n * 20, 100, 200, 0))], format_=XR24) for n in range(10)]
        screen = FakeScreen({GAME: (10, full_place(primary=True)), OVERLAY: (2, full_place(zpos=8))},
                            {2: overlay, 10: buffers[0]})
        held, deleted, delete = [], [], self.gles.delete_texture

        def change(screen):
            held.append(len(self.planes.textures))
            n = screen.waits // 9
            if screen.waits % 9 == 0 and n < len(buffers):
                fb_id = 10 + (n if n != 4 else 0)  # 0.3 s after the first was gone
                screen.buffers[fb_id] = buffers[n]
                screen.planes[GAME] = fb_id, full_place(primary=True)
        screen.each = change
        self.gles.delete_texture = lambda texture: (deleted.append(texture), delete(texture))
        try:
            with unittest.mock.patch.object(zerocopy, "BUFFER_KEPT_SEC", 0.4):
                _, h264 = self.capture(screen, seconds=1.6)
        finally:
            del self.gles.delete_texture
        self.assertLessEqual(max(held), 7)
        self.assertEqual(len(deleted), 9)
        self.assertEqual(len(self.planes.textures), 2)  # the last and the overlay
        rgb = decoded_rgb(h264, 80)
        self.assertColor(rgb, (640, 400), (180, 100, 200))
        self.assertColor(rgb, (640, 50), (0, 0, 0))

    def test_gamescope_compositing_by_itself_goes_on(self):
        """A Steam menu's blur: one buffer of another kind for a while, then the planes again."""
        whole = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (90, 90, 90, 255))])
        overlay = PlaneBuffer(self.gles, [(0, 0, WIDTH, 100, (100, 0, 0, 255))])
        apart = {GAME: (1, full_place(primary=True)), OVERLAY: (2, full_place(zpos=8))}
        screen = FakeScreen(apart, {1: self.game, 2: overlay, 5: whole})

        def change(screen):
            if screen.waits == 15:
                screen.planes = {GAME: (5, full_place(primary=True, composited=True))}
            elif screen.waits == 35:
                screen.planes = dict(apart)
        screen.each = change
        forced, told = [], []
        _, h264 = self.capture(screen, seconds=0.7, forced=forced, told=told.append)
        self.assertEqual(forced, [])
        self.assertEqual(told, [True, False])  # for CompositeColors; a game alone says nothing
        for index, want in ((4, (100, 0, 0)), (17, (90, 90, 90)), (32, (100, 0, 0))):
            self.assertColor(decoded_rgb(h264, index), (520, 50), want)

    def flat(self, *color, size=(WIDTH, HEIGHT)):
        return PlaneBuffer(self.gles, [(0, 0, *size, (*color, 255))], size=size)

    def frames_at(self, video, *spots):
        """Each frame's color at each of the spots."""
        def at(x, y):
            rgb = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-vf", f"crop=8:8:{x}:{y},scale=1:1:flags=area,format=rgb24", "-f", "rawvideo", "-"],
                                 input=video, capture_output=True, check=True).stdout
            return [tuple(rgb[i:i + 3]) for i in range(0, len(rgb), 3)]
        return list(zip(*(at(*spot) for spot in spots)))

    def assertFrames(self, frames, spans):
        """frames, one color each, are those of spans: [(color, how many, give or take)]."""
        runs = []
        for color in frames:
            if runs and max(abs(a - b) for a, b in zip(color, runs[-1][0])) <= 6:
                runs[-1][1] += 1
            else:
                runs.append([color, 1])
        self.assertEqual(len(runs), len(spans), runs)
        for (color, count), (want, many, delta) in zip(runs, spans):
            self.assertLessEqual(max(abs(a - b) for a, b in zip(color, want)), 6, runs)
            self.assertAlmostEqual(count, many, delta=delta, msg=runs)

    def test_the_game_alone(self):
        """Neither what is over it nor Steam's home in its place, which gives way in steps as
        the game comes back; a cursor has gamescope composite, and all of that is shown."""
        game, back = (200, 30, 30), (30, 200, 30)
        buffers = dict(enumerate(map(lambda color: self.flat(*color), (game, (250, 250, 0), (0, 0, 250), (120, 120, 120), back, (0, 250, 250))), 1))
        screen = FakeScreen({GAME: (1, full_place(primary=True)), OVERLAY: (2, full_place(zpos=8))}, buffers)
        view = zerocopy.View("game")

        def change(screen):
            n = screen.waits
            if n == 27:
                view.show("hold")
            elif n == 28:
                screen.planes = {GAME: (3, full_place(primary=True))}   # Steam's home, for 0.4 s
            elif n == 64:
                view.show("game")
            elif n == 66:
                screen.planes = {GAME: (4, full_place(primary=True, composited=True))}  # both in one
            elif n == 84:
                screen.planes = {GAME: (5, full_place(primary=True)), OVERLAY: (2, full_place(zpos=8))}
            elif n == 126:
                screen.planes = {GAME: (6, full_place(primary=True, composited=True))}  # the cursor
        screen.each = change
        frames, h264 = self.capture(screen, seconds=1.7, view=view)
        self.assertAlmostEqual(frames, 102, delta=5)  # the rate held
        shown = [frame for frame, in self.frames_at(h264, (640, 400))]
        self.assertFrames(shown, [(game, 57, 6), (back, 28, 6), ((0, 250, 250), 17, 6)])

    def test_the_game_alone_can_be_turned_on_and_off(self):
        """At once: no picture is held for it."""
        game, over = self.flat(200, 30, 30), self.flat(250, 250, 0)
        screen = FakeScreen({GAME: (1, full_place(primary=True)), OVERLAY: (2, full_place(zpos=8))}, {1: game, 2: over})
        view = zerocopy.View()
        screen.each = lambda screen: {30: lambda: view.show("game"), 60: lambda: view.show("all")}.get(screen.waits, lambda: None)()
        _, h264 = self.capture(screen, seconds=1, view=view)
        self.assertFrames([frame for frame, in self.frames_at(h264, (640, 400))],
                          [((250, 250, 0), 20, 4), ((200, 30, 30), 20, 3), ((250, 250, 0), 20, 4)])
        self.assertRaises(ValueError, view.show, "menu")

    def test_nothing_of_steams_stays_where_the_game_alone_is_wanted(self):
        """Turned on, or a recording ended, with Steam's home on the screen: that is no last picture."""
        screen = FakeScreen({GAME: (1, full_place(primary=True))}, {n: self.flat(0, 0, 250) for n in (1, 2, 3)})
        for what, at in itertools.product(("turned on", "recorded"), range(24, 30)):
            with self.subTest(what, at=at):
                view = zerocopy.View("all" if what == "turned on" else "game")
                if what == "recorded":
                    view.show("hold")
                    view.recorded = True
                start = screen.waits

                def change(screen):
                    # 60 of them a second: one waits for its frame at times.
                    screen.planes[GAME] = 1 + (screen.waits - start) * 2 // 3 % 3, full_place(primary=True)
                    if screen.waits - start == at:
                        view.show("hold") if what == "turned on" else view.record(False)
                screen.each = change
                _, h264 = self.capture(screen, seconds=0.5, view=view)
                self.assertFrames([frame for frame, in self.frames_at(h264, (640, 400))], [((0, 0, 250), at / 1.5, 4), ((0, 0, 0), 30 - at / 1.5, 5)])

    def test_begun_without_the_game_in_front(self):
        """There is no last picture of it: black, not Steam's."""
        screen = FakeScreen({GAME: (1, full_place(primary=True))}, {1: self.flat(0, 0, 250), 2: self.flat(200, 30, 30)})
        view = zerocopy.View("game")
        view.show("hold")

        def change(screen):
            if screen.waits == 20:
                view.show("game")
                screen.planes[GAME] = 2, full_place(primary=True)
        screen.each = change
        _, h264 = self.capture(screen, seconds=0.7, view=view)
        self.assertFrames([frame for frame, in self.frames_at(h264, (640, 400))], [((0, 0, 0), 20, 5), ((200, 30, 30), 22, 5)])

    def test_a_dark_screen_is_no_held_picture(self):
        screen = FakeScreen({GAME: (1, full_place(primary=True))}, {1: self.flat(200, 30, 30)})
        view = zerocopy.View("game")

        def change(screen):
            if screen.waits == 10:
                view.show("hold")
                screen.planes = {}
        screen.each = change
        with unittest.mock.patch.object(zerocopy, "NO_FRAME_LIMIT_SEC", 0.2), self.assertRaisesRegex(RuntimeError, "no picture for a second"):
            self.capture(screen, seconds=1.5, view=view)

    def test_a_recording_of_it_has_all_of_the_screen(self):
        """From its first frame on, whatever was drawn for that already; and nothing of it goes on after."""
        over = self.flat(250, 250, 0)
        for going, name in ((True, "game"), (False, "hold")):
            with self.subTest(name):
                screen = FakeScreen({GAME: (1, full_place(primary=True)), OVERLAY: (9, full_place(zpos=8))},
                                    {**{n: self.flat(200 + n, 30, 30) for n in range(1, 5)}, 9: over})
                view, spans, done = zerocopy.View("game"), [], threading.Event()

                def change(screen):
                    if going:  # a new picture at every refresh: one waits for its frame all the time
                        screen.planes[GAME] = 1 + screen.waits % 4, full_place(primary=True)
                screen.each = change

                def recordings():
                    time.sleep(0.2)
                    if not going:
                        view.show("hold")
                    for n in range(8):
                        time.sleep(0.05 + n * 0.003)
                        asked = time.monotonic()
                        view.record(True)
                        took, first = time.monotonic() - asked, self.encoder.frames_sent
                        time.sleep(0.06)
                        last = self.encoder.frames_sent
                        view.record(False)
                        spans.append((first, last, took))
                    done.set()
                threading.Thread(target=recordings, daemon=True).start()
                _, h264 = self.capture(screen, seconds=1.7, view=view)
                self.assertTrue(done.is_set())
                whole = [frame[2] < 15 and frame[1] > 200 for frame, in self.frames_at(h264, (640, 400))]
                for first, last, took in spans:
                    self.assertEqual(whole[first:last], [True] * (last - first), (first, last, whole))
                    self.assertGreater(last - first, 1)
                    self.assertLess(took, 0.1)
                between = [whole[last + 2:first] for (_, last, _), (first, _, _) in zip(spans, spans[1:])]
                self.assertTrue(all(False in each for each in between), whole)
                self.assertFalse(any(whole[spans[-1][1] + 2:]), whole)

    def test_an_unknown_buffer_has_gamescope_composite(self):
        whole = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (90, 90, 90, 255))])
        video = PlaneBuffer(self.gles, [])
        video.claims = zerocopy.fourcc("NV12")
        screen = FakeScreen({GAME: (1, full_place(primary=True))}, {1: self.game, 2: video, 5: whole})
        forced = []

        def change(screen):
            if screen.waits == 10:
                screen.planes[GAME] = 2, full_place(primary=True)
            elif screen.waits == 20:
                screen.planes[GAME] = 5, full_place(primary=True, composited=True)
        screen.each = change
        frames, h264 = self.capture(screen, seconds=0.6, forced=forced)
        self.assertEqual(len(forced), 1, forced)
        self.assertIn("NV12", forced[0])
        self.assertAlmostEqual(frames, 36, delta=4)  # the rate held meanwhile
        self.assertColor(decoded_rgb(h264, 28), (640, 400), (90, 90, 90))

    def test_a_first_picture_that_cannot_be_read_says_so(self):
        """Its words tell the log view it was the picture's format, not an empty screen."""
        video = PlaneBuffer(self.gles, [])
        video.claims = zerocopy.fourcc("NV12")
        forced = []
        with self.assertRaisesRegex(RuntimeError, r"^the screen's first picture cannot be read: .*NV12"):
            self.capture(FakeScreen({GAME: (2, full_place(primary=True))}, {2: video}), forced=forced)
        self.assertEqual(len(forced), 1, forced)
        with self.assertRaisesRegex(RuntimeError, "^nothing on the screen$"):
            self.capture(FakeScreen({}, {}))

    def test_a_game_turning_hdr_is_read_on(self):
        """Begun with an SDR game: its HDR picture gets the shader, and nothing is composited."""
        hooks = self.hdr_hooks()
        grey = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (130, 130, 130, 255))])
        screen = FakeScreen({GAME: (1, full_place(primary=True))}, {1: grey, 2: grey, 3: grey})

        def change(screen):
            if screen.waits == 15:
                screen.planes[GAME] = 2, full_place(primary=True, hdr=True)
            elif screen.waits == 35:
                screen.planes[GAME] = 3, full_place(primary=True, composited=True)
        screen.each = change
        forced = []
        _, h264 = self.capture(screen, seconds=0.7, forced=forced, hooks=hooks)
        self.assertEqual(forced, [])
        for index, want in ((5, (130,) * 3), (17, self.converted(grey, hooks[zerocopy.GAME_HDR])[:3]),
                            (33, self.converted(grey, hooks[zerocopy.SCREEN_HDR])[:3])):
            self.assertColor(decoded_rgb(h264, index), (640, 400), want)

    def test_begun_with_a_menu_over_the_game(self):
        """gamescope's picture first, before any of the game's own: the plugin says which game."""
        hooks = {**self.hdr_hooks(), zerocopy.SCREEN_SDR: (main.pq_shader(203), zerocopy.IN_PQ)}
        grey = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (130, 130, 130, 255))])
        for hdr, kind in ((True, zerocopy.SCREEN_HDR), (False, zerocopy.SCREEN_SDR)):
            with self.subTest(hdr=hdr):
                _, h264 = self.capture(FakeScreen({GAME: (1, full_place(primary=True, composited=True))}, {1: grey}),
                                       seconds=0.2, hooks=hooks, hdr=hdr)
                self.assertColor(decoded_rgb(h264, 4), (640, 400), self.converted(grey, hooks[kind])[:3])

    def hdr_hooks(self):
        """{Place.kind: (shader, in_mode)} of an HDR recording on Deck OLED, as the plugin makes them."""
        peak, white = 1000, main.hdr_white_nits(1000, 300)
        return {zerocopy.GAME_HDR: (main.pq_shader(white, peak_nits=peak), zerocopy.IN_PQ),
                zerocopy.SCREEN_HDR: (main.deck_shader(peak, white, panel_nits=1000), zerocopy.IN_GAMMA22)}

    def converted(self, buffer, hook):
        """A whole buffer through Converter, which draws no layers, as RGB24."""
        image = self.gles.image([buffer.gbm.gbm_bo_get_fd(buffer.bo)], buffer.format, *buffer.size, [0], [buffer.pitch], 0)
        texture = self.gles.texture(image)
        with tempfile.TemporaryFile() as out:
            encoder, converter = zerocopy.Encoder(self.gles, WIDTH, HEIGHT, 60, 50000, fd_path(out)), zerocopy.Converter(self.gles, *hook)
            for _ in range(12):
                encoder.encode(lambda target: converter.draw(texture, target))
            encoder.finish()
            out.seek(0)
            return decoded_rgb(out.read())

    def test_an_hdr_games_picture_is_made_sdr_under_the_overlays(self):
        hooks = self.hdr_hooks()
        overlay = PlaneBuffer(self.gles, [(0, 0, WIDTH, 100, (0, 0, 0, 128)), (0, 100, WIDTH, 100, (100, 0, 0, 255))])
        screen = FakeScreen({GAME: (1, full_place(primary=True, hdr=True)), OVERLAY: (2, full_place(zpos=8))},
                            {1: self.game, 2: overlay})
        forced = []
        frames, h264 = self.capture(screen, forced=forced, hooks=hooks)
        self.assertAlmostEqual(frames, 30, delta=4)
        self.assertEqual(forced, [])
        rgb, want = decoded_rgb(h264), bar_colors(self.converted(self.game, hooks[zerocopy.GAME_HDR]))
        self.assertGreater(max(abs(a - b) for x, y in zip(want, STREAM_COLORS) for a, b in zip(x, y)), 40)  # it does change them
        for bar, color in enumerate(want):
            x = bar * 80 + 40
            self.assertColor(rgb, (x, 700), color)
            self.assertColor(rgb, (x, 50), [value * 127 / 255 for value in color])
            self.assertColor(rgb, (x, 150), (100, 0, 0))  # Steam's planes are SDR as they are

    def test_each_picture_gets_the_shader_for_what_it_holds(self):
        """An HDR game; a Steam menu's blur; the game again; its HDR turned off; the menu over that."""
        grey = lambda value: PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (value, value, value, 255))])
        buffers = {1: grey(120), 2: grey(130), 3: grey(140), 4: grey(150)}
        game, menu = full_place(primary=True, hdr=True), full_place(primary=True, composited=True)
        shown = [(0, 1, game), (14, 2, menu), (32, 1, game), (50, 3, full_place(primary=True)), (68, 4, menu)]
        for pq_screen in (False, True):  # an HDR display's composited picture is HDR10 with an SDR game too
            with self.subTest(pq_screen=pq_screen):
                hooks = self.hdr_hooks()
                if pq_screen:
                    hooks[zerocopy.SCREEN_SDR] = main.pq_shader(203, lut_top=main.sdr_lut_top(203)), zerocopy.IN_PQ
                through = lambda fb, kind: self.converted(buffers[fb], hooks[kind])[:3]
                screen = FakeScreen({GAME: (1, game)}, buffers)

                def change(screen):
                    for at, fb_id, place in shown:
                        if screen.waits == at:
                            screen.planes[GAME] = fb_id, place
                screen.each = change
                forced = []
                _, h264 = self.capture(screen, seconds=1.05, forced=forced, hooks=hooks)
                self.assertEqual(forced, [])
                for index, want in ((4, through(1, zerocopy.GAME_HDR)), (16, through(2, zerocopy.SCREEN_HDR)),
                                    (28, through(1, zerocopy.GAME_HDR)), (40, (140,) * 3),
                                    (55, through(4, zerocopy.SCREEN_SDR) if pq_screen else (150,) * 3)):
                    self.assertColor(decoded_rgb(h264, index), (640, 400), want)

    def test_a_picture_newer_than_the_plugins_answer_keeps_its_kind(self):
        """HDR begins between the plugin's answer and the look at the plane."""
        screen = FakeScreen({GAME: (1, full_place(primary=True))}, {1: self.game, 2: self.game})
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        planes = zerocopy.Planes(self.gles, ours, screen)

        def answer(change):
            theirs.recv(16)
            message, fds = screen.grab_planes()
            change()
            socket.send_fds(theirs, [message], fds)
            for fd in fds:
                os.close(fd)

        def kind(now, change=lambda: None):
            server = threading.Thread(target=answer, args=(change,), daemon=True)
            server.start()
            layers, fb_id = planes.picture(now)
            server.join(5)
            return fb_id, layers[0][2].kind
        try:
            self.assertEqual(kind(1.0), (1, zerocopy.SDR))
            self.assertEqual(kind(2.0, lambda: screen.planes.update({GAME: (2, full_place(primary=True, hdr=True))})),
                             (1, zerocopy.SDR))
            self.assertEqual(kind(3.0), (2, zerocopy.GAME_HDR))
        finally:
            ours.close()
            theirs.close()

    def test_an_scrgb_games_colors_are_hdr10s(self):
        """The same colors in half floats and in HDR10, under an overlay; one is outside BT.709."""
        hooks, step = self.hdr_hooks(), WIDTH // BARS
        wide = [(v,) * 3 for v in (0, 5, 80, 200, 450, 700, 1000)] + [
            (400, 200, 100), (120, 300, 60), (90, 160, 500), (600, 590, 80), (10, 8, 6), (900, 500, 450),
            (200, 60, 240), (60, 400, 390), (1200, 1100, 1000)]  # BT.2020, nits
        to_709 = [[sum(m * c for m, c in zip(row, color)) for row in zerocopy.TO_709] for color in wide]
        self.assertLess(min(map(min, to_709)), -1)

        def bars(colors, name, one):
            return PlaneBuffer(self.gles, [(i * step, 0, step, HEIGHT, (*color, one)) for i, color in enumerate(colors)],
                               format_=zerocopy.fourcc("X" + name), paint=zerocopy.fourcc("A" + name), one=one)
        scrgb, hdr10 = bars(to_709, "B4H", 80), bars([[main.pq_from_nits(c) for c in color] for color in wide], "B30", 1)
        overlay = PlaneBuffer(self.gles, [(0, 100, WIDTH, 100, (100, 0, 0, 255))])
        screen = FakeScreen({GAME: (1, full_place(primary=True)), OVERLAY: (2, full_place(zpos=8))},
                            {1: scrgb, 2: overlay})
        forced = []
        rgb = decoded_rgb(self.capture(screen, forced=forced, hooks=hooks)[1])
        self.assertEqual(forced, [])
        for bar, color in enumerate(bar_colors(self.converted(hdr10, hooks[zerocopy.GAME_HDR]))):
            self.assertColor(rgb, (bar * 80 + 40, 700), color, near=6)  # HDR10's 10 bits
            self.assertColor(rgb, (bar * 80 + 40, 150), (100, 0, 0))

    HDR10_COLORS = [(v,) * 3 for v in (0, 5, 80, 200, 450, 1000, 4000)] + [
        (400, 200, 100), (120, 300, 60), (90, 160, 500), (600, 590, 80), (10, 8, 6), (900, 500, 450),
        (200, 60, 240), (60, 400, 390), (1200, 1100, 1000)]  # BT.2020, nits; some are outside BT.709

    def hdr10_bars(self):
        """(HDR10_COLORS as an HDR10 game's picture, as an scRGB one's)"""
        step = WIDTH // BARS

        def bars(colors, name, one):
            return PlaneBuffer(self.gles, [(i * step, 0, step, HEIGHT, (*color, one)) for i, color in enumerate(colors)],
                               format_=zerocopy.fourcc("X" + name), paint=zerocopy.fourcc("A" + name), one=one)
        return (bars([[main.pq_from_nits(c) for c in color] for color in self.HDR10_COLORS], "B30", 1),
                bars([[sum(m * c for m, c in zip(row, color)) for row in zerocopy.TO_709]
                      for color in self.HDR10_COLORS], "B4H", 80))

    def assertNits(self, pixel, at, want, codes=4):
        """want: BT.2020, nits; codes: how far off in PQ's 1023."""
        got = [value * 1023 for value in pixel(*at)]
        want = [main.pq_from_nits(value) * 1023 for value in want]
        self.assertLessEqual(max(abs(a - b) for a, b in zip(got, want)), codes, f"{got} vs {want} at {at}")

    def sdr_nits(self, color, white=203):
        """A BT.709 color of 255 in an HDR10 video."""
        linear = [(value / 255) ** 2.2 * white for value in color]
        return [sum(m * c for m, c in zip(row, linear)) for row in main.matrix_inverse(zerocopy.TO_709)]

    def test_hdr10_keeps_an_hdr_games_picture(self):
        """As the game made it, HDR10 or scRGB, and Steam's planes over it as the panel blends them."""
        overlay = PlaneBuffer(self.gles, [(0, 0, WIDTH, 100, (0, 0, 0, 128)), (0, 100, WIDTH, 100, (200, 40, 0, 255))])
        for name, picture, place in zip(("HDR10", "scRGB"), self.hdr10_bars(),
                                        (full_place(primary=True, hdr=True), full_place(primary=True))):
            with self.subTest(name):
                screen = FakeScreen({GAME: (1, place), OVERLAY: (2, full_place(zpos=8))}, {1: picture, 2: overlay})
                forced = []
                frames, hdr10 = self.capture(screen, forced=forced, codec="hdr10")
                self.assertAlmostEqual(frames, 30, delta=4)
                self.assertEqual(forced, [])
                pixel = decoded_pq(hdr10)
                for bar, color in enumerate(self.HDR10_COLORS):
                    x = bar * 80 + 40
                    self.assertNits(pixel, (x, 700), color)
                    self.assertNits(pixel, (x, 50), [value * (127 / 255) ** 2.2 for value in color], codes=6)
                    self.assertNits(pixel, (x, 150), self.sdr_nits((200, 40, 0)))

    def test_hdr10_says_what_it_is(self):
        """In the file's header and the stream: 10 bits, BT.2020, PQ, and the peak set."""
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "video.mkv")
            encoder = zerocopy.Encoder(self.gles, WIDTH, HEIGHT, 60, 12000, path, codec="hdr10", peak=640)
            compositor = zerocopy.Compositor(self.gles, {}, True)
            for _ in range(60):
                encoder.encode(lambda target: compositor.draw([], target))
            encoder.finish()
            mp4 = os.path.join(folder, "video.mp4")
            subprocess.run(main.mux_cmd(path, None, mp4, hevc=True), check=True, capture_output=True)
            # What the save asks of it is read right beside all this.
            late = os.path.join(folder, "late.mkv")
            subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-c", "copy", "-output_ts_offset", "0.25", late], check=True)
            self.assertTrue(asyncio.run(main.is_hevc(path)))
            self.assertAlmostEqual(asyncio.run(main.video_start(late)), 0.25, delta=0.02)
            for name in (path, mp4):
                found = json.loads(subprocess.run(
                    ["ffprobe", "-v", "error", "-show_streams", "-show_frames", "-read_intervals", "%+#1", "-of", "json",
                     name], capture_output=True, check=True).stdout)
                stream = found["streams"][0]
                self.assertEqual([stream[key] for key in ("codec_name", "profile", "pix_fmt", "color_range", "color_space",
                                                          "color_transfer", "color_primaries", "r_frame_rate")],
                                 ["hevc", "Main 10", "yuv420p10le", "tv", "bt2020nc", "smpte2084", "bt2020", "60/1"])
                for data in (stream["side_data_list"], found["frames"][0]["side_data_list"]):
                    mastering = next(entry for entry in data if entry["side_data_type"] == "Mastering display metadata")
                    self.assertAlmostEqual(float(Fraction(mastering["max_luminance"])), 640, delta=0.1)
                    self.assertAlmostEqual(float(Fraction(mastering["red_x"])), 0.708, delta=0.001)
                    self.assertAlmostEqual(float(Fraction(mastering["green_y"])), 0.797, delta=0.001)
                self.assertEqual(decode_errors(name), "")

    def test_hdr10_goes_on_whatever_is_on_the_screen(self):
        """An HDR game; a menu's blur over it on Deck OLED; its HDR turned off, SDR; the blur over that; HDR again."""
        colorimetry = ((0.680, 0.319), (0.237, 0.723), (0.138, 0.050)), (0.3127, 0.3290)
        hooks = {zerocopy.SCREEN_HDR: (main.panel_pq_shader(1000, colorimetry), zerocopy.IN_NONE)}
        flat = lambda color, **format_: PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (*color, 255))], **format_)
        color = (120, 180, 90)
        hdr = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (main.pq_from_nits(600),) * 3 + (1,))],
                          format_=zerocopy.fourcc("XB30"), paint=zerocopy.fourcc("AB30"), one=1)
        game, menu = full_place(primary=True, hdr=True), full_place(primary=True, composited=True)
        screen = FakeScreen({GAME: (1, game)}, {1: hdr, 2: flat(color), 3: flat(color), 4: flat((130, 130, 130))})

        def change(screen):
            for at, fb_id, place in ((14, 2, menu), (32, 3, full_place(primary=True)), (50, 4, menu), (68, 1, game)):
                if screen.waits == at:
                    screen.planes[GAME] = fb_id, place
        screen.each = change
        forced, told = [], []
        _, hdr10 = self.capture(screen, seconds=1.05, forced=forced, hooks=hooks, hdr=True, codec="hdr10",
                                game_hdr=lambda: told.append(True))
        self.assertEqual((forced, told), ([], []))  # it was HDR from the start
        light = [(value / 255) ** 2.2 * 1000 for value in color]
        to_2020 = main.matrix_product(main.matrix_inverse(main.xyz_from_rgb(main.BT2020_PRIMARIES, main.D65_WHITE)),
                                      main.xyz_from_rgb(*colorimetry))
        panel = [sum(m * c for m, c in zip(row, light)) for row in to_2020]
        for index, want in ((4, (600,) * 3), (16, panel), (28, self.sdr_nits(color)), (40, self.sdr_nits((130,) * 3)),
                            (55, (600,) * 3)):
            self.assertNits(decoded_pq(hdr10, index), (640, 400), want)

    def test_an_hdr_displays_composited_picture_is_hdr10_already(self):
        picture, _ = self.hdr10_bars()
        for hdr, kind in ((True, zerocopy.SCREEN_HDR), (False, zerocopy.SCREEN_SDR)):
            with self.subTest(hdr=hdr):
                screen = FakeScreen({GAME: (1, full_place(primary=True, composited=True))}, {1: picture})
                _, hdr10 = self.capture(screen, seconds=0.2, hooks={kind: ("", zerocopy.IN_PQ)}, hdr=hdr, codec="hdr10")
                pixel = decoded_pq(hdr10, 4)
                for bar, color in enumerate(self.HDR10_COLORS):
                    self.assertNits(pixel, (bar * 80 + 40, 400), color)

    def test_a_game_turning_hdr_on_is_told_once(self):
        """HDR10 or scRGB; the replay begins anew in HDR on it."""
        grey = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (130, 130, 130, 255))])
        for picture, place in zip(self.hdr10_bars(), (full_place(primary=True, hdr=True), full_place(primary=True))):
            screen = FakeScreen({GAME: (1, full_place(primary=True))}, {1: grey, 2: picture})
            told, before = [], []

            def change(screen):
                if screen.waits == 15:
                    before.append(len(told))
                if screen.waits in (15, 35):
                    screen.planes[GAME] = 2, place
                elif screen.waits == 25:
                    screen.planes[GAME] = 1, full_place(primary=True)
            screen.each = change
            # Long enough for the planes to be asked for again (PLANES_REFRESH_SEC).
            self.capture(screen, seconds=1.2, hooks=self.hdr_hooks(), game_hdr=lambda: told.append(True))
            self.assertEqual((before, told), ([0], [True]))

    def test_a_game_turning_to_scrgb_is_read_on(self):
        """SDR; scRGB; a menu's blur over that, an HDR game's; SDR again, and the blur over that."""
        hooks = self.hdr_hooks()
        grey = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (130, 130, 130, 255))])
        scrgb = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (100, 100, 100, 80))], format_=zerocopy.fourcc("XB4H"),
                            paint=zerocopy.fourcc("AB4H"), one=80)
        game, menu = full_place(primary=True), full_place(primary=True, composited=True)
        screen = FakeScreen({GAME: (1, game)}, {1: grey, 2: scrgb, 3: grey, 4: grey})

        def change(screen):
            for at, fb_id, place in ((14, 2, game), (32, 3, menu), (50, 1, game), (68, 4, menu)):
                if screen.waits == at:
                    screen.planes[GAME] = fb_id, place
        screen.each = change
        forced = []
        _, h264 = self.capture(screen, seconds=1.05, forced=forced, hooks=hooks)
        self.assertEqual(forced, [])
        nits = 255 * (100 / main.hdr_white_nits(1000, 300)) ** (1 / 2.2)  # below the roll-off
        for index, want in ((4, (130,) * 3), (16, (nits,) * 3), (28, self.converted(grey, hooks[zerocopy.SCREEN_HDR])[:3]),
                            (40, (130,) * 3), (55, (130,) * 3)):
            self.assertColor(decoded_rgb(h264, index), (640, 400), want)

    def test_another_screen_is_fitted_into_the_video(self):
        """A monitor plugged in: its planes in the first screen's size, its own shader for what gamescope composites."""
        hooks = self.hdr_hooks()
        grey = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (130, 130, 130, 255))])
        big = PlaneBuffer(self.gles, [(0, 0, 1920, 1080, (60, 120, 200, 255))], size=(1920, 1080))
        label = PlaneBuffer(self.gles, [(0, 0, 96, 96, (255, 255, 255, 255))], size=(96, 96))
        whole = PlaneBuffer(self.gles, [(0, 0, 1920, 1080, (130, 130, 130, 255))], size=(1920, 1080))
        place = full_place(src=(0, 0, 1920, 1080), dst=(0, 0, 1920, 1080))
        screen = FakeScreen({GAME: (1, full_place(primary=True))}, {1: grey, 2: big, 3: label, 4: whole})

        def change(screen):
            if screen.waits == 15:
                screen.becomes = 1920, 1080
                screen.planes = {GAME: (2, place._replace(primary=True)), OVERLAY: (3, full_place(
                    zpos=8, src=(0, 0, 96, 96), dst=(1728, 960, 96, 96)))}
            elif 15 < screen.waits < 24:
                raise OSError(22, "Invalid argument")  # WAIT_VBLANK, between two modes
            elif screen.waits == 45:
                screen.planes = {GAME: (4, place._replace(primary=True, composited=True))}
        screen.each = change
        asked, hdr10 = [], (main.pq_shader(203), zerocopy.IN_PQ)

        def changed(mode):
            asked.append(mode)
            return [("game-hdr", *hooks[zerocopy.GAME_HDR]), ("screen-sdr", *hdr10)]
        frames, h264 = self.capture(screen, seconds=0.8, hooks=hooks, changed=changed)
        self.assertEqual(asked, [(1920, 1080, 0)])
        self.assertAlmostEqual(frames, 48, delta=4)  # the rate held
        self.assertColor(decoded_rgb(h264, 4), (640, 400), (130,) * 3)
        rgb = decoded_rgb(h264, 22)  # still WIDTH x HEIGHT: 1280x720, black above and below
        self.assertColor(rgb, (640, 20), (0, 0, 0))
        self.assertColor(rgb, (640, 780), (0, 0, 0))
        self.assertColor(rgb, (5, 45), (60, 120, 200))
        self.assertColor(rgb, (1274, 754), (60, 120, 200))
        self.assertColor(rgb, (1184, 712), (255, 255, 255))  # (1776, 1008) there
        self.assertColor(rgb, (1140, 712), (60, 120, 200))
        self.assertColor(decoded_rgb(h264, 42), (640, 400), self.converted(grey, hdr10)[:3])

    def test_hdr_turned_on_and_off_in_the_same_mode(self):
        """An external display's: what gamescope composites of an SDR game goes through the shader for HDR10 meanwhile."""
        hooks = self.hdr_hooks()
        grey = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (130, 130, 130, 255))])
        screen = FakeScreen({GAME: (1, full_place(primary=True, composited=True))}, {1: grey})

        def change(screen):
            if screen.waits in (15, 40):
                screen.hdr_becomes = screen.waits == 15
        screen.each = change
        asked, hdr10 = [], (main.pq_shader(203), zerocopy.IN_PQ)

        def changed(screen):
            asked.append(screen)
            return [("game-hdr", *hooks[zerocopy.GAME_HDR])] + ([("screen-sdr", *hdr10)] if screen[2] else [])
        frames, h264 = self.capture(screen, seconds=0.8, hooks=hooks, changed=changed)
        self.assertEqual(asked, [(WIDTH, HEIGHT, 1), (WIDTH, HEIGHT, 0)])
        self.assertAlmostEqual(frames, 48, delta=4)
        self.assertColor(decoded_rgb(h264, 4), (640, 400), (130,) * 3)
        self.assertColor(decoded_rgb(h264, 20), (640, 400), self.converted(grey, hdr10)[:3])
        self.assertColor(decoded_rgb(h264, 40), (640, 400), (130,) * 3)

    def test_a_screen_back_in_the_same_mode_is_found_again(self):
        """Off, then on again in its mode: found again, so HDR turned on later is seen, and the
        next screen change waits for its picture. Display.find() keeps the last mode when the
        screen is off, which FakeScreen's own same_size() does not show."""
        grey = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (130, 130, 130, 255))])
        big = PlaneBuffer(self.gles, [(0, 0, 1920, 1080, (60, 120, 200, 255))], size=(1920, 1080))
        screen = FakeScreen({GAME: (1, full_place(primary=True))}, {1: grey, 2: big})
        screen.showing = screen.size  # the mode the display shows now, as read_mode()
        screen.same_size = lambda: all(screen.showing) and tuple(screen.showing) == tuple(screen.size)

        def find():
            if not screen.planes:
                return False  # the mode left as it was
            screen.size = screen.showing
            return True
        screen.find = find
        place = full_place(primary=True, src=(0, 0, 1920, 1080), dst=(0, 0, 1920, 1080))

        def change(screen):
            if screen.waits == 15:
                screen.showing, screen.planes = (0, 0), {}  # off
            elif screen.waits == 30:
                screen.showing, screen.planes = (WIDTH, HEIGHT), {GAME: (1, full_place(primary=True))}
            elif screen.waits == 45:
                screen.hdr_becomes = True
            elif screen.waits == 90:  # another screen, its picture after more than a second
                screen.showing, screen.planes = (1920, 1080), {}
            elif screen.waits == 207:
                screen.planes = {GAME: (2, place)}
        screen.each = change
        asked = []

        def changed(mode):
            asked.append(mode)
            return []
        # The time a screen change has (5 s), shorter than from the first change to the end of the last.
        with unittest.mock.patch.object(zerocopy, "SCREEN_CHANGE_LIMIT_SEC", 1.5):
            frames, h264 = self.capture(screen, seconds=2.7, changed=changed)
        self.assertEqual(asked, [(WIDTH, HEIGHT, 0), (WIDTH, HEIGHT, 1), (1920, 1080, 1)])
        self.assertFalse(self.planes.between)
        self.assertAlmostEqual(frames, 162, delta=8)  # the rate held
        self.assertColor(decoded_rgb(h264, 150), (640, 400), (60, 120, 200))

    def test_a_smaller_video_of_the_whole_screen(self):
        """--size: game and overlay scaled together, to the edges; another screen goes into the same size."""
        game = PlaneBuffer(self.gles, [(0, 0, WIDTH, HEIGHT, (60, 120, 200, 255))])
        label = PlaneBuffer(self.gles, [(0, 0, 200, 200, (255, 255, 255, 255))], size=(200, 200))
        big = PlaneBuffer(self.gles, [(0, 0, 1920, 1080, (200, 120, 60, 255))], size=(1920, 1080))
        screen = FakeScreen({GAME: (1, full_place(primary=True)), OVERLAY: (2, full_place(
            zpos=8, src=(0, 0, 200, 200), dst=(1000, 500, 200, 200)))}, {1: game, 2: label, 3: big})

        def change(screen):
            if screen.waits == 25:
                screen.becomes = 1920, 1080
                screen.planes = {GAME: (3, full_place(primary=True, src=(0, 0, 1920, 1080), dst=(0, 0, 1920, 1080)))}
        screen.each = change
        size = main.recording_size((WIDTH, HEIGHT), 480)
        self.assertEqual(size, (768, 480))
        _, h264 = self.capture(screen, seconds=0.7, size=size, changed=lambda mode: [])

        def color(rgb, x, y):
            return tuple(rgb[(y * size[0] + x) * 3:][:3])
        rgb = decoded_rgb(h264, 5)
        self.assertEqual(len(rgb), size[0] * size[1] * 3)
        for at, want in (((1, 1), (60, 120, 200)), ((766, 478), (60, 120, 200)), ((660, 360), (255,) * 3),
                         ((604, 304), (255,) * 3), ((594, 294), (60, 120, 200)), ((726, 426), (60, 120, 200))):
            self.assertLessEqual(max(abs(a - b) for a, b in zip(color(rgb, *at), want)), 6, (at, color(rgb, *at)))
        rgb = decoded_rgb(h264, 36)  # 768x432 of it, black above and below
        for at, want in (((384, 10), (0, 0, 0)), ((384, 240), (200, 120, 60)), ((2, 30), (200, 120, 60))):
            self.assertLessEqual(max(abs(a - b) for a, b in zip(color(rgb, *at), want)), 6, (at, color(rgb, *at)))

    def test_shrinking_past_half_leaves_no_pixel_out(self):
        """White lines every fourth pixel, shrunk to a quarter: an even grey, wherever the lines are."""
        wide, high = 2560, 1600
        for phase in range(4):
            row = b"".join((b"\xff" if x % 4 == phase else b"\x00") * 3 + b"\xff" for x in range(wide))
            texture = rgb_texture(self.gles, wide, high, row * high)
            converter = zerocopy.Converter(self.gles, "", zerocopy.IN_NONE)
            with tempfile.TemporaryFile() as out:
                encoder = zerocopy.Encoder(self.gles, 640, 400, 60, 50000, fd_path(out))
                for _ in range(12):
                    encoder.encode(lambda target: converter.draw(texture, target, (wide, high)))
                encoder.finish()
                out.seek(0)
                rgb = decoded_rgb(out.read())
            middle = rgb[(200 * 640 + 320) * 3:][:30]
            self.assertLess(max(abs(value - 64) for value in middle), 8, (phase, list(middle)))

    def test_back_to_the_first_screen(self):
        """Nothing lit for longer than a capture without a picture may last, and no shaders from the plugin."""
        big = PlaneBuffer(self.gles, [(0, 0, 1920, 1080, (60, 120, 200, 255))], size=(1920, 1080))
        screen = FakeScreen({GAME: (1, full_place(primary=True))}, {1: self.game, 2: big})

        def change(screen):
            if screen.waits == 10:
                screen.becomes, screen.planes = (1920, 1080), {}
            elif screen.waits == 120:
                screen.planes = {GAME: (2, full_place(primary=True, src=(0, 0, 1920, 1080), dst=(0, 0, 1920, 1080)))}
            elif screen.waits == 140:
                screen.becomes, screen.planes = (WIDTH, HEIGHT), {GAME: (1, full_place(primary=True))}
        screen.each = change
        frames, h264 = self.capture(screen, seconds=1.9)
        self.assertAlmostEqual(frames, 114, delta=5)
        self.assertColor(decoded_rgb(h264, 88), (640, 20), (0, 0, 0))
        rgb = decoded_rgb(h264, 108)
        for bar, color in enumerate(STREAM_COLORS):
            self.assertColor(rgb, (bar * 80 + 40, 20), color)

    def test_the_screen_gone_ends_the_capture(self):
        def gone(screen):
            if screen.waits == 10:
                screen.planes = {}

        def off(screen):  # a monitor unplugged, and nothing lit in its place
            gone(screen)
            screen.becomes = (1920, 1080) if screen.waits >= 10 else None
        for each, limit in ((gone, zerocopy.NO_FRAME_LIMIT_SEC), (off, 1.5)):
            with self.subTest(each.__name__), unittest.mock.patch.object(zerocopy, "SCREEN_CHANGE_LIMIT_SEC", 1.5):
                screen = FakeScreen({GAME: (1, full_place(primary=True))}, {1: self.game})
                screen.each = each
                begun = time.monotonic()
                with self.assertRaisesRegex(RuntimeError, "no picture"):
                    self.capture(screen, seconds=8)
                self.assertGreater(time.monotonic() - begun, limit)
        with self.assertRaisesRegex(RuntimeError, "nothing on the screen"):
            self.capture(FakeScreen({}, {}))


class PlaneTimes(unittest.TestCase):
    """Which picture of the game goes into which frame, in made-up time."""

    def steps(self, source_fps, fps=60, refresh=90, reading=0.003, seconds=10, offset=0.004, short=2):
        """How many pictures on each frame is from the one before. short: how many frames
        the video may be, for what is being read as it ends."""
        clock = types.SimpleNamespace(now=0.5)
        sent, stop, reads = [], [], []
        flips = Pacing.vblanks(source_fps, refresh, seconds + 2, offset)

        def game():
            return 1 + sum(1 for at in flips if at <= clock.now + 1e-9)

        def wait():
            clock.now = (int(clock.now * refresh + 1e-6) + 1) / refresh
            if clock.now > seconds:
                stop.append(True)

        def prepare(draw):
            reads.append(clock.now)
            clock.now += reading
            return draw(None)

        encoder = types.SimpleNamespace(frames_sent=0, discard=lambda frame: None, finish=lambda: None,
                                        prepare=prepare, send=lambda frame, times: sent.extend([frame] * times),
                                        started=lambda: None)
        compositor = types.SimpleNamespace(draw=lambda layers, target: layers[0])  # the picture's number
        planes = types.SimpleNamespace(game=game, picture=lambda now: ([game()], game()))
        real, stderr = zerocopy.time, sys.stderr
        zerocopy.time = types.SimpleNamespace(monotonic=lambda: clock.now, time=lambda: clock.now, sleep=None)
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
        try:
            zerocopy.record_planes(types.SimpleNamespace(wait=wait), planes, compositor, encoder, fps, stop)
        finally:
            sys.stderr.close()
            zerocopy.time, sys.stderr = real, stderr
        self.assertAlmostEqual(len(sent), (seconds - 0.5) * fps, delta=short)  # the rate is constant
        self.assertEqual(sent, sorted(sent))
        self.reads = len(reads)
        return [b - a for a, b in zip(sent, sent[1:])][fps // 2:]

    def test_a_60_fps_game_keeps_every_frame(self):
        for offset in (0.0, 0.002, 0.004, 0.006, 0.008, 0.01):
            with self.subTest(offset=offset):
                self.assertEqual(set(self.steps(60, offset=offset)), {1})

    def test_other_rates(self):
        for source, repeats, skips in ((47, 13 / 60, 0), (72, 0, 12 / 60), (90, 0, 30 / 60), (30, 0.5, 0)):
            with self.subTest(source=source):
                steps = self.steps(source)
                self.assertAlmostEqual(steps.count(0) / len(steps), repeats, delta=0.03)
                self.assertAlmostEqual(sum(step > 1 for step in steps) / len(steps), skips, delta=0.03)
                self.assertLessEqual(max(steps), 2)

    def test_a_faster_game_is_not_read_for_nothing(self):
        self.steps(90)
        self.assertLess(self.reads, 9.5 * 60 * 1.1)  # not 90 a second

    def test_slow_reading_keeps_the_rate(self):
        self.assertLessEqual(max(self.steps(60, reading=0.012)), 2)

    def test_a_game_that_holds_up_the_gpu(self):
        """Its pictures take as long to read as to be made: the video still keeps the time
        (steps), with hardly any of them left out."""
        for source, reading in ((40, 0.022), (27, 0.036), (22, 0.045), (12, 0.08)):
            with self.subTest(source=source):
                steps = self.steps(source, reading=reading, short=2 + reading * 60)
                self.assertGreater(sum(step > 0 for step in steps) / len(steps) * 60, source * 0.8)


def fake_ending_sound_main():
    """fake_pipewire_main, the sound ending by itself after a second."""
    pieces = sound.Source.pieces

    def ending(source):
        until = time.monotonic() + 1
        for piece in pieces(source):
            if time.monotonic() > until and threading.current_thread().name == "sound":
                raise RuntimeError("PulseAudio: Connection terminated")
            yield piece
    sound.Source.pieces = ending
    fake_pipewire_main()


def fake_hung_sound_main():
    """fake_pipewire_main, the sound not ending when it is asked to."""
    def hung(recorder, timeout=None):
        time.sleep(timeout or 0)
        return False
    sound.Recorder.stop, zerocopy.SOUND_STOP_SEC = hung, 1
    fake_pipewire_main()


def fake_planes_main():
    """zerocopy.py --planes in a process of its own, with one plane whose buffer the
    plugin (FakeGrabber) hands over (Recording)."""
    class Screen(FakeScreen):
        def __init__(self, card):
            super().__init__({GAME: (7, full_place(primary=True))}, {})

        def shape(self, fb_id):
            return WIDTH, HEIGHT, XR30, SCREEN_MODIFIER
    zerocopy.Display = Screen
    zerocopy.main()


def fake_hdr_main():
    """fake_planes_main with an HDR game."""
    place = full_place
    globals()["full_place"] = lambda **changes: place(hdr=True, **changes)
    record_planes = zerocopy.record_planes

    def told(*args):
        print("[warning] the view is", args[-1] and args[-1].asked[0], file=sys.stderr, flush=True)
        record_planes(*args)
    zerocopy.record_planes = told
    fake_planes_main()


def fake_composited_main():
    """fake_planes_main, gamescope compositing from 0.5 s to 1.2 s after the start."""
    def composite(screen):
        screen.planes[GAME] = 7, full_place(primary=True, composited=45 < screen.waits < 108)

    start = FakeScreen.__init__

    def with_menu(self, *args):
        start(self, *args)
        self.each = composite
    FakeScreen.__init__ = with_menu
    fake_planes_main()


def fake_switched_main():
    """fake_planes_main, another screen 0.5 s after the start."""
    def switch(screen):
        if screen.waits == 45:
            screen.becomes = 1920, 1080
            screen.planes = {GAME: (7, full_place(primary=True, dst=(0, 0, 1920, 1080)))}

    start = FakeScreen.__init__

    def with_monitor(self, *args):
        start(self, *args)
        self.each = switch
    FakeScreen.__init__ = with_monitor
    fake_planes_main()


class FakeGrabber:
    """main.ScreenGrabber, the screen being a test buffer."""
    screen = None

    def grab_planes(self):
        fields, fds = reply_for(FakeGrabber.screen)
        return main.PLANES_COUNT.pack(1) + main.PLANE_REPLY.pack(GAME, CRTC, *fields), fds

    def __init__(self, card):
        self.closed = False

    def close(self):
        self.closed = True


class Recording(unittest.TestCase):
    """Recordings through start_recording, as tests.test_recorder.Lifecycle sets them up,
    with the sound of a sink no one hears."""
    SINK = f"screen_recorder_test_{os.getpid()}_video"

    def setUp(self):
        recorder.Lifecycle.prepare(self)

        async def sink():
            return self.SINK
        # gamescope's stream is a test's too, for PipeWire recordings and what KMS goes over to.
        self.real_pw_cmd = main.zerocopy_pw_cmd
        self.streams, self.sources = [], []
        patched = unittest.mock.patch.multiple(main, default_sink=sink, STREAM_DUMP=["echo", "[]"],
                                               zerocopy_pw_cmd=self.fake_stream("fake_pipewire_main"),
                                               pw_source_cmd=self.fake_source)
        patched.start()
        self.addCleanup(patched.stop)

    def fake_stream(self, child):
        """zerocopy_pw_cmd's stand-in: child here in place of zerocopy.main. self.streams: the sizes asked for."""
        def command(output, width, height, kbps, fps, node):
            self.streams.append((width, height))
            return [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r}); import tests.test_zerocopy as t; t.{child}()",
                    *self.real_pw_cmd(output, width, height, kbps, fps, node)[len(main.ZEROCOPY_RUN):]]
        return command

    def fake_source(self, width, height, fps=60):
        """And pw_source_cmd's. self.sources: the same."""
        self.sources.append((width, height))
        return ["gst-launch-1.0", "-e", "-q", "videotestsrc", "is-live=true", "do-timestamp=true", "!",
                "videoconvert", "!", f"video/x-raw,format=NV12,width={width},height={height},framerate={fps}/1",
                "!", "fdsink", "fd=1"]

    def tearDown(self):
        recorder.Lifecycle.tearDown(self)
        main._zerocopy_ok, main._zerocopy_sound_ok, main._hevc_ok, main._hdr10_ok = None, False, None, None

    keep_panel = False  # panel() has the root properties
    max_height = 0      # the setting
    video_codec = "h264"  # and this one
    hdr_games = "sdr"     # and this one
    game_only = False     # and this one, of the replay

    @classmethod
    def setUpClass(cls):
        cls.gles = zerocopy.Gles()
        FakeGrabber.screen = ScreenBuffer(cls.gles)
        module = null_sink(cls.SINK)
        cls.addClassCleanup(subprocess.run, ["pactl", "unload-module", module], check=False)

    def hdr_recording(self, start_zerocopy=None, seconds=2, off=False, planes_cmd=None):
        """An HDR game on Deck OLED recorded (off: with the zerocopy-off file; planes_cmd: in place of zerocopy_planes_cmd,
        else the planes cannot be read): (zerocopy used, GStreamer sources started, output)."""
        self.sources.clear()
        names = ("read_root_prop", "external_display", "DECK_PANEL", "KMS_START_ATTEMPTS",
                 "ScreenGrabber", "SETTINGS_DIR", "start_zerocopy", "g22_panel_nits", "zerocopy_planes_cmd",
                 "original_color_props")
        originals = {name: getattr(main, name) for name in names}

        def without(*_):
            self.assertFalse(off)
            return [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: nothing on the screen')"]

        async def props(name):
            return "1" if name == main.HDR_APP_PROP else "0"

        async def scenario():
            main.state = main.State()
            main.state.prefs.update(max_height=self.max_height, video_codec=self.video_codec, hdr_games=self.hdr_games)
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            self.size, self.hdr10 = (main.state.size, main.state.kbps), main.snapshot()["hdr10"]
            await asyncio.sleep(seconds)
            state = main.state
            zerocopy_used = state.zerocopy
            await main.finish_recording()
            self.assertEqual(state.error, "", state.error_detail)
            return zerocopy_used, state.last_file

        if off:
            open(os.path.join(self.temp.name, main.ZEROCOPY_OFF_MARK), "w").close()
        main.read_root_prop = props
        main.external_display = lambda: False
        main.g22_panel_nits = lambda: 1000.0
        main.zerocopy_planes_cmd, main.original_color_props = planes_cmd or without, lambda output_hdr=False: {}
        main.DECK_PANEL = "oled"
        main.KMS_START_ATTEMPTS = 1
        main.ScreenGrabber = FakeGrabber
        main.SETTINGS_DIR = self.temp.name
        main._zerocopy_ok = None
        if start_zerocopy:
            main.start_zerocopy = start_zerocopy
        try:
            used, output = asyncio.run(scenario())
        finally:
            for name, value in originals.items():
                setattr(main, name, value)
        return used, list(self.sources), output

    def test_replay_of_an_hdr_game(self):
        self.replay_of_an_hdr_game("h264,avc1")

    def test_hevc_replay_of_an_hdr_game(self):
        self.video_codec = "hevc"
        with unittest.mock.patch.object(main, "_hevc_ok", True):
            self.replay_of_an_hdr_game("hevc,hvc1")

    def test_replay_of_an_hdr_game_in_hdr(self):
        """The game's own picture from the planes."""
        self.hdr_games = "hdr"
        with unittest.mock.patch.multiple(main, _hevc_ok=True, _hdr10_ok=True):
            self.replay_of_an_hdr_game("hevc,hvc1", self.fake_hdr_game()[0])

    def test_a_recording_made_of_the_replay(self):
        """By zerocopy.py itself, between two clips: as one of a capture of its own."""
        self.hdr_games = "hdr"
        with unittest.mock.patch.multiple(main, _hevc_ok=True, _hdr10_ok=True), self.assertLogs(main.log, "INFO") as logs:
            output = self.replay_of_an_hdr_game("hevc,hvc1", self.fake_hdr_game()[0], recording=True)
        self.recording_of_the_replay(output, "kms", "hevc,hvc1", logs)

    def test_a_recording_made_of_the_replay_of_the_game_alone(self):
        """zerocopy.py is asked for the game, and then for a recording."""
        self.hdr_games = "hdr"
        self.of_the_game_alone("the view is game", "kms", "hevc,hvc1", self.fake_hdr_game()[0])

    def test_a_recording_made_of_the_replay_of_the_game_alone_with_pipewire(self):
        """The stream by the game's number."""
        self.of_the_game_alone("the stream is asked for 1", "pw", "h264,avc1")

    def of_the_game_alone(self, asked, method, video, planes_cmd=None):
        self.game_only = True
        said, take = [], main.ProcessLog.take

        def listen(log, text):
            said.append(text)
            return take(log, text)
        with unittest.mock.patch.multiple(main, _hevc_ok=True, _hdr10_ok=True), self.assertLogs(main.log, "INFO") as logs, \
                unittest.mock.patch.object(main.ProcessLog, "take", listen):
            output = self.replay_of_an_hdr_game(video, planes_cmd, recording=True)
        self.recording_of_the_replay(output, method, video, logs)
        self.assertIn(asked, "".join(map(str, said)))
        self.assertNotIn("not done", "".join(map(str, said)))

    def test_a_recording_made_of_the_replay_in_place_of_kms(self):
        """Of PipeWire, where KMS was chosen and does not start: no second capture is begun."""
        with self.assertLogs(main.log, "INFO") as logs:
            output = self.replay_of_an_hdr_game("h264,avc1", recording=True)
        self.recording_of_the_replay(output, "pw", "h264,avc1", logs)
        self.assertEqual(len(self.streams), 1)
        entry = next(entry for entry in main.log_entries(recorder.log_text(logs.records)) if entry["kind"] == "recording")
        self.assertEqual(entry["fallback"]["way"], "pipewire")

    def recording_of_the_replay(self, output, method, video, logs):
        self.assertRegex(os.path.basename(output), r"^Recording_\d{8}-\d{6}_%s\.mp4$" % method)
        self.assertEqual(self.video_of(output), video)
        length, = {line for line in logs.output if "wrote " in line}
        frames = int(length.split("wrote ")[1].split()[0])
        self.assertAlmostEqual(frames / 60, 1.5, delta=0.3)
        self.assertEqual(len(probe(output, "packet=pts", "-select_streams", "v")), frames)
        streams = [float(line.strip(",")) for line in probe(output, "stream=duration")]
        self.assertEqual(len(streams), 2)
        self.assertAlmostEqual(streams[0], streams[1], delta=0.05)
        self.assertTrue(any("sound lined up" in line and "start times" in line for line in logs.output), logs.output)
        if hevc_reads():
            self.assertEqual(decode_errors(output), "")

    def test_replay_begun_under_the_viewer(self):
        """An HDR recording shown in HDR over the game is not what the replay goes on with."""
        self.hdr_games = "hdr"
        with unittest.mock.patch.multiple(main, _hevc_ok=True, _hdr10_ok=True):
            self.replay_of_an_hdr_game("h264,avc1", self.fake_hdr_game()[0], viewer=True)

    def fake_hdr_game(self):
        """(zerocopy_planes_cmd for an HDR game on the test's screen, the commands it was asked for)"""
        real, commands = main.zerocopy_planes_cmd, []

        def fake_screen(*args):
            commands.append(real(*args))
            return [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                    "import tests.test_zerocopy as t; t.fake_hdr_main()", *commands[-1][len(main.ZEROCOPY_RUN):]]
        return fake_screen, commands

    def replay_of_an_hdr_game(self, video, planes_cmd=None, viewer=False, recording=False):
        """The replay by zerocopy.py itself, of PipeWire where the planes cannot be read
        (planes_cmd): a clip of what is kept, picture and sound, and nothing left of it.
        viewer: the HDR is viewer.py's. recording: one is made of it meanwhile, and returned."""
        async def props(name):
            return {main.HDR_APP_PROP: "1", main.FOCUSED_APP_PROP: "7"}.get(name, "0")

        async def scenario():
            main.state = main.State()
            main.state.viewer_app = 7 if viewer else None
            main.state.prefs.update(video_codec=self.video_codec, hdr_games=self.hdr_games, replay_game_only=self.game_only)
            main.set_replay(True)
            for _ in range(600):
                if main.replay_state() == "on" or main.state.error:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(main.replay_state(), "on", main.state.error_detail)
            self.assertEqual((main.state.planes, main.state.zerocopy, main.state.hdr, main.state.chosen_method),
                             (bool(planes_cmd), True, "deck" if planes_cmd else "gamescope", "kms"))
            recorded.clear()
            if recording:
                video_was = main.state.video
                await main.start_recording()
                self.assertEqual((main.state.status, main.state.attached), ("recording", True), main.state.error_detail)
                await asyncio.sleep(1.5)
                await main.finish_recording()
                self.assertIs(main.state.video, video_was)
                recorded.append(main.state.last_file)
            await asyncio.sleep(2.5)
            self.assertTrue(main.save_replay())
            await main.stop_replay()
            self.assertEqual((main.state.error, main.state.finished), ("", 1 + recording), main.state.error_detail)
            return main.state.last_file

        recorded = []

        async def in_a_game():  # test_recorder.ReplayRuns has the watch itself
            main.set_game(True)
            main.set_shown_game(1)
            await asyncio.Event().wait()

        def without(*_):
            return [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: a buffer of another kind (NV12)')"]
        with unittest.mock.patch.multiple(
                main, watch_games=in_a_game, read_root_prop=props, external_display=lambda: False, g22_panel_nits=lambda: 1000.0,
                zerocopy_planes_cmd=planes_cmd or without, original_color_props=lambda output_hdr=False: {}, DECK_PANEL="oled",
                KMS_START_ATTEMPTS=1, ScreenGrabber=FakeGrabber, SETTINGS_DIR=self.temp.name, _zerocopy_ok=None):
            output = asyncio.run(scenario())
        self.assertRegex(os.path.basename(output), r"^Recording_\d{8}-\d{6}_%s_replay\.mp4$" % ("kms" if planes_cmd else "pw"))
        self.assertEqual(self.composite, [False])
        self.assertEqual(os.listdir(main.REPLAY_DIR), [])
        probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-of", "json", "-show_entries",
                                           "stream=codec_name,r_frame_rate,duration", output],
                                          capture_output=True, text=True, check=True).stdout)["streams"]
        self.assertEqual((self.video_of(output), probe[1]["codec_name"]), (video, "aac"))
        self.assertEqual(probe[0]["r_frame_rate"], "60/1")
        self.assertGreater(float(probe[0]["duration"]), 2.5)
        self.assertAlmostEqual(float(probe[0]["duration"]), float(probe[1]["duration"]), delta=0.05)
        if self.video_codec == "h264" or hevc_reads():
            self.assertEqual(decode_errors(output), "")
        return recorded[0] if recording else output

    def test_hdr_recording_without_copies(self):
        with self.assertLogs(main.log, "INFO") as logs:
            used, calls, output = self.hdr_recording(planes_cmd=self.fake_hdr_game()[0], seconds=3)
        self.assertTrue(used)
        self.assertEqual(calls, [])
        self.assertTrue(any("deck without copies" in line for line in logs.output), logs.output)
        self.assertTrue(any("sound lined up" in line and "start times" in line for line in logs.output), logs.output)
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,r_frame_rate,color_range",
                                "-of", "default=nw=1", output], capture_output=True, text=True, check=True).stdout
        for line in ("codec_name=h264", "codec_name=aac", "r_frame_rate=60/1", "color_range=tv"):
            self.assertIn(line, probe.splitlines())
        duration = float(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                                         "format=duration", "-of", "csv=p=0", output],
                                        capture_output=True, text=True, check=True).stdout)
        self.assertGreater(duration, 2.0)

    def test_hdr_recording_reads_the_planes(self):
        fake_screen, commands = self.fake_hdr_game()
        with self.assertLogs(main.log, "INFO") as logs:
            used, calls, output = self.hdr_recording(planes_cmd=fake_screen)
        self.assertTrue(used)
        self.assertEqual(calls, [])
        kinds = [commands[0][i + 1] for i, word in enumerate(commands[0]) if word == "--hook"]
        self.assertEqual(kinds, ["game-hdr", "screen-hdr"])
        self.assertIn("--hdr", commands[0])
        self.assertEqual(self.composite, [False])  # never forced
        self.assertFalse(os.path.exists(main.RESTORE_FILE))
        self.assertTrue(any("deck without copies from the planes" in line for line in logs.output), logs.output)
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,r_frame_rate", "-of",
                                "default=nw=1", output], capture_output=True, text=True, check=True).stdout.splitlines()
        for line in ("codec_name=h264", "codec_name=aac", "r_frame_rate=60/1"):
            self.assertIn(line, probe)

    def test_hdr_games_are_recorded_in_hdr(self):
        """As chosen: HDR10 from the planes, whatever codec is; SDR as gamescope makes it, in that
        codec, where those cannot be read; and an SDR game as before."""
        def told(path):
            return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                                   "stream=pix_fmt,color_transfer,r_frame_rate", "-of", "csv=p=0", path],
                                  capture_output=True, text=True, check=True).stdout.strip().rstrip(",")
        self.hdr_games = "hdr"
        with unittest.mock.patch.multiple(main, _hevc_ok=True, _hdr10_ok=True):
            fake_screen, commands = self.fake_hdr_game()
            with self.assertLogs(main.log, "INFO") as logs:
                used, calls, output = self.hdr_recording(planes_cmd=fake_screen, seconds=1)
            self.assertEqual((used, calls, self.composite, self.hdr10), (True, [], [False], True))
            self.assertEqual((self.video_of(output), told(output)), ("hevc,hvc1", "yuv420p10le,smpte2084,60/1"))
            self.assertEqual(self.size[1], main.bitrate_for(main.DEFAULT_PRESET, HEIGHT, codec="hdr10"))
            self.assertEqual([commands[0][i + 1] for i, word in enumerate(commands[0]) if word == "--hook"], ["screen-hdr"])
            entry = main.log_entries(recorder.log_text(logs.records))[-1]
            self.assertEqual((entry["hdr10"], entry["result"], entry["fallback"]), (True, "saved", None))
            if hevc_reads():
                self.assertEqual(decode_errors(output), "")
            used, _, output = self.hdr_recording(seconds=1)  # no planes
            self.assertEqual((used, self.video_of(output), self.hdr10), (True, "h264,avc1", False))
            self.assertIn("yuv420p,bt709", told(output))
            self.assertEqual(self.size[1], main.bitrate_for(main.DEFAULT_PRESET, HEIGHT))  # as SDR is
            used, output = self.sdr_recording(seconds=1)
            self.assertEqual((used, self.video_of(output)), (True, "h264,avc1"))
        with unittest.mock.patch.multiple(main, _hevc_ok=True, _hdr10_ok=False):
            used, _, output = self.hdr_recording(planes_cmd=self.fake_hdr_game()[0], seconds=1)
            self.assertEqual((used, self.video_of(output)), (True, "h264,avc1"))

    def test_shaders_of_an_hdr_recording(self):
        """Only gamescope's own pictures need one: as they are where the display takes HDR10."""
        async def shaders(output_hdr):
            main.state = main.State()
            main.state.video_codec = "hdr10"
            return await main.plane_shaders(output_hdr)
        with unittest.mock.patch.multiple(main, external_display=lambda: False, internal_pq=lambda: False,
                                          g22_panel_nits=lambda: 993.0, panel_colorimetry=lambda: None):
            (kind, text, in_mode), = asyncio.run(shaders(False))
            self.assertEqual((kind, in_mode), ("screen-hdr", zerocopy.IN_NONE))
            self.assertIn("993.0", text)
            self.assertIn("mat3(1.000000, 0.000000, 0.000000, 0.000000, 1.000000", text.replace("-0.000000", "0.000000"))
            self.assertEqual(asyncio.run(shaders(True)), [("screen-hdr", "", zerocopy.IN_PQ), ("screen-sdr", "", zerocopy.IN_PQ)])
            with unittest.mock.patch.object(main, "internal_pq", lambda: True):
                self.assertEqual(asyncio.run(shaders(False)), [("screen-hdr", "", zerocopy.IN_PQ)])

    def test_video_that_cannot_start_leaves_no_sound_running(self):
        """No KMS device, or no process for it: the sound and microphone captures begun before it end too."""
        for source in ("", "mic"):
            with self.subTest(source=source):
                started = []
                real = main.spawn

                async def spawn(*args, **kwargs):
                    started.append(await real(*args, **kwargs))
                    return started[-1]

                async def broken(*_):
                    raise RuntimeError("no KMS screen: [Errno 19] No such device")

                async def scenario():
                    main.state = main.State()
                    main.state.zerocopy, main._zerocopy_sound_ok = True, False  # ffmpeg's captures
                    with self.assertRaisesRegex(RuntimeError, "no KMS screen"):
                        await main.start_capture("kms", self.temp.name, "sink", source, 12000, (WIDTH, HEIGHT))
                    return [process.returncode for process in started], main.state.started_at
                with (unittest.mock.patch.object(main, "spawn", spawn),
                      unittest.mock.patch.object(main, "start_zerocopy", broken)):
                    codes, started_at = asyncio.run(scenario())
                self.assertEqual(len(codes), 2 if source else 1)
                self.assertNotIn(None, codes)
                self.assertEqual(started_at, 0.0)

    def test_hdr_planes_fall_back_to_pipewire(self):
        with self.assertLogs(main.log, "INFO") as logs:
            used, calls, output = self.hdr_recording(seconds=1)
        self.assertEqual((used, calls, self.streams), (True, [], [(WIDTH, HEIGHT)]))  # still without copies
        self.assertRegex(output, r"_pw\.mp4$")
        self.assertEqual(self.composite, [False])  # never forced
        self.assertTrue(any("falling back to PipeWire" in line for line in logs.output), logs.output)
        self.assertTrue(any(line.endswith(" gamescope without copies in place of kms") for line in logs.output), logs.output)
        self.assertEqual(self.logged(logs), {"way": "pipewire", "reason": {"code": "no_screen", "detail": ""}})

    def test_a_first_picture_of_another_kind_is_told_as_its_format(self):
        """The log view's reason for PipeWire: the picture's format, not an empty screen."""
        said = ("import sys; sys.path.insert(0, %r); import zerocopy; "
                "zerocopy.log('warning', 'zerocopy: a buffer of another kind (NV12): "
                "recording gamescope\\'s composited picture from here'); "
                "zerocopy.log('error', 'zerocopy: the screen\\'s first picture cannot be read: "
                "a buffer of another kind (NV12)'); sys.exit(1)") % str(ROOT)
        with self.assertLogs(main.log, "INFO") as logs:
            used, _, _ = self.hdr_recording(planes_cmd=lambda *_: [sys.executable, "-c", said], seconds=1)
        self.assertTrue(used)
        self.assertEqual(self.logged(logs), {"way": "pipewire", "reason": {"code": "format", "detail": ""}})
        self.assertEqual(main._planes_unreadable, {})  # tried again next time

    def test_what_does_not_start_twice_goes_through_gstreamer(self):
        """The log view tells the first failure."""
        async def failing(*args):
            raise RuntimeError("zerocopy: EGL did not take the buffer")

        with self.assertLogs(main.log, "INFO") as logs, unittest.mock.patch.object(main, "start_zerocopy_pw", failing):
            used, calls, _ = self.hdr_recording(seconds=1)
        self.assertEqual((used, calls, self.composite), (False, [(WIDTH, HEIGHT)], [False]))
        self.assertEqual(self.logged(logs), {"way": "gst", "reason": {"code": "no_screen", "detail": ""}})

    def logged(self, logs):
        """What the log view says of how a recording was made instead."""
        entry = main.log_entries(recorder.log_text(logs.records))[-1]
        self.assertEqual(entry["kind"], "recording")
        return entry["fallback"]

    def test_composition_forced_as_it_runs_is_logged(self):
        """zerocopy.py's words for it are the ones the plugin looks for."""
        told = io.StringIO()
        with unittest.mock.patch.object(zerocopy.subprocess, "Popen"), contextlib.redirect_stderr(told):
            zerocopy.force_composition("the screen is NV12")

        async def scenario():
            capture_log = main.ProcessLog()
            process = await main.spawn(["sh", "-c", 'printf "%s" "$0" >&2', told.getvalue()], capture_log)
            await process.wait()
            await capture_log.drained()
            return capture_log.composited
        with self.assertLogs(main.log, "WARNING") as logs:
            self.assertTrue(asyncio.run(scenario()))
        self.assertEqual([record.getMessage() for record in logs.records],
                         ["recording the composited screen from here: the screen is NV12"])

    def sdr_recording(self, command=None, colors="always", off=False, seconds=2, child="fake_planes_main", root=()):
        """A KMS SDR recording: (zerocopy used, output). root: properties of an external display."""
        names = ("ScreenGrabber", "SETTINGS_DIR", "zerocopy_planes_cmd", "KMS_START_ATTEMPTS", "original_color_props",
                 "external_display", "read_root_prop")
        originals = {name: getattr(main, name) for name in names}

        async def props(name):
            return dict(root).get(name, "0")

        def fake_screen(*args):
            self.commands.append(originals["zerocopy_planes_cmd"](*args))
            arguments = originals["zerocopy_planes_cmd"](*args)[len(main.ZEROCOPY_RUN):]
            return [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                    f"import tests.test_zerocopy as t; t.{child}()", *arguments]

        async def scenario():
            main.state = main.State()
            main.state.prefs.update(original_colors=colors, max_height=self.max_height, video_codec=self.video_codec)
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            # Put back after a crash even when nothing forced composition yet: zerocopy.py may,
            # reading the planes. With PipeWire there is nothing to put back.
            self.assertEqual(os.path.exists(main.RESTORE_FILE), main.state.planes)
            await asyncio.sleep(seconds)
            used = main.state.zerocopy
            self.size = main.state.size, main.state.kbps
            await main.finish_recording()
            self.assertEqual(main.state.error, "", main.state.error_detail)
            return used, main.state.last_file

        main.ScreenGrabber, main.SETTINGS_DIR, main.KMS_START_ATTEMPTS = FakeGrabber, self.temp.name, 1
        main.zerocopy_planes_cmd = command or fake_screen
        main.external_display = lambda: bool(root)
        self.commands = []
        if not self.keep_panel:
            main.original_color_props, main.read_root_prop = lambda output_hdr=False: {}, props
        main._zerocopy_ok = None
        if off:
            open(os.path.join(self.temp.name, main.ZEROCOPY_OFF_MARK), "w").close()
        try:
            return asyncio.run(scenario())
        finally:
            for name, value in originals.items():
                setattr(main, name, value)

    def test_sdr_recording_reads_the_planes(self):
        with self.assertLogs(main.log, "INFO") as logs:
            used, output = self.sdr_recording()
        self.assertTrue(used)
        self.assertEqual(self.composite, [False])  # never forced; off again at the end all the same
        self.assertFalse(os.path.exists(main.RESTORE_FILE))
        self.assertTrue(any("without copies" in line for line in logs.output), logs.output)
        self.assertTrue(any("sound lined up" in line and "start times" in line for line in logs.output), logs.output)
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,r_frame_rate,color_range,"
                                "color_space", "-of", "default=nw=1", output], capture_output=True, text=True,
                               check=True).stdout.splitlines()
        for line in ("codec_name=h264", "codec_name=aac", "r_frame_rate=60/1", "color_range=tv", "color_space=bt709"):
            self.assertIn(line, probe)

    def test_a_game_turned_hdr_reaches_the_plugin(self):
        """Told by zerocopy.py over the socket, of a game that was SDR as the recording began."""
        for child, times in (("fake_planes_main", 0), ("fake_hdr_main", 1)):
            told = []
            with self.subTest(child), unittest.mock.patch.object(main.ProcessLog, "game_is_hdr", lambda log: told.append(log)):
                self.assertTrue(self.sdr_recording(seconds=0.5, child=child)[0])
                self.assertEqual(len(told), times)

    def test_recordings_no_taller_than_set(self):
        """Each way of recording: KMS, PipeWire in its place and by itself, and GStreamer."""
        self.max_height = 720
        fallback = [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: no')"]

        async def screen():
            return WIDTH, HEIGHT

        def size_of(path):
            return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                                   "stream=width,height", "-of", "csv=p=0", path], capture_output=True, text=True,
                                  check=True).stdout.strip()
        small, kbps = (1152, 720), main.bitrate_for(main.DEFAULT_PRESET, 720)
        with unittest.mock.patch.object(main, "display_size", screen):
            used, output = self.sdr_recording(seconds=1)
            self.assertEqual((used, size_of(output), self.streams), (True, "1152,720", []))
            used, output = self.sdr_recording(command=lambda *_: fallback, seconds=1)
            self.assertEqual((used, size_of(output), self.streams), (True, "1152,720", [small]))
            used, _, output, _ = self.pipewire_recording(seconds=1.5)
            self.assertEqual((used, size_of(output)), (True, "1152,720"))
            used, sources, output, _ = self.pipewire_recording(command=lambda *_: fallback, seconds=1.5)
            self.assertEqual((used, sources, size_of(output)), (False, [small], "1152,720"))
            used, _, output = self.hdr_recording(planes_cmd=self.fake_hdr_game()[0], seconds=1)
            self.assertEqual((used, size_of(output), self.size), (True, "1152,720", (small, kbps)))
            used, _, output = self.hdr_recording(seconds=1, off=True)
            self.assertEqual((used, size_of(output), self.size), (False, "1152,720", (small, kbps)))

    @staticmethod
    def video_of(output):
        return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                               "stream=codec_name,codec_tag_string", "-of", "csv=p=0", output],
                              capture_output=True, text=True, check=True).stdout.strip().rstrip(",")  # HDR10's side data

    def test_hevc_recordings(self):
        """HEVC as chosen, KMS, PipeWire in its place and by itself, tagged for every player;
        through GStreamer H.264, and its bitrate."""
        self.video_codec = "hevc"
        failing = [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: no')"]
        hevc, h264 = (main.bitrate_for(main.DEFAULT_PRESET, HEIGHT, codec=codec) for codec in ("hevc", "h264"))
        self.assertLess(hevc, h264)

        async def screen():
            return WIDTH, HEIGHT

        def recorded(logs):
            line = next(line for line in logs.output if ":recording: " in line)
            entry = main.log_entries(recorder.log_text(logs.records))[-1]
            return " hevc" in line, entry["kind"], entry["width"], bool(entry["fallback"])

        with unittest.mock.patch.object(main, "display_size", screen), unittest.mock.patch.object(main, "_hevc_ok", True):
            with self.assertLogs(main.log, "INFO") as logs:
                used, output = self.sdr_recording(seconds=1)
            self.assertEqual((used, self.video_of(output), self.size[1]), (True, "hevc,hvc1", hevc))
            self.assertEqual(recorded(logs), (True, "recording", WIDTH, False))
            used, _, output, _ = self.pipewire_recording(seconds=1.5)
            self.assertEqual((used, self.video_of(output), self.size[1]), (True, "hevc,hvc1", hevc))
            used, _, output = self.hdr_recording(seconds=1)
            self.assertEqual((used, self.video_of(output), self.size[1]), (True, "hevc,hvc1", hevc))
            with self.assertLogs(main.log, "INFO") as logs:
                used, output = self.sdr_recording(command=lambda *_: failing, seconds=1)
            self.assertEqual((used, self.video_of(output), self.size[1]), (True, "hevc,hvc1", hevc))
            self.assertEqual(recorded(logs), (True, "recording", WIDTH, True))
            with self.assertLogs(main.log, "INFO") as logs, unittest.mock.patch.object(main, "zerocopy_pw_cmd", lambda *_: failing):
                used, output = self.sdr_recording(command=lambda *_: failing, seconds=1)
            self.assertEqual((used, self.video_of(output), self.size[1]), (False, "h264,avc1", h264))
            self.assertEqual(recorded(logs), (False, "recording", WIDTH, True))
            used, _, output, _ = self.pipewire_recording(command=lambda *_: failing, seconds=1.5)
            self.assertEqual((used, self.video_of(output), self.size[1]), (False, "h264,avc1", h264))
            # With the off file, from the start.
            used, _, _ = self.hdr_recording(seconds=1, off=True)
            self.assertEqual((used, self.size[1]), (False, h264))
        # And where HEVC cannot be read, H.264 without copies.
        os.remove(os.path.join(self.temp.name, main.ZEROCOPY_OFF_MARK))
        with unittest.mock.patch.object(main, "display_size", screen), unittest.mock.patch.object(main, "_hevc_ok", False):
            used, output = self.sdr_recording(seconds=1)
            self.assertEqual((used, self.video_of(output), self.size[1]), (True, "h264,avc1", h264))

    def panel(self, values):
        """Root properties kept in values; (what was set: (name, value, whether recording))."""
        written = []

        async def read(name):
            return values.get(name, "0")

        async def write(name, value):
            values[name] = value
            written.append((name, value))
            return True
        for name, fake in (("read_root_prop", read), ("write_root_prop", write),
                           ("original_color_props", lambda output_hdr=False: {main.MURA_DISABLED_PROP: "1"})):
            patch = unittest.mock.patch.object(main, name, fake)
            patch.start()
            self.addCleanup(patch.stop)
        return written

    def test_original_colors_only_while_composited(self):
        mura = {main.MURA_DISABLED_PROP: "0"}
        written = self.panel(mura)
        self.keep_panel = True
        used, _ = self.sdr_recording(colors="auto", child="fake_composited_main")
        self.assertTrue(used)
        self.assertEqual(written, [(main.MURA_DISABLED_PROP, "1"), (main.MURA_DISABLED_PROP, "0")])
        self.assertFalse(os.path.exists(main.RESTORE_FILE))
        # "always": the colors are the original ones all along, whatever gamescope does.
        written.clear()
        self.sdr_recording(child="fake_composited_main")
        self.assertEqual(written, [(main.MURA_DISABLED_PROP, "1"), (main.MURA_DISABLED_PROP, "0")])
        # Ended with the menu still open.
        written.clear()
        self.sdr_recording(colors="auto", child="fake_composited_main", seconds=0.3)
        self.assertEqual(mura, {main.MURA_DISABLED_PROP: "0"})
        self.assertIn(len(written), (0, 2))

    def test_recording_goes_on_with_another_screen(self):
        """Its original colors instead of the first one's, and the user's own back at the end."""
        panel = {main.MURA_DISABLED_PROP: "0", main.GAMUT_WIDENESS_PROP: "5"}
        written = self.panel(panel)
        self.keep_panel = True
        screens = iter([{main.MURA_DISABLED_PROP: "1", main.GAMUT_WIDENESS_PROP: "9"}, {main.GAMUT_WIDENESS_PROP: "0"}])
        during = []
        real = main.new_screen_colors

        async def colors(output_hdr):
            await real(output_hdr)
            during.append(dict(panel))
        with (unittest.mock.patch.object(main, "original_color_props", lambda output_hdr=False: next(screens)),
              unittest.mock.patch.object(main, "new_screen_colors", colors),
              unittest.mock.patch.object(main, "lit_outputs_have", lambda mode: mode == (1920, 1080)),
              self.assertLogs(main.log, "INFO") as logs):
            used, output = self.sdr_recording(child="fake_switched_main")
        self.assertTrue(used)
        self.assertTrue(any("recording goes on" in line for line in logs.output), logs.output)
        self.assertEqual(during, [{main.MURA_DISABLED_PROP: "0", main.GAMUT_WIDENESS_PROP: "0"}])
        self.assertEqual(panel, {main.MURA_DISABLED_PROP: "0", main.GAMUT_WIDENESS_PROP: "5"}, written)
        self.assertFalse(os.path.exists(main.RESTORE_FILE))
        size = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
                               "-of", "csv=p=0", output], capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(size, f"{WIDTH},{HEIGHT}")

    def test_another_screen_with_colors_to_set(self):
        """From a screen with nothing to set to one with: set there, unless "off"."""
        panel = {main.MURA_DISABLED_PROP: "0", main.NIGHT_MODE_PROP: "1,2"}
        written = self.panel(panel)
        self.keep_panel = True
        real = main.new_screen_colors
        for colors in ("always", "auto", "off"):
            written.clear()
            screens = iter([{}, {main.MURA_DISABLED_PROP: "1"}])
            during = []

            async def changed(output_hdr):
                during.append(list(written))  # the first screen was left alone
                if main.state.composite_colors:  # gamescope composites
                    main.state.composite_colors.want(True)
                    await asyncio.sleep(0.1)
                    during.append(list(written))
                await real(output_hdr)
                await asyncio.sleep(0.1)
                during.append(dict(panel))
            with (self.subTest(colors),
                  unittest.mock.patch.object(main, "original_color_props", lambda output_hdr=False: next(screens)),
                  unittest.mock.patch.object(main, "new_screen_colors", changed),
                  unittest.mock.patch.object(main, "lit_outputs_have", lambda mode: True)):
                used, _ = self.sdr_recording(colors=colors, child="fake_switched_main")
                self.assertTrue(used)
                self.assertTrue(during)
                self.assertFalse(any(during[:-1]), during)
                self.assertEqual(during[-1], {main.MURA_DISABLED_PROP: "0", main.NIGHT_MODE_PROP: "1,2"}
                                 if colors == "off" else
                                 {main.MURA_DISABLED_PROP: "1", main.NIGHT_MODE_PROP: "0,2"})
                self.assertEqual(panel, {main.MURA_DISABLED_PROP: "0", main.NIGHT_MODE_PROP: "1,2"})

    def test_no_shaders_for_another_screen_keeps_the_old(self):
        async def broken(mode):
            raise OSError("no")
        with (unittest.mock.patch.object(main, "new_screen_shaders", broken), self.assertLogs(main.log, "ERROR")):
            used, _ = self.sdr_recording(child="fake_switched_main", seconds=1.5)
        self.assertTrue(used)

    def test_colors_left_alone_when_off(self):
        written = self.panel({main.MURA_DISABLED_PROP: "0"})
        self.keep_panel = True
        used, _ = self.sdr_recording(colors="off", child="fake_composited_main")
        self.assertTrue(used)
        self.assertEqual(written, [])
        self.assertEqual(self.composite, [False])  # off costs nothing: the planes all the same

    def test_sdr_on_an_hdr_display_reads_the_planes(self):
        with self.assertLogs(main.log, "INFO") as logs:
            used, _ = self.sdr_recording(root={main.HDR_OUTPUT_PROP: "1"})
        self.assertTrue(used)
        self.assertEqual(self.composite, [False])
        self.assertTrue(any("external_sdr without copies from the planes" in line for line in logs.output), logs.output)
        kinds = [self.commands[0][i + 1] for i, word in enumerate(self.commands[0]) if word == "--hook"]
        self.assertEqual(kinds, ["game-hdr", "screen-hdr", "screen-sdr"])
        self.assertNotIn("--hdr", self.commands[0])

    def test_the_colors_are_the_users_again_for_pipewire(self):
        """Those set for KMS go before it is tried; it has the game's own without."""
        mura = {main.MURA_DISABLED_PROP: "0"}
        written = self.panel(mura)
        self.keep_panel = True
        seen = []
        failing = [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: nothing on the screen')"]
        real = main.start_capture

        async def capture(method, *args):
            seen.append((method, mura[main.MURA_DISABLED_PROP], os.path.exists(main.RESTORE_FILE)))
            return await real(method, *args)
        for colors, kms in (("always", "1"), ("auto", "0")):
            with self.subTest(colors), unittest.mock.patch.object(main, "start_capture", capture):
                seen.clear()
                written.clear()
                used, _ = self.sdr_recording(command=lambda *_: failing, seconds=1, colors=colors)
                self.assertTrue(used)
                self.assertEqual(seen, [("kms", kms, True), ("pw", "0", False)])
                self.assertEqual([value for _, value in written], ["1", "0"] if colors == "always" else [])

    def test_sdr_falls_back_to_pipewire(self):
        failing = [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: nothing on the screen')"]
        with self.assertLogs(main.log, "WARNING") as logs:
            used, output = self.sdr_recording(command=lambda *_: failing, seconds=1)
        self.assertEqual((used, self.composite, self.sources), (True, [False], []))
        self.assertRegex(output, r"_pw\.mp4$")
        self.assertTrue(any("falling back to PipeWire" in line for line in logs.output), logs.output)

    def test_a_driver_that_cannot_give_the_planes_is_not_asked_again(self):
        """Its failure is kept: the next recording goes at once the way the first fell back to,
        with the panel saying so and the log view telling why."""
        def unused(*_):
            raise AssertionError("the planes were read")

        for error in main.PLANES_DRIVER_ERRORS:
            with self.subTest(error):
                main._planes_unreadable.clear()
                failing = [sys.executable, "-c", f"import sys; sys.exit('[error] zerocopy: the driver {error}')"]
                self.assertTrue(main.planes_usable())
                used, output = self.sdr_recording(command=lambda *_: failing, seconds=1)
                self.assertTrue(used)
                self.assertRegex(output, r"_pw\.mp4$")
                self.assertFalse(main.planes_usable())
                self.composite.clear()
                with self.assertLogs(main.log, "INFO") as logs:
                    used, output = self.sdr_recording(command=unused, seconds=1)
                self.assertTrue(used)
                self.assertRegex(output, r"_pw\.mp4$")
                self.assertEqual(self.composite, [])  # the screen is not touched at all
                self.assertTrue(any("planes skipped" in line for line in logs.output), logs.output)
                self.assertEqual(self.logged(logs), {"way": "pipewire", "reason": {"code": "driver", "detail": ""}})
        # Another GPU's display is still read.
        self.assertFalse(main.planes_usable())
        with unittest.mock.patch.object(main, "display_devices", lambda: ("/dev/dri/card9", "/dev/dri/renderD137")):
            self.assertTrue(main.planes_usable())

    def test_a_passing_failure_to_read_the_planes_is_tried_again(self):
        failing = [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: nothing on the screen')"]
        _, output = self.sdr_recording(command=lambda *_: failing, seconds=1)
        self.assertRegex(output, r"_pw\.mp4$")
        self.assertEqual(main._planes_unreadable, {})
        self.assertTrue(main.planes_usable())
        _, output = self.sdr_recording(seconds=1)
        self.assertRegex(output, r"_kms\.mp4$")
        self.assertTrue(self.commands)

    def pipewire_recording(self, command=None, seconds=2.5, off=False, child="fake_pipewire_main", mic="", errors=("",),
                           meanwhile=None):
        """A PipeWire recording: (zerocopy used, GStreamer sources started, output, starts.json's).
        self.sounds: ffmpeg's sound captures started. mic: the microphone's device, a track of
        its own. errors: what the panel is told, at the end. meanwhile: awaited as it records,
        in place of seconds."""
        seen = []
        self.sounds = []
        self.sources.clear()
        names = ("zerocopy_pw_cmd", "SETTINGS_DIR", "read_starts", "audio_cmd", "default_source")
        originals = {name: getattr(main, name) for name in names}

        async def microphone():
            return mic

        def sound(_sink, output):
            self.sounds.append(output)
            # Says when it starts in the real time, as the pulse input does.
            return main.capture_base() + ["-use_wallclock_as_timestamps", "1", "-re", "-f", "lavfi", "-i", "sine"] \
                + main.audio_args() + [output]

        async def scenario():
            main.state = main.State()
            main.state.prefs.update(max_height=self.max_height, video_codec=self.video_codec)
            main.state.prefs.update(method="pw", mic=bool(mic), mic_mode="separate")
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            await (meanwhile() if meanwhile else asyncio.sleep(seconds))
            used = main.state.zerocopy
            self.size = main.state.size, main.state.kbps
            await main.finish_recording()
            self.assertIn(main.state.error, errors, main.state.error_detail)
            return used, main.state.last_file

        main.default_source = microphone
        main.zerocopy_pw_cmd, main.audio_cmd = command or self.fake_stream(child), sound
        main.read_starts = lambda folder: seen.append(originals["read_starts"](folder)) or seen[-1]
        main.SETTINGS_DIR = self.temp.name
        main._zerocopy_ok = None
        if off:
            open(os.path.join(self.temp.name, main.ZEROCOPY_OFF_MARK), "w").close()
        try:
            used, output = asyncio.run(scenario())
        finally:
            for name, value in originals.items():
                setattr(main, name, value)
        return used, list(self.sources), output, seen[-1]

    def test_pipewire_recording_without_copies(self):
        with self.assertLogs(main.log, "INFO") as logs:
            used, sources, output, starts = self.pipewire_recording()
        self.assertTrue(used)
        self.assertEqual(sources, [])
        self.assertEqual(set(starts), {"video", "audio"})
        self.assertLess(abs(starts["video"] - starts["audio"]), 3)
        self.assertTrue(any("sound lined up" in line and "start times" in line for line in logs.output), logs.output)
        self.assertEqual(self.composite, [])  # no forced compositing
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,r_frame_rate,color_range,"
                                "color_space", "-of", "default=nw=1", output], capture_output=True, text=True,
                               check=True).stdout.splitlines()
        for line in ("codec_name=h264", "codec_name=aac", "r_frame_rate=60/1", "color_range=tv", "color_space=bt709"):
            self.assertIn(line, probe)

    @staticmethod
    def tracks(output):
        """(codec, channels, seconds) of a recording's streams."""
        streams = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,channels,duration",
                                             "-of", "json", output], capture_output=True, text=True, check=True).stdout)["streams"]
        return [(s["codec_name"], s.get("channels"), float(s["duration"])) for s in streams]

    def test_sound_and_microphone_without_ffmpeg(self):
        with self.assertLogs(main.log, "INFO") as logs:
            used, _, output, starts = self.pipewire_recording(mic=f"{self.SINK}.monitor", child="fake_pipewire_main")
        self.assertTrue(used)
        self.assertEqual(self.sounds, [])
        self.assertIsNone(main.state.audio)
        self.assertIsNone(main.state.mic)
        self.assertEqual(set(starts), {"video", "audio", "mic"})
        # Each its own; asked to start first, the sound may still be a moment behind the
        # test's stream, which begins at once (track_offset lines up either).
        self.assertEqual(len(set(starts.values())), 3)
        for name in ("audio", "mic"):
            self.assertLess(starts[name] - starts["video"], 0.1)
            self.assertLess(starts["video"] - starts[name], 1)
        video, game, mic = self.tracks(output)
        self.assertEqual((video[0], game[:2], mic[:2]), ("h264", ("aac", 2), ("aac", 1)))
        self.assertAlmostEqual(game[2], video[2], delta=0.3)
        self.assertAlmostEqual(mic[2], video[2], delta=0.3)
        self.assertEqual(decode_errors(output), "")
        self.assertFalse(any("mic_missing" in line or "stopped" in line for line in logs.output), logs.output)

    def test_the_microphone_is_turned_on_and_off_as_it_records(self):
        """Begun without one: its track starts where it was turned on, and goes on after a pause."""
        plugin, kept = main.Plugin(), []

        async def meanwhile():
            await asyncio.sleep(1)
            self.assertFalse(main.state.prefs["mic"])
            self.assertTrue(main.snapshot()["mic_switchable"])
            self.assertFalse((await plugin.set_mic(True))["prefs"]["mic"])  # there is none yet
            self.assertEqual(main.state.error, "mic_missing")
            main.default_source = microphone
            for enabled in (True, False, True):
                told = await plugin.set_mic(enabled)
                self.assertEqual((told["prefs"]["mic"], told["mic_recorded"]), (enabled, enabled))
                await asyncio.sleep(1.3)
            kept.append(main.read_starts(main.state.work_dir))  # for a recovered capture too

        async def microphone():
            return f"{self.SINK}.monitor"
        with self.assertLogs(main.log, "INFO") as logs, \
                unittest.mock.patch.object(main, "PREFS_FILE", os.path.join(self.temp.name, "prefs.json")):
            used, _, output, starts = self.pipewire_recording(meanwhile=meanwhile, errors=("mic_missing",))
        self.assertTrue(used)
        self.assertEqual(kept, [starts])
        late = starts["mic"] - starts["video"]
        self.assertTrue(0.9 < late < 2.5, late)
        video, game, mic = self.tracks(output)
        self.assertEqual((video[0], game[:2], mic[:2]), ("h264", ("aac", 2), ("aac", 1)))
        self.assertAlmostEqual(game[2], video[2], delta=0.3)
        self.assertAlmostEqual(mic[2], video[2] - late, delta=0.3)
        self.assertEqual(decode_errors(output), "")
        self.assertFalse(any("stopped" in line for line in logs.output), logs.output)
        # The missing microphone is this recording's, not the next one's.
        entries = main.log_entries(recorder.log_text(logs.records))
        self.assertEqual([[problem["code"] for problem in entry["problems"]] for entry in entries], [["mic_missing"]])

    def test_ffmpeg_records_the_sound_where_sound_py_cannot(self):
        """Without copies all the same (_zerocopy_sound_ok)."""
        async def supported():
            main._zerocopy_sound_ok = False
            return True
        with unittest.mock.patch.object(main, "zerocopy_supported", supported):
            used, sources, output, starts = self.pipewire_recording(seconds=1.5)
        self.assertEqual((used, sources, len(self.sounds)), (True, [], 1))
        self.assertEqual(set(starts), {"video", "audio"})
        self.assertEqual([track[0] for track in self.tracks(output)], ["h264", "aac"])

    def test_a_sound_that_ends_is_told_and_the_video_goes_on(self):
        """In the captured files and the MP4."""
        seconds, mux = {}, main.mux_recording

        async def look(work_dir, *args, **kwargs):
            for name in ("video.mkv", "audio.mka", "mic.mka"):
                path = os.path.join(work_dir, name)
                seconds[name] = float(probe(path, "format=duration")[0])
                self.assertEqual(decode_errors(path), "")
            return await mux(work_dir, *args, **kwargs)
        with (self.assertLogs(main.log, "WARNING") as logs, unittest.mock.patch.object(main, "mux_recording", look)):
            used, _, output, _ = self.pipewire_recording(mic=f"{self.SINK}.monitor", child="fake_ending_sound_main",
                                                         seconds=3.5, errors=("audio_stopped",))
        self.assertTrue(used)
        self.assertEqual(main.state.error_count, 1)  # told once, and of the sound only
        self.assertTrue(any("sound stopped: PulseAudio: Connection terminated" in line for line in logs.output), logs.output)
        self.assertFalse(any("microphone stopped" in line for line in logs.output), logs.output)
        self.assertGreater(seconds["video.mkv"], 3)
        self.assertLess(seconds["audio.mka"], 2)
        self.assertGreater(seconds["mic.mka"], 3)
        video, game, mic = self.tracks(output)
        self.assertAlmostEqual(video[2], seconds["video.mkv"], delta=0.05)
        self.assertLess(game[2], 2)
        self.assertAlmostEqual(mic[2], video[2], delta=0.1)

    def test_a_sound_that_does_not_end_holds_up_no_video(self):
        """The video's file is ended first, and the process ends on its own, not killed after STOP_TIMEOUT_SEC."""
        codes, kept = [], []
        real, mux = main.stop_capture, main.mux_recording

        async def stop():
            video = main.state.video
            began = time.monotonic()
            self.assertTrue(main.being_written(main.state.work_dir))
            await real()
            self.assertFalse(main.being_written(main.state.work_dir))
            codes.append((video.returncode, time.monotonic() - began))

        async def look(work_dir, *args, **kwargs):
            kept.append(probe(os.path.join(work_dir, "video.mkv"), "stream_tags=DURATION")[0])
            return await mux(work_dir, *args, **kwargs)
        with (unittest.mock.patch.object(main, "stop_capture", stop), unittest.mock.patch.object(main, "mux_recording", look)):
            _, _, output, _ = self.pipewire_recording(child="fake_hung_sound_main", seconds=2)
        self.assertEqual(codes[0][0], 0)
        self.assertLess(codes[0][1], 4)
        self.assertTrue(kept[0])  # in the trailer
        self.assertEqual([track[0] for track in self.tracks(output)], ["h264", "aac"])

    def test_pipewire_falls_back_to_gstreamer(self):
        failing = [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: no GStreamer for Python')"]
        with self.assertLogs(main.log, "WARNING") as logs:
            used, sources, _, starts = self.pipewire_recording(command=lambda *_: failing, seconds=1)
        self.assertFalse(used)
        self.assertEqual((len(sources), starts), (1, {}))
        self.assertEqual(len(self.sounds), 1)  # ffmpeg's, for the capture that recorded
        self.assertTrue(any("falling back to GStreamer" in line for line in logs.output), logs.output)

    def test_off_file_records_pipewire_through_gstreamer(self):
        def unused(*_):
            raise AssertionError("zerocopy started with the off file")

        used, sources, _, _ = self.pipewire_recording(command=unused, seconds=1, off=True)
        self.assertFalse(used)
        self.assertEqual(len(sources), 1)

    def test_off_file_records_kms_through_gstreamer_too(self):
        async def unused(*args):
            raise AssertionError("zerocopy started with the off file")

        with self.assertLogs(main.log, "INFO") as logs, unittest.mock.patch.object(main, "start_zerocopy_pw", unused):
            used, calls, output = self.hdr_recording(start_zerocopy=unused, seconds=1, off=True)
        self.assertEqual((used, calls, self.composite), (False, [(WIDTH, HEIGHT)], []))
        self.assertRegex(output, r"_pw\.mp4$")
        self.assertFalse(any("falling back" in line for line in logs.output), logs.output)
        self.assertEqual(self.logged(logs), {"way": "gst", "reason": {"code": "off", "detail": ""}})


if __name__ == "__main__":
    unittest.main()
