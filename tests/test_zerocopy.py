"""Tests of zerocopy.py, the capture without copies. Run with:
python3 -m unittest tests.test_zerocopy

A test buffer stands in for the screen: a GBM buffer laid out as gamescope's
framebuffer on Deck OLED (XR30, compressed), handed over the way the plugin will.
They need this system's GPU, VAAPI and FFmpeg 8.1.
"""

import asyncio
import ctypes as C
import os
import pathlib
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import main  # noqa: E402
import zerocopy  # noqa: E402
import tests.test_recorder as recorder  # noqa: E402
from tests.test_recorder import rgb10_swapped  # noqa: E402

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


class ScreenBuffer:
    """A GBM buffer like the screen's, filled with the test picture through GLES."""

    def __init__(self, gles, modifier=SCREEN_MODIFIER):
        gbm = gles.gbm
        for name, res, args in [
            ("gbm_bo_create_with_modifiers2", C.c_void_p,
             [C.c_void_p, C.c_uint32, C.c_uint32, C.c_uint32, C.POINTER(C.c_uint64), C.c_uint, C.c_uint32]),
            ("gbm_bo_get_plane_count", C.c_int, [C.c_void_p]), ("gbm_bo_get_fd", C.c_int, [C.c_void_p]),
            ("gbm_bo_get_offset", C.c_uint32, [C.c_void_p, C.c_int]),
            ("gbm_bo_get_stride_for_plane", C.c_uint32, [C.c_void_p, C.c_int]),
            ("gbm_bo_get_modifier", C.c_uint64, [C.c_void_p]),
        ]:
            function = getattr(gbm, name)
            function.restype, function.argtypes = res, args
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


class Plugin(threading.Thread):
    """main.serve_screen, the plugin's side, with replies(n) for the n-th
    request: (reply fields after ok, fds), or None for no framebuffer."""

    def __init__(self, sock, replies):
        super().__init__(daemon=True)
        self.sock, self.replies, self.served = sock, replies, 0

    def grab(self):
        answer = self.replies(self.served)
        self.served += 1
        return answer

    def run(self):
        main.serve_screen(self.sock, self.grab)


def reply_for(screen, fb_id=7, modifier=None):
    pad = [0] * (4 - screen.planes)
    return ((fb_id, WIDTH, HEIGHT, XR30, screen.modifier if modifier is None else modifier, screen.planes,
             *screen.offsets, *pad, *screen.pitches, *pad, 1), screen.fds())


def record(replies, shader="", in_mode=zerocopy.IN_NONE, frames=30, kbps=50000, fps=60):
    """Run zerocopy against the plugin's server until it has served frames: (exit code, H.264, stderr)."""
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    read_shader, write_shader = os.pipe()
    os.write(write_shader, shader.encode())
    os.close(write_shader)
    process = subprocess.Popen(
        [sys.executable, "-I", str(ROOT / "zerocopy.py"), "--socket-fd", str(theirs.fileno()),
         "--shader-fd", str(read_shader), "--in-mode", str(in_mode), "--kbps", str(kbps), "--fps", str(fps)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(theirs.fileno(), read_shader))
    theirs.close()
    os.close(read_shader)
    plugin = Plugin(ours, replies)
    plugin.start()
    output = []
    reader = threading.Thread(target=lambda: output.append(process.stdout.read()), daemon=True)
    reader.start()
    errors = []
    err_reader = threading.Thread(target=lambda: errors.append(process.stderr.read()), daemon=True)
    err_reader.start()
    deadline = 20
    while plugin.served < frames + 1 and process.poll() is None and deadline > 0:
        threading.Event().wait(0.05)
        deadline -= 0.05
    if process.poll() is None:
        process.send_signal(signal.SIGINT)
    code = process.wait(10)
    reader.join(5)
    err_reader.join(5)
    process.stdout.close()
    process.stderr.close()
    ours.close()
    return code, output[0] if output else b"", (errors[0] if errors else b"").decode("utf-8", "replace")


def decoded_rgb(h264, index=10):
    """Frame index of an H.264 stream as full-range RGB24 bytes."""
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "h264", "-i", "-", "-vf",
         f"select=eq(n\\,{index}),scale=in_range=tv:in_color_matrix=bt709:out_range=pc,format=rgb24",
         "-frames:v", "1", "-f", "rawvideo", "-"], input=h264, capture_output=True, check=True).stdout


