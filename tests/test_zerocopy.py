"""Tests of zerocopy.py, the capture without copies. Run with:
python3 -m unittest tests.test_zerocopy

A test buffer stands in for the screen: a GBM buffer laid out as gamescope's
framebuffer on Deck OLED (XR30, compressed), handed over the way the plugin will.
They need this system's GPU, VAAPI and FFmpeg 8.1 or 9.0.
"""

import asyncio
import contextlib
import ctypes as C
import io
import os
import pathlib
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

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import main  # noqa: E402
import zerocopy  # noqa: E402
import tests.test_recorder as recorder  # noqa: E402
from tests.test_recorder import on_libplacebos_device, rgb10_swapped  # noqa: E402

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


def record(replies, shader="", in_mode=zerocopy.IN_NONE, frames=30, kbps=50000, fps=60, size=()):
    """Run zerocopy against the plugin's server until it has served frames: (exit code, H.264, stderr)."""
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    read_shader, write_shader = os.pipe()
    os.write(write_shader, shader.encode())
    os.close(write_shader)
    process = subprocess.Popen(
        [sys.executable, "-I", str(ROOT / "zerocopy.py"), "--socket-fd", str(theirs.fileno()),
         "--shader-fd", str(read_shader), "--in-mode", str(in_mode), "--kbps", str(kbps), "--fps", str(fps),
         *main.size_args(size)],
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
        return subprocess.run(on_libplacebos_device(
            ["ffmpeg", "-v", "error", "-init_hw_device", f"drm=dr:{main.VAAPI_DEVICE}", "-init_hw_device", "vaapi=va@dr",
             "-init_hw_device", "vulkan=vk@dr", "-filter_hw_device", "vk", "-f", "rawvideo",
             "-pixel_format", "x2rgb10le", "-video_size", f"{WIDTH}x{HEIGHT}", "-i", raw, "-frames:v", "1",
             "-vf", chain, "-f", "rawvideo", "-"]), capture_output=True, check=True).stdout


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

    def test_the_installed_ffmpeg_of_those_known_is_opened(self):
        def libraries(installed):
            def cdll(name):
                if name not in installed:
                    raise OSError(f"{name}: cannot open shared object file")
                return name
            return unittest.mock.patch.object(zerocopy.C, "CDLL", cdll)

        for installed, opened in ((("libavutil.so.61", "libavcodec.so.63"), ("libavutil.so.61", "libavcodec.so.63")),
                                  (("libavutil.so.60", "libavcodec.so.62"), ("libavutil.so.60", "libavcodec.so.62")),
                                  # Only a whole pair: not 9.0's libavutil with 8.1's libavcodec
                                  (("libavutil.so.61", "libavcodec.so.62", "libavutil.so.60"),
                                   ("libavutil.so.60", "libavcodec.so.62"))):
            with self.subTest(installed), libraries(installed):
                self.assertEqual(zerocopy.open_ffmpeg(), opened)
        with libraries(("libavutil.so.62", "libavcodec.so.64")):
            self.assertRaises(OSError, zerocopy.open_ffmpeg)
            self.assertTrue(zerocopy.check().startswith("no FFmpeg libraries of libavcodec 63, 62 ("))

    def test_an_ffmpeg_of_another_major_is_not_used(self):
        with unittest.mock.patch.object(zerocopy.AV, "majors", lambda self: (64, 62)):
            self.assertEqual(zerocopy.check(), "FFmpeg is libavcodec 64, libavutil 62")

    def test_reply_layout(self):
        self.assertEqual(zerocopy.FRAME_REPLY.size, 4 * 5 + 8 + 4 + 16 + 16 + 4)

    def test_screen_reply_is_zerocopys(self):
        self.assertEqual(main.SCREEN_REPLY.format, zerocopy.FRAME_REPLY.format)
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
        finally:
            display.close()

    def test_planes_that_do_not_say_what_they_hold_are_not_read(self):
        """Another maker's driver, or a kernel without AMD's color properties: gamescope's
        HDR picture would be taken for SDR, so the composited screen is recorded instead."""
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
        command = main.zerocopy_pw_cmd(1920, 1080, 24000, 30, "/dev/dri/renderD129")
        self.assertEqual(command[:3], [main.ZEROCOPY_PYTHON, "-I", main.ZEROCOPY_SCRIPT])
        for flag, value in (("--pipewire", "1920x1080"), ("--kbps", "24000"), ("--fps", "30"),
                            ("--render-node", "/dev/dri/renderD129")):
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertNotIn("--socket-fd", command)
        command = main.zerocopy_planes_cmd(5, "/dev/dri/card1", 24000, 30, "/dev/dri/renderD129")
        self.assertEqual(command[:3], [main.ZEROCOPY_PYTHON, "-I", main.ZEROCOPY_SCRIPT])
        for flag, value in (("--socket-fd", "5"), ("--planes", "/dev/dri/card1"), ("--kbps", "24000"), ("--fps", "30"),
                            ("--render-node", "/dev/dri/renderD129")):
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertFalse({"--hook", "--hdr", "--size"} & set(command))
        for command in (main.zerocopy_cmd(5, 6, 0, 1000, 60, "/dev/dri/renderD128", (1152, 720)),
                        main.zerocopy_planes_cmd(5, "/dev/dri/card0", 1000, 60, "/dev/dri/renderD128", size=(1152, 720))):
            self.assertEqual(command[command.index("--size") + 1], "1152x720")
        command = main.zerocopy_planes_cmd(5, "/dev/dri/card1", 24000, 30, "/dev/dri/renderD129",
                                           [("game-hdr", 7, zerocopy.IN_PQ), ("screen-hdr", 6, zerocopy.IN_GAMMA22)], True)
        self.assertEqual(command[-9:], ["--hook", "game-hdr", "7", "2", "--hook", "screen-hdr", "6", "1", "--hdr"])

    def test_plugin_shaders_compile(self):
        gles = zerocopy.Gles()
        for hook in ("", main.deck_shader(1000, 450, panel_nits=1000), main.pq_shader(450, peak_nits=1000),
                     main.pq_shader(203, lut_top=main.sdr_lut_top(203))):
            for in_mode in (zerocopy.IN_NONE, zerocopy.IN_GAMMA22, zerocopy.IN_PQ, zerocopy.IN_SCRGB):
                zerocopy.Converter(gles, hook, in_mode)
                if hook:
                    zerocopy.Compositor(gles, {zerocopy.GAME_HDR: (hook, in_mode)})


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

    def test_a_smaller_video_of_the_composited_screen(self):
        _, whole, _ = record(lambda n: reply_for(self.screen), frames=12)
        code, h264, stderr = record(lambda n: reply_for(self.screen), frames=12, size=(1152, 720))
        self.assertEqual(code, 0, stderr)
        large, small = decoded_rgb(whole, 5), decoded_rgb(h264, 5)
        self.assertEqual(len(small), 1152 * 720 * 3)
        for x, y in ((int((bar + 0.5) * WIDTH / BARS), 100) for bar in range(BARS)):
            a, b = large[(y * WIDTH + x) * 3:][:3], small[(y * 9 // 10 * 1152 + x * 9 // 10) * 3:][:3]
            self.assertLessEqual(max(abs(p - q) for p, q in zip(a, b)), 6, (x, y, tuple(a), tuple(b)))

    def test_format_change_ends_the_capture(self):
        code, _, errors = record(lambda n: reply_for(self.screen, modifier=0 if n > 5 else None), frames=30)
        self.assertEqual(code, 1)
        self.assertIn("format changed", errors)

    def test_no_framebuffer_ends_the_capture(self):
        code, _, errors = record(lambda n: reply_for(self.screen) if n < 3 else None, frames=200)
        self.assertEqual(code, 1)
        self.assertIn("no framebuffer", errors)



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
    its last one with ends set, the stream has ended."""

    def __init__(self, pictures, ends=False):
        self.pictures, self.ends, self.begun = list(pictures), ends, None

    def pull(self, timeout):
        now = time.monotonic()
        self.begun = self.begun or now
        if not self.pictures and self.ends:
            raise RuntimeError("the PipeWire stream ended")
        due = self.begun + self.pictures[0][0] if self.pictures else now + 60
        if due > now + timeout:
            time.sleep(max(timeout, 0))
            return None
        time.sleep(max(due - now, 0))
        return self.pictures.pop(0)[1]

    def close(self):
        pass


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
    def stream(gles):
        texture = rgb_texture(gles, WIDTH, HEIGHT, stream_picture())
        return FakeStream([(n / 60, (texture, (WIDTH, HEIGHT))) for n in range(6000)])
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

    def capture(self, stream, seconds=0.6, shot=None, size=(WIDTH, HEIGHT)):
        """(H.264, what it printed)"""
        stop, shots = [], []

        def screenshot():
            shots.append(shot or FakeShot(OSError("no gamescope")))
            return shots[-1]

        args = types.SimpleNamespace(pipewire=size, fps=60, kbps=50000, render_node=zerocopy.RENDER_NODE)
        timer = threading.Timer(seconds, stop.append, [True])
        read_err, write_err = os.pipe()
        with tempfile.TemporaryFile() as out, os.fdopen(read_err) as reader:
            stderr, sys.stderr = sys.stderr, os.fdopen(write_err, "w")
            timer.start()
            try:
                zerocopy.record_stream(self.gles, stream, args, out.fileno(), stop, screenshot)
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

    def test_frames_told_in_another_size_are_left_out(self):
        """The first frame after the screen changed size: told 1920x1080, its buffer
        1280x800. The next good one is used; nothing but such frames is an error."""
        def stream(told):
            made = zerocopy.Stream.__new__(zerocopy.Stream)
            made.textures, made.held, made.misfits, frames = {}, None, 0, iter(told)
            buffer = tempfile.TemporaryFile()
            self.addCleanup(buffer.close)
            buffer.truncate(5120 * 800)

            def pull(timeout):
                time.sleep(0.01)
                size = next(frames, None)
                meta = size and types.SimpleNamespace(width=size[0], height=size[1], offset=[0], stride=[5120])
                return size and types.SimpleNamespace(
                    get_buffer=lambda: types.SimpleNamespace(meta=meta, peek_memory=lambda _: buffer))

            made.sink = types.SimpleNamespace(try_pull_sample=pull)
            made.bus = types.SimpleNamespace(pop_filtered=lambda _: None)
            made.gst = types.SimpleNamespace(MessageType=types.SimpleNamespace(ERROR=1, EOS=2))
            made.video = types.SimpleNamespace(buffer_get_video_meta=lambda b: b.meta)
            made.allocators = types.SimpleNamespace(is_dmabuf_memory=lambda _: True,
                                                    dmabuf_memory_get_fd=lambda b: b.fileno())
            made.gles = types.SimpleNamespace(image=lambda fds, code, width, height, *_: (width, height),
                                              texture=lambda image: image, destroy_image=lambda *_: None, display=None)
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

    def capture(self, screen, seconds=0.5, forced=None, told=None, hooks=None, hdr=False, changed=None, size=None):
        """(frames recorded, H.264)"""
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        server = threading.Thread(target=main.serve_screen, args=(theirs, None, screen.grab_planes, told, changed),
                                  daemon=True)
        server.start()
        stop = []
        timer = threading.Timer(seconds, stop.append, [True])
        stderr, sys.stderr = sys.stderr, open(os.devnull, "w", encoding="utf-8")
        try:
            with tempfile.TemporaryFile() as out:
                encoder = zerocopy.Encoder(self.gles, *(size or screen.size), 60, 50000, out.fileno())
                self.planes = zerocopy.Planes(self.gles, ours, screen, force=(forced if forced is not None else []).append,
                                              hdr=hdr, use=(compositor := zerocopy.Compositor(self.gles, hooks)).use,
                                              frame=size)
                timer.start()
                zerocopy.record_planes(screen, self.planes, compositor, encoder, 60, stop)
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
        """A whole buffer through the path of the composited screen, as RGB24."""
        image = self.gles.image([buffer.gbm.gbm_bo_get_fd(buffer.bo)], buffer.format, *buffer.size, [0], [buffer.pitch], 0)
        texture = self.gles.texture(image)
        with tempfile.TemporaryFile() as out:
            encoder, converter = zerocopy.Encoder(self.gles, WIDTH, HEIGHT, 60, 50000, out.fileno()), zerocopy.Converter(self.gles, *hook)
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
                encoder = zerocopy.Encoder(self.gles, 640, 400, 60, 50000, out.fileno())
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

    def steps(self, source_fps, fps=60, refresh=90, reading=0.003, seconds=10, offset=0.004):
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
                                        prepare=prepare, send=sent.append)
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
        self.assertAlmostEqual(len(sent), (seconds - 0.5) * fps, delta=2)  # the rate is constant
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
        return main.PLANES_COUNT.pack(1) + main.PLANE_REPLY.pack(GAME, CRTC, *fields[:-1]), fds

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

    keep_panel = False  # panel() has the root properties
    max_height = 0      # the setting

    @classmethod
    def setUpClass(cls):
        cls.gles = zerocopy.Gles()
        FakeGrabber.screen = ScreenBuffer(cls.gles)

    def hdr_recording(self, start_zerocopy=None, seconds=2, off=False, planes_cmd=None):
        """An HDR game on Deck OLED recorded (off: with the zerocopy-off file; planes_cmd: in place of zerocopy_planes_cmd,
        else the planes cannot be read): (zerocopy used, ffmpeg path calls, output)."""
        calls = []
        names = ("kms_hdr_cmd", "read_root_prop", "external_display", "DECK_PANEL", "KMS_START_ATTEMPTS",
                 "ScreenGrabber", "SETTINGS_DIR", "start_zerocopy", "g22_panel_nits", "zerocopy_planes_cmd",
                 "original_color_props")
        originals = {name: getattr(main, name) for name in names}

        def without(*_):
            self.assertFalse(off)
            return [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: nothing on the screen')"]

        async def props(name):
            return "1" if name == main.HDR_APP_PROP else "0"

        def fake_hdr(output, kbps, fps=60, mode="deck", rgb10=False, shader="", cache="", wide=False):
            calls.append((mode, rgb10))
            return recorder.synthetic_video(output, kbps, fps)

        async def scenario():
            main.state = main.State()
            main.state.prefs["max_height"] = self.max_height
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            self.size = main.state.size, main.state.kbps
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

    def test_hdr_recording_reads_the_planes(self):
        real, commands = main.zerocopy_planes_cmd, []

        def fake_screen(*args):
            commands.append(real(*args))
            return [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                    "import tests.test_zerocopy as t; t.fake_hdr_main()", *commands[-1][3:]]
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
                    main.state.zerocopy = True
                    with self.assertRaisesRegex(RuntimeError, "no KMS screen"):
                        await main.start_capture("kms", self.temp.name, "sink", source, 12000, (WIDTH, HEIGHT))
                    return [process.returncode for process in started], main.state.started_at
                with (unittest.mock.patch.object(main, "spawn", spawn),
                      unittest.mock.patch.object(main, "start_zerocopy", broken)):
                    codes, started_at = asyncio.run(scenario())
                self.assertEqual(len(codes), 2 if source else 1)
                self.assertNotIn(None, codes)
                self.assertEqual(started_at, 0.0)

    def test_hdr_planes_fall_back_to_the_composited_screen(self):
        with self.assertLogs(main.log, "INFO") as logs:
            used, calls, _ = self.hdr_recording(seconds=1)
        self.assertTrue(used)  # still without copies, as before the planes were read
        self.assertEqual(calls, [])
        self.assertEqual(self.composite, [True, False])
        self.assertTrue(any("falling back to the composited screen" in line for line in logs.output), logs.output)
        self.assertFalse(any("from the planes\n" in line or line.endswith("from the planes") for line in logs.output), logs.output)
        self.assertEqual(self.logged(logs), {"way": "composited", "reason": {"code": "no_screen", "detail": ""}})

    def test_a_first_picture_of_another_kind_is_told_as_its_format(self):
        """The log view's reason for the composited screen: the picture's format, not an empty screen."""
        said = ("import sys; sys.path.insert(0, %r); import zerocopy; "
                "zerocopy.log('warning', 'zerocopy: a buffer of another kind (NV12): "
                "recording gamescope\\'s composited picture from here'); "
                "zerocopy.log('error', 'zerocopy: the screen\\'s first picture cannot be read: "
                "a buffer of another kind (NV12)'); sys.exit(1)") % str(ROOT)
        with self.assertLogs(main.log, "INFO") as logs:
            used, _, _ = self.hdr_recording(planes_cmd=lambda *_: [sys.executable, "-c", said], seconds=1)
        self.assertTrue(used)
        self.assertEqual(self.logged(logs), {"way": "composited", "reason": {"code": "format", "detail": ""}})
        self.assertEqual(main._planes_unreadable, {})  # tried again next time

    def test_failed_start_falls_back_to_ffmpeg(self):
        async def failing(*args):
            raise RuntimeError("zerocopy: EGL did not take the buffer")

        with self.assertLogs(main.log, "INFO") as logs:
            used, calls, _ = self.hdr_recording(start_zerocopy=failing, seconds=1)
        self.assertFalse(used)
        # The ffmpeg path as with zerocopy off: red and blue checked again.
        self.assertEqual([mode for mode, _ in calls], ["deck"])
        self.assertTrue(any("falling back to ffmpeg" in line for line in logs.output), logs.output)
        self.assertEqual(self.logged(logs), {"way": "ffmpeg_hdr", "reason": {"code": "buffers", "detail": ""}})

    def test_without_ffmpegs_hdr_filters_the_sdr_path_records(self):
        """Where libplacebo does not take FFmpeg's Vulkan device (FFmpeg 9 with
        libplacebo 7.360), the ffmpeg HDR path is not tried: neither after zerocopy.py
        fails nor with the off file, and no 10-bit retry is offered."""
        async def failing(*args):
            raise RuntimeError("zerocopy: EGL did not take the buffer")

        async def unused(*args):
            raise AssertionError("zerocopy started with the off file")

        for off, start, reason in ((False, failing, "buffers"), (True, unused, "off")):
            main._hdr_filters_ok = False
            with self.subTest(off=off), self.assertLogs(main.log, "INFO") as logs:
                used, calls, _ = self.hdr_recording(start_zerocopy=start, seconds=1, off=off)
            self.assertFalse(used)
            self.assertEqual(calls, [])
            self.assertIsNone(main._rgb10_order)
            self.assertFalse(main.snapshot()["hdr_rgb10_failed"])
            self.assertEqual(self.logged(logs), {"way": "ffmpeg", "reason": {"code": reason, "detail": ""}})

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
        with self.assertLogs(main.log, "WARNING") as logs:
            asyncio.run(scenario())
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
            arguments = originals["zerocopy_planes_cmd"](*args)[3:]
            return [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                    f"import tests.test_zerocopy as t; t.{child}()", *arguments]

        async def scenario():
            main.state = main.State()
            main.state.prefs["original_colors"], main.state.prefs["max_height"] = colors, self.max_height
            await main.start_recording("kms")
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            # Put back after a crash even when nothing forced composition yet: zerocopy.py may.
            self.assertTrue(os.path.exists(main.RESTORE_FILE))
            self.assertEqual(os.path.exists(os.path.join(main.state.work_dir, main.FULL_RANGE_MARK)),
                             not main.state.zerocopy)
            await asyncio.sleep(seconds)
            used = main.state.zerocopy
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

    def test_recordings_no_taller_than_set(self):
        """Each way of recording: KMS from the planes and through ffmpeg, PipeWire and GStreamer."""
        self.max_height = 720
        fallback = [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: no')"]

        async def screen():
            return WIDTH, HEIGHT

        def synthetic(output, kbps, fps=60, size=None):
            sizes.append(size)
            return recorder.synthetic_video(output, kbps, fps)

        def size_of(path):
            return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                                   "stream=width,height", "-of", "csv=p=0", path], capture_output=True, text=True,
                                  check=True).stdout.strip()
        sizes = []
        with unittest.mock.patch.object(main, "display_size", screen), \
                unittest.mock.patch.object(main, "kms_cmd", synthetic):
            used, output = self.sdr_recording(seconds=1)
            self.assertEqual((used, size_of(output), sizes), (True, "1152,720", []))
            self.assertFalse(self.sdr_recording(command=lambda *_: fallback, seconds=1)[0])
            self.assertEqual(sizes, [(1152, 720)])
            used, _, output, _ = self.pipewire_recording(seconds=1.5)
            self.assertEqual((used, size_of(output)), (True, "1152,720"))
            used, sources, output, _ = self.pipewire_recording(command=lambda *_: fallback, seconds=1.5)
            self.assertEqual((used, sources, size_of(output)), (False, [(1152, 720)], "1152,720"))
            # HDR through the composited screen too, but not through ffmpeg's HDR filters.
            main_kbps = main.bitrate_for(main.DEFAULT_PRESET, 720)
            used, _, output = self.hdr_recording(seconds=1)
            self.assertEqual((used, size_of(output), self.size), (True, "1152,720", ((1152, 720), main_kbps)))
            used, _, _ = self.hdr_recording(seconds=1, off=True)
            self.assertEqual((used, self.size[0]), (False, (WIDTH, HEIGHT)))

    def panel(self, values):
        """Root properties kept in values; (what was set: (name, value, whether recording))."""
        written = []

        async def read(name):
            return values.get(name, "0")

        async def write(name, value):
            values[name] = value
            written.append((name, value))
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

    def test_composited_fallback_has_original_colors_throughout(self):
        mura = {main.MURA_DISABLED_PROP: "0"}
        written = self.panel(mura)
        self.keep_panel = True
        seen = []
        failing = [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: nothing on the screen')"]
        real = main.start_capture

        async def capture(*args):
            seen.append((main.state.zerocopy, mura[main.MURA_DISABLED_PROP]))
            return await real(*args)
        with unittest.mock.patch.object(main, "start_capture", capture):
            used, _ = self.sdr_recording(command=lambda *_: failing, seconds=1, colors="auto")
        self.assertFalse(used)
        self.assertEqual(seen, [(True, "0"), (False, "1")])
        self.assertEqual(written[-1], (main.MURA_DISABLED_PROP, "0"))

    def test_sdr_falls_back_to_a_composited_screen(self):
        failing = [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: nothing on the screen')"]
        with self.assertLogs(main.log, "WARNING") as logs:
            used, _ = self.sdr_recording(command=lambda *_: failing, seconds=1)
        self.assertFalse(used)
        self.assertEqual(self.composite, [True, False])
        self.assertTrue(any("falling back to ffmpeg" in line for line in logs.output), logs.output)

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
                used, _ = self.sdr_recording(command=lambda *_: failing, seconds=1)
                self.assertFalse(used)
                self.assertFalse(main.planes_usable())
                with self.assertLogs(main.log, "INFO") as logs:
                    used, _ = self.sdr_recording(command=unused, seconds=1)
                self.assertFalse(used)  # ffmpeg, as after the failure
                self.assertTrue(any("planes skipped" in line for line in logs.output), logs.output)
                self.assertEqual(self.logged(logs), {"way": "ffmpeg", "reason": {"code": "driver", "detail": ""}})
        failing = [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: the driver does not list its planes')"]
        main._planes_unreadable.clear()
        used, calls, _ = self.hdr_recording(planes_cmd=lambda *_: failing, seconds=1)
        self.assertTrue(used)
        with self.assertLogs(main.log, "INFO") as logs:
            used, calls, _ = self.hdr_recording(planes_cmd=unused, seconds=1)
        self.assertTrue(used)  # the composited screen, still without copies
        self.assertEqual(calls, [])
        self.assertEqual(self.logged(logs), {"way": "composited", "reason": {"code": "driver", "detail": ""}})
        # Another GPU's display is still read.
        self.assertFalse(main.planes_usable())
        with unittest.mock.patch.object(main, "display_devices", lambda: ("/dev/dri/card9", "/dev/dri/renderD137")):
            self.assertTrue(main.planes_usable())

    def test_a_passing_failure_to_read_the_planes_is_tried_again(self):
        failing = [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: nothing on the screen')"]
        used, _ = self.sdr_recording(command=lambda *_: failing, seconds=1)
        self.assertFalse(used)
        self.assertEqual(main._planes_unreadable, {})
        self.assertTrue(main.planes_usable())
        used, _ = self.sdr_recording(seconds=1)
        self.assertTrue(used)
        self.assertTrue(self.commands)

    def test_sdr_with_the_off_file_is_composited(self):
        def unused(*_):
            raise AssertionError("the planes were read")

        used, _ = self.sdr_recording(command=unused, seconds=1, off=True)
        self.assertFalse(used)
        self.assertEqual(self.composite, [True, False])

    def pipewire_recording(self, command=None, seconds=2.5, off=False):
        """A PipeWire recording: (zerocopy used, GStreamer sources started, output, starts.json's)."""
        sources, seen = [], []
        names = ("zerocopy_pw_cmd", "pw_source_cmd", "SETTINGS_DIR", "read_starts", "audio_cmd")
        originals = {name: getattr(main, name) for name in names}

        def fake_stream(width, height, kbps, fps, node):
            arguments = originals["zerocopy_pw_cmd"](width, height, kbps, fps, node)[3:]
            return [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
                    "import tests.test_zerocopy as t; t.fake_pipewire_main()", *arguments]

        def sound(_sink, output):
            # Says when it starts in the real time, as the pulse input does.
            return main.capture_base() + ["-use_wallclock_as_timestamps", "1", "-re", "-f", "lavfi", "-i", "sine"] \
                + main.audio_args() + [output]

        def source(width, height, fps=60):
            sources.append((width, height))
            return ["gst-launch-1.0", "-e", "-q", "videotestsrc", "is-live=true", "do-timestamp=true", "!",
                    "videoconvert", "!", f"video/x-raw,format=NV12,width={width},height={height},framerate={fps}/1",
                    "!", "fdsink", "fd=1"]

        async def scenario():
            main.state = main.State()
            main.state.prefs["max_height"] = self.max_height
            await main.start_recording("pw")
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            await asyncio.sleep(seconds)
            used = main.state.zerocopy
            await main.finish_recording()
            self.assertEqual(main.state.error, "", main.state.error_detail)
            return used, main.state.last_file

        main.zerocopy_pw_cmd, main.pw_source_cmd, main.audio_cmd = command or fake_stream, source, sound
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
        return used, sources, output, seen[-1]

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

    def test_pipewire_falls_back_to_gstreamer(self):
        failing = [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: no GStreamer for Python')"]
        with self.assertLogs(main.log, "WARNING") as logs:
            used, sources, _, starts = self.pipewire_recording(command=lambda *_: failing, seconds=1)
        self.assertFalse(used)
        self.assertEqual((len(sources), starts), (1, {}))
        self.assertTrue(any("falling back to GStreamer" in line for line in logs.output), logs.output)

    def test_off_file_records_pipewire_through_gstreamer(self):
        def unused(*_):
            raise AssertionError("zerocopy started with the off file")

        used, sources, _, _ = self.pipewire_recording(command=unused, seconds=1, off=True)
        self.assertFalse(used)
        self.assertEqual(len(sources), 1)

    def test_off_file_records_through_ffmpeg(self):
        async def unused(*args):
            raise AssertionError("zerocopy started with the off file")

        with self.assertLogs(main.log, "INFO") as logs:
            used, calls, _ = self.hdr_recording(start_zerocopy=unused, seconds=1, off=True)
        self.assertFalse(used)
        self.assertEqual([mode for mode, _ in calls], ["deck"])
        self.assertFalse(any("falling back" in line for line in logs.output), logs.output)
        self.assertEqual(self.logged(logs), {"way": "ffmpeg_hdr", "reason": {"code": "off", "detail": ""}})


if __name__ == "__main__":
    unittest.main()