def plugin_path_rgb(hdr, shader_text, wide=False):
    """The test picture through the plugin's current KMS HDR filters (kms_hdr_cmd), uploaded instead of
    mapped, as full-range RGB24 bytes."""
    with tempfile.TemporaryDirectory() as folder:
        raw = os.path.join(folder, "frame.x2rgb10le")
        with open(raw, "wb") as handle:
            handle.write(struct.pack(f"<{WIDTH * HEIGHT}I", *words()))
        shader = os.path.join(folder, "shader.glsl")
        with open(shader, "w", encoding="utf-8") as handle:
            handle.write(shader_text)
        command = main.kms_hdr_cmd("out.mkv", 12000, 60, hdr, True, shader=shader, wide=wide)
        chain = command[command.index("-vf") + 1]
        chain = chain.replace("hwmap=derive_device=vaapi,", "format=x2rgb10le,hwupload=derive_device=vaapi,")
        chain = chain.split(",select=")[0] + ",hwdownload,format=nv12,scale=in_range=tv:in_color_matrix=bt709:" \
                                             "out_range=pc,format=rgb24"
        return subprocess.run(
            ["ffmpeg", "-v", "error", "-init_hw_device", f"drm=dr:{main.VAAPI_DEVICE}", "-init_hw_device", "vaapi=va@dr",
             "-init_hw_device", "vulkan=vk@dr", "-filter_hw_device", "vk", "-f", "rawvideo",
             "-pixel_format", "x2rgb10le", "-video_size", f"{WIDTH}x{HEIGHT}", "-i", raw, "-frames:v", "1",
             "-vf", chain, "-f", "rawvideo", "-"], capture_output=True, check=True).stdout


def bar_colors(rgb, row=HEIGHT // 4):
    width = WIDTH // BARS
    return [tuple(rgb[(row * WIDTH + bar * width + width // 2) * 3:][:3]) for bar in range(BARS)]


class Basics(unittest.TestCase):
    def test_to_709_is_mains_matrix(self):
        expected = main.matrix_product(main.matrix_inverse(main.xyz_from_rgb(main.SRGB_PRIMARIES, main.D65_WHITE)),
                                       main.xyz_from_rgb(main.BT2020_PRIMARIES, main.D65_WHITE))
        for row, want in zip(zerocopy.TO_709, expected):
            for value, wanted in zip(row, want):
                self.assertAlmostEqual(value, wanted, places=9)

    def test_this_ffmpeg_is_known(self):
        self.assertEqual(zerocopy.check(), "")

    def test_reply_layout(self):
        self.assertEqual(zerocopy.FRAME_REPLY.size, 4 * 5 + 8 + 4 + 16 + 16 + 4)

    def test_screen_reply_is_zerocopys(self):
        self.assertEqual(main.SCREEN_REPLY.format, zerocopy.FRAME_REPLY.format)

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

    @unittest.skipIf(os.geteuid() == 0, "root gets the handles")
    def test_grabber_reads_the_screen_without_root(self):
        card = main.display_devices()[0]
        if not os.path.exists(card):
            self.skipTest("no KMS device")
        grabber = main.ScreenGrabber(card)
        try:
            self.assertTrue(grabber.primary)
            described = grabber.describe()
            if described is None:
                self.skipTest("nothing on screen")
            fb_id, width, height, format_, _ = described
            self.assertTrue(fb_id and width >= 640 and height >= 360, described)
            self.assertIn(format_.to_bytes(4, "little")[:2], (b"AR", b"XR", b"AB", b"XB"))
            # Without root the framebuffer comes with no handles: nothing to hand on.
            self.assertIsNone(grabber.grab())
        finally:
            grabber.close()

    def test_server_says_none_when_drm_fails(self):
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)

        def failing():
            raise OSError(13, "permission denied")

        server = threading.Thread(target=main.serve_screen, args=(theirs, failing), daemon=True)
        with self.assertLogs(main.log, "WARNING"):
            server.start()
            ours.send(zerocopy.FRAME_REQUEST)
            message, fds, _, _ = socket.recv_fds(ours, zerocopy.FRAME_REPLY.size, 4)
        self.assertEqual(zerocopy.FRAME_REPLY.unpack(message)[0], 0)
        self.assertEqual(fds, [])
        ours.close()
        server.join(5)
        self.assertFalse(server.is_alive())

    def test_in_mode_follows_the_ffmpeg_path(self):
        self.assertEqual(main.zerocopy_in_mode("deck", False), zerocopy.IN_GAMMA22)
        self.assertEqual(main.zerocopy_in_mode("external", False), zerocopy.IN_PQ)
        self.assertEqual(main.zerocopy_in_mode("external_sdr", False), zerocopy.IN_PQ)
        # A narrow display's SDR: pq_tonemap_filter(wide) keeps BT.2020 for the shader's matrix.
        self.assertEqual(main.zerocopy_in_mode("external_sdr", True), zerocopy.IN_NONE)
        # Deck OLED's panel primaries: deck_tonemap_filter(wide) leaves them to the shader too.
        self.assertEqual(main.zerocopy_in_mode("deck", True), zerocopy.IN_NONE)

    def test_commands(self):
        command = main.zerocopy_cmd(5, 6, zerocopy.IN_PQ, 24000, 30, "/dev/dri/renderD129")
        self.assertEqual(command[:3], [main.ZEROCOPY_PYTHON, "-I", main.ZEROCOPY_SCRIPT])
        self.assertTrue(os.path.samefile(main.ZEROCOPY_SCRIPT, ROOT / "zerocopy.py"))
        for flag, value in (("--socket-fd", "5"), ("--shader-fd", "6"), ("--in-mode", "2"), ("--kbps", "24000"),
                            ("--fps", "30"), ("--render-node", "/dev/dri/renderD129")):
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertNotIn("--shader-fd", main.zerocopy_cmd(5, None, 0, 1000, 60, "/dev/dri/renderD128"))
        writer = main.zerocopy_writer_cmd("/x/video.mkv", 30)
        self.assertEqual(writer[writer.index("-f") + 1:writer.index("-i") + 2], ["h264", "-framerate", "30", "-i", "-"])
        self.assertEqual(writer[-1], "/x/video.mkv")

    def test_plugin_shaders_compile(self):
        gles = zerocopy.Gles()
        for hook in ("", main.deck_shader(1000, 450, panel_nits=1000), main.pq_shader(450, peak_nits=1000),
                     main.pq_shader(203, lut_top=main.sdr_lut_top(203))):
            for in_mode in (zerocopy.IN_NONE, zerocopy.IN_GAMMA22, zerocopy.IN_PQ):
                zerocopy.Converter(gles, hook, in_mode)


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
        """Framebuffers seen again keep their texture; past TEXTURES new ones, the
        least recently drawn is deleted (gamescope making new buffers)."""
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        order = [7, 8, 9] * 3 + list(range(20, 20 + zerocopy.TEXTURES)) + [9]
        served = iter(order)
        server = threading.Thread(target=main.serve_screen,
                                  args=(theirs, lambda: reply_for(self.screen, fb_id=next(served))), daemon=True)
        server.start()
        screen = zerocopy.Screen(self.gles, ours)
        deleted, made = [], []
        delete, make = self.gles.delete_texture, self.gles.texture
        self.gles.delete_texture = lambda texture: (deleted.append(texture), delete(texture))
        self.gles.texture = lambda image: made.append(make(image)) or made[-1]
        try:
            first = [screen.grab() for _ in range(9)]
            self.assertEqual(first[:3], first[3:6])  # 7, 8, 9 again: the same textures
            self.assertEqual((len(made), deleted), (3, []))
            for _ in range(zerocopy.TEXTURES):
                screen.grab()
            self.assertEqual(len(screen.textures), zerocopy.TEXTURES)
            # 7, 8 and 9 were drawn longest ago: those went first, in that order.
            self.assertEqual(deleted, first[:3])
            screen.grab()  # 9 comes back: made again (GL may give it a freed name)
            self.assertEqual(len(made), 3 + zerocopy.TEXTURES + 1)
            self.assertEqual(len(screen.textures), zerocopy.TEXTURES)
        finally:
            del self.gles.delete_texture, self.gles.texture
            ours.close()
            server.join(5)

    def test_records_at_a_steady_rate_and_says_when(self):
        code, h264, errors = record(lambda n: reply_for(self.screen, fb_id=7 + n // 2 % 3), frames=30)
        self.assertEqual(code, 0, errors)
        lines = errors.splitlines()
        starts = [main.INPUT_START_RE.search(line) for line in lines if main.INFO_LINE_RE.search(line)]
        self.assertTrue(any(starts), errors)
        counts = [int(m.group(1)) for m in map(main.PROGRESS_FRAME_RE.match, lines) if m]
        self.assertGreaterEqual(counts[-1], 30)
        probe = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_entries",
                                "stream=codec_name,width,height,nb_read_frames,color_range,color_primaries",
                                "-of", "default=nw=1", "-f", "h264", "-"], input=h264, capture_output=True,
                               check=True).stdout.decode()
        self.assertIn("codec_name=h264", probe)
        self.assertIn(f"width={WIDTH}", probe)
        self.assertIn("color_range=tv", probe)
        self.assertIn("color_primaries=bt709", probe)
        self.assertIn(f"nb_read_frames={counts[-1]}", probe)

    def test_hdr_colors_match_the_plugins_path(self):
        swap = rgb10_swapped()
        peak, white = 1000, main.hdr_white_nits(1000, 300)
        gamut = main.panel_gamut_matrix(((0.6797, 0.3193), (0.2373, 0.7227), (0.1377, 0.0498)), (0.3125, 0.3291))
        cases = [
            ("deck", zerocopy.IN_GAMMA22, False, main.deck_shader(peak, white, panel_nits=1000),
             main.deck_shader(peak, white, swap_rb=swap, panel_nits=1000)),
            ("deck", zerocopy.IN_NONE, True, main.deck_shader(peak, white, panel_nits=1000, gamut=gamut),
             main.deck_shader(peak, white, swap_rb=swap, panel_nits=1000, gamut=gamut)),
            ("external", zerocopy.IN_PQ, False, main.pq_shader(white, peak_nits=peak),
             main.pq_shader(white, peak_nits=peak, swap_rb=swap)),
        ]
        for hdr, in_mode, wide, ours, theirs in cases:
            with self.subTest(hdr=hdr, wide=wide):
                code, h264, errors = record(lambda n: reply_for(self.screen), shader=ours, in_mode=in_mode, frames=12)
                self.assertEqual(code, 0, errors)
                got, want = decoded_rgb(h264), plugin_path_rgb(hdr, theirs, wide)
                for bar, (a, b) in enumerate(zip(bar_colors(got), bar_colors(want))):
                    self.assertLessEqual(max(abs(x - y) for x, y in zip(a, b)), 6, f"bar {bar}: {a} vs {b}")
                ramp = [abs(x - y) for x, y in zip(got[len(got) * 5 // 8:], want[len(want) * 5 // 8:])]
                self.assertLess(sum(ramp) / len(ramp), 2.0)

    def test_format_change_ends_the_capture(self):
        code, _, errors = record(lambda n: reply_for(self.screen, modifier=0 if n > 5 else None), frames=30)
        self.assertEqual(code, 1)
        self.assertIn("format changed", errors)

    def test_no_framebuffer_ends_the_capture(self):
        code, _, errors = record(lambda n: reply_for(self.screen) if n < 3 else None, frames=200)
        self.assertEqual(code, 1)
        self.assertIn("no framebuffer", errors)



class FakeGrabber:
    """main.ScreenGrabber, the screen being a test buffer."""
    screen = None

    def __init__(self, card):
        self.closed = False

    def grab(self):
        return reply_for(FakeGrabber.screen)

    def close(self):
        self.closed = True


class Recording(unittest.TestCase):
    """Recordings through start_recording, as tests.test_recorder.Lifecycle sets them up."""
    setUp = recorder.Lifecycle.setUp
    tearDown = recorder.Lifecycle.tearDown

    @classmethod
    def setUpClass(cls):
        cls.gles = zerocopy.Gles()
        FakeGrabber.screen = ScreenBuffer(cls.gles)

    def hdr_recording(self, start_zerocopy=None, seconds=2, off=False):
        """An HDR game on Deck OLED recorded (off: with the zerocopy-off file): (zerocopy used, ffmpeg path
        calls, output)."""
        calls = []
        names = ("kms_hdr_cmd", "read_root_prop", "external_display", "DECK_PANEL", "KMS_START_ATTEMPTS",
                 "ScreenGrabber", "SETTINGS_DIR", "start_zerocopy", "g22_panel_nits")
        originals = {name: getattr(main, name) for name in names}

        async def props(name):
            return "1" if name == main.HDR_APP_PROP else "0"

        def fake_hdr(output, kbps, fps=60, mode="deck", rgb10=False, shader="", cache="", wide=False):
            calls.append((mode, rgb10))
            return recorder.synthetic_video(output, kbps, fps)

        async def scenario():
            main.state = main.State()
            main.state.prefs["kms_original_color"] = False
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            await asyncio.sleep(seconds)
            state = main.state
            zerocopy_used = state.zerocopy
            await main.finish_recording()
            self.assertEqual(state.error, "", state.error_detail)
            return zerocopy_used, state.last_file

        if off:
            open(os.path.join(self.temp.name, main.ZEROCOPY_OFF_MARK), "w").close()
        main.kms_hdr_cmd, main.read_root_prop = fake_hdr, props
        main.external_display = lambda: False
        main.g22_panel_nits = lambda: 1000.0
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
        return used, calls, output

    def test_hdr_recording_without_copies(self):
        with self.assertLogs(main.log, "INFO") as logs:
            used, calls, output = self.hdr_recording(seconds=3)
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

    def test_failed_start_falls_back_to_ffmpeg(self):
        async def failing(*args):
            raise RuntimeError("zerocopy: EGL did not take the buffer")

        with self.assertLogs(main.log, "WARNING") as logs:
            used, calls, _ = self.hdr_recording(start_zerocopy=failing, seconds=1)
        self.assertFalse(used)
        # The ffmpeg path as with zerocopy off: red and blue checked again.
        self.assertEqual([mode for mode, _ in calls], ["deck"])
        self.assertTrue(any("falling back to ffmpeg" in line for line in logs.output), logs.output)

    def test_off_file_records_through_ffmpeg(self):
        async def unused(*args):
            raise AssertionError("zerocopy started with the off file")

        with self.assertLogs(main.log, "INFO") as logs:
            used, calls, _ = self.hdr_recording(start_zerocopy=unused, seconds=1, off=True)
        self.assertFalse(used)
        self.assertEqual([mode for mode, _ in calls], ["deck"])
        self.assertFalse(any("falling back" in line for line in logs.output), logs.output)


if __name__ == "__main__":
    unittest.main()
