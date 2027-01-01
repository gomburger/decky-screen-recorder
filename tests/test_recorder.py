"""Run with: python3 -I tests/test_recorder.py

The lifecycle test replaces the screen sources with a synthetic ffmpeg source,
so it never opens the gamescope stream that can crash a running game.
"""

import asyncio
import contextlib
import errno
import fcntl
import functools
import io
import json
import logging
import os
import pathlib
import random
import re
import shlex
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import unittest.mock
import warnings
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import main  # noqa: E402

# The thumbnail cache is the user's real one otherwise (~/.cache), which a test's
# prune would empty.
_thumbs = tempfile.TemporaryDirectory(prefix="screen-recorder-thumbs-")
main.THUMB_DIR = os.path.join(_thumbs.name, "thumbnails")
# As is the replay's folder, whose clips a recovery would take.
main.REPLAY_DIR = os.path.join(_thumbs.name, "replay")
main.REPLAY_FOLDERS = {**main.REPLAY_FOLDERS, "ssd": main.REPLAY_DIR}
main.SCREENSHOT_DIR = os.path.join(_thumbs.name, "screenshots")
# And what is known of a new version of the plugin.
main.UPDATE_DIR = os.path.join(_thumbs.name, "update")


# What main.py does itself (in this process, as root on the device), seen through
# Python's audit events: file writes and the commands it starts. Its child
# processes are not seen; the commands show which run as the user.
WRITE_EVENTS = {"os.remove", "os.rename", "os.chown", "os.chmod", "os.mkdir", "os.rmdir", "shutil.rmtree",
                "os.symlink", "os.link", "os.truncate", "os.utime", "shutil.copyfile", "shutil.move"}
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_watch = []


def _audit_hook(event, args):
    for watch in _watch:
        if event == "open":
            path, mode, flags = args
            if isinstance(path, int) or path is None:
                continue
            if (isinstance(mode, str) and any(c in mode for c in "wax+")) or (isinstance(flags, int) and flags & WRITE_FLAGS):
                watch.wrote("open", path)
        elif event in ("os.symlink", "os.link"):
            watch.wrote(event, args[1])
        elif event in WRITE_EVENTS:
            watch.wrote(event, args[0])
        elif event == "subprocess.Popen":
            argv = [os.fsdecode(part) for part in args[1]]
            if argv[:1] == ["env"] and argv[1].startswith("SR_AS_UID="):
                watch.user_commands.append((int(argv[1].split("=", 1)[1]), ends_with_plugin(argv[2:])))
            else:
                watch.root_commands.append(ends_with_plugin(argv))


def ends_with_plugin(argv):
    """The program spawn starts: without the setpriv that asks it to finish with the plugin."""
    return argv[3:] if argv[:2] == ["setpriv", "--pdeathsig"] else argv


sys.addaudithook(_audit_hook)


def log_text(records):
    """As Decky writes them to the plugin's log file."""
    formatter = logging.Formatter("[%(asctime)s][%(levelname)s]: %(message)s")
    return "".join(formatter.format(record) + "\n" for record in records)


class RootWatch:
    """Records, while the block runs, what main.py writes itself under tree (as
    root on the device) and the commands it starts: as the user (as_user, with
    the uid it switches to) or as root."""

    def __init__(self, tree):
        self.tree = os.path.realpath(tree)
        self.writes, self.root_commands, self.user_commands = [], [], []

    def wrote(self, event, path):
        if isinstance(path, int):
            return
        path = os.path.abspath(os.fsdecode(path))
        if main.inside(path, self.tree) or main.inside(os.path.realpath(path), self.tree):
            self.writes.append((event, path))

    def as_user(self, command):
        command = self.inner(command)
        if command[:2] and command[0] == "env" and command[1].startswith("SR_AS_UID="):
            return command  # marked by another watch already
        return ["env", f"SR_AS_UID={main.user_ids()[0]}", *command]

    def __enter__(self):
        self.inner = main.as_user
        main.as_user = self.as_user
        _watch.append(self)
        return self

    def __exit__(self, *_):
        _watch.remove(self)
        main.as_user = self.inner


def uninstall(gone=(), wait=0, plugin="/nonexistent/plugin"):
    """Plugin._uninstall, and what it starts to remove the caches once plugin is gone for
    wait seconds: awaited, for gone to be so, or returned without gone."""
    started, popen = [], subprocess.Popen

    def start(*args, **options):
        started.append(popen(*args, **options))
        return started[-1]
    with unittest.mock.patch.multiple(main, UNINSTALLED_SEC=wait, PLUGIN_DIR=plugin), \
            unittest.mock.patch.object(main.subprocess, "Popen", start):
        asyncio.run(main.Plugin()._uninstall())
    if gone:
        for process in started:
            process.wait(10)
        assert not any(map(os.path.lexists, gone)), gone
    return started


def synthetic_video(output, kbps, fps=60, size=None):
    """A recording by ffmpeg of a synthetic source, with the frame count on stderr as zerocopy.py's has it."""
    return main.ffmpeg_base() + ["-progress", "pipe:2", "-stats_period", "0.5"] + [
        "-re", "-vaapi_device", main.VAAPI_DEVICE, "-f", "lavfi", "-i", f"testsrc2=s=1280x800:r={fps}",
        "-vf", "format=nv12,hwupload",
    ] + main.encode_args(kbps, fps) + ["-f", "matroska"] + main.FLUSH_ARGS + [output]


def from_the_planes(video, given=None):
    """zerocopy_planes_cmd's stand-in: video(output, kbps, fps, size), a command like
    synthetic_video's, in zerocopy.py's place. What start_zerocopy adds is not for it.
    given: called with {kind: (shader as handed over, its input)} and whether a game is in HDR."""
    def command(output, _socket_fd, _card, kbps, fps, _render_node, hooks, hdr, size=None):
        if given:
            given({kind: (os.pread(fd, 1 << 20, 0).decode(), in_mode) for kind, fd, in_mode in hooks}, hdr)
        return ["sh", "-c", 'exec ' + shlex.join(video(output, kbps, fps, size))]
    return command


def from_the_stream(video):
    """And zerocopy_pw_cmd's."""
    return lambda output, width, height, kbps, fps, _render_node: ["sh", "-c", "exec " + shlex.join(video(output, kbps, fps, (width, height)))]


def from_gstreamer(video):
    """And pw_encode_cmd's: what comes through the pipe is not looked at, but its end is video's."""
    return lambda output, width, height, kbps, fps=60: [
        "sh", "-c", "exec 3<&0; (cat <&3 > /dev/null; kill -TERM $$) & exec 3<&- < /dev/null " + shlex.join(video(output, kbps, fps, (width, height)))]


def not_starting(output, *_):
    """In place of synthetic_video: ends at once, saying why."""
    return main.ffmpeg_base() + ["-f", "nonexistent", "-i", "x", output]


class NoScreen:
    """ScreenGrabber's stand-in: no KMS device is opened, and nothing asks for a picture."""

    def __init__(self, card):
        self.card = card

    def grab_planes(self):
        return main.PLANES_COUNT.pack(0), []

    def close(self):
        pass


def write_deck_shader(peak_nits, white_nits, folder, panel_nits=None):
    """main.deck_shader written into folder, for the filter tests."""
    with open(os.path.join(folder, main.DECK_SHADER_NAME), "w", encoding="utf-8") as handle:
        handle.write(main.deck_shader(peak_nits, white_nits, panel_nits))


def write_pq_shader(white_nits, folder, peak_nits=None):
    """main.pq_shader written into folder, for the filter tests."""
    with open(os.path.join(folder, main.SHADER_NAME), "w", encoding="utf-8") as handle:
        handle.write(main.pq_shader(white_nits, peak_nits))


def synthetic_audio(_sink, output):
    return main.ffmpeg_base() + ["-re", "-f", "lavfi", "-i", "sine"] + main.audio_args() + [output]


def hdr_edid(max_code, eotfs=0b101):
    """A 256-byte EDID whose CTA block holds HDR static metadata with that max code."""
    data = bytearray(256)
    block = bytearray(128)
    block[0], block[1], block[2] = 0x02, 0x03, 4 + 7
    block[4:11] = bytes([(7 << 5) | 6, 6, eotfs, 0x01, max_code, max_code, 0])
    data[128:] = block
    return bytes(data)


def panel_edid(vendor, product, model="", hdr=True):
    """An EDID with a base block naming the panel, and HDR (PQ, ~1000 nits) if asked."""
    data = bytearray(hdr_edid(139) if hdr else bytes(256))
    data[:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    code = sum((ord(letter) - 64) << shift for letter, shift in zip(vendor, (10, 5, 0)))
    data[8], data[9], data[10], data[11] = code >> 8, code & 255, product & 255, product >> 8
    data[54:59] = b"\x00\x00\x00\xfc\x00"
    data[59:72] = (model + "\n").ljust(13).encode()[:13]
    return bytes(data)


def narrow_edid(red=(0.585, 0.364), green=(0.350, 0.580), blue=(0.163, 0.143), white=(0.3127, 0.3290)):
    """A base-block EDID with those chromaticities (an sRGB-narrow monitor by default)."""
    data = bytearray(panel_edid("ZZZ", 1, hdr=True))
    codes = [round(value * 1024) for point in (red, green, blue, white) for value in point]
    data[25] = (codes[0] & 3) << 6 | (codes[1] & 3) << 4 | (codes[2] & 3) << 2 | (codes[3] & 3)
    data[26] = (codes[4] & 3) << 6 | (codes[5] & 3) << 4 | (codes[6] & 3) << 2 | (codes[7] & 3)
    data[27:35] = bytes(code >> 2 for code in codes)
    return bytes(data)


def gamescope_sdr_pq(color, white_nits, forward, edge=17):
    """An 8-bit SDR color as gamescope 3.16.30.2 puts it on a PQ output: BT.2020 PQ
    (0..1) through its shaper and 17-point 3D LUT (calcColorTransform, grid points
    past the white clamped to it, tetrahedral lookup); forward: the display's RGB to
    BT.2020 (the color transform at vibrancy 0 on a narrow display)."""
    def pq(nits):
        return main.pq_from_nits(nits)

    def nits(e):
        m1, m2, c1, c2, c3 = 2610 / 16384, 2523 / 32, 3424 / 4096, 2413 / 128, 2392 / 128
        p = e ** (1 / m2)
        return (max(p - c1, 0.0) / (c2 - c3 * p)) ** (1 / m1) * 10000

    top = pq(white_nits)

    def source(index):
        # The shaper's inverse at a grid point, clamped to the white.
        value = index / (edge - 1)
        return 1.0 if value >= top else (nits(value) / white_nits) ** (1 / 2.2)

    def lut(r, g, b):
        linear = [source(index) ** 2.2 * white_nits for index in (r, g, b)]
        return [pq(max(sum(forward[i][k] * linear[k] for k in range(3)), 0.0)) for i in range(3)]

    coords = [pq((value / 255) ** 2.2 * white_nits) * (edge - 1) for value in color]
    base = [min(int(c), edge - 2) for c in coords]
    frac = [c - b for c, b in zip(coords, base)]
    order = sorted(range(3), key=lambda axis: -frac[axis])
    corner = list(base)
    result = [0.0, 0.0, 0.0]
    previous = lut(*corner)
    weights = [1 - frac[order[0]], frac[order[0]] - frac[order[1]], frac[order[1]] - frac[order[2]], frac[order[2]]]
    result = [w * v for w, v in zip([weights[0]] * 3, previous)]
    for step, axis in enumerate(order):
        corner[axis] += 1
        value = lut(*corner)
        result = [a + weights[step + 1] * v for a, v in zip(result, value)]
    return result


class Builders(unittest.TestCase):
    def test_kms_is_default(self):
        self.assertEqual(main.State().prefs["method"], "kms")

    def test_custom_bitrate(self):
        self.assertEqual(main.bitrate_for("custom", 800, 40), 40000)
        self.assertEqual(main.bitrate_for("custom", 2160, 40), 40000)
        main.state = main.State()
        plugin = main.Plugin()
        prefs_file = main.PREFS_FILE
        temp = tempfile.TemporaryDirectory()
        main.PREFS_FILE = os.path.join(temp.name, "prefs.json")
        try:
            snap = asyncio.run(plugin.set_quality("custom"))
            self.assertEqual(snap["prefs"]["quality"], "custom")
            for value, stored in ((40, 40), (99, 50), (1, 2), (12.6, 13)):
                snap = asyncio.run(plugin.set_custom_mbps(value))
                self.assertEqual(snap["prefs"]["custom_mbps"], stored)
            self.assertEqual(snap["preview_kbps"], {"800": 13000, "1080": 13000})
            # Saved and read back.
            main.state = main.State()
            main.load_prefs()
            self.assertEqual((main.state.prefs["quality"], main.state.prefs["custom_mbps"]), ("custom", 13))
        finally:
            main.PREFS_FILE = prefs_file
            temp.cleanup()

    def test_a_codec_ffmpeg_cannot_encode_is_recorded_as_aac(self):
        """An FFmpeg without libopus could not start a capture with Opus: it is not
        offered, and a chosen one records as AAC while the choice is kept."""
        main.state = main.State()
        plugin = main.Plugin()
        temp = tempfile.TemporaryDirectory()
        saved = main._audio_codecs
        try:
            # This system's FFmpeg has both.
            asyncio.run(main.find_audio_encoders())
            self.assertEqual(main.audio_codecs(), ["aac", "opus"])
            with unittest.mock.patch.object(main, "PREFS_FILE", os.path.join(temp.name, "prefs.json")):
                asyncio.run(plugin.set_audio_codec("opus"))
                listed = (" V....D libx264              libx264 H.264\n"
                          " A....D aac                  AAC (Advanced Audio Coding)\n"
                          " A....D opus                 Opus (Opus Interactive Audio Codec)\n")
                with unittest.mock.patch.object(main, "run_user", unittest.mock.AsyncMock(return_value=(0, listed))), \
                        self.assertLogs(main.log, "WARNING") as logs:
                    asyncio.run(main.find_audio_encoders())
                self.assertIn("no libopus encoder", logs.output[0])
                snap = main.snapshot()
                self.assertEqual((snap["audio_codecs"], snap["prefs"]["audio_codec"]), (["aac"], "aac"))
                self.assertEqual(main.state.prefs["audio_codec"], "opus")
                for command in (main.audio_cmd("sink", "a.mka"), main.mic_cmd("mic", "m.mka"),
                                main.mux_cmd("v.mkv", "a.mka", "o.mp4", "m.mka", "mix")):
                    self.assertEqual(command[command.index("-c:a") + 1], "aac")
                asyncio.run(plugin.set_audio_codec("aac"))
                self.assertEqual(asyncio.run(plugin.set_audio_codec("opus"))["prefs"]["audio_codec"], "aac")
                # No answer: nothing is held back, and it is asked again on the next load.
                main._audio_codecs = None
                with unittest.mock.patch.object(main, "run_user", unittest.mock.AsyncMock(return_value=(-1, ""))), \
                        self.assertLogs(main.log, "WARNING"):
                    asyncio.run(main.find_audio_encoders())
                self.assertEqual(main.audio_codecs(), ["aac", "opus"])
        finally:
            main._audio_codecs = saved
            temp.cleanup()

    def test_hevc_is_offered_where_it_can_be_read(self):
        """One recording set to HEVC goes by H.264 where FFmpeg refuses what the encoder makes
        (SteamOS 3.9), and where zerocopy.py is not used; the choice is kept."""
        main.state = main.State()
        plugin = main.Plugin()
        frames = "#software: Lavf63\n#tb 0: 1/60\n" + "".join(f"0, {n}, {n}, 1, 384000, 0x01ddedf6\n" for n in range(30))
        refused = "[hevc @ 0x55] Invalid NAL unit\n" + frames[:-40]  # as many lines as when all are read
        with tempfile.TemporaryDirectory() as temp, \
                unittest.mock.patch.multiple(main, PREFS_FILE=os.path.join(temp, "prefs.json"), _hevc_ok=None, _hdr10_ok=False,
                                             _zerocopy_ok=None, zerocopy_wanted=lambda: True):
            self.assertEqual(main.video_codecs(), ["h264"])  # until it is known
            for code, output, ok in ((0, frames, True), (0, refused, False), (1, frames, False),
                                     (0, frames[:-40], False), (127, "bash: ffmpeg: not found", False), (-1, "", None)):
                main._hevc_ok = None
                with self.subTest(output=output[:40], code=code), self.assertLogs(main.log, "INFO") as logs, \
                        unittest.mock.patch.object(main, "run_user", unittest.mock.AsyncMock(return_value=(code, output))):
                    main.log.info("asked")
                    asyncio.run(main.find_video_codecs())
                    self.assertEqual(main._hevc_ok, ok)
                    self.assertEqual(len(logs.output), 1 if ok else 2)
            self.assertEqual(asyncio.run(plugin.set_video_codec("hevc"))["prefs"]["video_codec"], "h264")
            main._hevc_ok = True
            for wrong in ("av1", None):
                asyncio.run(plugin.set_video_codec(wrong))
            before = main.snapshot()
            snap = asyncio.run(plugin.set_video_codec("hevc"))
            self.assertEqual((snap["video_codecs"], snap["prefs"]["video_codec"]), (["h264", "hevc"], "hevc"))
            self.assertEqual((before["preview_kbps"]["800"], snap["preview_kbps"]["800"]), (7500, 6000))
            for name, value in (("_hevc_ok", False), ("_zerocopy_ok", False), ("zerocopy_wanted", lambda: False)):
                with self.subTest(name=name), unittest.mock.patch.object(main, name, value):
                    snap = main.snapshot()
                    self.assertEqual((snap["video_codecs"], snap["prefs"]["video_codec"]), (["h264"], "h264"))
                    self.assertEqual(snap["preview_kbps"], before["preview_kbps"])
            main.state = main.State()
            main.load_prefs()
            self.assertEqual(main.video_codec(), "hevc")
            with open(main.PREFS_FILE, "w", encoding="utf-8") as handle:
                json.dump({"video_codec": "av1"}, handle)
            main.state = main.State()
            main.load_prefs()
            self.assertEqual(main.state.prefs["video_codec"], "h264")

    def test_hevc_is_found_out_with_this_systems_encoder(self):
        """The check itself: an answer, not a mistake in its command."""
        with unittest.mock.patch.multiple(main, _hevc_ok=None, _hdr10_ok=None), self.assertLogs(main.log, "INFO") as logs:
            main.log.info("asked")
            asyncio.run(main.find_video_codecs())
            self.assertIsNotNone(main._hevc_ok)
            self.assertEqual(main._hdr10_ok, main._hevc_ok)  # known of no system that reads only one
            if not main._hevc_ok:  # refused by the decoder, as on SteamOS 3.9
                self.assertRegex(logs.output[-1], r"HEVC is not offered: \[(hevc|vist)")

    def test_hdr_is_offered_where_it_can_be_read(self):
        """The choice for HDR games is there once 10-bit HEVC is found readable, and kept where it is not."""
        plugin, asked = main.Plugin(), []
        frames = "".join(f"0, {n}, {n}, 1, 384000, 0x01ddedf6\n" for n in range(30))

        async def answer(command, **_):
            asked.append(command[-1])
            return answers[command[-1]]
        with tempfile.TemporaryDirectory() as temp, unittest.mock.patch.multiple(
                main, PREFS_FILE=os.path.join(temp, "prefs.json"), _hevc_ok=None, _hdr10_ok=None, _zerocopy_ok=True,
                _planes_unreadable={}, zerocopy_wanted=lambda: True, run_user=answer):
            main.state = main.State()
            self.assertFalse(main.codecs_wanted())
            for main_, main10, told, runs in (
                    ((0, frames), (0, frames), (True, True), ["main", "main10"]),
                    ((0, frames), (1, "[hevc] no\n"), (True, False), ["main", "main10"]),
                    ((1, ""), (0, frames), (False, False), ["main"]),
                    ((0, frames), (-1, ""), (True, None), ["main", "main10"]),
                    ((-1, ""), (0, frames), (None, None), ["main"])):
                main._hevc_ok = main._hdr10_ok = None
                answers = {"main": main_, "main10": main10}
                asked.clear()
                with self.subTest(told=told):
                    asyncio.run(main.find_video_codecs())
                    self.assertEqual(((main._hevc_ok, main._hdr10_ok), asked), (told, runs))
            main._hevc_ok, answers = True, {"main10": (0, frames)}
            asked.clear()
            asyncio.run(main.find_video_codecs())  # only what there was no answer to
            asyncio.run(main.find_video_codecs())
            self.assertEqual((asked, main._hdr10_ok), (["main10"], True))
            main._hdr10_ok = False
            snap = asyncio.run(plugin.set_hdr_games("hdr"))
            self.assertEqual((snap["hdr_games_choices"], snap["prefs"]["hdr_games"]), (["sdr"], "sdr"))
            main._hdr10_ok = True
            asyncio.run(plugin.set_hdr_games("hlg"))
            snap = asyncio.run(plugin.set_hdr_games("hdr"))
            self.assertEqual((snap["hdr_games_choices"], snap["prefs"]["hdr_games"], snap["hdr10"]), (["sdr", "hdr"], "hdr", False))
            self.assertTrue(main.codecs_wanted())
            for name, value in (("_hdr10_ok", False), ("_zerocopy_ok", False), ("zerocopy_wanted", lambda: False),
                                ("_planes_unreadable", {main.display_devices()[0]: "no"})):
                with self.subTest(name=name), unittest.mock.patch.object(main, name, value):
                    snap = main.snapshot()
                    self.assertEqual((snap["hdr_games_choices"], snap["prefs"]["hdr_games"]), (["sdr"], "sdr"))
            main.state = main.State()
            main.load_prefs()
            self.assertEqual(main.hdr_games(), "hdr")
            with open(main.PREFS_FILE, "w", encoding="utf-8") as handle:
                json.dump({"hdr_games": "hlg"}, handle)
            main.state = main.State()
            main.load_prefs()
            self.assertEqual(main.state.prefs["hdr_games"], "sdr")

    def hdr10_mp4(self, path, nits):
        """A second of HDR10 saved as the plugin does, in columns of grey that bright."""
        columns = b"".join(struct.pack("<H", round(64 + 876 * main.pq_from_nits(value)) << 6) * (640 // len(nits)) for value in nits)
        frame = columns * 400 + struct.pack("<H", 512 << 6) * (640 * 200)
        capture = path + ".mkv"
        subprocess.run(main.ffmpeg_base() + [
            "-vaapi_device", main.display_devices()[1], "-f", "rawvideo", "-pixel_format", "p010le", "-video_size", "640x400",
            "-framerate", "60", "-i", "-", "-vf",
            "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv,hwupload",
            "-c:v", "hevc_vaapi", "-profile:v", "main10", "-bf", "0", "-g", "30", "-f", "hevc", capture + ".hevc"],
            input=frame * 60, check=True, stderr=subprocess.DEVNULL)
        # Its header from the stream itself, as zerocopy.VideoMuxer has it: ffmpeg's own from the encoder is another.
        subprocess.run(main.ffmpeg_base() + ["-r", "60", "-f", "hevc", "-i", capture + ".hevc", "-c", "copy", capture], check=True, stderr=subprocess.DEVNULL)
        os.remove(capture + ".hevc")
        subprocess.run(main.mux_cmd(capture, None, path, hevc=True), check=True, stderr=subprocess.DEVNULL)
        os.remove(capture)

    def test_an_hdr_recording_in_the_list_and_the_player(self):
        """A thumbnail as SDR shows it; and what the player gets differs by the bit that keeps its colors right."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        name = "Recording_20261225-120000_kms.mp4"
        path = os.path.join(temp.name, name)
        self.hdr10_mp4(path, (0, 40, 203, 1000))
        main.state = main.State()
        with unittest.mock.patch.object(main, "OUTPUT_DIR", temp.name):
            jpeg, info = asyncio.run(main.ensure_thumbnail(path))
            self.assertEqual((info["hdr"], info["width"], info["fps"]), (True, 640, 60))
            grey = subprocess.run(["ffmpeg", "-v", "error", "-i", jpeg, "-vf", "scale=4:1:flags=area,format=gray", "-f",
                                   "rawvideo", "-"], capture_output=True, check=True).stdout
            self.assertLess(grey[0], 10)
            self.assertAlmostEqual(grey[1], 255 * (40 / 203) ** (1 / 2.2), delta=20)  # as an SDR game's grey
            self.assertGreater(grey[2], 180)
            self.assertGreater(grey[3], grey[2] + 10)  # brighter than white is still told apart

            async def served(*ranges):
                server, parts = main.RecordingServer(), []
                base = await server.start()
                for span in ranges:
                    reader, writer = await asyncio.open_connection("127.0.0.1", int(base.split(":")[2].split("/")[0]))
                    writer.write(f"GET /{server.token}/{name} HTTP/1.1\r\n{f'Range: bytes={span}' if span else 'X: y'}\r\n\r\n".encode())
                    parts.append((await reader.read()).partition(b"\r\n\r\n")[2])
                    writer.close()
                server.stop()
                return parts
            with open(path, "rb") as file:
                data = file.read()
            whole, = asyncio.run(served(""))
            self.assertEqual(len(whole), len(data))
            at, = [n for n, (a, b) in enumerate(zip(whole, data)) if a != b]
            self.assertEqual((whole[at] ^ data[at]).bit_count(), 1)
            self.assertEqual(asyncio.run(served(f"{at}-{at}", f"{at - 9}-{at + 9}", f"0-{at - 1}", f"{at + 1}-")),
                             [whole[at:at + 1], whole[at - 9:at + 10], data[:at], data[at + 1:]])
            with unittest.mock.patch.object(main, "SERVE_CHUNK", at):  # the first byte of the next piece
                self.assertEqual(asyncio.run(served("")), [whole])
        with open(path, "wb") as file:
            file.write(whole)
        told = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=color_space,color_transfer,color_primaries",
                               "-of", "csv=p=0", path], capture_output=True, text=True, check=True).stdout.strip()
        # ffprobe has the first from the file's own colr box or the stream's; the SPS is what players decode with.
        self.assertIn("smpte2084", told)
        with open(path, "rb") as file:
            self.assertEqual(main.player_patch(file, len(whole)), {})  # told of BT.709's there now
        for junk in (b"", b"\0" * 40, data[:300], data[:at], b"\0\0\0\x01moov\0\0\0\0"):
            self.assertEqual(main.player_patch(io.BytesIO(junk), len(junk)), {})
        # Not read into memory, however large it says it is.
        with unittest.mock.patch.object(main, "HEVC_CONFIG_LIMIT", 30):
            self.assertEqual(main.player_patch(io.BytesIO(data), len(data)), {})

    def test_a_file_of_nothing_but_boxes(self):
        """Looked through as far as a recording could go."""
        boxes = struct.pack(">I4s", 8, b"free") * (main.MP4_BOXES_LIMIT - 1)
        for more, found in ((b"", True), (struct.pack(">I4s", 8, b"free"), False)):
            data = boxes + more + struct.pack(">I4s", 12, b"moov") + b"here"
            self.assertEqual(main.mp4_box(io.BytesIO(data), 0, len(data), b"moov"), (len(data) - 4, len(data)) if found else None)

    def test_other_recordings_are_played_as_they_are(self):
        with tempfile.TemporaryDirectory() as temp:
            for encoder in ("libx264", "libx265"):
                path = os.path.join(temp, f"{encoder}.mp4")
                subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=320x200:d=0.2", "-c:v", encoder, "-tag:v",
                                                     "avc1" if encoder == "libx264" else "hvc1", "-colorspace", "bt709", path],
                               check=True, stderr=subprocess.DEVNULL)
                with open(path, "rb") as file:
                    self.assertEqual(main.player_patch(file, os.path.getsize(path)), {})

    def test_hevc_bitrates(self):
        """A fifth less than H.264's but at the highest quality and what is set by hand."""
        for preset, share in (("preset_low", .8), ("preset_medium", .8), ("preset_default", .8), ("preset_ultra", 1)):
            for height in (720, 800, 1080, 1440, 2160):
                self.assertEqual(main.bitrate_for(preset, height, codec="hevc"), main.bitrate_for(preset, height) * share)
        self.assertEqual(main.bitrate_for(main.CUSTOM_PRESET, 800, 24, "hevc"), 24000)
        self.assertEqual(main.bitrate_for("gone", 800, codec="hevc"), main.bitrate_for(main.DEFAULT_PRESET, 800, codec="hevc"))

    def test_hdr_bitrates(self):
        """A quarter more than H.264's, but what is set by hand."""
        for preset, height, kbps in (("preset_low", 800, 4687), ("preset_medium", 1080, 11250), ("preset_default", 800, 9375),
                                     ("preset_default", 1080, 15000), ("preset_ultra", 800, 15000), ("preset_ultra", 2160, 62500)):
            self.assertEqual(main.bitrate_for(preset, height, codec="hdr10"), kbps)
        self.assertEqual(main.bitrate_for(main.CUSTOM_PRESET, 800, 24, "hdr10"), 24000)

    def test_audio_codec_and_bitrate(self):
        """Chosen for game sound and microphone alike, and for sound made again in the
        mux; copied sound stays as it was captured. An MP4 holds Opus as it does AAC."""
        main.state = main.State()
        plugin = main.Plugin()
        temp = tempfile.TemporaryDirectory()
        try:
            with unittest.mock.patch.object(main, "PREFS_FILE", os.path.join(temp.name, "prefs.json")):
                command = main.audio_cmd("sink", "a.mka")
                self.assertEqual(command[command.index("-c:a"):command.index("-c:a") + 4], main.audio_args())
                self.assertEqual(main.audio_args(), ["-c:a", "aac", "-b:a", "160k"])  # as before there was a choice
                asyncio.run(plugin.set_audio_codec("opus"))
                asyncio.run(plugin.set_audio_codec("mp3"))
                asyncio.run(plugin.set_audio_kbps(256))
                for wrong in (100, True, "320"):
                    snap = asyncio.run(plugin.set_audio_kbps(wrong))
                self.assertEqual((snap["prefs"]["audio_codec"], snap["prefs"]["audio_kbps"]), ("opus", 256))
                self.assertEqual((snap["audio_codecs"], snap["audio_kbps_choices"]), (["aac", "opus"], [320, 256, 192, 160, 128]))
                opus = ["-c:a", "libopus", "-b:a", "256k"]
                for command in (main.audio_cmd("sink", "a.mka"), main.mic_cmd("mic", "m.mka", True),
                                main.mux_cmd("v.mkv", "a.mka", "o.mp4", "m.mka", "mix"),
                                main.mux_cmd("v.mkv", "a.mka", "o.mp4", repair=True)):
                    self.assertEqual(command[command.index("-c:a"):command.index("-c:a") + 4], opus)
                self.assertIn("copy", main.mux_cmd("v.mkv", "a.mka", "o.mp4", "m.mka", "separate"))
                # Saved and read back; what is not a choice is not.
                main.state = main.State()
                main.load_prefs()
                self.assertEqual((main.state.prefs["audio_codec"], main.state.prefs["audio_kbps"]), ("opus", 256))
                with open(main.PREFS_FILE, "w", encoding="utf-8") as handle:
                    json.dump({"audio_codec": "mp3", "audio_kbps": True}, handle)
                main.state = main.State()
                main.load_prefs()
                self.assertEqual((main.state.prefs["audio_codec"], main.state.prefs["audio_kbps"]), ("aac", 160))
            base = main.ffmpeg_base()
            video, game, mic, out = (os.path.join(temp.name, n) for n in ("v.mkv", "a.mka", "m.mka", "o.mp4"))
            subprocess.run(base + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=30:d=2", "-c:v", "mpeg4", video], check=True)
            subprocess.run(base + ["-f", "lavfi", "-i", "sine=f=440:d=2", "-ac", "2"] + main.audio_args("opus") + [game], check=True)
            subprocess.run(base + ["-f", "lavfi", "-i", "sine=f=1000:d=2", "-ac", "1"] + main.audio_args("opus") + [mic], check=True)
            for mode, codecs in (("mix", ["opus"]), ("separate", ["opus", "opus"])):
                subprocess.run(main.mux_cmd(video, game, out, mic, mode, offsets=(0.1, -0.1), encode=main.audio_args("opus")),
                               check=True)
                found = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_name",
                                        "-of", "csv=p=0", out], capture_output=True, text=True, check=True).stdout.split()
                self.assertEqual(found, codecs, mode)
                decoded = subprocess.run(["ffmpeg", "-v", "error", "-i", out, "-f", "null", "-"], capture_output=True, text=True)
                self.assertEqual(decoded.stderr, "", mode)
        finally:
            temp.cleanup()

    def test_parse_range(self):
        self.assertIsNone(main.parse_range(None, 1000))
        self.assertEqual(main.parse_range("bytes=0-", 1000), (0, 999))
        self.assertEqual(main.parse_range("bytes=100-199", 1000), (100, 199))
        self.assertEqual(main.parse_range("bytes=900-5000", 1000), (900, 999))
        self.assertEqual(main.parse_range("bytes=-100", 1000), (900, 999))
        for bad in ("bytes=1000-", "bytes=5-2", "bytes=-"):
            with self.assertRaises(ValueError, msg=bad):
                main.parse_range(bad, 1000)

    def test_recording_server(self):
        """Serves only Recording_*.mp4 from the save folder, behind the token, with ranges."""
        temp = tempfile.TemporaryDirectory()
        output = main.OUTPUT_DIR
        main.OUTPUT_DIR = temp.name
        main.state = main.State()
        data = bytes(range(256)) * 40
        with open(os.path.join(temp.name, "Recording_20261119-120000_pw.mp4"), "wb") as file:
            file.write(data)
        with open(os.path.join(temp.name, "secret.txt"), "w") as file:
            file.write("x")
        server = main.RecordingServer()

        async def get(path, extra=""):
            base = await server.start()
            port = int(base.split(":")[2].split("/")[0])
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(f"GET {path} HTTP/1.1\r\nHost: x\r\n{extra}\r\n".encode())
            await writer.drain()
            response = await reader.read()
            writer.close()
            head, _, body = response.partition(b"\r\n\r\n")
            return int(head.split()[1]), head.decode(), body

        async def scenario():
            token = server.token
            name = "Recording_20261119-120000_pw.mp4"
            results = [
                await get(f"/{token}/{name}"),
                await get(f"/{token}/{name}", "Range: bytes=10-19\r\n"),
                await get(f"/{token}/{name}", "Range: bytes=99999-\r\n"),
                await get(f"/wrong/{name}"),
                await get(f"/é{token}/{name}"),
                await get(f"/{token}/secret.txt"),
                await get(f"/{token}/..%2Fsecret.txt"),
            ]
            server.stop()
            return results

        try:
            full, part, unsatisfiable, wrong_token, strange_token, other_file, traversal = asyncio.run(scenario())
            self.assertEqual(strange_token[0], 404)
            self.assertEqual((full[0], full[2]), (200, data))
            self.assertEqual((part[0], part[2]), (206, data[10:20]))
            self.assertIn(f"Content-Range: bytes 10-19/{len(data)}", part[1])
            self.assertEqual(unsatisfiable[0], 416)
            self.assertEqual([wrong_token[0], other_file[0], traversal[0]], [404, 404, 404])
            self.assertEqual([item["name"] for item in main.list_recordings()], ["Recording_20261119-120000_pw.mp4"])
        finally:
            main.OUTPUT_DIR = output
            temp.cleanup()

    def test_thumbnail_caches_never_follow_links(self):
        """The thumbnail cache, new or old, swapped for a link: the folder it points
        to keeps its files. Thumbnails are made and pruned as the user."""
        temp = tempfile.TemporaryDirectory()
        saved = main.OUTPUT_DIR, main.THUMB_DIR, main.OLD_THUMB_DIR, main.USER_HOME
        home = os.path.join(temp.name, "home")
        target = os.path.join(temp.name, "target")
        main.USER_HOME = home
        main.OUTPUT_DIR = os.path.join(home, "Videos")
        main.THUMB_DIR = os.path.join(home, ".cache", "decky-screen-recorder", "thumbnails")
        main.OLD_THUMB_DIR = os.path.join(home, "homebrew", "settings", "decky-screen-recorder", "thumbnails")
        for folder in (main.OUTPUT_DIR, os.path.dirname(main.THUMB_DIR), os.path.dirname(main.OLD_THUMB_DIR), target):
            os.makedirs(folder)
        for name in ("Recording_a.1.1.jpg", "important"):
            with open(os.path.join(target, name), "w") as handle:
                handle.write("keep")
        os.symlink(target, main.THUMB_DIR)
        os.symlink(target, main.OLD_THUMB_DIR)
        name = "Recording_20261207-120000_kms.mp4"
        subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=30:d=1",
                                             "-c:v", "libx264", "-preset", "ultrafast",
                                             os.path.join(main.OUTPUT_DIR, name)], check=True)
        main.state = main.State()
        try:
            with RootWatch(temp.name) as watch:
                main.prune_thumbnails([name])
                jpeg, _ = asyncio.run(main.ensure_thumbnail(os.path.join(main.OUTPUT_DIR, name)))
                self.assertIsNone(jpeg)
                # The old cache: the link goes, not what it points to.
                self.assertTrue(main.remove_old_path(main.OLD_THUMB_DIR))
            self.assertEqual(sorted(os.listdir(target)), ["Recording_a.1.1.jpg", "important"])
            self.assertFalse(os.path.lexists(main.OLD_THUMB_DIR))
            self.assertEqual(watch.writes, [])
            self.assertEqual(watch.root_commands, [])

            # A real cache: made, and pruned, as the user.
            os.remove(main.THUMB_DIR)
            with RootWatch(temp.name) as watch:
                jpeg, info = asyncio.run(main.ensure_thumbnail(os.path.join(main.OUTPUT_DIR, name)))
                stale = os.path.join(main.THUMB_DIR, "Recording_old.1.1.jpg")
                subprocess.run(["touch", stale], check=True)
                main.prune_thumbnails([name])
            self.assertTrue(jpeg and os.path.getsize(jpeg) > 0)
            self.assertEqual(info["width"], 320)
            self.assertFalse(os.path.exists(stale))
            self.assertEqual(watch.writes, [])
            self.assertEqual(watch.root_commands, [["touch", stale]])
            programs = {command[0] for _, command in watch.user_commands}
            self.assertTrue({"ffprobe", "ffmpeg", "sh", "find", "rm", "mkdir"} <= programs, programs)
        finally:
            main.OUTPUT_DIR, main.THUMB_DIR, main.OLD_THUMB_DIR, main.USER_HOME = saved
            temp.cleanup()

    def test_server_sends_only_plain_files_of_the_user(self):
        """The player's server, reading as root, refuses a recording that is a link or a FIFO."""
        temp = tempfile.TemporaryDirectory()
        saved = main.OUTPUT_DIR
        main.OUTPUT_DIR = temp.name
        secret = os.path.join(temp.name, "secret")
        with open(secret, "w") as handle:
            handle.write("private")
        os.symlink(secret, os.path.join(temp.name, "Recording_link.mp4"))
        os.mkfifo(os.path.join(temp.name, "Recording_fifo.mp4"))
        with open(os.path.join(temp.name, "Recording_ok.mp4"), "w") as handle:
            handle.write("video")
        main.state = main.State()

        async def fetch(name):
            base = await main.recording_server.start()
            reader, writer = await asyncio.open_connection("127.0.0.1", main.recording_server.port)
            writer.write(f"GET /{base.split('/')[3]}/{name} HTTP/1.1\r\n\r\n".encode())
            await writer.drain()
            data = await asyncio.wait_for(reader.read(), 5)
            writer.close()
            return data

        async def scenario():
            try:
                return [await fetch(name) for name in ("Recording_link.mp4", "Recording_fifo.mp4", "Recording_ok.mp4")]
            finally:
                main.recording_server.stop()

        try:
            link, fifo, ok = asyncio.run(scenario())
        finally:
            main.OUTPUT_DIR = saved
            temp.cleanup()
        self.assertTrue(link.startswith(b"HTTP/1.1 404") and b"private" not in link, link)
        self.assertTrue(fifo.startswith(b"HTTP/1.1 404"), fifo)
        self.assertTrue(ok.startswith(b"HTTP/1.1 200") and ok.endswith(b"video"), ok)

    def test_probe_reads_size_and_set_rate(self):
        """The set frame rate (r_frame_rate), not KMS's lower average; missing parts are left out."""
        output = json.dumps({"streams": [{"width": 2560, "height": 1440, "r_frame_rate": "60000/1001",
                                          "avg_frame_rate": "433000/7841"}],
                             "format": {"duration": "7.84"}})
        self.assertEqual(main.parse_probe(output), {"duration": 7.84, "width": 2560, "height": 1440, "fps": 59.94})
        self.assertEqual(main.parse_probe(json.dumps({"streams": [{"color_transfer": "smpte2084"}]})), {"duration": 0.0, "hdr": True})
        self.assertEqual(main.parse_probe(b""), {"duration": 0.0})
        self.assertEqual(main.parse_probe(json.dumps({"streams": [{"r_frame_rate": "0/0"}]})), {"duration": 0.0})

    def test_thumbnails_and_delete(self):
        """A thumbnail and length are made on request, cached, pruned and deleted with the file."""
        temp = tempfile.TemporaryDirectory()
        output, settings = main.OUTPUT_DIR, main.SETTINGS_DIR
        main.OUTPUT_DIR = os.path.join(temp.name, "videos")
        main.SETTINGS_DIR = os.path.join(temp.name, "settings")
        os.makedirs(main.OUTPUT_DIR)
        main.state = main.State()
        names = ["Recording_20261119-120000_pw.mp4", "Recording_20261119-120100_kms.mp4"]
        for name in names:
            subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=640x400:r=30:d=2",
                                                 "-c:v", "libx264", "-preset", "ultrafast",
                                                 os.path.join(main.OUTPUT_DIR, name)], check=True)
        try:
            path = main.find_recording(names[0])
            jpeg, info = asyncio.run(main.ensure_thumbnail(path))
            self.assertTrue(os.path.getsize(jpeg) > 0)
            self.assertAlmostEqual(info["duration"], 2.0, delta=0.2)
            self.assertEqual((info["width"], info["height"], info["fps"]), (640, 400, 30))
            # Cached: same file, no new work.
            mtime = os.path.getmtime(jpeg)
            self.assertEqual(asyncio.run(main.ensure_thumbnail(path))[0], jpeg)
            self.assertEqual(os.path.getmtime(jpeg), mtime)
            # A cache with the length only gets the size and rate, not a new thumbnail.
            with open(main.thumb_paths(path)[1], "w", encoding="utf-8") as handle:
                json.dump({"duration": 2.0}, handle)
            jpeg_again, info = asyncio.run(main.ensure_thumbnail(path))
            self.assertEqual((jpeg_again, info["width"], info["fps"]), (jpeg, 640, 30))
            self.assertEqual(os.path.getmtime(jpeg), mtime)
            self.assertEqual(info["version"], main.META_VERSION)
            self.assertFalse(os.path.exists(main.thumb_paths(path)[1] + ".tmp"))
            # Two requests for one recording at once (a card and the player) make it once.
            probes = []
            probe_info = main.probe_info

            async def counted(target):
                probes.append(target)
                return await probe_info(target)

            async def both(target):
                return await asyncio.gather(main.ensure_thumbnail(target), main.ensure_thumbnail(target))

            main.probe_info = counted
            try:
                other = main.find_recording(names[1])
                first, second = asyncio.run(both(other))
                self.assertEqual(first, second)
                self.assertEqual(len(probes), 1)
                self.assertEqual(main.thumb_file_locks, {})
                # A file without video keeps its meta, and is not probed on every request.
                silent = os.path.join(main.OUTPUT_DIR, "Recording_20261119-120200_pw.mp4")
                subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "anullsrc=d=1", "-c:a", "aac", silent],
                               check=True)
                probes.clear()
                asyncio.run(main.ensure_thumbnail(silent))
                _, info = asyncio.run(main.ensure_thumbnail(silent))
                self.assertEqual(len(probes), 1)
                self.assertNotIn("width", info)
                os.remove(silent)
            finally:
                main.probe_info = probe_info
            # A leftover from a recording that is gone is pruned.
            stale = os.path.join(main.THUMB_DIR, "Recording_old.1.1.jpg")
            open(stale, "w").close()
            main.prune_thumbnails(names)
            self.assertFalse(os.path.exists(stale))
            self.assertTrue(os.path.exists(jpeg))
            # Deleting removes the file and its cached thumbnail, only for recordings.
            main.state.last_file = path
            self.assertTrue(main.delete_recording(names[0]))
            self.assertFalse(os.path.exists(path) or os.path.exists(jpeg))
            self.assertEqual(main.state.last_file, "")
            self.assertFalse(main.delete_recording("../settings/x.mp4"))
            self.assertFalse(main.delete_recording(names[0]))
            self.assertEqual([item["name"] for item in main.list_recordings()], [names[1]])
            # No cap: past 100 recordings all are listed, newest first.
            many = [f"Recording_20261120-{i:06d}_pw.mp4" for i in range(120)]
            for i, name in enumerate(many):
                open(os.path.join(main.OUTPUT_DIR, name), "w").close()
                os.utime(os.path.join(main.OUTPUT_DIR, name), (1_800_000_000 + i, 1_800_000_000 + i))
            listed = [item["name"] for item in main.list_recordings()]
            self.assertEqual(len(listed), 121)
            self.assertEqual(listed[:2], [many[-1], many[-2]])
            for name in many:
                os.remove(os.path.join(main.OUTPUT_DIR, name))
        finally:
            main.OUTPUT_DIR, main.SETTINGS_DIR = output, settings
            temp.cleanup()

    def test_user_ids_are_never_roots(self):
        # A home folder of root's (~ is /root without DECKY_USER_HOME), or one
        # that is a link, gives no user: "as the user" must not become root.
        saved = main.USER_HOME
        temp = tempfile.TemporaryDirectory()
        home = os.path.join(temp.name, "home")
        os.mkdir(home)
        os.symlink(home, os.path.join(temp.name, "link"))
        try:
            for refused in ("/", os.path.join(temp.name, "link"), os.path.join(temp.name, "missing")):
                main.USER_HOME = refused
                with self.assertRaises(PermissionError):
                    main.user_ids()
                with self.assertRaises(PermissionError):
                    main.clean_env()
                # The server opens nothing then, not even the user's own file.
                with self.assertRaises(OSError):
                    main.open_served(__file__)
            main.USER_HOME = home
            self.assertEqual(main.user_ids(), (os.getuid(), os.getgid()))
        finally:
            main.USER_HOME = saved
            temp.cleanup()

    def test_user_files_never_follow_links(self):
        """Files in the user's folders are written and deleted as the user, never
        through a link; root reads only plain, small files there."""
        temp = tempfile.TemporaryDirectory()
        saved = main.USER_HOME
        home = os.path.join(temp.name, "home")
        settings = os.path.join(home, "settings")
        target = os.path.join(temp.name, "target")
        os.makedirs(settings)
        os.makedirs(target)
        secret = os.path.join(target, "secret")
        with open(secret, "w") as handle:
            handle.write("keep")
        main.USER_HOME = home
        try:
            linked = os.path.join(home, "linked")
            old = os.path.join(settings, "thumbnails")
            os.symlink(secret, os.path.join(settings, "prefs.json"))
            os.symlink(target, linked)
            os.symlink(secret, os.path.join(settings, "file-link"))
            os.symlink(target, os.path.join(settings, "dir-link"))
            os.makedirs(old)
            with RootWatch(temp.name) as watch:
                # A link where the file goes is replaced, not followed.
                self.assertTrue(main.write_user_file(os.path.join(settings, "prefs.json"), "{}"))
                self.assertFalse(os.path.islink(os.path.join(settings, "prefs.json")))
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(settings, "prefs.json")).st_mode), 0o644)
                with open(os.path.join(settings, "prefs.json")) as handle:
                    self.assertEqual(handle.read(), "{}")
                # A folder swapped for a link is not written into.
                self.assertFalse(main.write_user_file(os.path.join(linked, "prefs.json"), "{}"))
                self.assertFalse(os.path.exists(os.path.join(target, "prefs.json")))
                # Deleting a link deletes the link, also as a tree.
                self.assertTrue(main.remove_user_paths([os.path.join(settings, "file-link")]))
                self.assertTrue(main.remove_user_paths([os.path.join(settings, "dir-link")], tree=True))
                # Older leftovers only inside the home folder, along real folders.
                self.assertFalse(main.remove_old_path(os.path.join(linked, "secret")))
                self.assertFalse(main.remove_old_path(secret))
                self.assertTrue(main.remove_old_path(old))
                self.assertFalse(os.path.exists(old))
            self.assertEqual(watch.writes, [])
            self.assertTrue(watch.user_commands)
            self.assertEqual(watch.root_commands, [])
            self.assertTrue(all(uid == os.getuid() for uid, _ in watch.user_commands))
            with open(secret) as handle:
                self.assertEqual(handle.read(), "keep")
            self.assertEqual(sorted(os.listdir(target)), ["secret"])

            # Root reads: no link, no FIFO (which would block), nothing large.
            with open(os.path.join(settings, "small"), "w") as handle:
                handle.write("ok")
            self.assertEqual(main.read_user_file(os.path.join(settings, "small")), b"ok")
            os.symlink(secret, os.path.join(settings, "read-link"))
            os.mkfifo(os.path.join(settings, "fifo"))
            with open(os.path.join(settings, "large"), "wb") as handle:
                handle.write(b"x" * (main.USER_FILE_LIMIT + 1))
            for name in ("read-link", "fifo", "large"):
                with self.assertRaises(OSError):
                    main.read_user_file(os.path.join(settings, name))
        finally:
            main.USER_HOME = saved
            temp.cleanup()

    def test_transfer_copy_and_move(self):
        """Recordings copy or move to another folder, with free names, progress and cancel."""
        temp = tempfile.TemporaryDirectory()
        saved = (main.OUTPUT_DIR, main.SETTINGS_DIR, main.PREFS_FILE, main.as_user, main.same_device,
                 main.shutil.disk_usage, main.TRANSFER_POLL_SEC)
        main.OUTPUT_DIR = os.path.join(temp.name, "videos")
        main.SETTINGS_DIR = os.path.join(temp.name, "settings")
        main.PREFS_FILE = os.path.join(main.SETTINGS_DIR, "prefs.json")
        card = os.path.join(temp.name, "card")
        os.makedirs(main.OUTPUT_DIR)
        os.makedirs(card)
        main.state = main.State()
        names = [f"Recording_20261206-12000{i}_kms.mp4" for i in range(4)]
        for i, name in enumerate(names):
            with open(os.path.join(main.OUTPUT_DIR, name), "wb") as handle:
                handle.write(bytes([i]) * (1000 + i))
            os.utime(os.path.join(main.OUTPUT_DIR, name), (1_700_000_000 + i, 1_700_000_000 + i))

        async def run(names_, folder, mode):
            error = await main.start_transfer(names_, folder, mode)
            if not error:
                await main.state.transfer_task
            return error

        try:
            # Checks before starting.
            self.assertEqual(asyncio.run(run(names[:1], card, "sync")), "transfer_invalid")
            self.assertEqual(asyncio.run(run([], card, "copy")), "transfer_invalid")
            self.assertEqual(asyncio.run(run(["../x.mp4"], card, "copy")), "transfer_invalid")
            self.assertEqual(asyncio.run(run(names[:1], main.OUTPUT_DIR + "/", "copy")), "transfer_same_folder")
            self.assertEqual(asyncio.run(run(names[:1], os.path.join(card, "none"), "copy")),
                             "transfer_not_writable")
            # The default folder is one like any other while recordings are saved elsewhere;
            # one that is there itself is not in the list then.
            shutil.copy(os.path.join(main.OUTPUT_DIR, names[0]), os.path.join(card, "Recording_20261206-130000_kms.mp4"))
            main.state.prefs["output_dir"] = card
            self.assertEqual(asyncio.run(main.check_transfer(["Recording_20261206-130000_kms.mp4"], main.OUTPUT_DIR, "copy")),
                             [os.path.join(card, "Recording_20261206-130000_kms.mp4")])
            self.assertEqual(asyncio.run(main.check_transfer(names[:1], main.OUTPUT_DIR, "copy")), "transfer_invalid")
            self.assertEqual(asyncio.run(main.check_transfer(names[:1], card, "copy")), "transfer_same_folder")
            main.state.prefs["output_dir"] = ""
            os.unlink(os.path.join(card, "Recording_20261206-130000_kms.mp4"))
            main.shutil.disk_usage = lambda _path: shutil._ntuple_diskusage(10 ** 9, 10 ** 9, 1000)
            self.assertEqual(asyncio.run(run(names[:1], card, "copy")), "transfer_no_space")
            # A move within the file system needs no room.
            main.same_device = lambda _path, _folder: True
            self.assertEqual(asyncio.run(main.check_transfer(names[:1], card, "move")),
                             [os.path.join(main.OUTPUT_DIR, names[0])])
            self.assertEqual(main.state.transfer, None)
            main.shutil.disk_usage = saved[5]
            main.same_device = saved[4]

            # Copy: the original stays, mtime is kept, a taken name gets _2. The
            # plugin call gives the job's id (the player waits on it after a move).
            open(os.path.join(card, names[0]), "w").close()

            async def through_plugin():
                started = await main.Plugin().transfer_recordings(names[:2], card, "copy")
                await main.state.transfer_task
                return started["error"], started["id"]

            with RootWatch(main.OUTPUT_DIR) as watch, RootWatch(card) as on_card:
                self.assertEqual(asyncio.run(through_plugin()), ("", 1))
            self.assertEqual(watch.writes + on_card.writes, [])
            self.assertEqual(watch.root_commands, [])
            self.assertLessEqual({"test", "dd", "touch", "mv", "sync"}, {command[0] for _, command in watch.user_commands})
            view = main.transfer_view()
            self.assertEqual((view["mode"], view["running"], view["total"], view["done"], view["failed"],
                              view["percent"], view["error"]), ("copy", False, 2, 2, 0, 100, ""))
            copied = os.path.join(card, "Recording_20261206-120000_kms_2.mp4")
            self.assertEqual(os.path.getsize(copied), 1000)
            self.assertEqual(os.path.getmtime(copied), 1_700_000_000)
            self.assertTrue(os.path.exists(os.path.join(main.OUTPUT_DIR, names[0])))
            self.assertEqual([n for n in os.listdir(card) if n.endswith(".part")], [])
            self.assertEqual(main.state.prefs["transfer_dir"], os.path.realpath(card))
            self.assertEqual(main.snapshot()["transfer_start"], os.path.realpath(card))
            main.state.prefs["transfer_dir"] = os.path.join(card, "gone")
            self.assertEqual(main.transfer_start_dir(), main.OUTPUT_DIR)
            main.state.prefs["transfer_dir"] = os.path.realpath(card)
            with open(main.PREFS_FILE, encoding="utf-8") as handle:
                self.assertEqual(json.load(handle)["transfer_dir"], os.path.realpath(card))
            self.assertEqual(main.snapshot()["transfer"]["id"], 1)
            self.assertEqual(main.watch_state()["transfer"]["done"], 2)
            main.state = main.State()
            main.load_prefs()
            self.assertEqual(main.state.prefs["transfer_dir"], os.path.realpath(card))

            # Move within the file system: renamed, cached thumbnail and last recording forgotten.
            moved = os.path.join(main.OUTPUT_DIR, names[2])
            jpeg, meta = main.thumb_paths(moved)
            os.makedirs(os.path.dirname(jpeg), exist_ok=True)
            for cached in (jpeg, meta):
                open(cached, "w").close()
            main.state.last_file = moved
            self.assertEqual(asyncio.run(run(names[2:3], card, "move")), "")
            self.assertFalse(os.path.exists(moved) or os.path.exists(jpeg) or os.path.exists(meta))
            self.assertEqual(os.path.getsize(os.path.join(card, names[2])), 1002)
            self.assertEqual(main.state.last_file, "")
            self.assertEqual(main.transfer_view()["id"], 1)

            # Move to another file system: copied, then the original removed.
            main.same_device = lambda _path, _folder: False
            with RootWatch(main.OUTPUT_DIR) as watch, RootWatch(card) as on_card:
                self.assertEqual(asyncio.run(run(names[3:4], card, "move")), "")
            self.assertEqual(watch.writes + on_card.writes, [])
            self.assertEqual(watch.root_commands, [])
            self.assertIn(["rm", "-f", "--", os.path.join(main.OUTPUT_DIR, names[3])],
                          [command for _, command in watch.user_commands])
            self.assertFalse(os.path.exists(os.path.join(main.OUTPUT_DIR, names[3])))
            self.assertEqual(os.path.getmtime(os.path.join(card, names[3])), 1_700_000_003)
            self.assertEqual(main.state.latest_file, os.path.join(main.OUTPUT_DIR, names[1]))
            self.assertEqual(main.transfer_view()["id"], 2)
            self.assertEqual([item["name"] for item in main.list_recordings()], names[1::-1])
            main.same_device = saved[4]

            # Cancel: the copy in progress is stopped and its .part removed; the original stays.
            main.TRANSFER_POLL_SEC = 0.05

            def slow_cp(command):
                if command[0] != "dd":
                    return saved[3](command)
                source, part = command[1].removeprefix("if="), command[2].removeprefix("of=")
                return ["sh", "-c", 'head -c 100 "$1" > "$2"; sleep 30', "sh", source, part]

            main.as_user = slow_cp

            async def cancelled():
                self.assertEqual(await main.start_transfer(names[:2], card, "copy"), "")
                for _ in range(100):
                    await asyncio.sleep(0.05)
                    if main.state.transfer["current_bytes"]:
                        break
                view = main.transfer_view()
                self.assertTrue(view["running"])
                self.assertEqual(view["percent"], 100 * 100 // 2001)
                self.assertEqual(await main.start_transfer(names[1:2], card, "copy"), "transfer_busy")
                await main.cancel_transfer()
                return main.transfer_view()

            started = time.monotonic()
            view = asyncio.run(cancelled())
            self.assertLess(time.monotonic() - started, 10)
            self.assertEqual((view["running"], view["cancelled"], view["done"], view["failed"], view["error"]),
                             (False, True, 0, 0, ""))
            self.assertEqual([n for n in os.listdir(card) if n.startswith(".")], [])
            self.assertFalse(os.path.exists(os.path.join(card, "Recording_20261206-120000_kms_3.mp4")))
            self.assertTrue(os.path.exists(os.path.join(main.OUTPUT_DIR, names[0])))
            main.as_user = saved[3]

            # Anything going wrong with a file fails that file; the job still ends,
            # so the next one can start.
            real_copy = main.copy_file

            async def broken_copy(job, path, target):
                raise RuntimeError("unexpected")

            main.copy_file = broken_copy
            try:
                self.assertEqual(asyncio.run(run(names[:1], card, "copy")), "")
            finally:
                main.copy_file = real_copy
            view = main.transfer_view()
            self.assertEqual((view["running"], view["done"], view["failed"], view["error"]),
                             (False, 0, 1, "transfer_failed"))
            self.assertEqual(asyncio.run(run(names[:1], card, "copy")), "")
            self.assertEqual(main.transfer_view()["done"], 1)

            # A recording deleted between the list and the start has no size.
            real_find = main.find_recording
            main.find_recording = lambda name: os.path.join(main.OUTPUT_DIR, "gone.mp4")
            try:
                self.assertEqual(asyncio.run(run(names[:1], card, "copy")), "transfer_invalid")
            finally:
                main.find_recording = real_find
        finally:
            (main.OUTPUT_DIR, main.SETTINGS_DIR, main.PREFS_FILE, main.as_user, main.same_device,
             main.shutil.disk_usage, main.TRANSFER_POLL_SEC) = saved
            temp.cleanup()

    def on_a_card(self):
        """A recording on a card, the save folder, of which the default folder has a copy: (its
        name, its path on the card, the copy's)."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        inside, card = os.path.join(temp.name, "videos"), os.path.join(temp.name, "card")
        settings = os.path.join(temp.name, "settings")
        for folder in (inside, card, settings):
            os.mkdir(folder)
        patch = unittest.mock.patch.multiple(main, OUTPUT_DIR=inside, SETTINGS_DIR=settings, PREFS_FILE=os.path.join(settings, "prefs.json"),
                                             TRANSFER_POLL_SEC=0.01)
        patch.start()
        self.addCleanup(patch.stop)
        main.state = main.State()
        main.state.prefs["output_dir"] = card
        name = "Recording_20261206-120000_kms.mp4"
        for folder in (inside, card):
            pathlib.Path(folder, name).write_bytes(folder.encode() * 100)
        return name, os.path.join(card, name), os.path.join(inside, name)

    def test_a_copy_elsewhere_is_not_taken_for_a_card_that_is_gone(self):
        """The list still shows what was on it: deleted or moved, the copy would go in its place."""
        name, there, copy = self.on_a_card()
        os.rename(os.path.dirname(there), os.path.dirname(there) + " pulled out")
        elsewhere = os.path.join(os.path.dirname(os.path.dirname(copy)), "elsewhere")
        os.mkdir(elsewhere)

        async def ask():
            plugin = main.Plugin()
            self.assertFalse((await plugin.delete_recording(name))["deleted"])
            for mode in ("move", "copy"):
                self.assertEqual((await plugin.transfer_recordings([name], elsewhere, mode))["error"], "transfer_invalid")
            self.assertIsNone(await plugin.trim_points(name))
            self.assertEqual((await plugin.trim_recording(name, 0, 1))["error"], "transfer_invalid")
        asyncio.run(ask())
        self.assertTrue(os.path.exists(copy))
        self.assertEqual(os.listdir(elsewhere), [])
        # Back again, it is the card's own that goes.
        os.rename(os.path.dirname(there) + " pulled out", os.path.dirname(there))
        self.assertTrue(asyncio.run(main.Plugin().delete_recording(name))["deleted"])
        self.assertEqual((os.path.exists(there), os.path.exists(copy)), (False, True))

    def test_what_a_copy_cut_short_left_where_it_went_is_deleted(self):
        """As the plugin was killed, or the drive pulled out: its folder is the one copied to last."""
        name, path, copy = self.on_a_card()
        elsewhere = os.path.join(os.path.dirname(os.path.dirname(copy)), "elsewhere")
        os.mkdir(elsewhere)
        kept = [os.path.join(elsewhere, other) for other in (name, ".other.part", f".{name}")]
        for left in (*kept, os.path.join(elsewhere, f".{name}.part")):
            open(left, "w").close()
        asyncio.run(main.remove_old_parts())
        self.assertEqual(len(os.listdir(elsewhere)), 4)
        main.state.prefs["transfer_dir"] = elsewhere
        with RootWatch(elsewhere) as watch:
            asyncio.run(main.remove_old_parts())
        self.assertEqual((watch.writes, watch.root_commands), ([], []))
        self.assertEqual(sorted(os.listdir(elsewhere)), sorted(map(os.path.basename, kept)))
        self.assertTrue(os.path.exists(path))
        main.state.prefs["transfer_dir"] = elsewhere + " gone"
        asyncio.run(main.remove_old_parts())

    def test_two_jobs_do_not_begin_at_once(self):
        """However long the folder of the first is looked at: the second would go on unseen,
        and could move away what the first is at."""
        name, path, copy = self.on_a_card()
        elsewhere, looking, go_on = os.path.dirname(copy) + " too", asyncio.Event(), asyncio.Event()
        os.mkdir(elsewhere)
        os.unlink(copy)

        async def look(folder):
            if folder == elsewhere:
                looking.set()
                await go_on.wait()
            return ""

        async def scenario():
            first = asyncio.create_task(main.start_transfer([name], elsewhere, "move"))
            await looking.wait()
            self.assertEqual(await main.start_transfer([name], os.path.dirname(copy), "copy"), "")
            job, task = main.state.transfer, main.state.transfer_task
            go_on.set()
            self.assertEqual(await first, "transfer_busy")
            self.assertIs(main.state.transfer, job)
            await task
            self.assertEqual((job["done"], job["failed"], main.state.prefs["transfer_dir"]), (1, 0, os.path.dirname(copy)))
            self.assertEqual(await main.start_transfer([name], elsewhere, "move"), "")
            await main.state.transfer_task
        with unittest.mock.patch.multiple(main, check_output_dir=look, save_prefs=lambda: None):
            asyncio.run(scenario())
        self.assertEqual([os.path.exists(each) for each in (path, copy, os.path.join(elsewhere, name))], [False, True, True])

    def test_a_copy_cancelled_as_it_begins_ends(self):
        """Before there is a process to end: it does not go on to the file's end."""
        name, path, copy = self.on_a_card()
        os.unlink(copy)
        user = main.as_user

        def as_user(command):
            if command[0] != "dd":
                return user(command)
            main.state.transfer["cancel"] = True
            return ["sh", "-c", 'exec 1>&- 2>&-; exec sleep 20']

        async def begin():
            self.assertEqual(await main.start_transfer([name], os.path.dirname(copy), "copy"), "")
            await asyncio.wait_for(main.state.transfer_task, 5)
            return main.transfer_view()
        with unittest.mock.patch.object(main, "as_user", as_user):
            view = asyncio.run(begin())
        self.assertEqual((view["running"], view["done"], view["cancelled"]), (False, 0, True))
        self.assertEqual((os.listdir(os.path.dirname(copy)), os.path.exists(path)), ([], True))

    def test_what_does_not_reach_the_drive_is_no_copy(self):
        """Pulled out as the last of it is written: a move leaves the recording where it is."""
        name, path, copy = self.on_a_card()
        folder, running, pulled = os.path.dirname(copy), main.run_user, []
        os.unlink(copy)

        async def run_user(command, *args, **kwargs):
            if command[0] != "sync":
                return await running(command, *args, **kwargs)
            self.assertEqual((command[-1], os.listdir(folder)), (folder, [name]))
            if pulled:
                os.unlink(copy)
            return 1, "sync: error syncing: Input/output error"

        async def move(mode):
            self.assertEqual(await main.start_transfer([name], folder, mode), "")
            await main.state.transfer_task
            return main.transfer_view()
        with unittest.mock.patch.multiple(main, run_user=run_user, same_device=lambda *_: False):
            for pulled, mode in (([], "move"), ([1], "move"), ([], "copy")):
                with self.subTest(mode, pulled=bool(pulled)), self.assertLogs(main.log, "ERROR") as logs:
                    view = asyncio.run(move(mode))
                    self.assertEqual((view["done"], view["failed"], view["error"]), (0, 1, "transfer_failed"))
                    self.assertIn("Input/output error", logs.output[0])
                    self.assertTrue(os.path.exists(path))
                    self.assertEqual(os.listdir(folder), [])  # nothing that looks like a copy

    def test_drive_choices(self):
        """Mounted microSD cards and USB drives under /run/media, and where each picker starts."""
        temp = tempfile.TemporaryDirectory()
        saved = main.MOUNTS_FILE, main.MEDIA_ROOTS, main.USER_HOME
        media = os.path.join(temp.name, "media") + "/"
        card, usb, home = media + "deck/My Card", media + "deck/USB", os.path.join(temp.name, "home")
        for folder in (card + "/Clips", usb, home + "/Videos"):
            os.makedirs(folder)
        main.MOUNTS_FILE = os.path.join(temp.name, "mounts")
        main.MEDIA_ROOTS = (media,)
        main.USER_HOME = home
        with open(main.MOUNTS_FILE, "w", encoding="utf-8") as handle:
            handle.write("/dev/nvme0n1p8 /home ext4 rw 0 0\n"
                         f"/dev/sda1 {usb} exfat rw 0 0\n"
                         f"/dev/mmcblk0p1 {card.replace(' ', chr(92) + '040')} ext4 rw 0 0\n"
                         f"/dev/sdb1 {media}deck/Gone vfat rw 0 0\n")
        try:
            found = main.drive_choices(card + "/Clips")
            self.assertEqual([(d["name"], d["kind"], d["start"]) for d in found["drives"]],
                             [("My Card", "sd", card + "/Clips"), ("USB", "usb", usb)])
            self.assertTrue(all(d["free"] > 0 for d in found["drives"]))
            self.assertEqual(found["internal"]["start"], home)
            self.assertEqual(main.drive_choices(home + "/Videos")["internal"]["start"], home + "/Videos")
            self.assertEqual(main.drive_choices("")["drives"][0]["start"], card)
            main.MOUNTS_FILE = os.path.join(temp.name, "none")
            self.assertEqual(main.drive_choices(home)["drives"], [])
        finally:
            main.MOUNTS_FILE, main.MEDIA_ROOTS, main.USER_HOME = saved
            temp.cleanup()

    def test_mount_unmounted_drive(self):
        """Cards and USB drives SteamOS left unmounted (exFAT and the like) are offered and mounted."""
        devices = [
            {"path": "/dev/mmcblk0", "name": "mmcblk0", "fstype": None, "hotplug": True, "mountpoint": None},
            {"path": "/dev/mmcblk0p1", "name": "mmcblk0p1", "label": "CARD", "fstype": "exfat", "size": 64,
             "hotplug": True, "mountpoint": None},
            {"path": "/dev/sda1", "name": "sda1", "label": None, "fstype": "vfat", "size": "8", "hotplug": "1",
             "mountpoint": None, "uuid": "1A2B-3C4D"},
            {"path": "/dev/sdb1", "name": "sdb1", "fstype": "ext4", "hotplug": True, "mountpoint": "/run/media/deck/X"},
            {"path": "/dev/sdc1", "name": "sdc1", "fstype": "swap", "hotplug": True, "mountpoint": None},
            {"path": "/dev/nvme0n1p8", "name": "nvme0n1p8", "fstype": "ext4", "hotplug": False, "mountpoint": None},
        ]
        self.assertEqual(main.unmounted_drives(devices), [
            {"device": "/dev/mmcblk0p1", "name": "CARD", "kind": "sd", "size": 64, "fstype": "exfat", "uuid": ""},
            {"device": "/dev/sda1", "name": "sda1", "kind": "usb", "size": 8, "fstype": "vfat", "uuid": "1A2B-3C4D"},
        ])
        # The save folder's drive, by the label or (without one) the UUID udisks names its mount after.
        offered = main.unmounted_drives(devices)
        self.assertEqual(main.drive_for_folder("/run/media/deck/CARD/Videos", offered)["device"], "/dev/mmcblk0p1")
        self.assertEqual(main.drive_for_folder("/run/media/CARD", offered)["device"], "/dev/mmcblk0p1")
        self.assertEqual(main.drive_for_folder("/run/media/deck/1A2B-3C4D", offered)["device"], "/dev/sda1")
        self.assertIsNone(main.drive_for_folder("/run/media/deck/OTHER/Videos", offered))
        self.assertIsNone(main.drive_for_folder("/home/deck/CARD", offered))
        self.assertEqual(main.drive_choices("", main.unmounted_drives(devices[:2]))["unmounted"][0]["name"], "CARD")
        temp = tempfile.TemporaryDirectory()
        saved = main.block_devices, main.udisks_mount
        asked = []

        async def listed():
            return devices

        async def mounted(name, user):
            asked.append((name, user))
            return temp.name

        main.block_devices, main.udisks_mount = listed, mounted
        try:
            self.assertEqual(asyncio.run(main.mount_drive("/dev/sda1")), temp.name)
            self.assertEqual(asked[0][0], "sda1")
            asked.clear()
            # Only what was offered: not a mounted, internal or made-up device.
            for device in ("/dev/sdb1", "/dev/nvme0n1p8", "/dev/sda1; rm", ""):
                self.assertEqual(asyncio.run(main.mount_drive(device)), "")
            self.assertEqual(asked, [])
            # A save folder on a drive left unmounted is mounted before recording there.
            saved_roots = main.MEDIA_ROOTS
            main.MEDIA_ROOTS = (temp.name + "/",)
            try:
                folder = os.path.join(temp.name, "deck", "CARD", "Videos")

                async def mounted_card(name, user):
                    asked.append((name, user))
                    os.makedirs(folder)
                    return os.path.join(temp.name, "deck", "CARD")

                main.udisks_mount = mounted_card
                self.assertTrue(asyncio.run(main.mount_save_folder(folder)))
                self.assertEqual(asked[0][0], "mmcblk0p1")
                self.assertFalse(asyncio.run(main.mount_save_folder(os.path.join(temp.name, "deck", "GONE"))))
            finally:
                main.MEDIA_ROOTS = saved_roots
        finally:
            main.block_devices, main.udisks_mount = saved
            temp.cleanup()

    def test_drive_removal(self):
        """Safely Remove unmounts every partition of a card or USB drive, and cuts
        only a USB drive's own power; a busy drive is left mounted."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        media = os.path.join(temp.name, "media") + "/"
        blocks = os.path.join(temp.name, "class")
        usb, reader = os.path.join(temp.name, "usb/2-1:1.0"), os.path.join(temp.name, "usb/3-1:1.0")
        os.makedirs(blocks)
        for disk, parts, holder in (("sda", ("sda1", "sda2"), usb), ("sdb", ("sdb1",), reader), ("sdc", (), reader),
                                    ("mmcblk0", ("mmcblk0p1",), os.path.join(temp.name, "mmc")),
                                    ("nvme0n1", ("nvme0n1p8",), os.path.join(temp.name, "pci"))):
            folder = os.path.join(holder, disk)
            os.makedirs(folder)
            os.symlink(folder, os.path.join(blocks, disk))
            with open(os.path.join(folder, "diskseq"), "w", encoding="ascii") as handle:
                handle.write("7\n")
            for part in parts:
                os.makedirs(os.path.join(folder, part))
                open(os.path.join(folder, part, "partition"), "w", encoding="ascii").close()
                os.symlink(os.path.join(folder, part), os.path.join(blocks, part))
        mounts = os.path.join(temp.name, "mounts")
        table = {"sda1": "deck/MY STICK", "sda2": "deck/TWO", "sdb1": "deck/READER", "mmcblk0p1": "deck/CARD",
                 "nvme0n1p8": "deck/INTERNAL"}

        def write_mounts():
            with open(mounts, "w", encoding="utf-8") as handle:
                for name, path in table.items():
                    os.makedirs(media + path, exist_ok=True)
                    escaped = (media + path).replace(" ", "\\040")
                    handle.write(f"/dev/{name} {escaped} exfat rw 0 0\n")
                handle.write("/dev/sda1 /home exfat rw 0 0\n")

        write_mounts()
        os.makedirs(media + "deck/CARD/SteamLibrary/steamapps")
        kinds = {"sda": {"MediaCompatibility": [], "SiblingId": usb}, "sdb": {"MediaCompatibility": [], "SiblingId": reader},
                 "mmcblk0": {"MediaCompatibility": ["flash_sd"], "SiblingId": "", "ConnectionBus": "sdio"}}
        asked, busy = [], {}

        async def udisks_call(*args, timeout=30):
            if args[0] == "get-property":
                return {"type": "o", "data": "/drives/" + os.path.basename(args[2])}, ""
            name, method = os.path.basename(args[2]), args[4]
            if method == "GetAll":
                drive = {"CanPowerOff": True, "ConnectionBus": "usb", **kinds[name]}
                return {"data": [{key: {"data": value} for key, value in drive.items()}]}, ""
            asked.append((method, name))
            if method == "Unmount":
                if busy.get(name):
                    busy[name] -= 1
                    return None, f"Call failed: Error unmounting /dev/{name}: target is busy"
                shutil.rmtree(media + table.pop(name))
                write_mounts()
            return {}, ""

        async def block_devices():
            return [{"path": "/dev/mmcblk0p1", "name": "mmcblk0p1", "label": "CARD", "fstype": "exfat", "hotplug": True,
                     "mountpoint": None}]

        for name, value in (("MEDIA_ROOTS", (media,)), ("BLOCK_CLASS", blocks), ("MOUNTS_FILE", mounts), ("UNMOUNT_RETRY_SEC", 0),
                            ("udisks_call", udisks_call), ("block_devices", block_devices), ("state", main.State())):
            self.addCleanup(setattr, main, name, getattr(main, name))
            setattr(main, name, value)
        shown = [(drive["disk"], drive["kind"], drive["name"], drive["games"]) for drive in main.removable_drives()]
        self.assertEqual(shown, [("mmcblk0", "sd", "CARD", True), ("sda", "usb", "MY STICK, TWO", False), ("sdb", "usb", "READER", False)])

        async def scenario():
            # Not while a recording, its saving or a copy may be using it.
            main.state.status = "saving"
            self.assertEqual(await main.remove_drive("sda"), "recording")
            main.state.status, main.state.transfer = "idle", {"running": True}
            self.assertEqual(await main.remove_drive("sda"), "transfer")
            main.state.transfer = None
            # Nor what was not offered.
            for disk in ("nvme0n1", "sdc", "sda; rm", "", None):
                self.assertEqual(await main.remove_drive(disk), "gone")
            self.assertEqual(asked, [])
            # A file open for a moment is waited for, one kept open is not.
            busy["sda1"] = main.UNMOUNT_TRIES
            self.assertEqual(await main.remove_drive("sda"), "busy")
            self.assertEqual(asked, [("Unmount", "sda1")] * main.UNMOUNT_TRIES)
            self.assertIn("sda1", table)
            self.assertIsNone(main.state.removed)
            asked.clear()
            busy["sda1"] = 1
            self.assertEqual(await main.remove_drive("sda"), "")
            self.assertEqual(asked, [("Unmount", "sda1")] * 2 + [("Unmount", "sda2"), ("PowerOff", "sda")])
            asked.clear()
            # A reader of several cards keeps its power, and so does the Deck's own slot.
            self.assertEqual(await main.remove_drive("sdb"), "")
            self.assertEqual(await main.remove_drive("mmcblk0"), "")
            self.assertEqual(asked, [("Unmount", "sdb1"), ("Unmount", "mmcblk0p1")])
            self.assertEqual(main.removable_drives(), [])

            # The card is still in: opening the list leaves it so, what needs it does not,
            # and neither does one plugged in anew.
            mounted = []

            async def mount_save_folder(folder):
                mounted.append(folder)
                return False

            self.addCleanup(setattr, main, "mount_save_folder", main.mount_save_folder)
            main.mount_save_folder = mount_save_folder
            main.state.prefs["output_dir"] = media + "deck/CARD"
            await main.ensure_save_folder(asked=False)
            self.assertEqual(mounted, [])
            await main.ensure_save_folder()
            self.assertEqual(len(mounted), 1)
            with open(os.path.join(blocks, "mmcblk0", "diskseq"), "w", encoding="ascii") as handle:
                handle.write("8\n")
            await main.ensure_save_folder(asked=False)
            self.assertEqual(len(mounted), 2)

        asyncio.run(scenario())

    def test_mount_point_opened_only_when_safe(self):
        """chmod 777 (as root) only on a real mount point in a folder of root's
        under MEDIA_ROOTS; never through a link or under a folder others can write."""
        temp = tempfile.TemporaryDirectory()
        saved = main.MEDIA_ROOTS, set(main.TRUSTED_UIDS), main.is_mount_point
        media = os.path.join(temp.name, "media")
        parent = os.path.join(media, "deck")
        card, target = os.path.join(parent, "CARD"), os.path.join(temp.name, "target")
        for folder in (card, target):
            os.makedirs(folder, mode=0o755)
        os.chmod(temp.name, 0o755)
        os.symlink(target, os.path.join(parent, "LINK"))
        main.MEDIA_ROOTS = (media + "/",)
        main.TRUSTED_UIDS.add(os.getuid())

        def mode(path):
            return stat.S_IMODE(os.stat(path).st_mode)

        try:
            # Not a mount (the same file system as its folder).
            self.assertFalse(main.open_up_mount_point(card))
            main.is_mount_point = lambda info, parent_info: True
            self.assertFalse(main.open_up_mount_point(os.path.join(parent, "LINK")))
            self.assertFalse(main.open_up_mount_point(target))
            os.chmod(parent, 0o777)
            self.assertFalse(main.open_up_mount_point(card))
            os.chmod(parent, 0o755)
            self.assertEqual((mode(card), mode(target)), (0o755, 0o755))
            self.assertTrue(main.open_up_mount_point(card))
            self.assertEqual((mode(card), mode(target)), (0o777, 0o755))
        finally:
            main.MEDIA_ROOTS, trusted, main.is_mount_point = saved
            main.TRUSTED_UIDS.clear()
            main.TRUSTED_UIDS.update(trusted)
            temp.cleanup()

    def test_fat32_refuses_files_over_4_gib(self):
        """FAT32 holds no file of 4 GiB: copies of larger ones do not start, and the save folder says so."""
        temp = tempfile.TemporaryDirectory()
        saved = (main.OUTPUT_DIR, main.SETTINGS_DIR, main.MOUNTS_FILE, main.FAT_FILE_LIMIT, main.same_device)
        main.OUTPUT_DIR = os.path.join(temp.name, "videos")
        main.SETTINGS_DIR = os.path.join(temp.name, "settings")
        fat, exfat = os.path.join(temp.name, "fat"), os.path.join(temp.name, "fat", "exfat")
        for folder in (main.OUTPUT_DIR, exfat):
            os.makedirs(folder)
        main.MOUNTS_FILE = os.path.join(temp.name, "mounts")
        with open(main.MOUNTS_FILE, "w", encoding="utf-8") as handle:
            handle.write(f"/dev/nvme0n1p8 / ext4 rw 0 0\n/dev/sda1 {fat} vfat rw 0 0\n/dev/sdb1 {exfat} exfat rw 0 0\n")
        main.state = main.State()
        name = "Recording_20261206-130000_kms.mp4"
        with open(os.path.join(main.OUTPUT_DIR, name), "wb") as handle:
            handle.write(b"x" * 2000)
        # Sizes stand in for 4 GiB: the limit is lowered, not the file made.
        main.FAT_FILE_LIMIT = 1000
        try:
            self.assertEqual(main.folder_fstype(os.path.join(fat, "Clips")), "vfat")
            self.assertEqual(main.folder_fstype(exfat), "exfat")
            self.assertEqual(main.folder_fstype(main.OUTPUT_DIR), "ext4")
            # The card is another drive than the save folder (here both are in /tmp).
            main.same_device = lambda _path, _folder: False
            for mode in ("copy", "move"):
                self.assertEqual(asyncio.run(main.check_transfer([name], fat, mode)), "transfer_too_large")
            self.assertEqual(len(asyncio.run(main.check_transfer([name], exfat, "copy"))), 1)
            # A move within the FAT drive is a rename: nothing is written.
            main.same_device = lambda _path, _folder: True
            self.assertEqual(len(asyncio.run(main.check_transfer([name], fat, "move"))), 1)
            self.assertFalse(main.snapshot()["output_fat32"])
            main.state.prefs["output_dir"] = fat
            self.assertTrue(main.snapshot()["output_fat32"])
        finally:
            (main.OUTPUT_DIR, main.SETTINGS_DIR, main.MOUNTS_FILE, main.FAT_FILE_LIMIT, main.same_device) = saved
            temp.cleanup()

    def test_latest_recording(self):
        """The newest recording in the save folder, how many there are and their size,
        looked up only when asked to or as the folder comes and goes."""
        temp = tempfile.TemporaryDirectory()
        output = main.OUTPUT_DIR
        main.OUTPUT_DIR = temp.name
        main.state = main.State()
        try:
            self.assertEqual(main.survey_recordings(temp.name), ("", 0, 0))
            self.assertEqual(main.survey_recordings(os.path.join(temp.name, "missing")), ("", 0, 0))
            paths = [os.path.join(temp.name, name) for name in
                     ("Recording_20261119-120000_pw.mp4", "Recording_20261119-120100_kms.mp4", "other.mp4")]
            for n, path in enumerate(paths):
                with open(path, "wb") as handle:
                    handle.write(bytes(100 * (n + 1)))
                os.utime(path, (1000 + n, 1000 + n))

            def told():
                return tuple(main.snapshot()[key] for key in ("latest_file", "recordings", "recordings_bytes"))

            # other.mp4 is newest but not a recording.
            self.assertEqual(main.survey_recordings(temp.name), (paths[1], 2, 300))
            # A poll does not look at the folder; a refresh does.
            self.assertEqual(told(), ("", 0, 0))
            main.refresh_latest()
            self.assertEqual(told(), (paths[1], 2, 300))
            os.remove(paths[1])
            self.assertEqual(told(), (paths[1], 2, 300))
            main.refresh_latest()
            self.assertEqual(told(), (paths[0], 1, 100))
            # From a list already read: its first item, or none for an empty list.
            main.refresh_latest([])
            self.assertEqual(told(), ("", 0, 0))
            main.refresh_latest(main.list_recordings())
            self.assertEqual(told(), (paths[0], 1, 100))
            # Its drive taken out: nothing is there, until it is back.
            main.state.output_present = True
            away = temp.name + "-away"
            os.rename(temp.name, away)
            try:
                main.notice_save_folder_back()
                self.assertEqual(told(), ("", 0, 0))
            finally:
                os.rename(away, temp.name)
            with unittest.mock.patch.object(main.asyncio, "create_task", lambda task: task.close()):
                main.notice_save_folder_back()
            self.assertEqual(told(), (paths[0], 1, 100))
        finally:
            main.OUTPUT_DIR = output
            temp.cleanup()

    def test_thumbnails_are_kept_for_each_save_folder(self):
        """Changing the save folder, or the card in one, keeps the thumbnails of both;
        those of a place long unused go, and of too many."""
        temp = tempfile.TemporaryDirectory()
        names = ("OUTPUT_DIR", "THUMB_DIR", "MOUNTS_FILE", "DISKS_DIR")
        saved = [getattr(main, name) for name in names]
        real = os.path.realpath(temp.name)
        main.OUTPUT_DIR, main.THUMB_DIR, main.MOUNTS_FILE, main.DISKS_DIR = (
            os.path.join(real, name) for name in ("videos", "thumbnails", "mounts", "disks"))
        card = os.path.join(real, "media", "CARD")
        folder = os.path.join(card, "Recordings")
        for path in (main.OUTPUT_DIR, main.DISKS_DIR, folder):
            os.makedirs(path)
        for uuid, device in (("0A1B-2C3D", "sdz1"), ("1234-ABCD", "sdy1")):
            os.symlink(f"/dev/{device}", os.path.join(main.DISKS_DIR, uuid))
        name = "Recording_20261215-120000_kms.mp4"
        for path in (main.OUTPUT_DIR, folder):
            with open(os.path.join(path, name), "wb") as handle:
                handle.write(bytes(10))

        def mounted(device, at=card):
            with open(main.MOUNTS_FILE, "w", encoding="utf-8") as handle:
                handle.write(f"/dev/nvme0n1p8 / ext4 rw 0 0\n/dev/{device} {at} exfat rw 0 0\n")

        def listed(where, given=(name,)):
            main.state.prefs["output_dir"] = where
            main.prune_thumbnails(list(given))

        def made(where):
            jpeg, _ = main.thumb_paths(os.path.join(where, name))
            os.makedirs(os.path.dirname(jpeg), exist_ok=True)
            open(jpeg, "w").close()
            return jpeg

        main.state = main.State()
        try:
            mounted("sdz1")
            internal, first = made(main.OUTPUT_DIR), made(folder)
            self.assertEqual(os.path.dirname(internal), main.THUMB_DIR)
            self.assertEqual(os.path.dirname(os.path.dirname(first)), main.THUMB_DIR)
            mounted("sdy1")  # another card of the same name
            second = made(folder)
            self.assertEqual(len({internal, first, second}), 3)
            listed(folder)
            listed("")
            self.assertTrue(all(map(os.path.exists, (internal, first, second))))
            # Only the open one's are dropped with their recordings.
            listed(folder, [])
            self.assertEqual([os.path.exists(path) for path in (internal, first, second)], [True, True, False])
            # The first card again, mounted elsewhere: its own.
            elsewhere = card + "1"
            os.rename(card, elsewhere)
            mounted("sdz1", elsewhere)
            self.assertEqual(main.thumb_paths(os.path.join(elsewhere, "Recordings", name))[0], first)
            # Long unused: kept while it is the one open, as that is a use.
            long_ago = time.time() - (main.THUMB_PLACE_DAYS + 1) * 86400
            os.utime(os.path.dirname(first), (long_ago, long_ago))
            listed(os.path.join(elsewhere, "Recordings"))
            self.assertTrue(os.path.exists(first))
            os.utime(os.path.dirname(first), (long_ago, long_ago))
            listed("")
            self.assertFalse(os.path.exists(os.path.dirname(first)))
            # And no more than the places used last; nothing else there is touched.
            shutil.rmtree(os.path.dirname(second))
            os.makedirs(os.path.join(main.THUMB_DIR, "other"))
            for n in range(main.THUMB_PLACES + 2):
                place = os.path.join(main.THUMB_DIR, f"{n:016x}")
                os.makedirs(place)
                os.utime(place, (time.time() - n * 60,) * 2)
            listed("")
            self.assertEqual(sorted(os.listdir(main.THUMB_DIR)), sorted(
                [f"{n:016x}" for n in range(main.THUMB_PLACES)] + ["other", os.path.basename(internal)]))
        finally:
            for key, value in zip(names, saved):
                setattr(main, key, value)
            temp.cleanup()

    def test_steam_bitrate_table(self):
        self.assertEqual(main.bitrate_for("preset_low", 800), 3750)
        self.assertEqual(main.bitrate_for("preset_default", 720), 7500)
        self.assertEqual(main.bitrate_for("preset_medium", 1080), 9000)
        self.assertEqual(main.bitrate_for("preset_ultra", 1440), 32000)
        self.assertEqual(main.bitrate_for("preset_ultra", 2160), 50000)
        self.assertEqual(main.bitrate_for("unknown", 800), 7500)

    def test_recording_size(self):
        """Steam's maximum height: the shape kept, even numbers, never larger than the screen."""
        deck, full, wide = (1280, 800), (1920, 1080), (3440, 1440)
        for screen, limit, want in ((deck, 0, deck), (deck, 1080, deck), (deck, 800, deck), (deck, 720, (1152, 720)),
                                    (deck, 480, (768, 480)), (full, 800, (1422, 800)), (full, 480, (854, 480)),
                                    ((1920, 1200), 1080, (1728, 1080)), (wide, 1080, (2580, 1080)),
                                    ((3840, 2160), 1440, (2560, 1440)), ((1366, 768), 720, (1280, 720))):
            self.assertEqual(main.recording_size(screen, limit), want, (screen, limit))

    def test_max_height_is_kept(self):
        with tempfile.TemporaryDirectory() as folder, \
                unittest.mock.patch.object(main, "PREFS_FILE", os.path.join(folder, "prefs.json")):
            main.state = main.State()
            plugin = main.Plugin()
            self.assertEqual(main.snapshot()["prefs"]["max_height"], 0)
            for value, kept in ((1080, 1080), (900, 1080), (False, 1080), ("720", 1080), (720, 720)):
                self.assertEqual(asyncio.run(plugin.set_max_height(value))["prefs"]["max_height"], kept)
            main.state.status = "recording"
            self.assertEqual(asyncio.run(plugin.set_max_height(0))["prefs"]["max_height"], 720)
            main.state = main.State()
            main.load_prefs()
            self.assertEqual(main.state.prefs["max_height"], 720)
            with open(main.PREFS_FILE, "w", encoding="utf-8") as handle:
                json.dump({"max_height": 999}, handle)
            main.state = main.State()
            main.load_prefs()
            self.assertEqual(main.state.prefs["max_height"], 0)
            # The bit rate goes by the video's height.
            main.state.prefs.update(max_height=1080, quality="preset_ultra")
            self.assertEqual(main.limit_size((3840, 2160)), ((1920, 1080), 24000))
            self.assertEqual(main.state.scaled_to, (1920, 1080))
            self.assertEqual(main.limit_size((1280, 800)), ((1280, 800), 12000))
            self.assertIsNone(main.state.scaled_to)

    def test_pq_shader_white_level(self):
        temp = tempfile.TemporaryDirectory()
        try:
            write_pq_shader(202.64, temp.name)
            with open(os.path.join(temp.name, main.SHADER_NAME)) as file:
                text = file.read()
            self.assertIn("const float white_nits = 202.6;", text)
            self.assertNotIn("480.0;", text)
        finally:
            temp.cleanup()

    def test_original_colors_on_external_hdr(self):
        # Colorimetric vibrancy only: no mura, nothing from the internal panel's label set.
        self.assertEqual(main.original_color_props(True), {main.GAMUT_WIDENESS_PROP: "0"})

    def test_sdr_gamut_matrix(self):
        """BT.2020 to the display's RGB: for BT.709 primaries, the standard matrix."""
        matrix = main.sdr_gamut_matrix(main.SRGB_PRIMARIES, main.D65_WHITE)
        expected = ((1.6605, -0.5876, -0.0728), (-0.1246, 1.1329, -0.0083), (-0.0182, -0.1006, 1.1187))
        for row, want in zip(matrix, expected):
            for value, number in zip(row, want):
                self.assertAlmostEqual(value, number, places=3)
        edid = narrow_edid()
        self.assertEqual(main.edid_white(edid), (round(0.3127 * 1024) / 1024, round(0.3290 * 1024) / 1024))
        self.assertAlmostEqual(main.edid_primaries(edid)[1][1], 0.580, places=2)
        self.assertIsNone(main.edid_white(bytes(128)))
        # Nothing to calculate with: a white or a color without light, or all on one line.
        for places, value in (((26, 34), 0), ((25, 28), 0), ((26, 32), 0), (range(25, 33), 0x55)):
            broken = bytearray(edid)
            for place in places:
                broken[place] = value
            with self.subTest(places):
                of = main.edid_primaries(bytes(broken)), main.edid_white(bytes(broken))
                self.assertIn(None, of)
                if None not in of:
                    main.sdr_gamut_matrix(*of)

    def test_narrow_sdr_colorimetry(self):
        """Only a narrow display whose colorimetry is its EDID's, with a gamescope
        that keeps saturated SDR colors on its primaries."""
        temp = tempfile.TemporaryDirectory()
        saved = main.lit_display_edid, main.gamescope_version
        try:
            main.gamescope_version = lambda: (3, 16, 30, 2)
            main.lit_display_edid = lambda: narrow_edid()
            primaries, white = main.narrow_sdr_colorimetry((temp.name,))
            self.assertAlmostEqual(primaries[0][0], 0.585, places=2)
            self.assertAlmostEqual(white[0], 0.3127, places=2)
            main.gamescope_version = lambda: (3, 16, 30, 1)
            self.assertIsNone(main.narrow_sdr_colorimetry((temp.name,)))
            main.gamescope_version = lambda: (3, 16, 31)
            self.assertIsNotNone(main.narrow_sdr_colorimetry((temp.name,)))
            main.lit_display_edid = lambda: narrow_edid(red=(0.68, 0.31))
            self.assertIsNone(main.narrow_sdr_colorimetry((temp.name,)))
            main.lit_display_edid = lambda: None
            self.assertIsNone(main.narrow_sdr_colorimetry((temp.name,)))
        finally:
            main.lit_display_edid, main.gamescope_version = saved
            temp.cleanup()

    def test_pq_shader_gamut(self):
        self.assertIn("const mat3 gamut = mat3(1.0);", main.pq_shader(203))
        matrix = ((1.0, 0.25, 0.0), (0.0, 1.0, 0.5), (0.0, 0.0, 1.0))
        text = main.pq_shader(203, gamut=matrix)
        # Columns, as GLSL's mat3 takes them.
        self.assertIn("const mat3 gamut = mat3(1.000000, 0.000000, 0.000000, 0.250000, 1.000000, 0.000000, "
                      "0.000000, 0.500000, 1.000000);", text)

    def test_deck_shader_gamut(self):
        """Deck OLED's buffer holds its panel's RGB: the matrix to BT.709 keeps white
        (its EDID white is within 0.0002 of D65), and is none for a BT.709 panel."""
        oled = ((0.6797, 0.3193), (0.2373, 0.7227), (0.1377, 0.0498))
        matrix = main.panel_gamut_matrix(oled, (0.3125, 0.3291))
        for row, want in zip(matrix, ((1.3823, -0.3394, -0.0458), (-0.0483, 1.0572, -0.0081),
                                      (-0.0212, -0.0862, 1.1073))):
            self.assertAlmostEqual(sum(row), 1.0, delta=0.005)
            for value, number in zip(row, want):
                self.assertAlmostEqual(value, number, places=3)
        for i, row in enumerate(main.panel_gamut_matrix(main.SRGB_PRIMARIES, main.D65_WHITE)):
            for j, value in enumerate(row):
                self.assertAlmostEqual(value, float(i == j), places=6)
        self.assertIn("const mat3 gamut = mat3(1.0);", main.deck_shader(1000, 304.5))
        text = main.deck_shader(1000, 304.5, gamut=((1.0, 0.25, 0.0), (0.0, 1.0, 0.5), (0.0, 0.0, 1.0)))
        self.assertIn("const mat3 gamut = mat3(1.000000, 0.000000, 0.000000, 0.250000, 1.000000, 0.000000, "
                      "0.000000, 0.500000, 1.000000);", text)

    def test_sdr_lut_top(self):
        knee, slope = main.sdr_lut_top(202.64)
        self.assertEqual(knee, 9 / 16)
        self.assertAlmostEqual(slope, 0.288, places=3)
        self.assertEqual(main.sdr_lut_top(100)[0], 0.5)
        self.assertAlmostEqual(main.sdr_lut_top(180)[1], main.SDR_LUT_MIN_SLOPE)
        self.assertIsNone(main.sdr_lut_top(10000))
        self.assertIn("const float lut_knee = 1.0;", main.pq_shader(203))
        text = main.pq_shader(203, lut_top=(0.5625, 0.25))
        self.assertIn("const float lut_knee = 0.562500;", text)
        self.assertIn("const float lut_slope = 0.250000;", text)

    def test_display_hdr_peak_from_edid(self):
        self.assertAlmostEqual(main.edid_hdr_peak(hdr_edid(139)), 1015.2, places=1)
        self.assertIsNone(main.edid_hdr_peak(hdr_edid(139, eotfs=0b011)))
        self.assertIsNone(main.edid_hdr_peak(bytes(128)))
        # A data block said to be longer than the EDID is.
        block = bytearray(128)
        block[0], block[2] = 0x02, 127
        for at, length in ((4, 31), (36, 31), (68, 31), (100, 25), (126, 31)):
            block[at] = 7 << 5 | length
        block[127] = 6
        self.assertIsNone(main.edid_hdr_peak(bytes(128) + bytes(block)))
        self.assertEqual(main.round_peak(1015.2), 1000)
        self.assertEqual(main.round_peak(603.7), 600)
        self.assertEqual(main.round_peak(746.0), 750)
        self.assertEqual(main.round_peak(1450.0), 1450)

    def test_kept_highlights_roll_off_earlier(self):
        """Each shader of an HDR game's, from its own picture or the screen's, and of no other."""
        def knees(paper_white):
            main.state = main.State()
            main.state.prefs["hdr_paper_white"] = paper_white
            texts = [main.game_hdr_shader()] + [asyncio.run(main.hdr_shader(mode)) for mode in ("external", "deck", "external_sdr")]
            return [re.findall(r"const float knee_nits = ([0-9.]+);", text) for text in texts]

        async def no_prop(name):
            return None

        with unittest.mock.patch.object(main, "read_root_prop", no_prop), \
                unittest.mock.patch.object(main, "panel_colorimetry", lambda: None), \
                unittest.mock.patch.object(main, "narrow_sdr_colorimetry", lambda: None):
            self.assertEqual(knees(203), [["10000.0"]] * 4)
            self.assertEqual(knees(300), [["203.0"]] * 3 + [["10000.0"]])
        # A screenshot's own, whatever the recordings' is.
        for recordings, own, white, knee in ((300, 203, 304.5, 10000), (203, 300, 450, 203)):
            main.state.prefs["hdr_paper_white"] = recordings
            text = main.game_hdr_shader(own)
            self.assertIn(f"const float white_nits = {white:.1f};", text)
            self.assertIn(f"const float knee_nits = {knee:.1f};", text)

    def test_hdr_brightness_settings(self):
        self.assertEqual(main.hdr_white_nits(1000, 203), 304.5)
        # Never above the peak: with nothing left to roll off, the peak is white.
        self.assertEqual(main.hdr_white_nits(400, 400), 400)
        self.assertEqual(main.PAPER_WHITES, [203, 300])
        self.assertEqual(main.DEFAULT_PAPER_WHITE, 203)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        write_deck_shader(600, 304.5, temp.name)
        with open(os.path.join(temp.name, main.DECK_SHADER_NAME)) as file:
            text = file.read()
        self.assertIn("const float peak_nits = 600.0;", text)
        self.assertIn("const float white_nits = 304.5;", text)
        self.assertIn("const float panel_nits = 1000.0;", text)
        write_deck_shader(600, 304.5, temp.name, panel_nits=687.448)
        with open(os.path.join(temp.name, main.DECK_SHADER_NAME)) as file:
            self.assertIn("const float panel_nits = 687.4;", file.read())
        # Saved values are checked on load like the other settings.
        settings, prefs_file, state = main.SETTINGS_DIR, main.PREFS_FILE, main.state
        try:
            main.SETTINGS_DIR = temp.name
            main.PREFS_FILE = os.path.join(temp.name, "prefs.json")
            main.state = main.State()
            # None follows the display's peak; a value needs the top it was chosen under.
            for saved, peak, paper in (({"hdr_peak": 800, "hdr_peak_top": 1000, "hdr_paper_white": 203}, 800, 203),
                                       ({"hdr_peak": 800, "hdr_paper_white": 203}, None, 203),
                                       ({"hdr_peak": 805, "hdr_paper_white": 205}, None, 203),
                                       ({"hdr_peak": 20000, "hdr_paper_white": "x"}, None, 203),
                                       ({"hdr_paper_white": 300}, None, 300),
                                       # A slider value from a test build.
                                       ({"hdr_paper_white": 250}, None, 203),
                                       ({"hdr_peak": True}, None, 203)):
                main.state = main.State()
                with open(main.PREFS_FILE, "w") as file:
                    json.dump(saved, file)
                main.load_prefs()
                self.assertEqual((main.state.prefs["hdr_peak"], main.state.prefs["hdr_paper_white"]), (peak, paper), saved)
            plugin = main.Plugin()
            main.state = main.State()
            # Deck OLED's panel with gamescope's EDID (1000 nits).
            edid = os.path.join(temp.name, "edid.bin")
            with open(edid, "wb") as file:
                file.write(hdr_edid(139))
            originals = main.GAMESCOPE_EDID, main.external_display, main.DECK_PANEL
            main.GAMESCOPE_EDID, main.external_display, main.DECK_PANEL = edid, lambda: False, "oled"
            self.addCleanup(lambda: setattr(main, "GAMESCOPE_EDID", originals[0]))
            self.addCleanup(lambda: setattr(main, "external_display", originals[1]))
            self.addCleanup(lambda: setattr(main, "DECK_PANEL", originals[2]))
            self.assertEqual(main.hdr_peak(), 1000)
            asyncio.run(plugin.set_hdr_peak(734))
            self.assertEqual((main.state.prefs["hdr_peak"], main.state.prefs["hdr_peak_top"]), (730, 1000))
            self.assertEqual(main.hdr_peak(), 730)
            # The top itself follows the display.
            asyncio.run(plugin.set_hdr_peak(5000))
            self.assertEqual((main.state.prefs["hdr_peak"], main.hdr_peak()), (None, 1000))
            asyncio.run(plugin.set_hdr_peak(500))
            asyncio.run(plugin.set_hdr_paper_white(300))
            self.assertEqual(main.state.prefs["hdr_paper_white"], 300)
            asyncio.run(plugin.set_hdr_paper_white(250))
            self.assertEqual(main.state.prefs["hdr_paper_white"], 300)
            asyncio.run(plugin.set_hdr_paper_white(203))
            self.assertEqual(main.state.prefs["hdr_paper_white"], 203)
            snap = main.snapshot()
            self.assertEqual(snap["paper_whites"], main.PAPER_WHITES)
            self.assertEqual(snap["hdr_peak_range"], [400, 1000])
            self.assertTrue(snap["hdr_settings"])
            # An external 600-nit HDR monitor: the range ends there, and the 500 chosen
            # under a 1000-nit top goes back to following the top.
            with open(edid, "wb") as file:
                file.write(hdr_edid(115))
            os.utime(edid, ns=(1, 1))
            main.external_display = lambda: True
            snap = main.snapshot()
            self.assertEqual((snap["hdr_peak_range"], snap["hdr_peak"], snap["hdr_settings"]), ([400, 600], 600, True))
            self.assertIsNone(main.state.prefs["hdr_peak"])
            with open(main.PREFS_FILE) as file:
                self.assertIsNone(json.load(file)["hdr_peak"])
            # A monitor without PQ: no HDR, so the settings are not offered.
            with open(edid, "wb") as file:
                file.write(hdr_edid(115, eotfs=0b001))
            os.utime(edid, ns=(2, 2))
            self.assertFalse(main.snapshot()["hdr_settings"])
        finally:
            main.SETTINGS_DIR, main.PREFS_FILE, main.state = settings, prefs_file, state

    def test_external_display_detection(self):
        temp = tempfile.TemporaryDirectory()
        original = main.DRM_CLASS_DIR, main.DECK_PANEL
        try:
            def connector(name, enabled):
                os.makedirs(os.path.join(temp.name, name))
                with open(os.path.join(temp.name, name, "enabled"), "w") as file:
                    file.write(enabled + "\n")
            main.DRM_CLASS_DIR = temp.name
            main.DECK_PANEL = "oled"
            connector("card0-eDP-1", "enabled")
            connector("card0-DP-1", "disabled")
            connector("card0-Writeback-1", "enabled")
            self.assertEqual(main.hdr_mode(), "deck")
            main.DECK_PANEL = ""
            main.internal_hdr.cache_clear()
            # A panel gamescope says nothing about: the same, at the shader's 1000 nits.
            self.assertEqual(main.hdr_mode(), "deck")
            with open(os.path.join(temp.name, "card0-DP-1", "enabled"), "w") as file:
                file.write("enabled\n")
            self.assertEqual(main.hdr_mode(), "external")
        finally:
            main.DRM_CLASS_DIR, main.DECK_PANEL = original
            main.internal_hdr.cache_clear()
            temp.cleanup()

    def test_display_devices(self):
        """The KMS device and render node of the GPU whose output is lit, else the fixed ones."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        drm, dev = os.path.join(temp.name, "drm"), os.path.join(temp.name, "dev")
        os.makedirs(dev)
        saved = main.DRM_CLASS_DIR, main.DEV_DRI_DIR
        self.addCleanup(lambda: (setattr(main, "DRM_CLASS_DIR", saved[0]), setattr(main, "DEV_DRI_DIR", saved[1])))
        main.DRM_CLASS_DIR, main.DEV_DRI_DIR = drm, dev
        fixed = (main.KMS_DEVICE, main.VAAPI_DEVICE)

        def gpu(card, render, outputs):
            os.makedirs(os.path.join(drm, card, "device", "drm", render), exist_ok=True)
            for name, lit in outputs.items():
                os.makedirs(os.path.join(drm, f"{card}-{name}"), exist_ok=True)
                with open(os.path.join(drm, f"{card}-{name}", "enabled"), "w") as file:
                    file.write("enabled\n" if lit else "disabled\n")
            for node in (card, render):
                open(os.path.join(dev, node), "w").close()

        self.assertEqual(main.display_devices(), fixed)  # nothing to read
        gpu("card0", "renderD128", {"eDP-1": False, "Writeback-1": True})
        gpu("card1", "renderD129", {"DP-1": True})
        card1 = (os.path.join(dev, "card1"), os.path.join(dev, "renderD129"))
        self.assertEqual(main.display_devices(), card1)
        pw = main.pw_encode_cmd("v.mkv", 1280, 800, 1)
        self.assertEqual(pw[pw.index("-vaapi_device") + 1], card1[1])
        # Its render node missing: that one alone falls back.
        os.remove(os.path.join(dev, "renderD129"))
        self.assertEqual(main.display_devices(), (card1[0], main.VAAPI_DEVICE))
        # Its KMS device missing: both do.
        os.remove(os.path.join(dev, "card1"))
        self.assertEqual(main.display_devices(), fixed)

    def test_display_devices_unchanged_here(self):
        """On a one-GPU system like Steam Deck the commands keep the fixed paths."""
        if not os.path.exists(main.KMS_DEVICE) or len([n for n in os.listdir("/dev/dri") if n.startswith("card")]) != 1:
            self.skipTest("not a one-GPU system")
        self.assertEqual(main.display_devices(), (main.KMS_DEVICE, main.VAAPI_DEVICE))

    def test_internal_panel_eotf(self):
        """Other handhelds: gamescope's profile for the built-in panel says PQ or gamma 2.2
        (with its peak); without one, HDR in the EDID means PQ."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        scripts = os.path.join(temp.name, "scripts", "displays")
        os.makedirs(scripts)
        with open(os.path.join(scripts, "pq.lua"), "w") as file:
            file.write('''gamescope.config.known_displays.pq_panel = {
    hdr = { supported = true, eotf = gamescope.eotf.pq },
    matches = function(display)
        if display.vendor == "SDC" and display.product == 0x4301 then return 5000 end
        return -1
    end,
}''')
        with open(os.path.join(scripts, "g22.lua"), "w") as file:
            file.write('''local types = { { vendor = "DXQ", model = "DXQ7D0023" } }
gamescope.config.known_displays.g22_panel = {
    hdr = { supported = true, force_enabled = true, eotf = gamescope.eotf.gamma22,
            max_content_light_level = 687.448 },
}''')
        with open(os.path.join(scripts, "lcd.lua"), "w") as file:
            # HDR off: the gamma 2.2 there is only a fallback for docking.
            file.write('''gamescope.config.known_displays.lcd = {
    hdr = { supported = false, eotf = gamescope.eotf.gamma22 },
    matches = function(display) if display.vendor == "AAA" then return 5000 end end,
}''')
        drm = os.path.join(temp.name, "drm")
        os.makedirs(os.path.join(drm, "card0-eDP-1"))
        originals = (main.DRM_CLASS_DIR, main.DECK_PANEL, main.GAMESCOPE_SCRIPT_DIRS, main.external_display,
                     main.GAMESCOPE_EDID)

        def restore():
            (main.DRM_CLASS_DIR, main.DECK_PANEL, main.GAMESCOPE_SCRIPT_DIRS, main.external_display,
             main.GAMESCOPE_EDID) = originals
            main.internal_hdr.cache_clear()

        self.addCleanup(restore)
        main.DRM_CLASS_DIR, main.DECK_PANEL = drm, ""
        # Not the display connected here: its peak would cap the range below.
        main.GAMESCOPE_EDID = os.path.join(temp.name, "missing.bin")
        main.GAMESCOPE_SCRIPT_DIRS = (os.path.join(temp.name, "scripts"),)
        main.external_display = lambda: False

        def panel(edid, deck=""):
            with open(os.path.join(drm, "card0-eDP-1", "edid"), "wb") as file:
                file.write(edid)
            main.DECK_PANEL = deck
            main.internal_hdr.cache_clear()
            return main.internal_pq(), main.hdr_mode(), main.pq_output()

        self.assertEqual(main.edid_identity(panel_edid("SDC", 0x4301, "ATNA")), ("SDC", 0x4301, "ATNA"))
        self.assertEqual(panel(panel_edid("SDC", 0x4301)), (True, "external", True))
        # Gamma 2.2: Deck OLED's tone mapping with this panel's peak.
        self.assertEqual(panel(panel_edid("DXQ", 0x1234, "DXQ7D0023")), (False, "deck", False))
        self.assertEqual(main.g22_panel_nits(), 687.448)
        self.assertEqual(main.hdr_peak_range(), (400, 680))
        # No profile: the EDID decides.
        self.assertEqual(panel(panel_edid("AAA", 1)), (True, "external", True))
        self.assertEqual(panel(panel_edid("BBB", 1)), (True, "external", True))
        self.assertEqual(panel(panel_edid("BBB", 1, hdr=False)), (False, "deck", False))
        self.assertIsNone(main.g22_panel_nits())
        # A Deck never: its panel is known.
        self.assertEqual(panel(panel_edid("SDC", 0x4301), deck="oled"), (False, "deck", False))
        self.assertEqual(main.g22_panel_nits(), 1000)
        self.assertEqual(panel(panel_edid("SDC", 0x4301), deck="lcd"), (False, "deck", False))
        # The brightness settings come with the PQ path.
        panel(panel_edid("SDC", 0x4301))
        self.assertTrue(main.hdr_settings_apply())
        panel(panel_edid("DXQ", 0x1234, "DXQ7D0023"))
        self.assertTrue(main.hdr_settings_apply())
        panel(panel_edid("BBB", 1, hdr=False))
        self.assertFalse(main.hdr_settings_apply())

    def test_shipped_gamescope_profiles(self):
        """The profiles on this system read as expected, where they exist."""
        profiles = main.hdr_profiles()
        if not profiles:
            self.skipTest("no gamescope display profiles here")
        known = {("VLV", 0x3003, ""): ("gamma22", 1000), ("SDC", 0x4301, ""): ("pq", None),
                 ("DXQ", 0, "DXQ7D0023"): ("gamma22", 993), ("YHB", 0, "YHB02P25"): ("gamma22", 687.448)}
        for identity, expected in known.items():
            found = main.profile_hdr(identity, profiles)
            if found is not None:
                self.assertEqual(found, expected, identity)

    def test_roots_folder_is_its_alone(self):
        """Not one others can write to, nor a link put in its place."""
        with tempfile.TemporaryDirectory() as temp:
            folder, link = os.path.join(temp, "cache", "update"), os.path.join(temp, "link")
            main.make_private_dir(folder)
            main.make_private_dir(folder)
            self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
            os.symlink(folder, link)
            self.assertRaises(PermissionError, main.make_private_dir, link)
            os.chmod(folder, 0o770)
            self.assertRaises(PermissionError, main.make_private_dir, folder)

    def test_caches_go_with_the_plugin(self):
        """Uninstalled: the thumbnails as the user, root's own as root; nothing else,
        and not what a link put in their place points to."""
        temp = tempfile.TemporaryDirectory()
        saved = main.USER_HOME, main.THUMB_DIR, main.ROOT_CACHE
        home, root = os.path.join(temp.name, "home"), os.path.join(temp.name, "var")
        main.USER_HOME = home
        main.THUMB_DIR = os.path.join(home, ".cache", "decky-screen-recorder", "thumbnails")
        main.ROOT_CACHE = os.path.join(root, "decky-screen-recorder")
        kept = [os.path.join(home, "Videos", "Recording_a.mp4"), os.path.join(home, ".cache", "other", "x"), os.path.join(root, "other", "x")]
        try:
            for path in [*kept, os.path.join(main.THUMB_DIR, "place", "a.jpg"), os.path.join(main.ROOT_CACHE, "update", "a")]:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                open(path, "w").close()
            with RootWatch(home) as watch:
                uninstall(gone=[os.path.dirname(main.THUMB_DIR), main.ROOT_CACHE])
            self.assertEqual((watch.writes, [command[-1:] for command in watch.root_commands]), ([], [[main.ROOT_CACHE]]))
            self.assertEqual([command[-1:] for _, command in watch.user_commands], [[os.path.dirname(main.THUMB_DIR)]])
            self.assertTrue(all(map(os.path.exists, kept)))
            # Nothing there, and a link.
            os.symlink(os.path.join(home, "Videos"), os.path.dirname(main.THUMB_DIR))
            uninstall(gone=[os.path.dirname(main.THUMB_DIR)])
            self.assertTrue(all(map(os.path.exists, kept)))
        finally:
            main.USER_HOME, main.THUMB_DIR, main.ROOT_CACHE = saved
            temp.cleanup()

    def test_caches_stay_through_an_update(self):
        """Decky takes the plugin out for an update as for good, and puts the new one in."""
        with tempfile.TemporaryDirectory() as home:
            thumb = os.path.join(home, ".cache", "decky-screen-recorder", "thumbnails", "a.jpg")
            found = os.path.join(home, "var", "decky-screen-recorder", "update", "found.json")
            for path in (thumb, found):
                os.makedirs(os.path.dirname(path))
                open(path, "w").close()
            plugin = os.path.join(home, "plugins", "decky-screen-recorder")
            with unittest.mock.patch.multiple(main, USER_HOME=home, THUMB_DIR=os.path.dirname(thumb), ROOT_CACHE=os.path.dirname(os.path.dirname(found))):
                removing = uninstall(wait=0.3, plugin=plugin)
                os.makedirs(plugin)
                self.assertEqual([process.wait(5) for process in removing], [0, 0])
            self.assertTrue(os.path.exists(thumb) and os.path.exists(found))

    def test_a_clip_not_saved_yet_outlives_the_plugin(self):
        """Uninstalled while a replay's clip waits for the save folder: it is a recording."""
        with tempfile.TemporaryDirectory() as home:
            cache = os.path.join(home, ".cache", "decky-screen-recorder")
            replay = os.path.join(cache, "replay")
            clip = os.path.join(replay, ".rec-20261224-120000_replay", "video.mkv")
            thumb = os.path.join(cache, "thumbnails", "a.jpg")
            with unittest.mock.patch.multiple(main, USER_HOME=home, THUMB_DIR=os.path.dirname(thumb), REPLAY_DIR=replay,
                                              ROOT_CACHE=os.path.join(home, "var", "decky-screen-recorder")):
                for path in (clip, thumb):
                    os.makedirs(os.path.dirname(path))
                    with open(path, "w") as file:
                        file.write("x")
                uninstall(gone=[os.path.dirname(thumb)])
                self.assertEqual((os.path.exists(clip), os.listdir(cache)), (True, ["replay"]))
                # Nor while it cannot be told whether there is one.
                with unittest.mock.patch.object(main.os, "lstat", side_effect=OSError(errno.EIO, "Input/output error")):
                    self.assertTrue(main.clips_wait())
                # Without one, all of it goes.
                shutil.rmtree(os.path.dirname(clip))
                uninstall(gone=[cache])

    def test_framerate_in_commands(self):
        self.assertTrue(any("framerate=30/1" in part for part in main.pw_source_cmd(1280, 800, 30)))
        pw = main.pw_encode_cmd("v.mkv", 1280, 800, 1, 30)
        self.assertEqual(pw[pw.index("-framerate") + 1], "30")
        self.assertEqual(pw[pw.index("-g") + 1], "60")

    def test_captures_say_when_they_start(self):
        """The sound and microphone captures print their input's summary (capture_base)
        for ProcessLog.start; the video through GStreamer does not need it."""
        for command in (main.audio_cmd("sink", "a.mka"), main.mic_cmd("mic", "m.mka")):
            self.assertEqual(command[command.index("-loglevel") + 1], "level+info")
            self.assertIn("-nostats", command)
        pw = main.pw_encode_cmd("v.mkv", 1280, 800, 1)
        self.assertEqual(pw[pw.index("-loglevel") + 1], "error")

    def test_track_offset(self):
        real = 1_796_967_462.0
        # From when the sound's input started to the video's first frame kept.
        self.assertAlmostEqual(main.track_offset(0.4, real + 0.2, real, True), 0.6, places=5)
        self.assertAlmostEqual(main.track_offset(0.1, real, real + 0.5, True), -0.4, places=5)
        # Not known: KMS takes the sound to start with its input, PipeWire with the video.
        self.assertAlmostEqual(main.track_offset(0.4, None, real, True), 0.4)
        self.assertAlmostEqual(main.track_offset(0.4, real, None, True), 0.4)
        self.assertEqual(main.track_offset(0.02, None, None, False), 0.0)

    def test_starts_file(self):
        temp = tempfile.TemporaryDirectory()
        old = main.state
        try:
            main.state = main.State()
            main.state.capture_log, main.state.audio_log, main.state.mic_log = (
                main.ProcessLog(), main.ProcessLog(), main.ProcessLog())
            main.state.capture_log.start, main.state.audio_log.start = 1796967462.15, 1796967461.9
            main.write_starts(temp.name)
            self.assertEqual(main.read_starts(temp.name), {"video": 1796967462.15, "audio": 1796967461.9})
            # Without the video's, nothing is written: the file starts are used.
            other = os.path.join(temp.name, "other")
            os.mkdir(other)
            main.state.capture_log.start = None
            main.write_starts(other)
            self.assertEqual(main.read_starts(other), {})
        finally:
            main.state = old
            temp.cleanup()

    def test_mux_lines_up_start_times(self):
        """A flash and a beep at the same real time, in files that each start at 0 s
        but whose inputs started at other times (the sound first, as captured, or
        after the video): together in the MP4."""
        temp = tempfile.TemporaryDirectory()
        try:
            real = 1_796_967_462.0
            video, out = os.path.join(temp.name, "v.mkv"), os.path.join(temp.name, "o.mp4")
            # The video's input started at real+0.5; its first frame kept 0.25 s later;
            # white at real+2.0, 1.5 s into the file: frames 75-77.
            subprocess.run(main.ffmpeg_base() + [
                "-f", "lavfi", "-i", "color=c=black:s=320x200:r=60:d=4,format=yuv420p,"
                "drawbox=w=iw:h=ih:color=white:t=fill:enable='between(n,75,77)'",
                "-output_ts_offset", "0.25", "-c:v", "libx264", "-g", "600", video], check=True)
            video_from = asyncio.run(main.video_start(video))
            self.assertAlmostEqual(video_from, 0.25, places=2)
            # Opus too: its pre-skip and the edit list together.
            for codec, begins in ((codec, begins) for codec in main.AUDIO_ENCODERS for begins in (0.0, 1.0)):
                sound = os.path.join(temp.name, f"a{begins}.{codec}.mka")
                beep = 2.0 - begins
                subprocess.run(main.ffmpeg_base() + [
                    "-f", "lavfi", "-i",
                    f"aevalsrc='if(between(t,{beep},{beep + 0.05}),0.5*sin(2*PI*1000*t),0)':s=48000:d=4",
                    ] + main.audio_args(codec) + [sound], check=True)
                offset = main.track_offset(video_from, real + 0.5, real + begins, True)
                subprocess.run(main.mux_cmd(video, sound, out, offsets=(offset, 0.0)), check=True)
                frames = subprocess.run(
                    ["ffprobe", "-v", "error", "-f", "lavfi", "-i", f"movie={out},signalstats", "-show_entries",
                     "frame=pts_time:frame_tags=lavfi.signalstats.YAVG", "-of", "csv=p=0"],
                    capture_output=True, text=True, check=True).stdout.split()
                flash = min(float(line.split(",")[0]) for line in frames if float(line.split(",")[1]) > 128)
                sound_from = float(subprocess.run(
                    ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=start_time",
                     "-of", "csv=p=0", out], capture_output=True, text=True, check=True).stdout.strip() or 0)
                pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", out, "-map", "0:a", "-ac", "1", "-ar", "48000",
                                      "-f", "s16le", "-"], capture_output=True, check=True).stdout
                samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
                heard = sound_from + next(i for i, sample in enumerate(samples) if abs(sample) > 3000) / 48000
                # Cut to the sample (the edit list), not to whole AAC frames (21 ms):
                # within a video frame.
                self.assertLess(abs(heard - flash), 1 / 60, f"{codec} from {begins}: flash {flash}, beep {heard}")
        finally:
            temp.cleanup()

    def test_mixed_sounds_that_start_later_are_not_early(self):
        """A beep 1 s into the game's sound and one into the microphone's, whichever of
        them starts before the video's first frame and whichever after: each in its place."""
        with tempfile.TemporaryDirectory() as folder:
            video, out = os.path.join(folder, "v.mkv"), os.path.join(folder, "o.mp4")
            subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "color=s=320x200:r=60:d=9", "-c:v", "libx264",
                                                 "-preset", "ultrafast", video], check=True)
            sounds = []
            for name, tone, channels in (("game", 500, "2"), ("mic", 2000, "1")):
                sounds.append(os.path.join(folder, f"{name}.mka"))
                subprocess.run(main.ffmpeg_base() + [
                    "-f", "lavfi", "-i", f"aevalsrc='if(between(t,1,1.05),0.4*sin(2*PI*{tone}*t),0)':s=48000:d=3",
                    "-ac", channels] + main.audio_args() + [sounds[-1]], check=True)

            def heard(path, tone):
                told = subprocess.run(["ffmpeg", "-nostdin", "-i", path, "-map", "0:a", "-af",
                                       f"bandpass=f={tone}:w=300,silencedetect=n=-32dB:d=0.3", "-f", "null", "-"],
                                      capture_output=True, text=True, check=True).stderr
                return float(re.search(r"silence_end: ([\d.]+)", told).group(1))
            # From where the filter tells of it in the sound itself, a little late.
            alone = [heard(path, tone) for path, tone in zip(sounds, (500, 2000))]
            for offsets in ((0.1, 0.1), (0.1, -0.28), (0.1, -0.03), (-0.2, -0.28), (-0.2, 0.1), (0.0, -5.5)):
                subprocess.run(main.mux_cmd(video, sounds[0], out, sounds[1], "mix", offsets=offsets, length=9), check=True)
                for tone, offset, first in zip((500, 2000), offsets, alone):
                    with self.subTest(offsets=offsets, tone=tone):
                        self.assertAlmostEqual(heard(out, tone), first - offset, delta=0.005)

    def test_parse_dimensions(self):
        self.assertEqual(main.parse_dimensions("  dimensions:    1920x1080 pixels"), (1920, 1080))
        self.assertEqual(main.parse_dimensions("nothing"), main.FALLBACK_SIZE)

    def test_captures_flush_to_disk(self):
        commands = [main.pw_encode_cmd("v.mkv", 1280, 800, 1), main.audio_cmd("sink", "a.mka"), main.mic_cmd("mic", "m.mka")]
        for command in commands:
            self.assertEqual(command[-1 - len(main.FLUSH_ARGS):-1], main.FLUSH_ARGS, command[-1])

    def test_video_and_audio_stay_separate(self):
        self.assertNotIn("pulse", main.pw_encode_cmd("v.mkv", 1280, 800, 7500))
        self.assertNotIn("rawvideo", main.audio_cmd("sink", "a.mka"))

    def test_mux_cuts_sound_to_video_start(self):
        command = main.mux_cmd("v.mkv", "a.mka", "o.mp4", "m.mka", "separate", offsets=(0.4167, -0.2))
        at = command.index("a.mka")
        self.assertEqual(command[at - 3:at], ["-ss", "0.417", "-i"])
        at = command.index("m.mka")
        self.assertEqual(command[at - 3:at], ["-itsoffset", "0.200", "-i"])
        self.assertNotIn(command[command.index("v.mkv") - 3], ("-ss", "-itsoffset"))
        self.assertNotIn("-ss", main.mux_cmd("v.mkv", "a.mka", "o.mp4"))

    def test_mux_without_audio(self):
        self.assertNotIn("-t", main.mux_cmd("v.mkv", None, "o.mp4", length=3.0))
        # Sound is cut to the video, never the video to the sound.
        command = main.mux_cmd("v.mkv", "a.mka", "o.mp4", length=3.0)
        self.assertEqual(command[command.index("a.mka") - 3:command.index("a.mka")], ["-t", "3.000", "-i"])
        for command in (command, main.mux_cmd("v.mkv", "a.mka", "o.mp4")):
            self.assertNotIn("-shortest", command)
        # Sound from after the video's end is left out.
        self.assertNotIn("m.mka", main.mux_cmd("v.mkv", "a.mka", "o.mp4", "m.mka", offsets=(0.1, -3.5), length=3.0))

    def test_sound_that_ended_early_cuts_no_video(self):
        """The sound's device or PulseAudio gone while recording: the video is saved
        whole, and the other sound; sound that went on longer ends with the video."""
        with tempfile.TemporaryDirectory() as folder:
            video, early, late, out = (os.path.join(folder, name) for name in ("v.mkv", "e.mka", "l.mka", "o.mp4"))
            base = main.ffmpeg_base()
            subprocess.run(base + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=60:d=3", "-c:v", "mpeg4", video], check=True)
            for path, seconds in ((early, 1), (late, 4)):
                subprocess.run(base + ["-f", "lavfi", "-i", f"sine=f=440:d={seconds}", "-ac", "2"] + main.audio_args() + [path],
                               check=True)
            length = asyncio.run(main.video_length(video))
            for audio, mic, mode, ends in ((early, None, "mix", [1]), (late, None, "mix", [3]), (early, late, "mix", [3]),
                                           (early, late, "separate", [1, 3]), (late, early, "separate", [3, 1.1])):
                with self.subTest(audio=os.path.basename(audio), mic=mic and os.path.basename(mic), mode=mode):
                    subprocess.run(main.mux_cmd(video, audio, out, mic, mode, offsets=(0.0, -0.1), length=length), check=True)
                    streams = json.loads(subprocess.run(
                        ["ffprobe", "-v", "error", "-count_packets", "-show_entries", "stream=codec_type,nb_read_packets,start_time,duration",
                         "-of", "json", out], capture_output=True, text=True, check=True).stdout)["streams"]
                    self.assertEqual(int(streams[0]["nb_read_packets"]), 180)
                    self.assertEqual(len(streams), 1 + len(ends))
                    for stream, end in zip(streams[1:], ends):
                        # The microphone begins 0.1 s in. Copied sound ends with a whole AAC frame (23 ms).
                        self.assertAlmostEqual(float(stream.get("start_time", 0)) + float(stream["duration"]), end, delta=0.03)
                        self.assertLess(float(stream["duration"]), 3.05)

    def test_video_length(self):
        """From the first frame, which may not be at 0 s; also of a capture cut short."""
        with tempfile.TemporaryDirectory() as folder:
            whole, cut = os.path.join(folder, "v.mkv"), os.path.join(folder, "cut.mkv")
            subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=60:d=3", "-output_ts_offset", "0.4",
                                                 "-c:v", "mpeg4"] + main.FLUSH_ARGS + [whole], check=True)
            self.assertAlmostEqual(asyncio.run(main.video_length(whole)), 3.0, delta=0.02)
            # Written as it is recorded, so without what the end fills in; then cut within a frame.
            subprocess.run(["sh", "-c", '"$@" > "$0"', cut, *main.ffmpeg_base(), "-i", whole, "-c", "copy", "-copyts",
                            "-f", "matroska", "pipe:1"], check=True)
            os.truncate(cut, os.path.getsize(cut) // 2)
            length = asyncio.run(main.video_length(cut))
            packets = subprocess.run(["ffprobe", "-v", "quiet", "-show_entries", "packet=pts_time", "-of", "csv=p=0", cut],
                                     capture_output=True, text=True).stdout.split()
            self.assertAlmostEqual(length, len(packets) / 60, delta=0.03)
            self.assertTrue(0.5 < length < 2.9, length)
            with open(cut, "wb") as handle:
                handle.write(b"not a video")
            with self.assertLogs(main.log, "WARNING"):
                self.assertIsNone(asyncio.run(main.video_length(cut)))

    def test_mux_full_range_retag(self):
        self.assertNotIn("-bsf:v", main.mux_cmd("v.mkv", "a.mka", "o.mp4"))
        command = main.mux_cmd("v.mkv", "a.mka", "o.mp4", "m.mka", "mix", True)
        self.assertIn("h264_metadata=video_full_range_flag=1", command)
        self.assertEqual(command[command.index("-color_range") + 1], "pc")

    def test_mux_microphone_modes(self):
        mixed = main.mux_cmd("v.mkv", "a.mka", "o.mp4", "m.mka", "mix")
        self.assertIn("-filter_complex", mixed)
        separate = main.mux_cmd("v.mkv", "a.mka", "o.mp4", "m.mka", "separate")
        self.assertNotIn("-filter_complex", separate)
        self.assertIn("2:a", separate)
        mic_only = main.mux_cmd("v.mkv", None, "o.mp4", "m.mka", "mix")
        self.assertNotIn("-filter_complex", mic_only)
        self.assertIn("1:a", mic_only)


def log_lines(*messages):
    """A log file holding messages, each "LEVEL text", a second apart from 14:20:00."""
    return "".join("[2026-12-15 14:20:{:02d},123][{}]: {}\n".format(i, *message.split(" ", 1)) for i, message in enumerate(messages))


class LogView(unittest.TestCase):
    """log_entries and read_log: what the log view is told of the log files."""
    KMS = "INFO recording: kms 1280x800 60 fps 12000 kbps"
    USUAL = KMS + " without copies from the planes"
    UNKNOWN = {"code": "", "detail": ""}

    def entries(self, *messages, loaded=True):
        return main.log_entries(log_lines(*(("INFO loaded: 0.14.0",) if loaded else ()), *messages))

    def fallback(self, *messages, loaded=True):
        return self.entries(*messages, loaded=loaded)[-1]["fallback"]

    def test_a_recording(self):
        self.assertEqual(self.entries(
            "INFO HDR colors from the panel's primaries ((0.68, 0.32)), white (0.31, 0.33)",
            "INFO recording: kms 1280x800 60 fps 9600 kbps hevc deck without copies from the planes",
            "INFO wrote 2100 frames in 36.1 s (58.2 fps)", "INFO sound lined up with the video: +0.1 s, +0.0 s (start times)",
            "INFO saved /home/deck/Videos/ScreenRecorder/Recording_20261215-142036_kms.mp4"), [
                {"time": "2026-12-15 14:20:02", "kind": "recording", "method": "kms", "width": 1280, "height": 800, "fps": 60,
                 "hdr": "deck", "hdr10": False, "seconds": 35.0, "file": "Recording_20261215-142036_kms.mp4", "result": "saved",
                 "problems": [], "fallback": None}])
        kept, = self.entries("INFO recording: kms 1280x800 60 fps 12000 kbps hdr10 deck without copies from the planes")
        self.assertEqual((kept["hdr10"], kept["hdr"], kept["fallback"]), (True, "deck", None))
        # One that has not ended, and one told of by a log that does not say it was saved.
        self.assertEqual(self.entries(self.USUAL)[0]["result"], "open")
        self.assertEqual(self.entries(self.USUAL, "INFO wrote 60 frames in 1.5 s (40 fps)", loaded=False)[0]["result"], "saved")
        # Without a frame count, from the times.
        self.assertEqual(self.entries(self.USUAL, "INFO x", "INFO saved /v/a.mp4")[0]["seconds"], 2)

    def test_a_recording_made_of_the_replay(self):
        """No microphone is told of the recording, and the replay's own problems are not."""
        entries = self.entries(
            "INFO replay: kms 1280x800 60 fps 12000 kbps without copies from the planes, the last 60 s in memory",
            "ERROR mic_missing: ", "INFO " + main.ATTACHED_LINE, "ERROR mic_missing: ", self.USUAL,
            "INFO replay saved /v/Recording_20261215-142036_kms_replay.mp4", "ERROR replay_not_saved: No space left on device",
            "INFO wrote 120 frames in 2.0 s (60.0 fps)", "INFO replay ended", "INFO saved /v/Recording_20261215-142037_kms.mp4")
        self.assertEqual([entry["kind"] for entry in entries], ["problem", "recording", "replay", "problem"])
        self.assertEqual((entries[1]["result"], entries[1]["seconds"], [p["code"] for p in entries[1]["problems"]]),
                         ("saved", 2.0, ["mic_missing"]))
        self.assertEqual((entries[0]["code"], entries[3]["reason"]["code"]), ("mic_missing", "space"))
        # The replay went on after it, however it was saved: what comes is the replay's again.
        for ended, result in (("INFO saved /v/a.mp4", "saved"), ("ERROR save_failed: No space left on device", "failed")):
            made, missing, after = self.entries("INFO " + main.ATTACHED_LINE, self.USUAL, ended, "ERROR mic_missing: ", self.USUAL)
            self.assertEqual((made["result"], missing["kind"], missing["code"], after["problems"]), (result, "problem", "mic_missing", []))

    def test_recordings_made_of_a_replay_have_its_reason(self):
        """Each of them, whatever comes between: how the replay is captured is told only as it begins."""
        skipped = "WARNING KMS capture from the planes skipped: the display driver does not tell what its planes hold"
        begins = "INFO replay: pw 1280x800 60 fps 12000 kbps without copies in place of kms, the last 60 s in memory"
        attached = "INFO " + main.ATTACHED_LINE, "INFO recording: pw 1280x800 60 fps 12000 kbps without copies in place of kms"
        between = ("INFO saved /v/a.mp4",), ("ERROR replay_not_saved: No space left on device",), ("ERROR start_failed: x", "ERROR start_failed: y")
        switch = "WARNING recording the composited screen from here: the screen is in a format this does not read"
        usual = "INFO " + main.ATTACHED_LINE, self.USUAL, "INFO saved /v/a.mp4"

        def fallbacks(*messages):
            return [entry["fallback"] for entry in self.entries(*messages) if entry["kind"] == "recording"]
        driver = {"way": "pipewire", "reason": {"code": "driver", "detail": ""}}
        after = "INFO replay: the capture ended, or the Deck slept, before the clip of an achievement was saved"
        for lines in between:
            with self.subTest(lines[0]):
                self.assertEqual(fallbacks(after, skipped, "WARNING KMS capture without copies failed to start, falling back to PipeWire",
                                           begins, *attached, *lines, *attached, "INFO saved /v/b.mp4", "INFO replay ended", self.USUAL),
                                 [driver, driver, None])
        # One of a capture of its own after it has its own.
        self.assertEqual(fallbacks(skipped, begins, "INFO replay ended", attached[1])[0]["reason"], None)
        switched = {"way": "switched", "reason": {"code": "format", "detail": ""}}
        begins = begins.replace("replay: pw", "replay: kms").replace(" in place of kms", " from the planes")
        self.assertEqual(fallbacks(begins, *usual, switch, *usual, *usual, "INFO replay ended", self.USUAL), [None, switched, switched, None])
        self.assertEqual(fallbacks(begins, *usual[:2], switch, usual[2], *usual), [switched] * 2)
        self.assertEqual(fallbacks(switch, begins, *usual, *usual), [switched] * 2)

    def test_a_screenshot_that_was_not_saved(self):
        entries = self.entries("INFO " + main.SHOT_FAILED_LINE + "x", f"WARNING {main.SHOT_FAILED_LINE}/v: not writable",
                               f"WARNING {main.SHOT_FAILED_LINE}cat: write error: No space left on device")
        self.assertEqual([(entry["kind"], entry["code"], entry["reason"]) for entry in entries[1:]],
                         [("problem", "shot_failed", {"code": "", "detail": "/v: not writable"}),
                          ("problem", "shot_failed", {"code": "space", "detail": ""})])

    def test_how_it_was_recorded_instead(self):
        failed = "WARNING capture attempt 1/1 failed:\n{}\n[out#0/matroska @ 0x55] Output file does not contain any stream"
        gst = "WARNING PipeWire capture without copies failed to start, falling back to GStreamer"
        pw = "INFO recording: pw 1280x800 60 fps 12000 kbps"
        self.assertIsNone(self.fallback(self.USUAL))
        self.assertIsNone(self.fallback(pw + " gamescope without copies"))
        self.assertEqual(self.fallback(failed.format("zerocopy: the PipeWire stream is not in DMA-BUFs"), gst, pw),
                         {"way": "gst", "reason": {"code": "buffers", "detail": ""}})
        self.assertEqual(self.fallback(failed.format("zerocopy: something new"), gst, pw),
                         {"way": "gst", "reason": {"code": "", "detail": "zerocopy: something new"}})
        # The first failure is why, not those after it.
        self.assertEqual(self.fallback(
            failed.format("zerocopy: the display driver does not tell what its planes hold"),
            "WARNING HDR capture from the planes failed to start, falling back to the composited screen",
            failed.format("zerocopy: EGL did not take the buffer (0x3003)"),
            "WARNING HDR capture without copies failed to start, falling back to ffmpeg", self.KMS + " deck"),
                         {"way": "ffmpeg_hdr", "reason": {"code": "driver", "detail": ""}})
        self.assertEqual(self.fallback("INFO capture without copies is turned off (zerocopy-off)", self.KMS),
                         {"way": "ffmpeg", "reason": {"code": "off", "detail": ""}})
        self.assertEqual(self.fallback(self.KMS + " deck without copies"), {"way": "composited", "reason": None})
        # Since 1.3.0: PipeWire, then GStreamer.
        down = "WARNING KMS capture without copies failed to start, falling back to PipeWire"
        empty = {"code": "no_screen", "detail": ""}
        self.assertEqual(self.fallback(failed.format("zerocopy: nothing on the screen"), down, pw + " gamescope without copies in place of kms"),
                         {"way": "pipewire", "reason": empty})
        self.assertEqual(self.fallback(failed.format("zerocopy: nothing on the screen"), down,
                                       failed.format("zerocopy: the PipeWire stream is not in DMA-BUFs"), gst, pw + " in place of kms"),
                         {"way": "gst", "reason": empty})
        self.assertEqual(self.fallback("WARNING capture attempt 1/3: " + main.KMS_NO_FRAMES, down, pw + " without copies in place of kms"),
                         {"way": "pipewire", "reason": empty})
        # One that ended without a word (killed): that the log does not say why, not the plugin's own line.
        self.assertEqual(self.fallback("WARNING capture attempt 1/4 failed:\n", down, pw + " without copies in place of kms"),
                         {"way": "pipewire", "reason": {"code": "", "detail": ""}})
        self.assertEqual(self.fallback("WARNING KMS capture from the planes skipped, as it failed before: zerocopy: the display driver "
                                       "does not tell what its planes hold", pw + " hevc without copies in place of kms"),
                         {"way": "pipewire", "reason": {"code": "driver", "detail": ""}})
        self.assertEqual(self.fallback("WARNING " + main.DISPLAY_LEFT_LINE, down, pw + " without copies in place of kms"),
                         {"way": "pipewire", "reason": {"code": "display", "detail": ""}})

        # Chosen to be PipeWire, whose stream is another's.
        taken, kms = {"code": "taken", "detail": ""}, "INFO recording: kms 1280x800 60 fps 12000 kbps without copies from the planes in place of pw"
        self.assertEqual(self.fallback("WARNING " + main.STREAM_TAKEN_LINE, kms), {"way": "kms", "reason": taken})
        self.assertEqual(self.fallback(failed.format("zerocopy: " + main.STREAM_TAKEN_ERROR), "WARNING " + main.STREAM_TAKEN_LINE, kms),
                         {"way": "kms", "reason": taken})
        self.assertEqual(self.fallback("WARNING " + main.STREAM_TAKEN_LINE, failed.format("zerocopy: nothing on the screen"),
                                       down.replace("PipeWire", "GStreamer"), pw), {"way": "gst", "reason": taken})
        # Why KMS did not start says more.
        self.assertEqual(self.fallback(failed.format("zerocopy: nothing on the screen"), down, "WARNING " + main.STREAM_TAKEN_LINE,
                                       pw + " in place of kms"), {"way": "gst", "reason": empty})

    def test_why_is_remembered_while_the_plugin_runs(self):
        """That FFmpeg is not supported is told once, at the first recording."""
        ffmpeg = {"way": "ffmpeg", "reason": {"code": "ffmpeg", "detail": ""}}
        told = "WARNING capture without copies unavailable{}: [error] zerocopy: FFmpeg is libavcodec 63, libavutil 61"
        both = [entry["fallback"] for entry in self.entries(told.format(""), self.KMS, "INFO saved /v/a.mp4", self.KMS)]
        self.assertEqual(both, [ffmpeg, ffmpeg])
        both = [entry["fallback"] for entry in self.entries(told.format(" this time"), self.KMS, "INFO saved /v/a.mp4", self.KMS)]
        self.assertEqual(both, [ffmpeg, {"way": "ffmpeg", "reason": None}])

    def test_the_replays_missing_microphone_is_not_the_next_recordings(self):
        saved = "INFO saved /v/Recording_20261224-120031_kms.mp4"
        replay = "INFO replay: kms 1280x800 60 fps 12000 kbps without copies from the planes, the last 30 s in memory"
        missing, recording = self.entries(replay, "ERROR mic_missing: ", "INFO replay ended", self.USUAL, saved)
        self.assertEqual((missing["kind"], missing["code"], recording["problems"]), ("problem", "mic_missing", []))
        # The recording's own, told as before.
        entry, = self.entries(replay, "INFO replay ended", "ERROR mic_missing: ", self.USUAL, saved)
        self.assertEqual([problem["code"] for problem in entry["problems"]], ["mic_missing"])

    def test_the_replay(self):
        """Its saved clips and why it ended; the next recording's story is its own."""
        ran = "INFO replay: kms 1280x800 60 fps 12000 kbps without copies from the planes, the last 30 s in memory"
        entries = self.entries(
            ran, "WARNING recording the composited screen from here: a plane of NV12", "INFO replay saved /v/a_replay.mp4",
            "INFO replay ended", self.USUAL, "INFO saved /v/b.mp4")
        self.assertEqual([(entry["kind"], entry["file"]) for entry in entries], [("replay", "a_replay.mp4"), ("recording", "b.mp4")])
        self.assertIsNone(entries[1]["fallback"])
        for detail, code in (("zerocopy: keeping the replay: No space left on device", "space"),
                             ("zerocopy: nothing on the screen", "no_screen")):
            entry = self.entries(ran, f"ERROR replay_stopped: {detail}")[-1]
            self.assertEqual((entry["kind"], entry["code"], entry["reason"]["code"]), ("problem", "replay_stopped", code))
        entry = self.entries("WARNING capture without copies unavailable: [error] zerocopy: FFmpeg is libavcodec 99, libavutil 99",
                             "ERROR replay_stopped: capture without copies is not possible here")[-1]
        self.assertEqual(entry["reason"]["code"], "ffmpeg")
        # A clip that could not be saved is no problem of the recording before it.
        entries = self.entries(self.USUAL, "INFO saved /v/b.mp4", "ERROR replay_not_saved: dd: No space left on device",
                               "ERROR replay_waits: /run/media/deck/x")
        self.assertEqual((entries[0]["result"], entries[0]["problems"]), ("saved", []))
        self.assertEqual([entry["code"] for entry in entries[1:]], ["replay_not_saved", "replay_waits"])
        # Where one was saved instead is told with it, whatever else was saved before.
        noted = [{"code": "replay_elsewhere", "reason": self.UNKNOWN}]
        entries = self.entries(self.USUAL, "INFO saved /v/b.mp4", ran, "INFO replay saved /v/a_replay.mp4", "ERROR replay_elsewhere: /v",
                               "INFO replay saved /v/c_replay.mp4", "INFO recovered /v/d_replay_recovered.mp4", "ERROR replay_elsewhere: /v")
        self.assertEqual([(entry["kind"], entry["file"], entry.get("problems", [])) for entry in entries],
                         [("recording", "b.mp4", []), ("replay", "a_replay.mp4", noted), ("replay", "c_replay.mp4", []), ("recovered", "d_replay_recovered.mp4", noted)])
        # With nothing saved in what is left of the log, by itself.
        self.assertEqual([(entry["kind"], entry["code"]) for entry in self.entries("ERROR replay_elsewhere: /v")], [("problem", "replay_elsewhere")])

    def test_older_logs_are_not_taken_for_fallbacks(self):
        self.assertIsNone(self.fallback(self.KMS, loaded=False))
        self.assertIsNone(self.fallback(self.KMS + " deck without copies", loaded=False))

    def test_composited_as_it_ran(self):
        switched = {"way": "switched", "reason": {"code": "format", "detail": ""}}
        line = "WARNING recording the composited screen from here: the screen is in a format this does not read"
        self.assertEqual(self.fallback(self.USUAL, line), switched)
        self.assertEqual(self.fallback(self.USUAL, "INFO saved /v/a.mp4", line, self.USUAL), switched)
        first, last = self.entries(self.USUAL, line, "INFO wrote 60 frames in 1.5 s (40 fps)", "INFO saved /v/a.mp4", self.USUAL)
        self.assertEqual((first["fallback"], last["fallback"]), (switched, None))

    def test_problems_of_a_recording(self):
        def told(*messages):
            entry, = self.entries(self.USUAL, *messages)
            return entry["result"], [(problem["code"], problem["reason"]) for problem in entry["problems"]]
        saved = "INFO saved /v/a.mp4"
        self.assertEqual(told("WARNING capture ended (slept):\n", saved, "ERROR slept: "), ("saved", [("slept", self.UNKNOWN)]))
        self.assertEqual(told("WARNING capture ended (capture_stopped):\nzerocopy: writing the video: File too large", saved, "ERROR file_limit: /v"),
                         ("saved", [("file_limit", self.UNKNOWN)]))
        self.assertEqual(told(saved, "ERROR saved_elsewhere: /v"), ("saved", [("saved_elsewhere", self.UNKNOWN)]))
        self.assertEqual(told("ERROR audio_stopped: ", saved), ("saved", [("audio_stopped", self.UNKNOWN)]))
        self.assertEqual(told(saved, "ERROR capture_stopped: zerocopy: the screen's framebuffer format changed"),
                         ("saved", [("capture_stopped", {"code": "screen", "detail": ""})]))
        self.assertEqual(told("ERROR save failed\nTraceback (most recent call last):", "ERROR save_failed: av_write: No space left on device (/v/.rec-1)"),
                         ("failed", [("save_failed", {"code": "space", "detail": ""})]))
        self.assertEqual(told("ERROR drive_removed: /run/media/deck/usb/.rec-1"), ("failed", [("drive_removed", self.UNKNOWN)]))
        # Said before the recording is.
        entry, = self.entries("ERROR mic_missing: ", self.USUAL, saved)
        self.assertEqual([problem["code"] for problem in entry["problems"]], ["mic_missing"])

    def test_other_problems(self):
        def told(*messages):
            return [{key: value for key, value in entry.items() if key != "time"} for entry in self.entries(*messages)]
        self.assertEqual(told(
            "WARNING capture attempt 1/1 failed:\nzerocopy: PipeWire: stream error: target not found\nError opening output files",
            "WARNING PipeWire capture without copies failed to start, falling back to GStreamer",
            "WARNING capture attempt 1/1 failed:\nFailed to set pipeline to PAUSED.",
            "ERROR start failed\nTraceback (most recent call last):\nRuntimeError: Nothing was written",
            "ERROR start_failed: Nothing was written into output file"),
                         [{"kind": "start", "code": "start_failed", "reason": {"code": "no_screen", "detail": ""}}])
        self.assertEqual(told("ERROR output_missing: /run/media/deck/usb"), [{"kind": "start", "code": "output_missing", "reason": self.UNKNOWN}])
        self.assertEqual(told("INFO recovered /v/Recording_1_recovered.mp4"), [{"kind": "recovered", "file": "Recording_1_recovered.mp4"}])
        for after in ("ERROR save_failed: broken (/v/.rec-1)", "ERROR drive_removed: /v/.rec-1"):
            self.assertEqual(told("ERROR could not recover /v/.rec-1\nTraceback", after), [{"kind": "recover_failed"}])
        for line in ("copying /v/a.mp4 failed: dd: no space", "moving /v/a.mp4 failed: mv: no", "could not move /v/a.mp4\nTraceback",
                     "could not rename /u/.a.mp4.part: mv: no"):
            self.assertEqual(told("ERROR " + line), [{"kind": "transfer", "file": "a.mp4"}])
        self.assertEqual(told("ERROR something new\nTraceback"), [{"kind": "problem", "code": "", "detail": "something new"}])
        self.assertEqual(told("WARNING composite_force failed: no display", "INFO deleted /v/a.mp4"), [])

    def test_the_files(self):
        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch.object(main, "LOG_DIR", folder):
            def write(name, *messages):
                with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
                    handle.write(log_lines(*messages))
            write("2026-12-14 10.00.00.log", self.USUAL, "INFO saved /v/a.mp4", self.USUAL, "INFO saved /v/b.mp4")
            write("2026-12-15 09.00.00.log", self.USUAL, "INFO saved /v/c.mp4")
            write("notes.log", self.USUAL, "INFO saved /v/no.mp4")
            os.symlink(os.path.join(folder, "notes.log"), os.path.join(folder, "2026-12-15 10.00.00.log"))
            with self.assertLogs(main.log, "WARNING"):
                self.assertEqual([entry["file"] for entry in main.read_log()], ["c.mp4", "b.mp4", "a.mp4"])
            os.unlink(os.path.join(folder, "2026-12-15 10.00.00.log"))
            with unittest.mock.patch.object(main, "LOG_ENTRIES", 2):
                self.assertEqual([entry["file"] for entry in main.read_log()], ["c.mp4", "b.mp4"])
            # The end of a long one, from within a line.
            with unittest.mock.patch.object(main, "LOG_FILE_LIMIT", 170):
                self.assertEqual([entry["file"] for entry in main.read_log()], ["c.mp4", "b.mp4"])
        with unittest.mock.patch.object(main, "LOG_DIR", folder):
            self.assertEqual(main.read_log(), [])


class Trimming(unittest.TestCase):
    """A part of a recording saved as one of its own."""

    NAME = "Recording_20261206-120000_kms_replay.mp4"
    KINDS = {"h264": ["libx264", "-bf", "0"], "h264 with B-frames": ["libx264", "-bf", "2"], "hevc": ["libx265", "-x265-params", "log-level=none:open-gop=0:min-keyint=1:bframes=0", "-tag:v", "hvc1"]}

    @classmethod
    def setUpClass(cls):
        cls.made = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.made.cleanup)
        for kind, encoder in cls.KINDS.items():
            # Keyframes every two seconds and one between, as saving a replay makes; two tracks of sound.
            subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=60:d=9", *(part for seed in "12" for part in ("-f", "lavfi", "-i", f"anoisesrc=d=9:r=48000:c=pink:s={seed}")),
                                                 "-map", "0", "-map", "1", "-map", "2",
                                                 "-c:v", *encoder, "-preset", "ultrafast", "-g", "600", "-pix_fmt", "yuv420p", "-force_key_frames", "0,2,3.35,4,6,8",
                                                 "-video_track_timescale", "16000", "-c:a", "aac", "-movflags", "+faststart",
                                                 cls.source(kind)], check=True)

    @classmethod
    def source(cls, kind="h264"):
        return os.path.join(cls.made.name, kind + ".mp4")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.videos = os.path.join(self.temp.name, "videos")
        os.mkdir(self.videos)
        patches = unittest.mock.patch.multiple(main, OUTPUT_DIR=self.videos, SETTINGS_DIR=os.path.join(self.temp.name, "settings"))
        patches.start()
        self.addCleanup(patches.stop)
        main.state = main.State()
        self.put()

    def put(self, kind="h264", name=NAME):
        path = os.path.join(self.videos, name)
        shutil.copy(self.source(kind), path)
        os.utime(path, (1_700_000_000.25, 1_700_000_000.25))
        return path

    @staticmethod
    def read(path):
        with open(path, "rb") as file:
            return file.read()

    def trim(self, start, end, name=NAME):
        """(the error, or the cut's name, what the job says of itself)"""
        async def whole():
            told = await main.Plugin().trim_recording(name, start, end)
            if told["error"]:
                return told["error"], None
            self.assertEqual((told["id"], told["state"]["transfer"]["mode"], told["state"]["transfer"]["running"]), (main.state.transfer["id"], "trim", True))
            await main.state.transfer_task
            view = main.transfer_view()
            return view["name"], view
        return asyncio.run(whole())

    @staticmethod
    def packets(path):
        """{track: [(when it is shown or heard, what it holds)]}"""
        told = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_data_hash", "md5", "-show_entries", "packet=stream_index,pts_time,data_hash", "-of", "json", path],
                                         capture_output=True, text=True, check=True).stdout)["packets"]
        found = {}
        for packet in told:
            found.setdefault(packet["stream_index"], []).append((float(packet["pts_time"]), packet["data_hash"]))
        return {track: sorted(each) for track, each in found.items()}

    def frames(self, path, start=0, count=None):
        """The pictures from the start-th on."""
        lines = subprocess.run(main.ffmpeg_base() + ["-i", path, "-map", "0:v", "-f", "framemd5", "-"], capture_output=True, text=True, check=True)
        self.assertEqual(lines.stderr, "")
        return [line.split(",")[-1] for line in lines.stdout.splitlines() if not line.startswith("#")][start:None if count is None else start + count]

    def test_where_a_cut_can_start(self):
        """As ffprobe finds it by reading all of the file."""
        for kind in self.KINDS:
            with self.subTest(kind):
                points = asyncio.run(main.Plugin().trim_points(os.path.basename(self.put(kind))))
                told = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", self.source(kind)],
                                      capture_output=True, text=True, check=True).stdout.split()
                keys = sorted(float(line.split(",")[0]) for line in told if "K" in line)
                self.assertEqual(len(keys), 6)
                self.assertEqual([round(key, 5) for key in points["keys"]], [round(key, 5) for key in keys])
                self.assertAlmostEqual(points["duration"], 9, 3)

    def test_a_part_is_as_it_was(self):
        """Its pictures, all of its tracks and how they fit together; nothing of what was cut off is in it."""
        for kind in self.KINDS:
            for start, end, first, count in ((4, 7.5, 240, 210), (3.9, 6, 201, 159), (0, 2, 0, 120), (6, 9, 360, 180), (-1, 99, 0, 540)):
                with self.subTest((kind, start, end)):
                    for name in os.listdir(self.videos):
                        os.unlink(os.path.join(self.videos, name))
                    path = self.put(kind)
                    before = self.read(path)
                    name, view = self.trim(start, end)
                    self.assertEqual((name, view["done"], view["failed"], view["percent"], view["error"]), ("Recording_20261206-120000_kms_replay_cut.mp4", 1, 0, 100, ""))
                    self.assertEqual(self.read(path), before)
                    self.assertEqual(main.state.transfer["cut"][1], None if end >= 9 else end)  # all that follows, sound that is longer as well
                    cut = os.path.join(self.videos, name)
                    whole, part = self.packets(path), self.packets(cut)
                    pictures, wanted = self.frames(cut), self.frames(path, first, count + 4)
                    self.assertEqual((pictures[:count], len(pictures), len(part[0])), (wanted[:count], len(part[0]), len(pictures)))
                    # With B-frames, as the plugin's had before 1.0, up to two more of the next few.
                    late = pictures[count:]
                    self.assertTrue(not late or "B-frames" in kind and len(late) <= 2 and set(late) <= set(wanted[count:]), late)
                    self.assertEqual(len(part), 3)
                    for track in part:
                        when = {held: at for at, held in whole[track]}
                        self.assertEqual(len(when), len(whole[track]))
                        for at, held in part[track]:
                            self.assertAlmostEqual(at + first / 60, when[held], delta=0.0015)
                        # Sound to within one of its pieces of either end, and what B-frames wait for.
                        edge = 0.06 if "B-frames" in kind else 0.03
                        self.assertLess(abs(part[track][0][0]), edge)
                        self.assertLess(abs(part[track][-1][0] - count / 60), edge)
                    tags = [subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,codec_tag_string,width,r_frame_rate,color_space", "-of", "csv", each],
                                           capture_output=True, text=True, check=True).stdout for each in (path, cut)]
                    self.assertEqual(*tags)

    def test_what_it_is_called_and_where_it_is_listed(self):
        """Beside what it was cut out of, whose time it has; a second one and one of a cut are told apart."""
        other = self.put(name="Recording_20261206-120001_kms.mp4")
        os.utime(other, (1_700_000_009, 1_700_000_009))
        cuts = [self.trim(2, 4)[0], self.trim(4, 6)[0]]
        cuts.append(self.trim(0, 1, cuts[1])[0])
        stem = self.NAME[:-4]
        self.assertEqual(cuts, [f"{stem}_cut.mp4", f"{stem}_cut_2.mp4", f"{stem}_cut_3.mp4"])
        # Of a copy, which has a number of its own; the recording's own number stays.
        for name in ("kms", "kms_replay_2", "replay_recovered_2"):
            for cut in ("", "_cut", "_cut_2", "_cut_2_2", "_cut_2_13"):
                self.assertEqual(main.trim_name(f"Recording_20270101-120000_{name}{cut}.mp4"), f"Recording_20270101-120000_{name}_cut.mp4")
        listed = os.listdir(self.videos)
        for order in (sorted(listed), sorted(listed, reverse=True)):
            with unittest.mock.patch.object(main.os, "listdir", lambda _: order):
                self.assertEqual([item["name"] for item in main.list_recordings()], [os.path.basename(other), cuts[2], cuts[1], cuts[0], self.NAME])
        self.assertEqual({os.path.getmtime(os.path.join(self.videos, name)) for name in (self.NAME, *cuts)}, {1_700_000_000.25})
        # The panel's newest is the list's, found with either.
        os.unlink(other)
        main.refresh_latest(main.list_recordings())
        self.assertEqual(os.path.basename(main.state.latest_file), cuts[2])
        self.assertEqual(os.path.basename(main.survey_recordings(self.videos)[0]), cuts[2])
        self.trim(0, 1)
        self.assertEqual((os.path.basename(main.state.latest_file), main.state.recordings), (f"{stem}_cut_4.mp4", 5))

    def test_the_tenth_is_after_the_ninth(self):
        names = [self.NAME] + [self.NAME[:-4] + end + ".mp4" for end in ("_cut", *(f"_cut_{n}" for n in range(2, 12)))]
        for name in names[1:]:
            os.utime(self.put(name=name), (1_700_000_000.75, 1_700_000_000.75))
        self.assertEqual([item["name"] for item in main.list_recordings()], names[::-1])
        self.assertEqual(os.path.basename(main.survey_recordings(self.videos)[0]), names[-1])
        os.utime(os.path.join(self.videos, self.NAME))
        self.assertEqual([main.list_recordings()[0]["name"], os.path.basename(main.survey_recordings(self.videos)[0])], [self.NAME] * 2)

    def test_it_is_not_moved_away_meanwhile(self):
        """A move that was asked for first, and whose folder takes long to look at."""
        elsewhere, looking, go_on = os.path.join(self.temp.name, "elsewhere"), asyncio.Event(), asyncio.Event()
        os.mkdir(elsewhere)

        async def look(folder):
            if folder == elsewhere:
                looking.set()
                await go_on.wait()
            return ""

        async def scenario():
            move = asyncio.create_task(main.start_transfer([self.NAME], elsewhere, "move"))
            await looking.wait()
            self.assertEqual(await main.start_trim(self.NAME, 0, 4), "")
            go_on.set()
            self.assertEqual(await move, "transfer_busy")
            await main.state.transfer_task
            self.assertEqual(main.state.transfer["done"], 1)
        with unittest.mock.patch.object(main, "check_output_dir", look):
            asyncio.run(scenario())
        self.assertEqual((sorted(os.listdir(self.videos)), os.listdir(elsewhere)), (sorted([self.NAME, self.NAME[:-4] + "_cut.mp4"]), []))

    def test_the_user_makes_it(self):
        with RootWatch(self.temp.name) as watch:
            self.trim(2, 4)
        self.assertEqual((watch.writes, watch.root_commands), ([], []))
        self.assertIn("ffmpeg", {command[0] for _, command in watch.user_commands})

    def test_what_cannot_be_cut(self):
        for start, end, name in ((2, 2.4, self.NAME), (5, 3, self.NAME), (9, 9.5, self.NAME), (float("nan"), 4, self.NAME), (0, float("inf"), self.NAME), ("0", 4, self.NAME),
                                 (True, 4, self.NAME), (None, 4, self.NAME), (0, 4, "../x.mp4"), (0, 4, "Recording_gone.mp4"), (0, 4, None)):
            with self.subTest((start, end, name)):
                self.assertEqual(self.trim(start, end, name), ("transfer_invalid", None))
        size = os.path.getsize(os.path.join(self.videos, self.NAME))
        needed = int(size * (6.35 - 3.35) / 9) + main.TRANSFER_SPARE_BYTES  # a little under 3 s, as floats have it
        for free, told in ((needed - 1, "transfer_no_space"), (needed, self.NAME[:-4] + "_cut.mp4")):
            with unittest.mock.patch.object(main.shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(10 ** 12, 0, free)):
                self.assertEqual(self.trim(3.35, 6.35)[0], told)
        with unittest.mock.patch.object(main, "check_output_dir", unittest.mock.AsyncMock(return_value="not writable")):
            self.assertEqual(self.trim(0, 4)[0], "transfer_not_writable")
        main.state.transfer["running"] = True
        self.assertEqual(self.trim(0, 4)[0], "transfer_busy")

    def test_files_that_say_nonsense_of_themselves(self):
        """Told as not to be cut, whatever they hold: these are read as root."""
        whole = self.read(self.source())
        path = os.path.join(self.videos, self.NAME)

        def told(data):
            with open(path, "wb") as file:
                file.write(data)
            with self.assertLogs(main.log, "WARNING"):
                self.assertIsNone(asyncio.run(main.Plugin().trim_points(self.NAME)))
                self.assertEqual(self.trim(0, 4)[0], "transfer_invalid")

        def changed(kind, offset, value):
            at = whole.index(kind) + 4 + offset
            return whole[:at] + value + whole[at + len(value):]
        for name, data in (("empty", b""), ("no MP4", b"x" * 5000), ("cut short", whole[:whole.index(b"stss") + 9]), ("no keyframes", whole.replace(b"stss", b"free", 1)),
                           ("a table larger than its box", changed(b"stts", 4, b"\xff\xff\xff\xff")), ("keyframes past the end", changed(b"stss", 28, b"\x7f\xff\xff\xff")),
                           ("no time scale", changed(b"mdhd", 12, bytes(4))), ("two edits", changed(b"elst", 4, b"\0\0\0\2")), ("no lengths", changed(b"stts", 4, bytes(4)))):
            with self.subTest(name):
                told(data)
        # Or more than any recording has: not read into memory.
        for limit in ("MP4_TABLE_LIMIT", "MP4_KEYS_LIMIT"):
            table = main.mp4_table

            def lower(handle, place, kind, layout, most=8 if limit == "MP4_TABLE_LIMIT" else main.MP4_TABLE_LIMIT):
                return table(handle, place, kind, layout, 8 if limit == "MP4_KEYS_LIMIT" and most == main.MP4_KEYS_LIMIT else most)
            with self.subTest(limit), unittest.mock.patch.object(main, "mp4_table", lower):
                told(whole)
        os.unlink(path)
        os.symlink(self.source(), path)
        with self.assertLogs(main.log, "WARNING"):
            self.assertIsNone(asyncio.run(main.Plugin().trim_points(self.NAME)))

    def test_one_that_fails_leaves_nothing(self):
        def fails(path, part, start, end):
            return ["sh", "-c", 'head -c 100000 /dev/zero > "$1"; head -c 200000 /dev/zero | tr "\\0" x >&2; echo "No space left on device" >&2; exit 1', "sh", part]
        with unittest.mock.patch.object(main, "trim_cmd", fails), self.assertLogs(main.log, "ERROR") as logs:
            name, view = self.trim(0, 4)
        self.assertEqual((name, view["done"], view["failed"], view["error"], view["running"]), ("", 0, 1, "transfer_failed", False))
        self.assertEqual((os.listdir(self.videos), main.state.parts), ([self.NAME], set()))
        self.assertIn("No space left on device", logs.output[0])
        self.assertTrue(logs.records[0].getMessage().startswith("trimming "))
        # As the log view has it.
        self.assertEqual(os.path.basename(main.LOG_FILE_FAILED_RE.match(logs.records[0].getMessage())["a"]), self.NAME)

    def test_it_can_be_cancelled(self):
        def slow(path, part, start, end):
            return ["sh", "-c", 'head -c 1000 /dev/zero > "$1"; exec sleep 30', "sh", part]

        async def scenario():
            self.assertEqual((await main.Plugin().trim_recording(self.NAME, 0, 4))["error"], "")
            while not main.state.transfer["current_bytes"]:
                await asyncio.sleep(0.02)
            self.assertTrue(main.update_busy())
            self.assertEqual(await main.start_transfer([self.NAME], self.temp.name, "copy"), "transfer_busy")
            await main.cancel_transfer()
            view = main.transfer_view()
            self.assertEqual((view["running"], view["cancelled"], view["done"], view["failed"], view["name"]), (False, True, 0, 0, ""))
        started = time.monotonic()
        with unittest.mock.patch.multiple(main, trim_cmd=slow, TRANSFER_POLL_SEC=0.05):
            asyncio.run(scenario())
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual((os.listdir(self.videos), main.state.parts), ([self.NAME], set()))

    def test_on_a_drive_it_is_there_before_it_is_listed(self):
        """Written through before it has its name; one that is not is no cut."""
        running, seen = main.run_user, []

        async def run_user(command, *args, **kwargs):
            if command[0] == "sync":
                seen.append((os.path.basename(command[-1]), sorted(os.listdir(self.videos))))
                if fails:
                    return 1, "Input/output error"
            return await running(command, *args, **kwargs)
        cut = self.NAME[:-4] + "_cut.mp4"
        with unittest.mock.patch.multiple(main, run_user=run_user, on_removable=lambda _: True):
            fails = False
            self.assertEqual(self.trim(0, 4)[0], cut)
            self.assertEqual(seen, [(f".{cut}.part", [f".{cut}.part", self.NAME]), ("videos", sorted([self.NAME, cut]))])
            os.unlink(os.path.join(self.videos, cut))
            fails = True
            with self.assertLogs(main.log, "ERROR"):
                self.assertEqual(self.trim(0, 4)[1]["error"], "transfer_failed")
        self.assertEqual(os.listdir(self.videos), [self.NAME])


class Lifecycle(unittest.TestCase):
    def test_what_a_slow_drive_is_behind_with_is_waited_for(self):
        """zerocopy.py ends the file with all it holds; not on a drive that is gone, nor what ffmpeg does."""
        with tempfile.TemporaryDirectory() as folder:
            for zerocopy, work_dir, code in ((True, folder, 0), (True, folder + "/gone", -9), (False, folder, -9), (True, "", -9)):
                async def scenario():
                    main.state = main.State()
                    main.state.zerocopy, main.state.work_dir = zerocopy, work_dir
                    main.state.video = process = await asyncio.create_subprocess_exec(
                        sys.executable, "-c", "import signal, sys, time\nsignal.signal(signal.SIGINT, lambda *_: (time.sleep(0.6), sys.exit()))\n"
                        "print(flush=True)\ntime.sleep(20)", stdout=subprocess.PIPE)
                    await process.stdout.readline()
                    await main.stop_capture()
                    return process.returncode
                with self.subTest(zerocopy=zerocopy, work_dir=work_dir), unittest.mock.patch.object(main, "STOP_TIMEOUT_SEC", 0.2):
                    self.assertEqual(asyncio.run(scenario()), code)

    def setUp(self):
        Lifecycle.prepare(self)
        # Without copies, as KMS records (from_the_planes); the sound by audio_cmd, whose
        # stand-in needs no sound server.
        fakes = unittest.mock.patch.multiple(
            main, zerocopy_wanted=lambda: True, _zerocopy_ok=True, _zerocopy_sound_ok=False, ScreenGrabber=NoScreen,
            zerocopy_planes_cmd=from_the_planes(synthetic_video),
            zerocopy_pw_cmd=unittest.mock.Mock(side_effect=AssertionError("the real gamescope stream")))
        fakes.start()
        self.addCleanup(fakes.stop)

    def prepare(self):
        """What every test that records starts from: nothing of the user's, nor of the real screen."""
        self.temp = tempfile.TemporaryDirectory()
        self.originals = (main.OUTPUT_DIR, main.audio_cmd, main.set_composite_force)
        main.OUTPUT_DIR = self.temp.name
        self.state_class = main.State

        class KmsState(self.state_class):
            def __init__(self):
                super().__init__()
                self.prefs["method"] = "kms"

        main.State = KmsState
        main.audio_cmd = synthetic_audio
        self.composite = []
        self.root_prop_originals = main.read_root_prop, main.write_root_prop
        self.restore_file = main.RESTORE_FILE
        main.RESTORE_FILE = os.path.join(self.temp.name, "restore.json")

        async def record_composite(enabled):
            self.composite.append(enabled)
            return True

        async def no_read(name):
            return "0"

        async def no_write(name, value):
            return True
        main.set_composite_force = record_composite
        # Mura correction is off by default, so keep tests away from the real display.
        main.read_root_prop, main.write_root_prop = no_read, no_write

    def each_way(self, video, count=3):
        """Recordings chosen to be KMS with video in the place of each way in turn: the planes,
        PipeWire where those do not start, and GStreamer where that does not either. Yields the
        way, and the ways tried so far. count: how many of the three, 1 for a video that is
        itself what does not start."""
        for way in ("kms", "pw", "gst")[:count]:
            tried = []

            def of(name):
                def command(*args):
                    tried.append(name)
                    return (video if ways.index(name) >= ways.index(way) else not_starting)(*args)
                return command
            ways = ["kms", "pw", "gst"]
            with unittest.mock.patch.multiple(
                    main, zerocopy_planes_cmd=from_the_planes(of("kms")), zerocopy_pw_cmd=from_the_stream(of("pw")),
                    pw_source_cmd=lambda *_: ["sleep", "60"],
                    pw_encode_cmd=from_gstreamer(of("gst"))):
                self.composite.clear()
                yield way, tried

    def record_a_second(self, **prefs):
        """A recording with those prefs: (state.hdr meanwhile, the error it ended with)."""
        async def scenario():
            main.state = main.State()
            main.state.prefs.update(prefs)
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            hdr = main.state.hdr
            await asyncio.sleep(1)
            await main.finish_recording()
            return hdr, main.state.error
        return asyncio.run(scenario())

    def tearDown(self):
        main.State = self.state_class
        main.OUTPUT_DIR, main.audio_cmd, main.set_composite_force = self.originals
        main.read_root_prop, main.write_root_prop = self.root_prop_originals
        main.RESTORE_FILE = self.restore_file
        main._planes_unreadable.clear()
        self.temp.cleanup()

    def test_record_and_mux(self):
        async def scenario():
            main.state = main.State()
            main.state.prefs["quality"] = "preset_default"
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            await asyncio.sleep(3)
            await main.finish_recording()
            self.assertEqual(main.state.status, "idle")
            self.assertEqual(main.state.error, "")
            return main.state.last_file

        for way, _ in self.each_way(synthetic_video):
            output = asyncio.run(scenario())
            self.assertEqual(self.composite, [False])  # never forced from here, whichever way
            tags = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=color_range", "-of", "csv=p=0", output],
                capture_output=True, text=True, check=True,
            ).stdout.strip().strip(",")
            self.assertNotEqual(tags, "pc", way)
            streams = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0", output],
                capture_output=True, text=True, check=True,
            ).stdout.split()
            self.assertEqual(sorted(s.strip(",") for s in streams), ["aac", "h264"])
            self.assertEqual([p for p in os.listdir(self.temp.name) if p.startswith(".rec-")], [])

    def test_capture_writes_nothing_as_root(self):
        """The default save folder as a link: recording works, as the user, and root
        writes, chowns or deletes nothing there. Nothing runs as root, whichever way records."""
        target = os.path.join(self.temp.name, "target")
        os.makedirs(target)
        main.OUTPUT_DIR = os.path.join(self.temp.name, "Videos", "ScreenRecorder")
        os.makedirs(os.path.dirname(main.OUTPUT_DIR))
        os.symlink(target, main.OUTPUT_DIR)
        before = os.stat(target)

        async def scenario():
            main.state = main.State()
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            await asyncio.sleep(2)
            await main.finish_recording()
            return main.state.last_file

        for way, _ in self.each_way(synthetic_video):
            # The whole tree: the save folder, the link's target and restore.json.
            with RootWatch(self.temp.name) as watch:
                output = asyncio.run(scenario())
            self.assertEqual(watch.writes, [], way)
            self.assertEqual(watch.root_commands, [], way)
            self.assertTrue(all(uid == os.getuid() for uid, _ in watch.user_commands))
            self.assertEqual(os.path.dirname(output), main.OUTPUT_DIR)
            self.assertTrue(os.path.exists(os.path.join(target, os.path.basename(output))))
        after = os.stat(target)
        self.assertEqual((after.st_uid, after.st_gid, after.st_mode), (before.st_uid, before.st_gid, before.st_mode))
        self.assertTrue(os.path.islink(main.OUTPUT_DIR))

    def test_settings_files_never_follow_links(self):
        """prefs.json and restore.json: links where the file goes, where a temporary
        file or a shader went, or in place of the settings folder never change what
        they point to."""
        home = os.path.join(self.temp.name, "home")
        settings = os.path.join(home, "settings")
        target = os.path.join(self.temp.name, "target")
        os.makedirs(settings)
        os.makedirs(target)
        secret = os.path.join(target, "secret")
        with open(secret, "w") as handle:
            handle.write("keep")
        saved = (main.USER_HOME, main.SETTINGS_DIR, main.PREFS_FILE, main.RESTORE_FILE, main.OLD_THUMB_DIR,
                 main.OLD_SHADER_CACHE)
        main.USER_HOME, main.SETTINGS_DIR = home, settings
        # Root's own, of the versions that recorded through ffmpeg: it goes as this one loads.
        var = tempfile.TemporaryDirectory()
        self.addCleanup(var.cleanup)
        main.OLD_SHADER_CACHE = shaders = os.path.join(var.name, "libplacebo")
        os.mkdir(shaders)
        open(os.path.join(shaders, "a"), "w").close()
        main.PREFS_FILE = os.path.join(settings, "prefs.json")
        main.RESTORE_FILE = os.path.join(settings, "restore.json")
        main.OLD_THUMB_DIR = os.path.join(settings, "thumbnails")
        for name in ("prefs.json", "prefs.json.tmp", "restore.json.tmp", main.SHADER_NAME, main.DECK_SHADER_NAME):
            os.symlink(secret, os.path.join(settings, name))

        async def scenario():
            main.state = main.State()
            main.save_prefs()
            main.state.prefs["fps"] = 30
            main.save_prefs()
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            # Written while recording, as the user.
            with open(main.RESTORE_FILE) as handle:
                self.assertTrue(json.load(handle)["composite_force"])
            await asyncio.sleep(1)
            await main.finish_recording()
            self.assertEqual(main.state.error, "")
            # Loading again: the prefs as saved, the old shader files go (the links, not their targets).
            await main.Plugin()._main()
            return main.state.prefs["fps"]

        os.symlink(target, os.path.join(home, "linked"))
        try:
            with RootWatch(self.temp.name) as watch:
                self.assertEqual(asyncio.run(scenario()), 30)
                # The settings folder swapped for a link is not written into.
                main.SETTINGS_DIR = os.path.join(home, "linked")
                main.PREFS_FILE = os.path.join(main.SETTINGS_DIR, "prefs.json")
                main.save_prefs()
        finally:
            (main.USER_HOME, main.SETTINGS_DIR, main.PREFS_FILE, main.RESTORE_FILE, main.OLD_THUMB_DIR,
             main.OLD_SHADER_CACHE) = saved
        self.assertEqual((watch.writes, watch.root_commands), ([], []))
        with open(secret) as handle:
            self.assertEqual(handle.read(), "keep")
        self.assertEqual(os.listdir(target), ["secret"])
        self.assertEqual(os.listdir(var.name), [])
        self.assertFalse(os.path.islink(os.path.join(settings, "prefs.json")))
        self.assertFalse(os.path.lexists(os.path.join(settings, "restore.json")))
        self.assertFalse(os.path.lexists(os.path.join(settings, main.SHADER_NAME)))
        self.assertFalse(os.path.lexists(os.path.join(settings, main.DECK_SHADER_NAME)))

    def test_records_at_30_fps(self):
        async def scenario():
            main.state = main.State()
            main.state.prefs["fps"] = 30
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            self.assertEqual(main.state.fps, 30)
            await asyncio.sleep(2)
            await main.finish_recording()
            return main.state.last_file

        output = asyncio.run(scenario())
        rate = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=avg_frame_rate", "-of", "csv=p=0", output],
            capture_output=True, text=True, check=True,
        ).stdout.strip().strip(",")
        numerator, denominator = (int(v) for v in rate.split("/"))
        self.assertAlmostEqual(numerator / denominator, 30, delta=0.1)

    def test_monitor_saves_when_capture_dies(self):
        async def scenario():
            main.state = main.State()
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            await asyncio.sleep(2)
            main.state.video.kill()
            monitor = main.state.monitor
            await asyncio.wait_for(monitor, 20)
            return main.state.error, main.state.last_file, main.state.status

        error, output, status = asyncio.run(scenario())
        self.assertEqual((error, status), ("capture_stopped", "idle"))
        self.assertEqual(self.composite, [False])
        self.assertTrue(os.path.exists(output))

    def test_a_capture_that_records_no_more_is_saved_at_once(self):
        """It ends its file before it ends itself, which takes a slow card long (zerocopy.say_over)."""
        async def scenario():
            main.state = main.State()
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            await asyncio.sleep(1.2)
            capture_log, video, monitor = main.state.capture_log, main.state.video, main.state.monitor
            capture_log.take("progress=continue")
            await asyncio.sleep(1.2)
            self.assertEqual(main.state.status, "recording")
            capture_log.take("progress=end")
            began = time.monotonic()
            while main.state.status == "recording" and time.monotonic() - began < 5:
                await asyncio.sleep(0.02)
            self.assertEqual((main.state.status, video.returncode), ("saving", None))
            self.assertLess(time.monotonic() - began, 1.5)
            await video.wait()
            capture_log.take("[error] zerocopy: writing the video: No space left on device")  # said last
            await asyncio.wait_for(monitor, 20)
            self.assertEqual((main.state.error, main.state.status, main.state.finished), ("capture_stopped", "idle", 1))
            self.assertEqual(main.state.error_detail, "zerocopy: writing the video: No space left on device")
        asyncio.run(scenario())

    def test_sleep_ends_the_recording(self):
        """Found by the watch, or before it: the capture ended by the sleep, or a stop by hand."""
        async def scenario(how):
            main.state = main.State()
            began = time.monotonic()
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            await asyncio.sleep(2)
            monitor, length = main.state.monitor, []
            mux_cmd = main.mux_cmd
            main.mux_cmd = lambda *args, **named: (length.append(args[-1]), mux_cmd(*args, **named))[1]
            main.time_asleep = lambda: asleep() + 20
            try:
                if how == "capture":
                    main.state.video.kill()
                    await main.finish_recording("capture_stopped")
                elif how == "hand":
                    await main.finish_recording()
                await asyncio.wait_for(monitor, 20)
            finally:
                main.time_asleep, main.mux_cmd = asleep, mux_cmd
            self.assertEqual((main.state.error, main.state.error_detail, main.state.status, main.state.finished),
                             ("slept", "", "idle", 1), how)
            self.assertTrue(os.path.exists(main.state.last_file))
            # None of the 20 s asleep is in it, however long the recording took to start and end.
            self.assertTrue(1 < length[0] < time.monotonic() - began, length)
            # The next is a recording of its own.
            await main.start_recording()
            await asyncio.sleep(1.5)
            self.assertEqual((main.state.status, main.state.error), ("recording", ""))
            await main.finish_recording()
            self.assertEqual(main.state.error, "")

        asleep = main.time_asleep
        for how in ("watch", "capture", "hand"):
            asyncio.run(scenario(how))

    def test_a_coming_sleep_saves_the_recording(self):
        """Told by logind before it comes: saved while the sleep is held off, then let go."""
        pid_file = os.path.join(self.temp.name, "hold.pid")
        told = "/org/freedesktop/login1: org.freedesktop.login1.Manager.PrepareForSleep (true,)"
        holding = []

        async def scenario():
            main.state = main.State()
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            watch = main.state.sleep_watch
            for _ in range(150):
                if main.state.status == "idle":
                    break
                await asyncio.sleep(0.1)
            await asyncio.wait_for(watch, 5)

        def hold_alive():
            with open(pid_file) as file:
                return os.path.exists(f"/proc/{file.read().strip()}")

        async def mux_recording(*args, **kwargs):
            holding.append(hold_alive())
            return await mux(*args, **kwargs)

        cmds, mux = main.sleep_watch_cmds, main.mux_recording
        main.sleep_watch_cmds = lambda: (["sh", "-c", f"sleep 2; echo '{told}'; exec sleep 60"],
                                         ["sh", "-c", f"echo $$ > {pid_file}; exec sleep 60"])
        main.mux_recording = mux_recording
        try:
            asyncio.run(scenario())
        finally:
            main.sleep_watch_cmds, main.mux_recording = cmds, mux
        self.assertEqual((main.state.error, main.state.error_detail, main.state.finished), ("slept", "", 1))
        self.assertTrue(os.path.exists(main.state.last_file))
        self.assertEqual(holding, [True])  # held off while saving
        self.assertFalse(hold_alive())  # and let go after

    def test_a_recording_goes_on_without_hearing_of_sleep(self):
        """No watch: the recording is as before. A stop by hand lets the hold go."""
        pid_file = os.path.join(self.temp.name, "hold.pid")

        async def scenario(listen):
            main.state = main.State()
            main.sleep_watch_cmds = lambda: (listen, ["sh", "-c", f"echo $$ > {pid_file}; exec sleep 60"])
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            watch = main.state.sleep_watch
            await asyncio.sleep(1.5)
            self.assertEqual(main.state.status, "recording")
            await main.finish_recording()
            await asyncio.wait_for(asyncio.gather(watch, return_exceptions=True), 5)

        cmds = main.sleep_watch_cmds
        try:
            for listen in (["/nonexistent/gdbus"], ["sleep", "60"]):
                with self.assertLogs(main.log, logging.INFO) as logs:
                    asyncio.run(scenario(listen))
                self.assertEqual((main.state.error, main.state.finished), ("", 1), listen)
                if listen[0] == "sleep":
                    with open(pid_file) as file:
                        self.assertFalse(os.path.exists(f"/proc/{file.read().strip()}"))
                else:
                    self.assertTrue(any("cannot hear of a sleep" in line for line in logs.output))
        finally:
            main.sleep_watch_cmds = cmds

    def test_the_sleep_watch_ends_with_the_plugin(self):
        """The real commands: the plugin killed, neither the hold nor the listener stays."""
        script = ("import asyncio, sys\n"
                  f"sys.path.insert(0, {str(pathlib.Path(main.__file__).resolve().parent)!r})\n"
                  "import main\n"
                  "main.state = main.State()\n"
                  "asyncio.run(main.watch_sleep())\n")
        plugin = subprocess.Popen([sys.executable, "-I", "-c", script])
        left = []

        def children(pid):
            try:
                with open(f"/proc/{pid}/task/{pid}/children") as file:
                    return [int(child) for child in file.read().split()]
            except OSError:
                return []

        def holding(pid):
            held = subprocess.run(["systemd-inhibit", "--list", "--no-pager", "--no-legend"],
                                  capture_output=True, text=True, check=True).stdout
            return any(str(pid) in line.split() for line in held.splitlines())

        try:
            for _ in range(100):
                watch = children(plugin.pid)
                if len(watch) == 2 and all(children(pid) or "gdbus" in open(f"/proc/{pid}/cmdline").read()
                                           for pid in watch):
                    break
                time.sleep(0.05)
            self.assertEqual(len(watch), 2, "the watch did not start")
            hold = next(pid for pid in watch if children(pid))
            self.assertTrue(holding(hold))
            left[:] = watch + children(hold)
            plugin.kill()
            plugin.wait()
            for _ in range(60):
                if not any(os.path.exists(f"/proc/{pid}") for pid in left):
                    break
                time.sleep(0.05)
            self.assertEqual([pid for pid in left if os.path.exists(f"/proc/{pid}")], [])
            self.assertFalse(holding(hold))
        finally:
            plugin.kill()
            plugin.wait()
            for pid in left + children(plugin.pid):
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)  # what a failing run leaves

    def test_a_capture_ends_with_the_plugin(self):
        """The plugin killed while recording: its sound capture, as start_capture runs
        it, finishes as it would when stopped instead of recording until a reboot."""
        out = os.path.join(self.temp.name, "audio.mka")
        script = ("import asyncio, sys, time\n"
                  f"sys.path.insert(0, {str(pathlib.Path(main.__file__).resolve().parent)!r})\n"
                  "import main\n"
                  "main.state = main.State()\n"
                  "async def run():\n"
                  "    await main.spawn(main.audio_cmd('@DEFAULT_SINK@', sys.argv[1]), main.ProcessLog())\n"
                  "    await asyncio.sleep(60)\n"
                  "asyncio.run(run())\n")
        plugin = subprocess.Popen([sys.executable, "-I", "-c", script, out])
        left = []

        def children(pid):
            try:
                with open(f"/proc/{pid}/task/{pid}/children") as file:
                    return [int(child) for child in file.read().split()]
            except OSError:
                return []

        try:
            for _ in range(200):
                left[:] = children(plugin.pid)
                if left and main.file_has_data(out):
                    break
                time.sleep(0.05)
            self.assertTrue(left and main.file_has_data(out), "the capture did not start")
            plugin.kill()
            plugin.wait()
            for _ in range(100):
                if not any(os.path.exists(f"/proc/{pid}") for pid in left):
                    break
                time.sleep(0.05)
            self.assertEqual([pid for pid in left if os.path.exists(f"/proc/{pid}")], [])
            # Asked to finish, not killed: what it wrote can be read to the end.
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                    "-of", "csv=p=0", out], capture_output=True, text=True)
            self.assertEqual(probe.returncode, 0, probe.stderr)
        finally:
            plugin.kill()
            plugin.wait()
            for pid in left:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)  # what a failing run leaves

    def test_a_save_ends_with_the_plugin(self):
        """The plugin killed while saving, as Decky does 5 s after asking it to end: its
        ffmpeg goes too, so that recovering the capture has the file to itself."""
        work_dir = os.path.join(self.temp.name, ".rec-20261225-120000")
        os.makedirs(work_dir)
        seconds = 400
        subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", f"testsrc2=s=320x200:r=10:d={seconds}", "-c:v", "libx264",
                                             "-preset", "ultrafast", os.path.join(work_dir, "video.mkv")], check=True)
        for name in ("audio", "mic"):  # mixed into one, which takes a while
            subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", f"sine=f=440:d={seconds}", "-ac", "2", "-c:a", "pcm_s16le",
                                                 os.path.join(work_dir, name + ".mka")], check=True)
        script = ("import asyncio, sys\n"
                  f"sys.path.insert(0, {str(pathlib.Path(main.__file__).resolve().parent)!r})\n"
                  "import main\n"
                  "main.state = main.State()\n"
                  "asyncio.run(main.mux_recording(sys.argv[1], 'kms'))\n")
        plugin = subprocess.Popen([sys.executable, "-I", "-c", script, work_dir])
        left = []
        try:
            for _ in range(500):
                if main.file_has_data(os.path.join(work_dir, main.SAVE_PART)):
                    break
                time.sleep(0.02)
            with open(f"/proc/{plugin.pid}/task/{plugin.pid}/children") as file:
                left = [int(child) for child in file.read().split()]
            self.assertTrue(left, "the save was over too soon")
            plugin.kill()
            plugin.wait()
            for _ in range(20):
                if not any(os.path.exists(f"/proc/{pid}") for pid in left):
                    break
                time.sleep(0.05)
            self.assertEqual([pid for pid in left if os.path.exists(f"/proc/{pid}")], [])
        finally:
            plugin.kill()
            plugin.wait()
            for pid in left:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)  # what a failing run leaves
        main.state = main.State()
        asyncio.run(main.recover_leftovers())
        self.assertEqual((main.state.error, main.state.finished), ("", 1), main.state.error_detail)
        self.assertFalse(os.path.exists(work_dir))
        self.assertEqual(subprocess.run(["ffmpeg", "-v", "error", "-i", main.state.last_file, "-f", "null", "-"],
                                        capture_output=True, text=True).stderr, "")
        length = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                 main.state.last_file], capture_output=True, text=True, check=True).stdout
        self.assertAlmostEqual(float(length), seconds, delta=0.2)

    def test_unfinished_copies_are_cleared_away(self):
        """As the plugin loads and as the save folder comes back; only files it made, and
        not one being copied."""
        old = ".Recording_20261225-120000_pw_replay.mp4.part"
        others = ("Recording_20261225-120000_pw.mp4", "Recording_20261225-120000_pw.mp4.part", ".Recording_.mp4.part",
                  ".Recording_20261225 120000.mp4.part", ".Recording_20261225-120000_pw.mkv.part", ".notes.mp4.part",
                  ".Recording_20261225-120000_pw.mp4.part2", ".Recording_20261225-120000_pw.mp4")
        linked = ".Recording_20261225-120001_pw.mp4.part"
        folder = ".Recording_20261225-120002_pw.mp4.part"
        copying = ".Recording_20261225-120003_pw.mp4.part"
        source = os.path.join(self.temp.name, "source")
        os.mkdir(source)
        source = os.path.join(source, copying[1:-len(".part")])
        os.mkfifo(source)

        def path(name):
            return os.path.join(self.temp.name, name)

        def write_old():
            with open(path(old), "w") as file:
                file.write("half of it")

        async def scenario():
            for name in others:
                open(path(name), "w").close()
            os.symlink(path(others[0]), path(linked))
            os.mkdir(path(folder))
            job = {"cancel": False, "process": None, "current_bytes": 0}
            with open(source, "r+b", buffering=0) as feed:  # both ends, so that dd waits for more
                task = asyncio.create_task(main.copy_file(job, source, path(copying[1:-len(".part")])))
                while not os.path.exists(path(copying)):
                    await asyncio.sleep(0.01)
                write_old()
                with RootWatch(self.temp.name) as watch:
                    await main.recover_leftovers()
                self.assertEqual(watch.writes + watch.root_commands, [])
                self.assertEqual([command for _, command in watch.user_commands], [["rm", "-f", "--", path(old)]])
                self.assertFalse(os.path.lexists(path(old)))
                write_old()
                main.state.output_present = False
                main.notice_save_folder_back()
                for _ in range(200):
                    if not os.path.lexists(path(old)):
                        break
                    await asyncio.sleep(0.01)
                left = set(os.listdir(self.temp.name))
                self.assertNotIn(old, left)
                self.assertLessEqual({*others, linked, folder, copying}, left)
                feed.write(b"all of it")
            self.assertTrue(await task)
            with open(path(copying[1:-len(".part")]), "rb") as file:
                self.assertEqual(file.read(), b"all of it")
            # Nothing copies it any more: one of its name is an old one again.
            os.rename(path(copying[1:-len(".part")]), path(copying))
            await main.recover_leftovers()
            self.assertFalse(os.path.exists(path(copying)))
        main.state = main.State()
        asyncio.run(scenario())

    def test_sleep_watch_commands(self):
        listen, hold = main.sleep_watch_cmds()
        self.assertEqual(listen[:2], ["gdbus", "monitor"])
        self.assertIn("--mode=delay", hold)
        self.assertIn("--what=sleep", hold)
        self.assertEqual(hold[-1], "cat")  # lasts as long as its stdin
        self.assertTrue(main.SLEEP_SIGNAL_RE.search(
            "/org/freedesktop/login1: org.freedesktop.login1.Manager.PrepareForSleep (true,)"))
        self.assertFalse(main.SLEEP_SIGNAL_RE.search(
            "/org/freedesktop/login1: org.freedesktop.login1.Manager.PrepareForSleep (false,)"))

    def test_sound_after_a_sleep_is_left_out(self):
        """Its times are as much later as the sleep took."""
        with tempfile.TemporaryDirectory() as folder:
            video, whole, sound, out = (os.path.join(folder, name) for name in ("v.mkv", "w.mka", "a.mka", "o.mp4"))
            base = main.ffmpeg_base()
            subprocess.run(base + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=60:d=3", "-c:v", "mpeg4", video], check=True)
            subprocess.run(base + ["-f", "lavfi", "-i", "sine=f=440:d=4", "-ac", "2"] + main.audio_args() + [whole], check=True)
            subprocess.run(base + ["-i", whole, "-c", "copy", "-bsf:a", "setts=ts='if(gt(TS*TB,3.2),TS+10/TB,TS)'", sound],
                           check=True)
            for mic, mode, offsets in ((None, "mix", (0.1, 0.0)), (sound, "mix", (0.1, -0.1)), (sound, "separate", (0.1, -0.1))):
                subprocess.run(main.mux_cmd(video, sound, out, mic, mode, offsets=offsets, length=3.0), check=True)
                ends = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "packet=pts_time", "-of", "csv=p=0", out],
                                      capture_output=True, text=True, check=True).stdout.split()
                self.assertAlmostEqual(max(float(end.strip(",")) for end in ends), 3.0, delta=0.05)

    def record_with_mic(self, mode):
        originals = main.mic_cmd, main.default_source

        def synthetic_mic(_source, output, mono=False):
            channels = ["-ac", "1"] if mono else []
            return main.ffmpeg_base() + ["-re", "-f", "lavfi", "-i", "sine=f=1000"] + channels + main.audio_args() + [output]

        async def fake_source():
            return "test_mic"

        async def scenario():
            main.state = main.State()
            main.state.prefs.update(mic=True, mic_mode=mode)
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            await asyncio.sleep(2)
            await main.finish_recording()
            self.assertEqual(main.state.error, "", main.state.error_detail)
            return main.state.last_file

        main.mic_cmd, main.default_source = synthetic_mic, fake_source
        try:
            output = asyncio.run(scenario())
        finally:
            main.mic_cmd, main.default_source = originals
        return subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream_tags=handler_name",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", output],
            capture_output=True, text=True, check=True,
        ).stdout.split()

    def test_microphone_mixed(self):
        streams = self.record_with_mic("mix")
        self.assertEqual(len(streams), 1)
        self.assertTrue(streams[0].startswith("aac"))

    def test_microphone_mono(self):
        self.assertIn("-ac", main.mic_cmd("src", "m.mka", True))
        self.assertNotIn("-ac", main.mic_cmd("src", "m.mka"))

    def test_mono_microphone_mixes_with_stereo_game(self):
        temp = tempfile.TemporaryDirectory()
        try:
            base = main.ffmpeg_base()
            video, game, mic, out = (os.path.join(temp.name, n) for n in ("v.mkv", "a.mka", "m.mka", "o.mp4"))
            subprocess.run(base + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=30:d=2", "-c:v", "libx264", video], check=False)
            if not os.path.exists(video):
                subprocess.run(base + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=30:d=2", "-c:v", "mpeg4", video], check=True)
            subprocess.run(base + ["-f", "lavfi", "-i", "sine=f=440:d=2", "-ac", "2"] + main.audio_args() + [game], check=True)
            subprocess.run(base + ["-f", "lavfi", "-i", "sine=f=1000:d=2", "-ac", "1"] + main.audio_args() + [mic], check=True)
            for mode, expected in (("mix", ["2"]), ("separate", ["2", "1"])):
                for offsets in ((0.0, 0.0), (0.107, -0.112)):  # -ss on the game made the mix mono
                    subprocess.run(main.mux_cmd(video, game, out, mic, mode, offsets=offsets), check=True)
                    channels = subprocess.run(
                        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=channels", "-of", "csv=p=0", out],
                        capture_output=True, text=True, check=True,
                    ).stdout.split()
                    self.assertEqual(channels, expected, (mode, offsets))
        finally:
            temp.cleanup()

    def test_microphone_separate(self):
        self.assertEqual(self.record_with_mic("separate"), ["aac,Game", "aac,Microphone"])

    def safe_pipewire(self):
        """Recordings through GStreamer, as where none is possible without copies, of a test
        source in place of the gamescope stream."""
        without = unittest.mock.patch.object(main, "zerocopy_wanted", lambda: False)
        without.start()
        self.addCleanup(without.stop)
        original = main.pw_source_cmd

        def test_source(width, height, fps=60):
            return [
                "gst-launch-1.0", "-e", "-q", "videotestsrc", "is-live=true", "do-timestamp=true", "!",
                "videoconvert", "!", f"video/x-raw,format=NV12,width={width},height={height},framerate={fps}/1",
                "!", "fdsink", "fd=1",
            ]
        main.pw_source_cmd = test_source
        self.addCleanup(setattr, main, "pw_source_cmd", original)

    def outputs(self):
        return sorted(name for name in os.listdir(self.temp.name) if name.endswith(".mp4"))

    def test_both_methods_record(self):
        self.safe_pipewire()

        async def scenario(method):
            main.state = main.State()
            main.state.prefs["method"] = method
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            await asyncio.sleep(1.5)
            await main.finish_recording()
            return main.state.status, main.state.error, os.path.basename(main.state.last_file).rsplit("_", 1)[-1]

        # Composition is given back after the planes were read; PipeWire changes nothing on the
        # screen, and is what records where KMS was chosen but nothing goes without copies.
        for method, copies, made, composite in (("kms", False, "kms", [False]), ("kms", True, "pw", []), ("pw", True, "pw", [])):
            with self.subTest(method, copies=copies), unittest.mock.patch.object(main, "zerocopy_wanted", lambda: not copies):
                self.composite.clear()
                self.assertEqual(asyncio.run(scenario(method)), ("idle", "", f"{made}.mp4"))
                self.assertEqual(self.composite, composite)
        self.assertEqual(len(self.outputs()), 3)

    def test_state_events_follow_a_recording(self):
        """Each change is sent as it happens: nothing the watch reads is skipped."""
        sent = []

        class Decky:
            async def emit(self, name, payload):
                sent.append((name, payload))

        async def scenario():
            main.state = main.State()
            await main.start_recording()
            await asyncio.sleep(1)
            await main.finish_recording()
            await asyncio.sleep(0)
            one = len(sent)
            main.fail("mic_missing")
            await asyncio.sleep(0)
            return one

        self.addCleanup(setattr, main, "decky", main.decky)
        main.decky = Decky()
        one = asyncio.run(scenario())
        self.assertEqual({name for name, _ in sent}, {main.STATE_EVENT})
        states = [payload for _, payload in sent]
        self.assertEqual([p["seq"] for p in states], sorted({p["seq"] for p in states}))
        changes = [(p["status"], p["capturing"], p["finished"]) for p in states[:one]]
        self.assertEqual([c for i, c in enumerate(changes) if not i or c != changes[i - 1]], [
            ("starting", False, 0), ("starting", True, 0), ("recording", True, 0),
            ("saving", False, 0), ("idle", False, 1),
        ])
        # The frontend keeps Steam's menu from blurring the game from the first of them on.
        self.assertEqual({p["method"] for p in states}, {main.state.prefs["method"]})
        self.assertEqual((states[-1]["error"], states[-1]["error_count"]), ("mic_missing", 1))

    def test_state_events_without_decky_or_a_working_emit(self):
        class Broken:
            async def emit(self, name, payload):
                raise ConnectionError("gone")

        async def scenario():
            main.publish()
            main.fail("start_failed")
            await asyncio.sleep(0.05)

        main.state = main.State()
        self.addCleanup(setattr, main, "decky", main.decky)
        main.decky = None
        asyncio.run(scenario())
        self.assertFalse(main.snapshot()["events"])
        main.decky = Broken()
        asyncio.run(scenario())
        main.publish()  # no running loop: nothing is sent, nothing raised
        self.assertTrue(main.snapshot()["events"])
        self.assertEqual(main.state.error_count, 2)
        self.assertLess(main.watch_state()["seq"], main.snapshot()["seq"])

    def test_original_colors_are_restored(self):
        writes = []
        originals = main.read_root_prop, main.write_root_prop

        panel_props = {}

        async def fake_read(name):
            return panel_props.get(name, "0")

        async def fake_write(name, value):
            writes.append((name, value))
            return True

        async def scenario(labelset):
            main.state = main.State()
            main.state.color_labelset = labelset
            main.state.prefs["original_colors"] = "always"
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            await asyncio.sleep(1)
            await main.finish_recording()

        def run(panel, labelset):
            writes.clear()
            main.DECK_PANEL = panel
            asyncio.run(scenario(labelset))
            return list(writes)

        main.read_root_prop, main.write_root_prop = fake_read, fake_write
        panel, drm = main.DECK_PANEL, main.DRM_CLASS_DIR
        # No readable EDID: the label set and the Deck model decide.
        main.DRM_CLASS_DIR = os.path.join(self.temp.name, "no-drm")
        mura, wideness = main.MURA_DISABLED_PROP, main.GAMUT_WIDENESS_PROP
        try:
            # Deck OLED before Steam reports a label set: Native is the top of the range.
            self.assertEqual(run("oled", None), [(mura, "1"), (wideness, "1065353216"), (mura, "0"), (wideness, "0")])
            # Deck LCD: Native is the bottom (0.0); no mura correction.
            self.assertEqual(run("lcd", None), [(wideness, "0"), (wideness, "0")])
            # Another device with Steam's narrow-panel label set.
            self.assertEqual(run("", 2), [(wideness, "0"), (wideness, "0")])
            # Another device with an unknown range: nothing is touched.
            self.assertEqual(run("", 0), [])
            self.assertEqual(run("", None), [])
            # Night mode on and a warm color temperature: both reset, then put back.
            night, white = main.NIGHT_MODE_PROP, main.VIRTUAL_WHITE_PROP
            panel_props.update({night: "1061997773,1032730852,1064514355", white: "1051595899,1051931443"})
            self.assertEqual(run("lcd", None), [
                (wideness, "0"), (night, "0,1032730852,1064514355"), (white, "0,0"),
                (wideness, "0"), (night, "1061997773,1032730852,1064514355"), (white, "1051595899,1051931443"),
            ])
            # Already off and native: left alone.
            panel_props.update({night: "0,1032730852,1064514355", white: "0,0"})
            self.assertEqual(run("lcd", None), [(wideness, "0"), (wideness, "0")])
        finally:
            main.read_root_prop, main.write_root_prop = originals
            main.DECK_PANEL, main.DRM_CLASS_DIR = panel, drm

    def test_native_follows_lit_display_edid(self):
        """Native comes from the lit display's EDID gamut, before any label set or Deck model."""
        def edid(primaries):
            values = [round(c * 1024) for xy in primaries for c in xy] + [320, 337]
            low1 = (values[0] & 3) << 6 | (values[1] & 3) << 4 | (values[2] & 3) << 2 | (values[3] & 3)
            low2 = (values[4] & 3) << 6 | (values[5] & 3) << 4 | (values[6] & 3) << 2 | (values[7] & 3)
            block = bytearray(128)
            block[:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
            block[25], block[26] = low1, low2
            block[27:35] = bytes(v >> 2 for v in values)
            return bytes(block)

        def connector(name, enabled, primaries):
            folder = os.path.join(self.temp.name, "drm", name)
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, "enabled"), "w") as file:
                file.write(enabled + "\n")
            with open(os.path.join(folder, "edid"), "wb") as file:
                file.write(edid(primaries))

        oled = ((0.6797, 0.3193), (0.2373, 0.7227), (0.1377, 0.0498))
        srgb = ((0.6396, 0.3301), (0.2998, 0.5996), (0.1504, 0.0596))
        drm, panel = main.DRM_CLASS_DIR, main.DECK_PANEL
        main.DRM_CLASS_DIR = os.path.join(self.temp.name, "drm")
        main.DECK_PANEL = "oled"
        try:
            main.state = main.State()
            main.state.color_labelset = 1  # stale, from the built-in panel
            connector("card0-eDP-1", "enabled", oled)
            connector("card0-DP-1", "disabled", srgb)
            self.assertEqual(main.native_wideness(), 1.0)
            self.assertEqual(main.original_color_note(), "oled")
            # Switched to an external sRGB monitor: Native is the bottom, no mura.
            connector("card0-eDP-1", "disabled", oled)
            connector("card0-DP-1", "enabled", srgb)
            self.assertEqual(main.native_wideness(), 0.0)
            self.assertEqual(main.original_color_props(), {main.GAMUT_WIDENESS_PROP: "0"})
            # Steam's slider there still reads sRGB..Native: 0 is its sRGB end.
            self.assertEqual(main.original_color_note(), "plain.srgb")
        finally:
            main.DRM_CLASS_DIR, main.DECK_PANEL = drm, panel

    def test_wide_gamut_follows_gamescope(self):
        """Wide gamut is decided like gamescope: the red primary only, and a
        matching display profile's colorimetry before the EDID."""
        drm_dir = os.path.join(self.temp.name, "drm")
        scripts = os.path.join(self.temp.name, "scripts")
        os.makedirs(scripts)

        def lit(primaries, vendor="ABC", product=0x1234, model=""):
            folder = os.path.join(drm_dir, "card0-DP-1")
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, "enabled"), "w") as file:
                file.write("enabled\n")
            data = bytearray(panel_edid(vendor, product, model, hdr=False))
            if primaries:
                values = [round(c * 1024) for xy in primaries for c in xy] + [320, 337]
                data[25] = (values[0] & 3) << 6 | (values[1] & 3) << 4 | (values[2] & 3) << 2 | (values[3] & 3)
                data[26] = (values[4] & 3) << 6 | (values[5] & 3) << 4 | (values[6] & 3) << 2 | (values[7] & 3)
                data[27:35] = bytes(v >> 2 for v in values)
            with open(os.path.join(folder, "edid"), "wb") as file:
                file.write(bytes(data))

        p3 = ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060))
        adobe = ((0.64, 0.33), (0.21, 0.71), (0.15, 0.06))
        bt2020 = ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046))
        oled = ((0.6797, 0.3193), (0.2373, 0.7227), (0.1377, 0.0498))
        saved = main.DRM_CLASS_DIR
        main.DRM_CLASS_DIR = drm_dir
        try:
            main.state = main.State()
            for primaries, wide in ((p3, False), (adobe, False), (bt2020, True), (oled, True), (None, False)):
                lit(primaries)
                self.assertEqual(main.lit_display_wide((scripts,)), wide, primaries)
            # Wider than sRGB by area, yet not wide for gamescope: Native is 0.
            lit(adobe)
            self.assertEqual(main.native_wideness(), 0.0)
            # A profile like OneXPlayer F1 OLED's sets sRGB colorimetry over a wide EDID.
            with open(os.path.join(scripts, "panel.lua"), "w") as file:
                file.write('''local srgb = {
    r = { x = 0.6396, y = 0.3300 },
    g = { x = 0.2998, y = 0.5996 },
    b = { x = 0.1504, y = 0.0596 },
    w = { x = 0.3125, y = 0.3291 },
}
gamescope.config.known_displays.panel = {
    colorimetry = srgb,
    matches = function(display)
        if display.vendor == "OXP" and display.product == 0x0001 then return 5000 end
        return -1
    end
}
''')
            main.colorimetry_profiles.cache_clear()  # read once per plugin run
            lit(oled, "OXP", 0x0001)
            self.assertFalse(main.lit_display_wide((scripts,)))
            # The deck shader's gamut follows: the profile's colorimetry over the EDID's.
            primaries, white = main.panel_colorimetry((scripts,))
            self.assertEqual(primaries, ((0.6396, 0.33), (0.2998, 0.5996), (0.1504, 0.0596)))
            self.assertEqual(white, (0.3125, 0.3291))
            lit(oled, "ABC", 0x0001)
            self.assertTrue(main.lit_display_wide((scripts,)))
            primaries, white = main.panel_colorimetry((scripts,))
            self.assertAlmostEqual(primaries[0][0], 0.6797, places=2)
            # Deck OLED also matches Deck LCD's model list (narrow colorimetry),
            # but its own profile scores higher and sets none: the EDID decides.
            main.colorimetry_profiles.cache_clear()
            shipped = ("/usr/share/gamescope/scripts",)
            if os.path.isfile("/usr/share/gamescope/scripts/00-gamescope/displays/valve.steamdeck.lcd.lua"):
                lit(oled, "VLV", 0x3003, "ANX7530 U")
                self.assertTrue(main.lit_display_wide(shipped))
                self.assertAlmostEqual(main.panel_colorimetry(shipped)[0][0][0], 0.6797, places=3)
                # A Deck LCD (same model, no OLED product code) takes its profile's.
                lit(oled, "VLV", 0x3001, "ANX7530 U")
                self.assertFalse(main.lit_display_wide(shipped))
        finally:
            main.DRM_CLASS_DIR = saved

    def test_original_note_follows_hdr_and_current_vibrancy(self):
        """The description says what recording changes as the screen is now: HDR
        output takes vibrancy 0, and a vibrancy already there changes nothing."""
        wide = ((0.6797, 0.3193), (0.2373, 0.7227), (0.1377, 0.0498))
        narrow = ((0.62, 0.33), (0.31, 0.58), (0.155, 0.07))
        drm_dir = os.path.join(self.temp.name, "drm")

        def lit(name, primaries):
            for other in ("card0-eDP-1", "card0-DP-1"):
                folder = os.path.join(drm_dir, other)
                os.makedirs(folder, exist_ok=True)
                with open(os.path.join(folder, "enabled"), "w") as file:
                    file.write("enabled\n" if other == name else "disabled\n")
            values = [round(c * 1024) for xy in primaries for c in xy] + [320, 337]
            block = bytearray(128)
            block[:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
            block[25] = (values[0] & 3) << 6 | (values[1] & 3) << 4 | (values[2] & 3) << 2 | (values[3] & 3)
            block[26] = (values[4] & 3) << 6 | (values[5] & 3) << 4 | (values[6] & 3) << 2 | (values[7] & 3)
            block[27:35] = bytes(v >> 2 for v in values)
            with open(os.path.join(drm_dir, name, "edid"), "wb") as file:
                file.write(bytes(block))

        props = {}

        async def read(name):
            return props.get(name)

        one, half, zero = main.float_bits(1.0), main.float_bits(0.5), main.float_bits(0.0)
        saved = main.DRM_CLASS_DIR, main.DECK_PANEL, main.read_root_prop, main.gamescope_version
        main.DRM_CLASS_DIR, main.DECK_PANEL, main.read_root_prop = drm_dir, "oled", read
        main.gamescope_version = lambda: (3, 16, 30, 2)
        try:
            main.state = main.State()
            lit("card0-eDP-1", wide)
            self.assertEqual(main.original_color_note(False, half), "oled")
            self.assertEqual(main.original_color_note(False, one), "oled.plain")
            # The slider reads sRGB..Native (Deck OLED's label set, until Steam
            # reports one): 0 is called sRGB there.
            lit("card0-DP-1", narrow)
            self.assertEqual(main.original_color_note(False, half), "pale.srgb")
            self.assertEqual(main.original_color_note(False, zero), "plain.srgb")
            self.assertEqual(main.original_color_note(True, half), "hdr")
            self.assertEqual(main.original_color_note(True, zero), "hdr.plain")
            # Native..sRGB..Boosted (Deck LCD's): 0 is called Native.
            main.state.color_labelset = 2
            self.assertEqual(main.original_color_note(False, half), "pale")
            self.assertEqual(main.original_color_note(False, zero), "plain")
            main.state.color_labelset = None
            lit("card0-DP-1", wide)
            self.assertEqual(main.original_color_note(False, half), "vivid")
            self.assertEqual(main.original_color_note(False, one), "plain")

            # The panel's poll reads both properties while idle on KMS.
            main.state.prefs["method"] = "kms"
            props.update({main.HDR_OUTPUT_PROP: "1", main.GAMUT_WIDENESS_PROP: half})
            snap = asyncio.run(main.Plugin().get_state())
            self.assertEqual(snap["original_color"], "hdr")
            # Recording sets vibrancy 0; the note picked before stays.
            main.state.status = "recording"
            props[main.GAMUT_WIDENESS_PROP] = zero
            self.assertEqual(asyncio.run(main.Plugin().get_state())["original_color"], "hdr")
            main.state.status = "idle"
            self.assertEqual(asyncio.run(main.Plugin().get_state())["original_color"], "hdr.plain")
        finally:
            main.DRM_CLASS_DIR, main.DECK_PANEL, main.read_root_prop, main.gamescope_version = saved

    def test_the_shaders_of_an_hdr_screen_without_copies(self):
        """What each picture of the screen is made SDR with, as handed to zerocopy.py: an HDR
        game's with the peak and 1.5 x the paper white, SDR content's on an HDR output with
        Steam's SDR white; the screen gamescope composites as what it holds."""
        given, writes, props = [], [], {}
        edid = os.path.join(self.temp.name, "edid.bin")
        with open(edid, "wb") as file:
            file.write(hdr_edid(115))

        async def read(name):
            return props.get(name, "0")

        async def write(name, value):
            writes.append((name, value))
            return True

        def on(external, oled, pq, screen, edid_file=edid):
            props.clear()
            props.update(screen)
            given.clear()
            writes.clear()
            return unittest.mock.patch.multiple(
                main, read_root_prop=read, write_root_prop=write, external_display=lambda: external, internal_pq=lambda: pq,
                DECK_PANEL="oled" if oled else "", SETTINGS_DIR=self.temp.name, GAMESCOPE_EDID=edid_file, panel_colorimetry=lambda: None,
                zerocopy_planes_cmd=from_the_planes(synthetic_video, lambda *what: given.append(what)))

        def made_with(kind, peak, white, in_mode):
            text, how = given[0][0][kind]
            self.assertIn(f"peak_nits = {peak};", text)
            self.assertIn(f"white_nits = {white};", text)
            self.assertNotIn("//!HOOK RGB", text)  # no red and blue to swap back
            self.assertEqual(how, in_mode)
        hdr_output, hdr_game, sdr_white = {main.HDR_OUTPUT_PROP: "1"}, {main.HDR_APP_PROP: "1"}, {main.SDR_ON_HDR_PROP: "1128965079"}
        with self.subTest("SDR content on an external HDR display"), on(True, False, False, {**hdr_output, **sdr_white}):
            self.assertEqual(self.record_a_second(original_colors="always"), ("external_sdr", ""))
            self.assertEqual((list(given[0][0]), given[0][1]), (["game-hdr", "screen-hdr", "screen-sdr"], False))
            made_with("screen-sdr", 202.6, 202.6, main.ZEROCOPY_IN_PQ)  # its own white, nothing to roll off
            self.assertEqual(writes, [(main.GAMUT_WIDENESS_PROP, "0")] * 2)
        with self.subTest("an HDR game there"), on(True, False, False, {**hdr_output, **hdr_game}):
            self.assertEqual(self.record_a_second(original_colors="off"), ("external", ""))
            self.assertTrue(given[0][1])
            for kind in ("game-hdr", "screen-hdr"):
                made_with(kind, 600.0, 304.5, main.ZEROCOPY_IN_PQ)
        # No gamescope EDID: the panel's 1000 nits.
        with self.subTest("an HDR game on Deck OLED"), on(False, True, False, hdr_game, os.path.join(self.temp.name, "missing.bin")):
            self.assertEqual(self.record_a_second(original_colors="off", hdr_peak=800, hdr_peak_top=1000, hdr_paper_white=300), ("deck", ""))
            self.assertEqual((list(given[0][0]), given[0][1]), (["game-hdr", "screen-hdr"], True))
            made_with("game-hdr", 800.0, 450.0, main.ZEROCOPY_IN_PQ)
            made_with("screen-hdr", 800.0, 450.0, main.ZEROCOPY_IN_GAMMA22)
        # A built-in PQ panel may report HDR output while it shows SDR.
        for game, hdr in (({}, ""), (hdr_game, "external")):
            with self.subTest("a built-in PQ panel", hdr=hdr), on(False, False, True, {**hdr_output, **game}):
                self.assertEqual(self.record_a_second(original_colors="off"), (hdr, ""))
                self.assertEqual((list(given[0][0]), given[0][1]), (["game-hdr", "screen-hdr"], bool(hdr)))

    def test_shaders_without_copies_are_handed_over_in_memory(self):
        """zerocopy.py reads them as it runs, by the descriptors it is given; the links where
        their files once were are left alone, and nothing runs as root."""
        secret, seen = os.path.join(self.temp.name, "secret"), os.path.join(self.temp.name, "seen")
        with open(secret, "w") as handle:
            handle.write("keep")
        for name in (main.SHADER_NAME, main.DECK_SHADER_NAME):
            os.symlink(secret, os.path.join(self.temp.name, name))

        async def hdr_output(name):
            return "1" if name == main.HDR_OUTPUT_PROP else "0"

        def reading(output, _socket_fd, _card, kbps, fps, _render_node, hooks, _hdr, size=None):
            shaders = " ".join(f"/proc/self/fd/{fd}" for _, fd, _ in hooks)
            return ["sh", "-c", f"cat {shaders} > {shlex.quote(seen)} && exec " + shlex.join(synthetic_video(output, kbps, fps, size))]
        with unittest.mock.patch.multiple(main, zerocopy_planes_cmd=reading, read_root_prop=hdr_output, external_display=lambda: True,
                                          SETTINGS_DIR=self.temp.name), RootWatch(self.temp.name) as watch:
            self.assertEqual(self.record_a_second(), ("external_sdr", ""))
        self.assertEqual((watch.writes, watch.root_commands), ([], []))
        with open(seen) as handle:
            text = handle.read()
        self.assertEqual(text.count("vec4 hook()"), 3)
        self.assertIn("white_nits = 203.0;", text)
        with open(secret) as handle:
            self.assertEqual(handle.read(), "keep")

    def test_unretryable_error_fails_at_once(self):
        """Once each way, the screen as it was in between and after; told by the last."""
        async def scenario():
            main.state = main.State()
            await main.start_recording()
            return main.state.status, main.state.error

        for _, tried in self.each_way(not_starting, 1):
            self.assertEqual(asyncio.run(scenario()), ("idle", "start_failed"))
            self.assertEqual(tried, ["kms", "pw", "gst"])
        self.assertEqual(self.composite, [False])
        self.assertFalse(os.path.exists(main.RESTORE_FILE))

    def test_display_restored_after_crash(self):
        writes = []

        async def record_write(name, value):
            writes.append((name, value))
            return True

        with open(main.RESTORE_FILE, "w", encoding="utf-8") as handle:
            handle.write('{"composite_force": true, "mura": {"value": "0"}}')
        main.write_root_prop = record_write
        main.state = main.State()
        asyncio.run(main.restore_after_crash())
        self.assertEqual(self.composite, [False])
        self.assertEqual(writes, [(main.MURA_DISABLED_PROP, "0")])
        self.assertFalse(os.path.exists(main.RESTORE_FILE))

    def test_what_is_to_be_put_back_stays_while_it_cannot_be_read(self):
        """It says what the user's own values are, for the next try. Not so what is no file of
        the plugin's, which no try would read."""
        writes = []

        async def write(name, value):
            writes.append((name, value))
            return True
        main.write_root_prop = write
        main.state = main.State()
        saved = {main.MURA_DISABLED_PROP: "0"}
        main.note_display_change(saved)
        with unittest.mock.patch.object(main, "read_user_file", side_effect=OSError(errno.EIO, "Input/output error")):
            self.assertFalse(asyncio.run(main.restore_after_crash()))
        self.assertEqual((writes, self.composite, os.path.exists(main.RESTORE_FILE)), ([], [False], True))
        self.assertTrue(asyncio.run(main.restore_after_crash()))
        self.assertEqual((writes, os.path.exists(main.RESTORE_FILE)), (list(saved.items()), False))
        for make in (lambda: os.symlink("/etc/hostname", main.RESTORE_FILE), lambda: os.mkfifo(main.RESTORE_FILE),
                     lambda: pathlib.Path(main.RESTORE_FILE).write_bytes(b"x" * (main.USER_FILE_LIMIT + 1)),
                     lambda: pathlib.Path(main.RESTORE_FILE).write_text("{")):
            make()
            self.assertTrue(asyncio.run(main.restore_after_crash()))
            self.assertFalse(os.path.lexists(main.RESTORE_FILE))

    def test_panel_restored_after_crash(self):
        writes = []

        async def record_write(name, value):
            writes.append((name, value))
            return True

        saved = {main.MURA_DISABLED_PROP: "0", main.GAMUT_WIDENESS_PROP: "1056964608"}
        main.note_display_change(saved)
        main.write_root_prop = record_write
        main.state = main.State()
        asyncio.run(main.restore_after_crash())
        self.assertEqual(writes, list(saved.items()))
        self.assertEqual(self.composite, [False])

    def test_what_could_not_be_put_back_is_later(self):
        """gamescope ends as a recording does: what the user had is put back once it is there
        again, as Steam starts, and no recording before that takes the changed for the user's."""
        values, there = {main.MURA_DISABLED_PROP: "0"}, True

        async def read(name):
            return values.get(name) if there else None

        async def write(name, value):
            if there:
                values[name] = value
            return there

        async def composite(enabled):
            self.composite.append(enabled)
            return there

        def left():
            return main.state.display_left, os.path.exists(main.RESTORE_FILE)

        async def record():
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)

        async def scenario():
            nonlocal there
            main.state = main.State()
            main.state.prefs["original_colors"] = "always"
            await record()
            self.assertEqual(values, {main.MURA_DISABLED_PROP: "1"})
            there = False
            await main.finish_recording()
            self.assertEqual((left(), main.state.finished, main.state.error), ((True, True), 1, ""))
            main.notice_display_left()
            await asyncio.sleep(0.05)
            self.assertEqual(left(), (True, True))
            # Another one meanwhile: with PipeWire, which changes nothing.
            await record()
            self.assertEqual((main.state.method, main.state.display_changed, left()), ("pw", False, (True, True)))
            # Back while that one goes on.
            there = True
            values[main.MURA_DISABLED_PROP] = "1"
            await main.Plugin().get_state()
            await asyncio.sleep(0.05)
            self.assertEqual((values, left()), ({main.MURA_DISABLED_PROP: "0"}, (False, False)))
            await main.finish_recording()
            self.composite.clear()
            await main.Plugin().get_state()  # nothing is left
            await asyncio.sleep(0.05)
            self.assertEqual(self.composite, [])
            # Or first of all by the next one with KMS, whose end it is to be put back after.
            await record()
            there = False
            await main.finish_recording()
            there = True
            await record()
            self.assertEqual((main.state.method, main.state.panel_saved, values), ("kms", {main.MURA_DISABLED_PROP: "0"}, {main.MURA_DISABLED_PROP: "1"}))
            there = False
            await main.new_screen_colors(False)  # nor does another screen take them for that
            there = True
            await main.finish_recording()
            self.assertEqual((values, left()), ({main.MURA_DISABLED_PROP: "0"}, (False, False)))
        with unittest.mock.patch.multiple(main, read_root_prop=read, write_root_prop=write, set_composite_force=composite,
                                          original_color_props=lambda output_hdr=False: {main.MURA_DISABLED_PROP: "1"},
                                          zerocopy_pw_cmd=from_the_stream(synthetic_video), START_CHECK_SEC=0.6):
            asyncio.run(scenario())

    def test_what_is_left_as_the_plugin_loads_is_put_back_with_steam(self):
        """The plugin is there before gamescope as the Deck starts."""
        there, plugin = False, main.Plugin()

        async def composite(enabled):
            self.composite.append(enabled)
            return there

        async def write(name, value):
            return takes

        async def scenario():
            nonlocal there, takes
            main.note_display_change({main.MURA_DISABLED_PROP: "0"})
            await plugin._main()
            try:
                # All of it has to be: composition without the settings is not enough.
                for there, takes in ((False, True), (True, False), (True, True)):
                    await plugin.get_state()
                    await asyncio.sleep(0.05)
                    left = not (there and takes)
                    self.assertEqual((main.state.display_left, os.path.exists(main.RESTORE_FILE)), (left, left))
            finally:
                await plugin._unload()
        takes = True
        with unittest.mock.patch.multiple(main, set_composite_force=composite, write_root_prop=write, watch_updates=unittest.mock.AsyncMock(),
                                          find_audio_encoders=unittest.mock.AsyncMock(), find_video_codecs=unittest.mock.AsyncMock(),
                                          PREFS_FILE=os.path.join(self.temp.name, "prefs.json"), load_found=lambda: None):
            asyncio.run(scenario())
        self.assertEqual(self.composite, [False] * 4)

    def test_what_could_not_be_put_back_while_composited_is_at_the_end(self):
        """With colors that follow composition: the note of the user's stays until they are back."""
        values, there, notes = {main.MURA_DISABLED_PROP: "0"}, True, []

        async def read(name):
            return values.get(name)

        async def write(name, value):
            if there:
                values[name] = value
            return there

        async def scenario():
            nonlocal there
            colors = main.CompositeColors({main.MURA_DISABLED_PROP: "1"})
            colors.want(True)
            await colors.task
            there = False
            colors.want(False)
            await colors.task
            self.assertEqual((values, notes), ({main.MURA_DISABLED_PROP: "1"}, [{main.MURA_DISABLED_PROP: "0"}]))
            colors.screen_changed({main.MURA_DISABLED_PROP: "2"})
            await colors.task
            there = True
            colors.want(True)  # the next change makes up for it
            await colors.task
            self.assertEqual((values, notes[1:]), ({main.MURA_DISABLED_PROP: "2"}, [None, {main.MURA_DISABLED_PROP: "0"}]))
            there = False
            colors.want(False)
            self.assertEqual(await colors.close(), {main.MURA_DISABLED_PROP: "0"})
        with unittest.mock.patch.multiple(main, read_root_prop=read, write_root_prop=write, note_display_change=notes.append):
            asyncio.run(scenario())

    def test_damaged_settings_do_not_stop_the_plugin(self):
        async def write(name, value):
            self.fail((name, value))
        main.write_root_prop = write
        for panel in ('["a"]', '"a"', "7", "true", "null", "{}"):
            with self.subTest(panel), open(main.RESTORE_FILE, "w", encoding="utf-8") as handle:
                handle.write(f'{{"composite_force": true, "panel": {panel}}}')
            asyncio.run(main.restore_after_crash())
            self.assertFalse(os.path.exists(main.RESTORE_FILE))
        prefs = os.path.join(self.temp.name, "prefs.json")
        with unittest.mock.patch.object(main, "PREFS_FILE", prefs):
            for value in ([], {}, [["aac"]], 7, None, "x"):
                with self.subTest(value), open(prefs, "w", encoding="utf-8") as handle:
                    json.dump(dict.fromkeys(main.default_prefs(), value), handle)
                main.state = main.State()
                main.load_prefs()
                self.assertEqual(main.state.prefs["audio_codec"], "aac")

    def test_restore_file_cleared_after_recording(self):
        async def scenario():
            main.state = main.State()
            await main.start_recording()
            self.assertTrue(os.path.exists(main.RESTORE_FILE))
            await asyncio.sleep(1)
            await main.finish_recording()

        asyncio.run(scenario())
        self.assertFalse(os.path.exists(main.RESTORE_FILE))

    def test_recovery_and_deletion_run_as_the_user(self):
        """Recovering, deleting a failed capture and deleting a recording run as the
        user, and links in a capture folder are never followed: the files they
        point to stay as they were."""
        target = os.path.join(self.temp.name, "target")
        os.makedirs(target)
        secret = os.path.join(target, "secret.mkv")
        subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=30:d=1",
                                             "-c:v", "libx264", "-preset", "ultrafast", secret], check=True)
        with open(secret, "rb") as handle:
            content = handle.read()
        before = os.stat(secret)
        # A capture whose video is a link: not a capture, so only the folder goes.
        linked = os.path.join(self.temp.name, ".rec-20261207-010000")
        os.makedirs(linked)
        os.symlink(secret, os.path.join(linked, "video.mkv"))
        # A real one, recovered; one that fails, with a link to a folder inside, which is the
        # user's and stays.
        real = os.path.join(self.temp.name, ".rec-20261207-020000")
        os.makedirs(real)
        shutil.copy(secret, os.path.join(real, "video.mkv"))
        broken = os.path.join(self.temp.name, ".rec-20261207-030000")
        os.makedirs(broken)
        with open(os.path.join(broken, "video.mkv"), "wb") as handle:
            handle.write(b"not a video" * 100)
        os.symlink(target, os.path.join(broken, "inner"))
        main.state = main.State()
        plugin = main.Plugin()

        async def scenario():
            await main.recover_leftovers()
            deleted_leftover = (await plugin.delete_leftover(".rec-20261207-030000"))["deleted"]
            deleted = (await plugin.delete_recording("Recording_20261207-020000_recovered.mp4"))["deleted"]
            return deleted_leftover, deleted

        with RootWatch(self.temp.name) as watch:
            self.assertEqual(asyncio.run(scenario()), (True, True))
        self.assertEqual(watch.writes, [])
        self.assertEqual(watch.root_commands, [])
        commands = [command for _, command in watch.user_commands]
        self.assertIn(["rm", "-fd", "--", os.path.join(linked, "video.mkv"), linked], commands)
        self.assertIn(["rm", "-fd", "--", os.path.join(real, "video.mkv"), real], commands)
        self.assertIn(["rm", "-fd", "--", os.path.join(broken, "video.mkv")], commands)
        self.assertIn(["rm", "-f", "--", os.path.join(self.temp.name, "Recording_20261207-020000_recovered.mp4")],
                      commands)
        self.assertTrue(all(uid == os.getuid() for uid, _ in watch.user_commands))
        self.assertEqual(sorted(os.listdir(self.temp.name)), [os.path.basename(broken), "target"])
        self.assertEqual((os.listdir(broken), os.readlink(os.path.join(broken, "inner"))), (["inner"], target))
        self.assertEqual(os.listdir(target), ["secret.mkv"])
        with open(secret, "rb") as handle:
            self.assertEqual(handle.read(), content)
        after = os.stat(secret)
        self.assertEqual((after.st_uid, after.st_mode, after.st_mtime_ns),
                         (before.st_uid, before.st_mode, before.st_mtime_ns))

    def test_leftover_states_in_the_list(self):
        """The list shows each capture left behind as recovering, waiting (while
        recording) or failed; only a failed one can be deleted, and one left
        waiting is saved when the list opens while idle."""
        broken = os.path.join(self.temp.name, ".rec-20261207-040000")
        waiting = os.path.join(self.temp.name, ".rec-20261207-050000")
        os.makedirs(broken)
        with open(os.path.join(broken, "video.mkv"), "wb") as handle:
            handle.write(b"not a video" * 100)
        main.state = main.State()
        asyncio.run(main.recover_leftovers())
        self.assertEqual(main.state.error, "save_failed")
        self.assertEqual(main.leftover_captures(), [
            {"name": "Recording_20261207-040000_recovered.mp4", "folder": ".rec-20261207-040000", "status": "failed"}])

        os.makedirs(waiting)
        subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=30:d=1",
                                             "-c:v", "libx264", "-preset", "ultrafast",
                                             os.path.join(waiting, "video.mkv")], check=True)
        main.state.status = "recording"
        self.assertEqual([(item["folder"], item["status"]) for item in main.leftover_captures()],
                         [(".rec-20261207-050000", "waiting"), (".rec-20261207-040000", "failed")])
        plugin = main.Plugin()
        # Only one that failed, and only a capture folder's name.
        self.assertFalse(asyncio.run(plugin.delete_leftover(".rec-20261207-050000"))["deleted"])
        self.assertFalse(asyncio.run(plugin.delete_leftover("../x"))["deleted"])
        self.assertTrue(asyncio.run(plugin.delete_leftover(".rec-20261207-040000"))["deleted"])
        self.assertFalse(os.path.exists(broken))
        self.assertEqual(main.state.recover_failed, set())

        async def idle_list():
            main.state.status = "idle"
            try:
                listed = await plugin.list_recordings()
                for _ in range(100):
                    await asyncio.sleep(0.1)
                    if main.state.finished:
                        break
                return [item["status"] for item in listed["recovering"]], [item["name"] for item in main.list_recordings()]
            finally:
                main.recording_server.stop()

        self.assertEqual(asyncio.run(idle_list()), (["recovering"], ["Recording_20261207-050000_recovered.mp4"]))

    def test_leftover_capture_is_recovered(self):
        work_dir = os.path.join(self.temp.name, ".rec-20261118-120000")
        os.makedirs(work_dir)
        subprocess.run(synthetic_video(os.path.join(work_dir, "video.mkv"), 2000)[:-1] + ["-t", "2", os.path.join(work_dir, "video.mkv")], check=True)
        empty_dir = os.path.join(self.temp.name, ".rec-20261118-120500")
        os.makedirs(empty_dir)
        main.state = main.State()
        asyncio.run(main.recover_leftovers())
        recovered = os.path.join(self.temp.name, "Recording_20261118-120000_recovered.mp4")
        self.assertTrue(os.path.exists(recovered))
        self.assertFalse(os.path.exists(work_dir))
        self.assertFalse(os.path.exists(empty_dir))
        self.assertEqual((main.state.status, main.state.finished), ("idle", 1))

    def leave(self, name, seconds=1):
        """A capture folder with that name, of a plugin that was killed."""
        work_dir = os.path.join(self.temp.name, name)
        os.makedirs(work_dir)
        subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", f"testsrc2=s=320x200:r=30:d={seconds}", "-c:v", "libx264",
                                             "-preset", "ultrafast", os.path.join(work_dir, "video.mkv")], check=True)
        return work_dir

    def test_only_the_plugins_own_folders_are_recovered(self):
        """The rest is the user's, whatever its name begins with; and so is a folder of ours that
        cannot be read now."""
        def files(folder):
            return sorted((os.path.relpath(os.path.join(at, name), folder), os.path.getsize(os.path.join(at, name)))
                          for at, _, names in os.walk(folder) for name in names)
        for name in (".rec-notes", ".rec-20261118-120000 (copy)", ".rec-20261118-120000_cut", "x.rec-20261118-120000", ".rec-20261118-1200000"):
            self.leave(name)
            os.makedirs(os.path.join(self.temp.name, name + " empty"))
        for name in (".rec-notes.txt", ".rec-20261118-120100"):  # files
            pathlib.Path(self.temp.name, name).write_text("the user's")
        elsewhere = self.leave("elsewhere")
        os.symlink(elsewhere, os.path.join(self.temp.name, ".rec-20261118-120200"))
        closed = self.leave(".rec-20261118-120300")
        os.chmod(closed, 0)
        before = files(self.temp.name), sorted(os.listdir(self.temp.name))
        main.state = main.State()
        for _ in range(2):
            with self.assertLogs(main.log, "ERROR"):
                asyncio.run(main.recover_leftovers())
            self.assertEqual((files(self.temp.name), sorted(os.listdir(self.temp.name))), before)
        self.assertEqual((main.state.finished, main.state.error, main.state.recover_failed), (0, "save_failed", {closed}))
        self.assertEqual([(item["folder"], item["status"]) for item in main.leftover_captures()], [(os.path.basename(closed), "failed")])
        self.assertFalse(main.delete_leftover(".rec-notes"))
        # Nor one whose drive has a fault just then, which is told apart from an empty one.
        faulty, look = self.leave(".rec-20261118-120350"), os.lstat

        def lstat(path, *rest, **more):
            if path == os.path.join(faulty, "video.mkv"):
                raise OSError(errno.EIO, "Input/output error")
            return look(path, *rest, **more)
        with unittest.mock.patch.object(main.os, "lstat", lstat), self.assertLogs(main.log, "ERROR"):
            asyncio.run(main.recover_leftovers())
        self.assertEqual(os.listdir(faulty), ["video.mkv"])
        shutil.rmtree(faulty)
        os.chmod(closed, 0o700)
        self.assertEqual([item["folder"] for item in main.leftover_captures()], [os.path.basename(closed)])
        asyncio.run(main.recover_leftovers())
        self.assertEqual((main.state.finished, os.path.exists(closed)), (1, False))
        # A replay's as well.
        self.leave(".rec-20261118-120400_replay")
        asyncio.run(main.recover_leftovers())
        self.assertTrue(os.path.exists(os.path.join(self.temp.name, "Recording_20261118-120400_replay_recovered.mp4")))

    def test_a_folder_with_more_in_it_is_the_users(self):
        """Named as ours are, without a video: only one with nothing but what the plugin puts
        there is cleared away."""
        ours, theirs = os.path.join(self.temp.name, ".rec-20261118-120000"), os.path.join(self.temp.name, ".rec-20261118-120100")
        for folder in (ours, theirs):
            os.makedirs(folder)
            for name in ("audio.mka", "mic.mka", "starts.json", ".starts.json.a1b2c3", "full-range", "saved.mp4", "video.mkv"):
                pathlib.Path(folder, name).touch()
        pathlib.Path(theirs, "keep.txt").write_text("the user's")
        there = sorted(os.listdir(theirs))
        main.state = main.State()
        asyncio.run(main.recover_leftovers())
        self.assertEqual((os.listdir(self.temp.name), sorted(os.listdir(theirs))), ([os.path.basename(theirs)], there))
        self.assertEqual((main.state.error, main.leftover_captures()), ("", []))
        # One saved by what recorded it, while its turn was waited for.
        saved = self.leave(".rec-20261118-120200")

        async def scenario():
            async with main.state.lock:
                recovering = asyncio.create_task(main.recover_leftovers())
                await asyncio.sleep(0.1)
                shutil.rmtree(saved)
            await recovering
        with self.assertNoLogs(main.log, "WARNING"):
            asyncio.run(scenario())
        self.assertEqual((main.state.error, main.state.recover_failed, main.state.finished), ("", set(), 0))

    def test_what_else_is_in_a_capture_folder_stays(self):
        """Also with a video in it: that is recovered, once, or deleted where it cannot be, and
        nothing goes with it but what the plugin puts there."""
        def there():
            return sorted(os.path.relpath(os.path.join(at, name), self.temp.name) for at, _, names in os.walk(self.temp.name) for name in names)
        good, bad, odd, link = (f".rec-20261118-12000{number}" for number in range(4))
        self.leave(good)
        self.leave(link)
        for name in (bad, odd):
            os.makedirs(os.path.join(self.temp.name, name))
        pathlib.Path(self.temp.name, bad, "video.mkv").write_bytes(b"no video" * 100)
        # A folder where the plugin makes files only, and a link to one of the user's.
        os.makedirs(os.path.join(self.temp.name, odd, "video.mkv"))
        pathlib.Path(self.temp.name, odd, "video.mkv", "keep.txt").write_text("the user's")
        theirs = os.path.join(self.temp.name, "theirs")
        os.makedirs(theirs)
        pathlib.Path(theirs, "keep.txt").write_text("the user's")
        os.symlink(theirs, os.path.join(self.temp.name, link, "starts.json"))
        for name in (good, bad):
            pathlib.Path(self.temp.name, name, "keep.txt").write_text("the user's")
            pathlib.Path(self.temp.name, name, "full-range").touch()
        # Of the plugin's own by its name, and not quite.
        pathlib.Path(self.temp.name, good, ".starts.json.a1B2c3").touch()
        pathlib.Path(self.temp.name, good, ".starts.json.backup.txt").write_text("the user's")
        main.state = main.State()
        with self.assertLogs(main.log, "WARNING") as logs:
            for _ in range(2):
                asyncio.run(main.recover_leftovers())
        self.assertEqual((main.state.finished, [line for line in logs.output if "could not remove" in line]), (2, []))
        recovered = ["Recording_20261118-120000_recovered.mp4", "Recording_20261118-120003_recovered.mp4"]
        kept = [f"{good}/.starts.json.backup.txt", f"{good}/keep.txt", f"{odd}/video.mkv/keep.txt", "theirs/keep.txt"]
        self.assertEqual(there(), sorted([*recovered, *kept, f"{bad}/full-range", f"{bad}/keep.txt", f"{bad}/video.mkv"]))
        self.assertFalse(os.path.lexists(os.path.join(self.temp.name, link)))
        self.assertEqual([(item["folder"], item["status"]) for item in main.leftover_captures()], [(bad, "failed")])
        self.assertTrue(main.delete_leftover(bad))
        self.assertEqual((there(), main.leftover_captures()), (sorted([*recovered, *kept, f"{bad}/keep.txt"]), []))

    def test_a_saved_capture_that_cannot_be_deleted_is_not_saved_again(self):
        """Its drive has a fault as it is to go, once or for as long as the list is open, which is
        read again as each save ends: one recording is made of it, and it goes once it can."""
        remove, plugin, stuck = main.run_user_sync, main.Plugin(), []

        def run(command, *args, **kwargs):
            if command[0] == "rm" and stuck and any(path.startswith(stuck[0]) and main.SAVE_PART not in path for path in command):
                return 1, os.strerror(errno.EIO)
            return remove(command, *args, **kwargs)

        async def look():
            shown = await plugin.list_recordings()
            await asyncio.sleep(0.1)
            while main.state.status != "idle":
                await asyncio.sleep(0.05)
            return [item["name"] for item in shown["items"]], [(item["folder"], item["status"]) for item in shown["recovering"]]

        async def scenario(work_dir):
            name = os.path.basename(work_dir)
            recording = f"Recording_{name[5:]}_recovered.mp4"
            stuck.append(work_dir)
            await main.recover_leftovers()
            for _ in range(3):
                self.assertEqual(await look(), ([recording], []))
            await main.recover_leftovers()
            self.assertEqual((main.state.finished, main.state.error), (1, ""))
            # It cannot even be looked at for a moment.
            with unittest.mock.patch.object(main, "file_mark", lambda path: main.UNREAD):
                self.assertEqual(await look(), ([recording], []))
            self.assertTrue(os.path.exists(os.path.join(work_dir, "video.mkv")))
            # Another capture in a folder of that name is one of its own.
            shutil.rmtree(work_dir)
            self.leave(name, 2)
            await main.recover_leftovers()
            self.assertEqual((main.state.finished, len(main.state.saved)), (2, 1))
            stuck.clear()
            self.assertEqual(await look(), ([recording.replace(".mp4", "_2.mp4"), recording], []))
            self.assertEqual((os.path.exists(work_dir), main.state.saved), (False, {}))
        main.state = main.State()
        with unittest.mock.patch.object(main, "run_user_sync", run):
            asyncio.run(scenario(self.leave(".rec-20261118-120000")))

    def test_a_failed_capture_that_could_not_be_deleted_is_still_failed(self):
        """Not one to be recovered again: it can be deleted once its drive lets it."""
        work_dir = os.path.join(self.temp.name, ".rec-20261118-120000")
        os.makedirs(work_dir)
        pathlib.Path(work_dir, "video.mkv").write_bytes(b"no video" * 100)
        main.state = main.State()
        asyncio.run(main.recover_leftovers())
        failed = [("failed", os.path.basename(work_dir))]
        with unittest.mock.patch.object(main, "run_user_sync", lambda *_, **__: (1, os.strerror(errno.EIO))):
            self.assertFalse(main.delete_leftover(os.path.basename(work_dir)))
        self.assertEqual([(item["status"], item["folder"]) for item in main.leftover_captures()], failed)
        # The user puts a file there just as it goes: that stays, and the capture is gone.
        remove = main.run_user_sync

        def late(command, *args, **kwargs):
            pathlib.Path(work_dir, "keep.txt").write_text("the user's")
            return remove(command, *args, **kwargs)
        with unittest.mock.patch.object(main, "run_user_sync", late):
            self.assertTrue(main.delete_leftover(os.path.basename(work_dir)))
        self.assertEqual((main.leftover_captures(), os.listdir(work_dir), main.state.recover_failed), ([], ["keep.txt"], set()))

    def leave_with_sound(self, stamp, seconds=1):
        """leave, with the game's sound and the microphone."""
        work_dir = self.leave(f".rec-{stamp}", seconds)
        for name in ("audio.mka", "mic.mka"):
            subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", f"sine=d={seconds}", *main.audio_args(), os.path.join(work_dir, name)], check=True)
        return work_dir

    def tracks(self, stamp):
        """What the recovered one has: [(kind, packets)]."""
        told = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries", "stream=codec_type,nb_read_packets", "-of", "csv=p=0",
                               os.path.join(self.temp.name, f"Recording_{stamp}_recovered.mp4")], capture_output=True, text=True, check=True).stdout
        return [(kind, int(packets)) for kind, packets in (line.split(",") for line in told.split())]

    def test_what_cannot_be_told_of_is_not_taken_for_none(self):
        """A card that fails for a moment: a video is not deleted as an empty one, and no track
        is left out as one that was never recorded, its capture deleted then. The others are saved."""
        look = os.lstat
        main.state = main.State()
        main.state.prefs["mic_mode"] = "separate"
        for number, (name, times) in enumerate((name, times) for name in ("video.mkv", "audio.mka", "mic.mka") for times in (1, 1000)):
            with self.subTest(name, times=times):
                stamp, other = f"20261118-12{number:02}00", f"20261118-12{number:02}30"
                faulty = os.path.join(self.leave_with_sound(stamp), name)
                self.leave(f".rec-{other}")
                there, failing, finished = sorted(os.listdir(os.path.dirname(faulty))), [1] * times, main.state.finished

                def lstat(path, *rest, **more):
                    if path == faulty and failing:
                        failing.pop()
                        raise OSError(errno.EIO, "Input/output error")
                    return look(path, *rest, **more)
                with unittest.mock.patch.object(main.os, "lstat", lstat), self.assertLogs(main.log, "ERROR"):
                    asyncio.run(main.recover_leftovers())
                self.assertEqual((sorted(os.listdir(os.path.dirname(faulty))), main.state.error), (there, "save_failed"))
                self.assertEqual((main.state.finished - finished, self.tracks(other)), (1, [("video", 30)]))
                self.assertEqual([(item["folder"], item["status"]) for item in main.leftover_captures()], [(f".rec-{stamp}", "failed")])
                asyncio.run(main.recover_leftovers())
                self.assertEqual([kind for kind, _ in self.tracks(stamp)], ["video", "audio", "audio"])
                self.assertEqual((os.path.exists(os.path.dirname(faulty)), main.state.recover_failed), (False, set()))

    def test_a_capture_that_cannot_be_read_on_is_kept(self):
        """A bad spot in a file: ffmpeg ends there as if that was all, with 0. What it made is
        not told as the recording, nor the capture deleted. One cut short by a crash is saved."""
        real = main.run_user
        main.state = main.State()
        for number, name in enumerate(("video.mkv", "audio.mka", "mic.mka")):
            with self.subTest(name):
                stamp = f"20261118-13{number:02}00"
                work_dir = self.leave_with_sound(stamp, 4)
                there = sorted(os.listdir(work_dir))

                async def failing(command, *args, **kwargs):
                    if "-movflags" in command:  # the recording's own ffmpeg
                        at = command.index("ffmpeg")
                        command = command[:at] + ["strace", "-f", "-qq", "-o", "/dev/null", "-P", os.path.join(work_dir, name), "-e", "trace=read",
                                                  "-e", "inject=read:error=EIO:when=2+", *command[at:]]
                    return await real(command, *args, **kwargs)
                with unittest.mock.patch.object(main, "run_user", failing), self.assertLogs(main.log, "ERROR"):
                    asyncio.run(main.recover_leftovers())
                self.assertEqual((sorted(os.listdir(work_dir)), main.state.error, main.state.recover_failed), (there, "save_failed", {work_dir}))
                self.assertIn("could not be read to its end", main.state.error_detail)
                self.assertEqual(main.list_recordings()[number:], [])
                asyncio.run(main.recover_leftovers())
                self.assertEqual((self.tracks(stamp)[0], os.path.exists(work_dir)), (("video", 120), False))
        work_dir = self.leave_with_sound("20261118-140000", 4)
        for name in ("video.mkv", "audio.mka"):
            path = os.path.join(work_dir, name)
            os.truncate(path, os.path.getsize(path) * 2 // 3)
        with self.assertNoLogs(main.log, "ERROR"):
            asyncio.run(main.recover_leftovers())
        (kind, packets), *_ = self.tracks("20261118-140000")
        self.assertEqual((kind, 40 < packets < 120, os.path.exists(work_dir)), ("video", True, False))

    def test_a_recording_takes_the_place_of_none(self):
        """Of the same second, as after the clock was set back: it has a number then."""
        there = pathlib.Path(self.temp.name, "Recording_20261118-120000_recovered.mp4")
        there.write_bytes(b"another one")
        self.leave(".rec-20261118-120000")
        main.state = main.State()
        asyncio.run(main.recover_leftovers())
        second = os.path.join(self.temp.name, "Recording_20261118-120000_recovered_2.mp4")
        self.assertEqual((main.state.last_file, there.read_bytes()), (second, b"another one"))
        self.assertEqual(subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", second],
                                        capture_output=True, text=True, check=True).stdout.strip(), "30")
        asyncio.run(main.recover_leftovers())
        self.assertEqual((sorted(os.listdir(self.temp.name)), main.state.parts), (sorted([there.name, os.path.basename(second)]), set()))

    def test_nor_of_one_that_comes_just_then(self):
        work_dir, free = self.leave(".rec-20261118-120000"), main.transfer_name
        names = [os.path.join(self.temp.name, f"Recording_20261118-120000_recovered{number}.mp4") for number in ("", "_2", "_3")]

        def late(folder, name):  # one is made between the look and the move
            name = free(folder, name)
            if coming and name.endswith(".mp4"):
                pathlib.Path(folder, name).write_bytes(coming.pop(0))
            return name
        main.state = main.State()
        with unittest.mock.patch.object(main, "transfer_name", late):
            coming = [b"1", b"2", b"3"]
            with self.assertLogs(main.log, "ERROR"):
                asyncio.run(main.recover_leftovers())
            self.assertEqual((main.state.error, main.state.recover_failed), ("save_failed", {work_dir}))
            self.assertEqual([pathlib.Path(name).read_bytes() for name in names], [b"1", b"2", b"3"])
            self.assertEqual(os.listdir(work_dir), ["video.mkv"])  # to be tried again
            os.unlink(names[1])
            coming = [b"4"]
            asyncio.run(main.recover_leftovers())
        self.assertEqual([pathlib.Path(name).read_bytes() for name in names], [b"1", b"4", b"3"])
        self.assertEqual((os.path.basename(main.state.last_file), os.path.exists(work_dir)), ("Recording_20261118-120000_recovered_4.mp4", False))

    def test_a_leftover_hevc_capture_is_recovered_as_hevc(self):
        """Whatever is set since: told by the file itself."""
        work_dir = os.path.join(self.temp.name, ".rec-20261118-120000")
        os.makedirs(work_dir)
        subprocess.run(main.ffmpeg_base() + ["-vaapi_device", main.display_devices()[1], "-f", "lavfi", "-i",
                                             "testsrc2=s=640x400:r=60:d=1", "-vf", "format=nv12,hwupload", "-c:v", "hevc_vaapi",
                                             "-bf", "0", os.path.join(work_dir, "video.mkv")], check=True)
        main.state = main.State()
        asyncio.run(main.recover_leftovers())
        found = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries",
                                "stream=codec_name,codec_tag_string,nb_read_packets", "-of", "csv=p=0",
                                os.path.join(self.temp.name, "Recording_20261118-120000_recovered.mp4")],
                               capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(found, "hevc,hvc1,60")

    def test_recovered_audio_drops_broken_packets(self):
        """Garbage in a leftover capture's audio (a pulled drive) is dropped on
        recovery, so the recording plays through instead of stopping there.
        Audio that decodes is copied as it is."""
        base = main.ffmpeg_base()

        def leftover(stamp, broken):
            work_dir = os.path.join(self.temp.name, f".rec-{stamp}")
            os.makedirs(work_dir)
            subprocess.run(synthetic_video(os.path.join(work_dir, "video.mkv"), 2000)[:-1] + ["-t", "4", os.path.join(work_dir, "video.mkv")], check=True)
            audio = os.path.join(work_dir, "audio.mka")
            subprocess.run(base + ["-f", "lavfi", "-i", "sine=f=440:d=4", "-ac", "2"] + main.audio_args() + [audio], check=True)
            if broken:
                with open(audio, "r+b") as handle:
                    data = bytearray(handle.read())
                    noise = random.Random(1)
                    for index in range(len(data) // 2, len(data) // 2 + 3000):
                        data[index] = noise.randrange(256)
                    handle.seek(0)
                    handle.write(data)
            return audio

        def decode_errors(path):
            return subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-map", "0:a", "-f", "null", "-"],
                                  capture_output=True, text=True).stderr.count("Error submitting packet")

        def packet_sizes(path):
            # The first field: FFmpeg 9 adds an empty one for a packet with side data
            # (AAC's last, its skip samples).
            output = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "packet=size",
                                     "-of", "csv=p=0", path], capture_output=True, text=True, check=True).stdout
            return [line.split(",")[0] for line in output.split()]

        broken = leftover("20261118-130000", True)
        clean = leftover("20261118-130500", False)
        self.assertGreater(decode_errors(broken), 0)
        self.assertFalse(asyncio.run(main.audio_broken(clean)))
        self.assertTrue(asyncio.run(main.audio_broken(broken)))
        clean_sizes = packet_sizes(clean)
        main.state = main.State()
        asyncio.run(main.recover_leftovers())
        recovered = os.path.join(self.temp.name, "Recording_20261118-130000_recovered.mp4")
        self.assertTrue(os.path.exists(recovered))
        self.assertEqual(decode_errors(recovered), 0)
        # Copied: the same packets, but for the last one or two past the video's end.
        copied = packet_sizes(os.path.join(self.temp.name, "Recording_20261118-130500_recovered.mp4"))
        self.assertGreaterEqual(len(copied), len(clean_sizes) - 2)
        self.assertEqual(copied, clean_sizes[:len(copied)])
        # A normal save copies the audio as it is, without reading it first.
        command = main.mux_cmd("v.mkv", "a.mka", "o.mp4")
        self.assertEqual(command[command.index("-c:a") + 1], "copy")

    def test_the_panel_is_told_the_defaults(self):
        """The settings before any is chosen, which the panel's menus mark, are the ones
        a first load records with, each among the choices the panel lists."""
        main.state = main.State()
        snap = main.snapshot()
        self.assertEqual(snap["defaults"], main.State().prefs)
        defaults = snap["defaults"]
        self.assertEqual({key: defaults[key] for key in ("method", "original_colors", "quality", "max_height", "fps", "video_codec", "hdr_games", "audio_codec", "audio_kbps")},
                         {"method": "kms", "original_colors": "auto", "quality": "preset_default", "max_height": 0, "fps": 60,
                          "video_codec": "h264", "hdr_games": "sdr",
                          "audio_codec": "aac", "audio_kbps": 160})
        self.assertIn(defaults["max_height"], snap["max_heights"])
        self.assertIn(defaults["video_codec"], snap["video_codecs"])
        self.assertIn(defaults["hdr_games"], snap["hdr_games_choices"])
        self.assertIn(defaults["audio_codec"], snap["audio_codecs"])
        self.assertIn(defaults["audio_kbps"], snap["audio_kbps_choices"])
        # Highest first, as the panel's other lists.
        self.assertEqual(snap["audio_kbps_choices"], sorted(snap["audio_kbps_choices"], reverse=True))
        # Each its own: one changed is not the next one's default.
        snap["defaults"]["shortcut_buttons"].append("x")
        self.assertNotIn("x", main.snapshot()["defaults"]["shortcut_buttons"])

    def test_loading_gives_back_what_compiling_took(self):
        """Decky compiles main.py from source when it cannot read the bytecode, and
        what that took stays with the process unless handed back, last thing loaded."""
        script = textwrap.dedent("""
            import importlib.util, sys
            sys.dont_write_bytecode = True  # as Decky's Python

            def anon():
                for line in open("/proc/self/status"):
                    if line.startswith("RssAnon:"):
                        return int(line.split()[1]) / 1024

            before = anon()
            spec = importlib.util.spec_from_file_location("_", sys.argv[1])  # as Decky loads it
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            loaded = anon()
            assert module.give_back_memory()
            assert not module.give_back_memory("libnot-here.so.0")
            print(loaded - before, anon() - before)
        """)
        # A copy with no bytecode beside it: the tests' own import of main.py leaves some.
        source = shutil.copy(main.__file__, self.temp.name)
        out = subprocess.run([sys.executable, "-I", "-c", script, source],
                             capture_output=True, text=True, check=True).stdout
        took, kept = map(float, out.split())
        self.assertLess(kept, took - 5, out)

        given = []
        saved = main.give_back_memory
        main.give_back_memory = lambda: given.append(True)
        try:
            async def load():
                await main.Plugin()._main()
            asyncio.run(load())
        finally:
            main.give_back_memory = saved
        self.assertEqual(len(given), 1)

    def test_unloading_goes_on_after_decky_closes_its_socket(self):
        """Decky's socket loop in the plugin's process, as in 3.3.1 and 4.0.0: at the end it
        reads "" over and over without giving the loop a turn, so what stops the plugin
        would wait forever. Mended, the loop waits there, and the rest goes on."""
        class UnixSocket:  # decky_loader/localplatform/localsocket.py
            def __init__(self, on_new_message):
                self.active = True
                self.on_new_message = on_new_message

            async def _read_single_line(self, reader):
                line = bytearray()
                while self.active:
                    try:
                        line.extend(await reader.readuntil())
                    except asyncio.LimitOverrunError:
                        line.extend(await reader.read(reader._limit))
                        continue
                    except asyncio.IncompleteReadError as err:
                        line.extend(err.partial)
                        break
                    except asyncio.CancelledError:
                        raise
                    else:
                        break
                return line.decode("utf-8")

            async def _listen_for_method_call(self, reader, writer):
                while self.active and self.on_new_message:
                    line = await self._read_single_line(reader)
                    asyncio.create_task(self.on_new_message(line)).add_done_callback(
                        lambda task: task.exception())

        async def on_new_message(line):
            json.loads(line)

        module = type(sys)(main.DECKY_SOCKET_MODULE)
        module.UnixSocket = UnixSocket
        self.addCleanup(sys.modules.pop, main.DECKY_SOCKET_MODULE, None)
        self.assertFalse(main.mend_decky_socket())  # not there: nothing to do
        sys.modules[main.DECKY_SOCKET_MODULE] = module
        self.assertTrue(main.mend_decky_socket())
        self.assertFalse(main.mend_decky_socket())  # once

        plugin_side, decky_side = socket.socketpair()
        decky = UnixSocket(on_new_message)
        unloaded = []

        async def stop():
            reader, writer = await asyncio.open_connection(sock=plugin_side)
            listening = asyncio.create_task(decky._listen_for_method_call(reader, writer))
            await asyncio.sleep(0.05)
            decky_side.close()  # Decky stopping the plugin
            for _ in range(5):  # what _unload waits for
                await asyncio.sleep(0.01)
            unloaded.append(True)
            listening.cancel()
            writer.close()

        running = threading.Thread(target=asyncio.run, args=(stop(),), daemon=True)
        running.start()
        running.join(3)
        if running.is_alive():
            decky.active = False  # lets the spinning loop go
            running.join(3)
        self.assertEqual(unloaded, [True])

    def test_label_set_outlives_a_recording(self):
        main.state = main.State()
        main.state.color_labelset = 2
        main.state.reset_capture()
        self.assertEqual(main.state.color_labelset, 2)

    def test_a_capture_and_its_recording_are_reset_apart(self):
        names = {}
        for reset in ("reset_capture", "reset_recording"):
            state = main.State()
            for name in vars(state):
                setattr(state, name, object())
            getattr(state, reset)()
            names[reset] = {name for name, value in vars(state).items() if type(value) is not object}
        self.assertFalse(names["reset_capture"] & names["reset_recording"])
        self.assertLessEqual({"video", "capture_log", "keeping", "size", "display_changed", "composite_colors",
                              "slept_before", "mic_lost"}, names["reset_capture"])
        self.assertEqual({"work_dir", "started_at", "write_through", "sync_task", "starts_written", "mic_mode",
                          "monitor", "sleep_watch", "fallback_noted", "attached"}, names["reset_recording"])

    def test_original_colors_choice_is_kept(self):
        with tempfile.TemporaryDirectory() as temp, \
                unittest.mock.patch.object(main, "PREFS_FILE", os.path.join(temp, "prefs.json")):
            main.state = main.State()
            plugin = main.Plugin()
            choose = lambda when: asyncio.run(plugin.set_original_colors(when))["prefs"]["original_colors"]
            self.assertEqual(main.snapshot()["prefs"]["original_colors"], "auto")
            self.assertEqual([choose(when) for when in ("always", "off", "sometimes", True)], ["always", "off", "off", "off"])
            main.state.status = "recording"
            self.assertEqual(choose("always"), "off")
            main.state = main.State()
            main.load_prefs()
            self.assertEqual(main.state.prefs["original_colors"], "off")
            # The settings before it, on or off, begin with the default.
            for old in ({"kms_original_color": False}, {"kms_original_color": True, "original_color_on_composite": True},
                        {"kms_disable_mura": False}, {"original_colors": "sometimes"}):
                with open(main.PREFS_FILE, "w", encoding="utf-8") as file:
                    json.dump({**old, "mic": True}, file)
                main.state = main.State()
                main.load_prefs()
                self.assertTrue(main.state.prefs["mic"])
                self.assertEqual(main.state.prefs["original_colors"], "auto")
                self.assertNotIn("kms_original_color", main.state.prefs)

    def test_plane_shaders_cover_what_a_recording_may_meet(self):
        async def read(_name):
            return None
        with unittest.mock.patch.multiple(main, read_root_prop=read, panel_colorimetry=lambda: None, hdr_peak=lambda: 1000,
                                          narrow_sdr_colorimetry=lambda: None, g22_panel_nits=lambda: 1000.0,
                                          internal_pq=lambda: False, external_display=lambda: False):
            main.state = main.State()
            kinds = lambda output_hdr: [(kind, in_mode) for kind, _, in_mode in asyncio.run(main.plane_shaders(output_hdr))]
            # Deck OLED: gamescope's own picture of an SDR game is SDR, which needs none.
            self.assertEqual(kinds(False), [("game-hdr", main.ZEROCOPY_IN_PQ), ("screen-hdr", main.ZEROCOPY_IN_GAMMA22)])
            main.external_display = lambda: True
            shaders = asyncio.run(main.plane_shaders(True))
            self.assertEqual([(kind, in_mode) for kind, _, in_mode in shaders],
                             [(kind, main.ZEROCOPY_IN_PQ) for kind in ("game-hdr", "screen-hdr", "screen-sdr")])
            self.assertEqual(shaders[0][1], shaders[1][1])  # HDR10 both
            self.assertIn(f"peak_nits = {main.SDR_ON_HDR_DEFAULT_NITS:.1f};", shaders[2][1])
            # A narrow display's: from its primaries, which only vibrancy 0 gives.
            main.narrow_sdr_colorimetry = lambda: (((0.62, 0.33), (0.31, 0.58), (0.155, 0.07)), (0.3127, 0.329))
            self.assertEqual(kinds(True)[2], ("screen-sdr", main.ZEROCOPY_IN_NONE))
            main.state.prefs["original_colors"] = "off"
            self.assertEqual(kinds(True)[2], ("screen-sdr", main.ZEROCOPY_IN_PQ))

    def test_composite_colors_follow_the_last_word(self):
        values = {main.MURA_DISABLED_PROP: "0", main.NIGHT_MODE_PROP: "1,5,6", main.VIRTUAL_WHITE_PROP: "0,0"}
        before, notes, busy = dict(values), [], []

        async def read(name):
            await asyncio.sleep(0.005)
            return values.get(name)

        async def write(name, value):
            self.assertNotIn(name, busy)  # never two changes of one at once
            busy.append(name)
            await asyncio.sleep(0.01)
            busy.remove(name)
            values[name] = value
            return True

        async def scenario():
            colors = main.CompositeColors({main.MURA_DISABLED_PROP: "1"})
            threading.Thread(target=colors.told, args=(True,)).start()
            await asyncio.sleep(0.1)
            self.assertEqual(values, {**before, main.MURA_DISABLED_PROP: "1", main.NIGHT_MODE_PROP: "0,5,6"})
            for composited in (False, True, False, True, False):  # a menu opened and closed fast
                colors.want(composited)
                await asyncio.sleep(0.004)
            await asyncio.sleep(0.15)
            self.assertEqual(values, before)
            self.assertIsNone(notes[-1])
            colors.want(True)
            await asyncio.sleep(0.001)
            saved = await colors.close()  # in the middle of a change
            self.assertEqual(saved, {name: before[name] for name in (main.MURA_DISABLED_PROP, main.NIGHT_MODE_PROP)})
            self.assertEqual(notes[-1], saved)
            colors.want(False)  # said too late
            await asyncio.sleep(0.05)
            self.assertEqual(values[main.MURA_DISABLED_PROP], "1")
            await main.write_panel(saved)
            self.assertEqual(values, before)

        with unittest.mock.patch.multiple(main, read_root_prop=read, write_root_prop=write,
                                          note_display_change=notes.append):
            asyncio.run(scenario())

    def test_another_screen_is_waited_for_until_it_is_lit(self):
        """sysfs told the screen before for a moment: its shaders and colors went to the new one."""
        drm = os.path.join(self.temp.name, "drm")

        def output(name, enabled, modes):
            os.makedirs(os.path.join(drm, name), exist_ok=True)
            for file, text in (("enabled", "enabled" if enabled else "disabled"), ("modes", modes)):
                with open(os.path.join(drm, name, file), "w") as out:
                    out.write(text + "\n")

        def monitor(lit):
            output("card0-eDP-1", not lit, "800x1280")
            output("card0-DP-1", lit, "1920x1080\n1280x720" if lit else "")
            output("card0-Writeback-1", False, "")

        async def read(name):
            return "1" if name == main.HDR_OUTPUT_PROP else "0"
        outputs = []

        async def shaders(output_hdr):
            outputs.append(output_hdr)
            return []

        async def colors(output_hdr):
            outputs.append(output_hdr)

        async def changed(before, mode, after=None):
            outputs.clear()
            monitor(before)
            begun = time.monotonic()
            if after is not None:
                asyncio.get_running_loop().call_later(0.1, monitor, after)
            await main.new_screen_shaders((*mode, mode != (800, 1280)))  # KMS: HDR10 on the monitor
            await asyncio.sleep(0)
            return list(outputs), time.monotonic() - begun

        async def scenario():
            main.state = main.State()
            answers, took = await changed(False, (1920, 1080), after=True)
            self.assertEqual(answers, [True, True])
            self.assertTrue(0.09 < took < 0.3, took)
            answers, took = await changed(True, (800, 1280), after=False)
            self.assertEqual(answers, [False, False])
            self.assertTrue(0.09 < took < 0.3, took)
            answers, took = await changed(True, (1920, 1080))  # told at once
            self.assertEqual(answers, [True, True])
            self.assertLess(took, 0.09)
            output("card0-eDP-1", True, "800x1280")  # halfway: both
            self.assertFalse(main.lit_outputs_have((1920, 1080)))
            with self.assertLogs(main.log, "WARNING"):  # a mode in no list: as sysfs has it then
                answers, took = await changed(True, (1234, 567))
            self.assertEqual(answers, [True, True])
            self.assertLess(took, main.LIT_OUTPUT_WAIT_SEC + 0.2)

        with unittest.mock.patch.multiple(main, DRM_CLASS_DIR=drm, read_root_prop=read, plane_shaders=shaders,
                                          new_screen_colors=colors):
            asyncio.run(scenario())

    def test_hdr_turned_on_or_off_is_waited_for_until_gamescope_tells_it(self):
        """KMS sees HDR turned on or off in the same mode a moment after gamescope's property: shaders and colors as both say."""
        drm = os.path.join(self.temp.name, "drm")

        def output(name, enabled, modes):
            os.makedirs(os.path.join(drm, name), exist_ok=True)
            for file, text in (("enabled", "enabled" if enabled else "disabled"), ("modes", modes)):
                with open(os.path.join(drm, name, file), "w") as out:
                    out.write(text + "\n")
        gamescope = {}

        async def read(name):
            return gamescope["hdr"] if name == main.HDR_OUTPUT_PROP else "0"
        outputs = []

        async def shaders(output_hdr):
            outputs.append(output_hdr)
            return []

        async def colors(output_hdr):
            outputs.append(output_hdr)

        async def changed(screen, before, after=None):
            outputs.clear()
            gamescope["hdr"] = before
            begun = time.monotonic()
            if after is not None:
                asyncio.get_running_loop().call_later(0.1, gamescope.__setitem__, "hdr", after)
            await main.new_screen_shaders(screen)
            await asyncio.sleep(0)
            return list(outputs), time.monotonic() - begun

        async def scenario():
            main.state = main.State()
            output("card0-eDP-1", False, "800x1280")
            output("card0-DP-1", True, "1920x1080")
            for hdr in (1, 0):
                answers, took = await changed((1920, 1080, hdr), str(1 - hdr), after=str(hdr))
                self.assertEqual(answers, [bool(hdr)] * 2)
                self.assertTrue(0.09 < took < 0.3, took)
            answers, took = await changed((1920, 1080, 1), "1")  # told at once
            self.assertEqual(answers, [True, True])
            self.assertLess(took, 0.09)
            with self.assertLogs(main.log, "WARNING"):  # as KMS has it
                answers, took = await changed((1920, 1080, 1), "0")
            self.assertEqual(answers, [True, True])
            self.assertLess(took, main.LIT_OUTPUT_WAIT_SEC + 0.2)
            output("card0-eDP-1", True, "800x1280")  # Deck's panel: gamescope says HDR, KMS sends no metadata
            output("card0-DP-1", False, "")
            answers, took = await changed((800, 1280, 0), "1")
            self.assertEqual(answers, [False, False])
            self.assertLess(took, 0.09)

        with unittest.mock.patch.multiple(main, DRM_CLASS_DIR=drm, read_root_prop=read, plane_shaders=shaders,
                                          new_screen_colors=colors):
            asyncio.run(scenario())

    def test_composite_colors_of_another_screen(self):
        """Put back for the first screen before the second one's are set, each only while composited."""
        values = {main.MURA_DISABLED_PROP: "0", main.GAMUT_WIDENESS_PROP: "5"}
        before = dict(values)

        async def read(name):
            return values.get(name)

        async def write(name, value):
            await asyncio.sleep(0.005)
            values[name] = value
            return True

        async def scenario():
            colors = main.CompositeColors({main.MURA_DISABLED_PROP: "1"})
            colors.want(True)
            await asyncio.sleep(0.05)
            self.assertEqual(values, {main.MURA_DISABLED_PROP: "1", main.GAMUT_WIDENESS_PROP: "5"})
            colors.screen_changed({main.GAMUT_WIDENESS_PROP: "0"})
            await asyncio.sleep(0.05)
            self.assertEqual(values, {main.MURA_DISABLED_PROP: "0", main.GAMUT_WIDENESS_PROP: "0"})
            colors.want(False)
            await asyncio.sleep(0.05)
            self.assertEqual(values, before)
            colors.screen_changed({main.MURA_DISABLED_PROP: "1"})  # nothing set meanwhile
            await asyncio.sleep(0.05)
            self.assertEqual(values, before)
            colors.want(True)
            colors.screen_changed({main.GAMUT_WIDENESS_PROP: "9"})  # in the middle of a change
            await main.write_panel(await colors.close())
            self.assertEqual(values, before)

        with unittest.mock.patch.multiple(main, read_root_prop=read, write_root_prop=write,
                                          note_display_change=lambda saved: None):
            asyncio.run(scenario())

    def test_close_on_start_is_kept(self):
        """Off by default, and read back after a restart."""
        prefs_file = main.PREFS_FILE
        main.PREFS_FILE = os.path.join(self.temp.name, "prefs.json")
        self.addCleanup(setattr, main, "PREFS_FILE", prefs_file)
        plugin = main.Plugin()
        main.state = main.State()
        self.assertFalse(main.snapshot()["prefs"]["close_on_start"])
        self.assertTrue(asyncio.run(plugin.set_close_on_start(True))["prefs"]["close_on_start"])
        main.state = main.State()
        main.load_prefs()
        self.assertTrue(main.state.prefs["close_on_start"])
        with open(main.PREFS_FILE, "w", encoding="utf-8") as handle:
            json.dump({"close_on_start": "yes"}, handle)
        main.state = main.State()
        main.load_prefs()
        self.assertFalse(main.state.prefs["close_on_start"])

    def test_sounds_are_kept(self):
        prefs_file = main.PREFS_FILE
        main.PREFS_FILE = os.path.join(self.temp.name, "prefs.json")
        self.addCleanup(setattr, main, "PREFS_FILE", prefs_file)
        plugin = main.Plugin()
        main.state = main.State()
        every = {"start": True, "stop": True, "replay": True}
        self.assertEqual(main.watch_state()["sounds"], every)
        self.assertEqual(asyncio.run(plugin.set_sound("start", False))["prefs"]["sounds"], {**every, "start": False})
        asyncio.run(plugin.set_sound("other", False))
        main.state = main.State()
        main.load_prefs()
        self.assertEqual(main.watch_state()["sounds"], {**every, "start": False})
        # One switch for all of them in 1.0.1; and what cannot be read is left as it was.
        for saved, sounds in ((False, dict.fromkeys(every, False)), (True, every), ("no", every),
                              ({"stop": False, "replay": 0, "other": True}, {**every, "stop": False})):
            with self.subTest(saved):
                with open(main.PREFS_FILE, "w", encoding="utf-8") as handle:
                    json.dump({"sounds": saved}, handle)
                main.state = main.State()
                main.load_prefs()
                self.assertEqual(main.state.prefs["sounds"], sounds)
        self.assertEqual(main.default_prefs()["sounds"], every)

    def test_saved_toast_is_kept(self):
        prefs_file = main.PREFS_FILE
        main.PREFS_FILE = os.path.join(self.temp.name, "prefs.json")
        self.addCleanup(setattr, main, "PREFS_FILE", prefs_file)
        plugin = main.Plugin()
        main.state = main.State()
        self.assertTrue(main.watch_state()["saved_toast"])
        self.assertFalse(asyncio.run(plugin.set_saved_toast(False))["prefs"]["saved_toast"])
        main.state = main.State()
        main.load_prefs()
        self.assertFalse(main.watch_state()["saved_toast"])

    def test_clips_of_achievements_are_kept_on(self):
        prefs_file = main.PREFS_FILE
        main.PREFS_FILE = os.path.join(self.temp.name, "prefs.json")
        self.addCleanup(setattr, main, "PREFS_FILE", prefs_file)
        main.state = main.State()
        self.assertFalse(main.snapshot()["prefs"]["replay_achievements"])
        self.assertTrue(asyncio.run(main.Plugin().set_replay_achievements(True))["prefs"]["replay_achievements"])
        main.state = main.State()
        main.load_prefs()
        self.assertTrue(main.state.prefs["replay_achievements"])

    def test_the_replay_of_the_game_alone_is_kept(self):
        prefs_file = main.PREFS_FILE
        main.PREFS_FILE = os.path.join(self.temp.name, "prefs.json")
        self.addCleanup(setattr, main, "PREFS_FILE", prefs_file)
        main.state = main.State()
        self.assertFalse(main.snapshot()["prefs"]["replay_game_only"])
        self.assertTrue(asyncio.run(main.Plugin().set_replay_game_only(True))["prefs"]["replay_game_only"])
        main.state = main.State()
        main.load_prefs()
        self.assertTrue(main.state.prefs["replay_game_only"])

    def test_only_what_the_recording_is_made_with_waits_for_its_end(self):
        """Any other setting can be changed meanwhile, and is kept."""
        prefs_file = main.PREFS_FILE
        main.PREFS_FILE = os.path.join(self.temp.name, "prefs.json")
        self.addCleanup(setattr, main, "PREFS_FILE", prefs_file)
        plugin = main.Plugin()
        free = {"close_on_start": True, "saved_toast": False, "shortcut": True, "shortcut_buttons": ["l4", "r4"],
                "replay_seconds": 120, "replay_store": "ssd", "replay_shortcut": True,
                "replay_shortcut_buttons": ["qam", "l4"]}
        fixed = {"method": "pw", "quality": "preset_ultra", "custom_mbps": 33, "fps": 30, "max_height": 720, "mic": True,
                 "mic_mono": False, "mic_mode": "separate", "audio_kbps": 320, "hdr_paper_white": 300,
                 "original_colors": "off"}
        for name, value in {**free, **fixed}.items():
            self.assertNotEqual(main.default_prefs()[name], value, name)

        async def change():
            for name, value in {**free, **fixed}.items():
                await getattr(plugin, f"set_{name}")(value)
            await plugin.set_sound("stop", False)

        # Nor while the replay holds a game's last moments, which they would clear.
        for status, replay in (("idle", "off"), ("idle", "waiting"), ("idle", "on"), ("idle", "starting"),
                               ("starting", "off"), ("recording", "paused"), ("saving", "paused")):
            with self.subTest(status, replay=replay), unittest.mock.patch.object(main, "replay_state", lambda: replay), \
                    unittest.mock.patch.object(main, "watch_buttons_if_wanted") as watch:
                main.state = main.State()
                main.state.status = status
                if replay in ("on", "starting"):
                    main.state.keeping = {}
                asyncio.run(change())
                self.assertEqual(watch.call_count, 2)
                main.state = main.State()
                main.load_prefs()
                expected = {**main.default_prefs(), **free, **(fixed if replay in ("off", "waiting") and status == "idle" else {}),
                            "sounds": {"start": True, "stop": False, "replay": True}}
                self.assertEqual({name: main.state.prefs[name] for name in expected}, expected)
                os.remove(main.PREFS_FILE)

    def test_the_microphone_is_switched_only_where_it_can_be(self):
        def recording(**changes):
            main.state = main.State()
            main.state.status = "recording"
            main.state.capture_log = main.ProcessLog({"mic": main.ProcessLog()})
            for name, value in changes.items():
                setattr(main.state, name, value)
            return main.snapshot()["mic_switchable"]
        self.assertTrue(recording())
        # ffmpeg records it, it failed, and not recording yet or any more.
        for changes in ({"capture_log": main.ProcessLog()}, {"capture_log": None}, {"mic_lost": True},
                        {"status": "starting"}, {"status": "saving"}, {"status": "idle"}):
            self.assertFalse(recording(**changes), changes)

    def test_tools_are_kept(self):
        prefs_file = main.PREFS_FILE
        main.PREFS_FILE = os.path.join(self.temp.name, "prefs.json")
        self.addCleanup(setattr, main, "PREFS_FILE", prefs_file)
        plugin = main.Plugin()
        main.state = main.State()
        self.assertFalse(asyncio.run(plugin.get_state())["prefs"]["tools"])
        self.assertTrue(asyncio.run(plugin.set_tools(True))["prefs"]["tools"])
        self.assertTrue(asyncio.run(plugin.set_tools("no"))["prefs"]["tools"])
        # They fold away and unfold while recording too.
        main.state.status = "recording"
        self.assertFalse(asyncio.run(plugin.set_tools(False))["prefs"]["tools"])
        self.assertTrue(asyncio.run(plugin.set_tools(True))["prefs"]["tools"])
        main.state = main.State()
        main.load_prefs()
        self.assertTrue(main.state.prefs["tools"])

    def test_a_fallback_points_to_the_log_view_once(self):
        """A dot, for each new cause, until the log view is opened or a
        recording ends that was made the usual way."""
        ffmpeg = "WARNING capture without copies unavailable: [error] zerocopy: FFmpeg is libavcodec 99, libavutil 99"
        kms, game = ("INFO recording: pw 1280x800 60 fps 12000 kbps" + rest + " in place of kms" for rest in ("", " gamescope"))
        usual = "INFO recording: kms 1280x800 60 fps 12000 kbps without copies from the planes"
        empty = "WARNING capture attempt 1/4 failed:\nzerocopy: nothing on the screen"
        copied = "INFO recording: pw 1280x800 60 fps 12000 kbps without copies in place of kms"
        switch = "WARNING recording the composited screen from here: the screen is in a format this does not read"
        gst = "INFO recording: pw 1280x800 60 fps 12000 kbps"
        logs = tempfile.mkdtemp(dir=self.temp.name)
        for name, value in (("PREFS_FILE", os.path.join(self.temp.name, "prefs.json")), ("LOG_DIR", logs)):
            patched = unittest.mock.patch.object(main, name, value)
            patched.start()
            self.addCleanup(patched.stop)
        plugin = main.Plugin()
        main.state = main.State()

        def record(*lines, zerocopy=False, method="kms", composited=False, made=""):
            """The log's lines so far, and what is shown as such a recording starts, then ends."""
            with open(os.path.join(logs, "2026-12-15 14.20.00.log"), "w", encoding="utf-8") as handle:
                handle.write(log_lines("INFO loaded: 1.1.0", *lines))
            state, shown = main.state, []
            state.reset_capture()
            state.reset_recording()
            state.chosen_method, state.zerocopy = method, zerocopy
            state.method = made or ("pw" if not zerocopy else method)
            state.capture_log = main.ProcessLog()
            state.capture_log.composited = composited
            for ended in (False, True):
                asyncio.run(main.note_fallback(ended))
                shown.append(main.snapshot()["fallback_unseen"])
            return shown

        self.assertEqual(record(usual, zerocopy=True), [False] * 2)
        self.assertEqual(record(ffmpeg, kms), [True] * 2)
        # Kept through a restart.
        main.state = main.State()
        main.load_prefs()
        self.assertTrue(main.snapshot()["fallback_unseen"])
        # Seen: not told again for the same cause, HDR or not.
        self.assertEqual(asyncio.run(plugin.get_log())["entries"][0]["fallback"]["way"], "gst")
        self.assertFalse(main.snapshot()["fallback_unseen"])
        self.assertFalse(main.state.prefs["tools"])  # the tools stay folded
        main.state = main.State()
        main.load_prefs()
        self.assertFalse(main.snapshot()["fallback_unseen"])
        self.assertEqual(record(ffmpeg, kms), [False] * 2)
        self.assertEqual(record(ffmpeg, game), [False] * 2)
        # Another method's, and another cause.
        self.assertEqual(record(ffmpeg, gst, method="pw"), [True] * 2)
        asyncio.run(plugin.get_log())
        # PipeWire without copies too, where KMS was chosen.
        self.assertEqual(record(empty, "WARNING KMS capture without copies failed to start, falling back to PipeWire", copied,
                                zerocopy=True, made="pw"), [True] * 2)
        asyncio.run(plugin.get_log())
        # It goes over as it runs. That it starts the usual way does not forget the cause.
        self.assertEqual(record(usual, switch, zerocopy=True, composited=True), [True] * 2)
        asyncio.run(plugin.get_log())
        self.assertEqual(record(usual, switch, zerocopy=True, composited=True), [False] * 2)
        # One made the usual way ends: told anew after it, or no longer told.
        self.assertEqual(record(usual, zerocopy=True), [False] * 2)
        self.assertEqual(record(ffmpeg, kms), [True] * 2)
        self.assertEqual(record(usual, zerocopy=True), [True, False])
        # Chosen, or not in the log.
        self.assertEqual(record("INFO capture without copies is turned off (zerocopy-off)", kms), [False] * 2)
        self.assertEqual(record("INFO nothing"), [False] * 2)
        with unittest.mock.patch.object(main, "read_log", side_effect=ValueError("broken")), self.assertLogs(main.log, "WARNING"):
            self.assertEqual(record(ffmpeg, kms), [False] * 2)

    def test_a_fallback_recording_is_noted_as_it_starts(self):
        logs = tempfile.mkdtemp(dir=self.temp.name)

        async def unsupported():
            main.log.warning("capture without copies unavailable: [error] zerocopy: FFmpeg is libavcodec 99, libavutil 99")
            return False

        async def scenario():
            main.state = main.State()
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            during = main.fallback_unseen()
            await main.finish_recording()
            return during, main.fallback_unseen(), main.state.status, main.state.last_file

        handler = logging.FileHandler(os.path.join(logs, "2026-12-15 14.20.00.log"))
        handler.setFormatter(logging.Formatter("[%(asctime)s][%(levelname)s]: %(message)s"))
        level = main.log.level
        main.log.addHandler(handler)
        main.log.setLevel(logging.INFO)
        try:
            with unittest.mock.patch.multiple(main, LOG_DIR=logs, PREFS_FILE=os.path.join(self.temp.name, "prefs.json"),
                                              zerocopy_wanted=lambda: True, zerocopy_supported=unsupported):
                main.log.info("%s1.1.0", main.LOADED_LINE)
                during, after, status, output = asyncio.run(scenario())
        finally:
            main.log.removeHandler(handler)
            main.log.setLevel(level)
            handler.close()
        self.assertEqual((during, after, status), (True, True, "idle"))
        self.assertTrue(os.path.getsize(output))

    def test_a_recording_is_in_the_log_view(self):
        """Its own log lines are ones log_entries knows."""
        async def scenario():
            main.state = main.State()
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            await asyncio.sleep(1)
            await main.finish_recording()
            return main.state.last_file

        with self.assertLogs(main.log, "INFO") as logs:
            output = asyncio.run(scenario())
        entry, = main.log_entries(log_text(logs.records))
        self.assertEqual((entry["kind"], entry["result"], entry["file"], entry["problems"]),
                         ("recording", "saved", os.path.basename(output), []))
        self.assertGreater(entry["seconds"], 0)

    def test_the_end_is_told_once_nothing_is_captured(self):
        """The stop sound plays on it, and must not be recorded."""
        told = []

        async def scenario():
            main.state = main.State()
            await main.start_recording()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            processes = main.state.audio, main.state.video
            with unittest.mock.patch.object(main, "publish", lambda: told.append(
                    (main.state.ended, main.state.status, [p.returncode is None for p in processes if p]))):
                await main.finish_recording()
            return main.state.ended
        self.assertEqual(asyncio.run(scenario()), 1)
        first = next(entry for entry in told if entry[0] == 1)
        self.assertEqual(first[1], "saving")
        self.assertFalse(any(first[2]), told)

    def test_shortcut_prefs(self):
        self.assertEqual(main.shortcut_buttons(["menu", "steam"]), ["steam", "menu"])
        for wrong in (None, "menu", ["menu"], ["a", "a"], ["a", "b", "x"], ["a", "home"], [1, 2], [["a"], "b"]):
            self.assertEqual(main.shortcut_buttons(wrong), [], wrong)
        main.state = main.State()
        self.assertFalse(main.state.prefs["shortcut"])
        self.assertEqual(main.state.prefs["shortcut_buttons"], ["steam", "menu"])

        async def choose():
            plugin = main.Plugin()
            with unittest.mock.patch.object(main, "watch_buttons_if_wanted"):
                await plugin.set_shortcut(True)
            await plugin.set_shortcut_buttons(["r4", "l4"])
            await plugin.set_shortcut_buttons(["r4"])
        asyncio.run(choose())
        main.state = main.State()
        main.load_prefs()
        self.assertTrue(main.state.prefs["shortcut"])
        self.assertEqual(main.state.prefs["shortcut_buttons"], ["l4", "r4"])
        # The panel has them without a controller too: one may come.
        with unittest.mock.patch.object(main, "deck_controller", lambda: ""):
            self.assertEqual(main.snapshot()["buttons"], list(main.BUTTONS))

    def test_shortcut_is_pressed_once_and_alone(self):
        shortcut = frozenset(("steam", "menu"))

        def presses(*held):
            watched = main.ShortcutPresses()
            return [watched.pressed(frozenset(names.split()), shortcut) for names in held].count(True)
        self.assertEqual(presses("", "steam", "steam menu", "steam menu", "steam", ""), 1)
        self.assertEqual(presses("", "steam menu", "", "menu", "steam menu"), 2)
        # One of the two is kept down: not let go yet.
        self.assertEqual(presses("", "steam menu", "steam", "steam menu"), 1)
        # With another button it is another combination, and stays one as that is let go.
        self.assertEqual(presses("", "a", "a steam menu", "steam menu", ""), 0)
        self.assertEqual(presses("steam", "steam menu", "", "steam menu"), 1)

    def test_controls_are_found_on_each_handheld(self):
        """The hidraw devices as the kernel lists them: Steam Deck's on its third USB
        interface, the other handhelds' made by InputPlumber."""
        def found(*devices):
            with tempfile.TemporaryDirectory() as root:
                for number, (place, hid_id) in enumerate(devices):
                    device = os.path.join(root, "devices", place, f"{hid_id}.{number:04X}")
                    listed = os.path.join(root, "class", f"hidraw{number}")
                    os.makedirs(device)
                    os.makedirs(listed)
                    with open(os.path.join(device, "uevent"), "wb") as uevent:
                        bus, vendor, product = hid_id.split(":")
                        # The kernel cuts a long name, also within a character.
                        uevent.write(f"DRIVER=hid-steam\nHID_ID={bus}:0000{vendor}:0000{product}\nHID_NAME=".encode()
                                     + "컨트롤러".encode()[:-1] + b"\n")
                    os.symlink(device, os.path.join(listed, "device"))
                with unittest.mock.patch.object(main, "HIDRAW_CLASS", os.path.join(root, "class")):
                    return main.deck_controller()

        touch = ("i2c-FTS3528:00", "0018:2808:1015")
        deck = [(f"usb3/3-3/3-3:1.{interface}", "0003:28DE:1205") for interface in range(3)]
        self.assertEqual(found(touch, *deck), "/dev/hidraw3")
        self.assertEqual(found(touch, *deck[:2]), "")
        # 12F0 is most handhelds', 12FA to 12FF are some's own, and 12F1 is nobody's yet.
        for product in ("12F0", "12F1", "12F9", "12FA", "12FB", "12FC", "12FD", "12FE", "12FF"):
            with self.subTest(product=product):
                self.assertEqual(found(touch, ("virtual/misc/uhid", f"0003:28DE:{product}")), "/dev/hidraw1")
        # Steam's own controllers and pads, and another maker's with such a number.
        for other in ("0003:28DE:1102", "0003:28DE:1142", "0003:28DE:11FF", "0003:28DE:12E0", "0003:28DE:1300", "0003:045E:12F0"):
            with self.subTest(other=other):
                self.assertEqual(found(touch, ("virtual/misc/uhid", other)), "")
        self.assertEqual(found(), "")

    def test_button_reports_are_told_as_they_change(self):
        def report(*names, kind=9, stick=0):
            bits = sum(1 << main.BUTTONS[name] for name in names)
            return bytes((1, 0, kind, 60)) + bytes(4) + bits.to_bytes(8, "little") + bytes((stick,)) * 48

        reader, writer = os.pipe2(os.O_NONBLOCK | os.O_DIRECT)  # a report a read, as hidraw gives
        try:
            def told(*reports):
                for each in reports:
                    os.write(writer, each)
                return [sorted(held) for held in main.read_buttons(reader)]

            self.assertEqual(told(report(), report(stick=1), report("a"), report("a", stick=2), report("a", "b"), report()),
                [[], ["a"], ["a", "b"], []])
            # Again in the next read, where a press may be looked for anew.
            self.assertEqual(told(report(), report("a", kind=4), report()), [[]])
            self.assertEqual(told(), [])
        finally:
            os.close(reader)
            os.close(writer)

    def test_shortcut_starts_and_stops_from_the_controllers_reports(self):
        """The reports as the kernel gives them, through a real start_recording."""
        def report(*names):
            bits = sum(1 << main.BUTTONS[name] for name in names)
            return bytes((1, 0, 9, 60)) + bytes(4) + bits.to_bytes(8, "little") + bytes(48)
        # A packet socket: each read is one report, as from hidraw.
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        ours.setblocking(False)

        async def press(*names):
            for held in ((), names[:1], names, names[:1], ()):
                theirs.send(report(*held))

        async def until(check):
            for _ in range(400):
                if check():
                    return
                await asyncio.sleep(0.05)
            self.fail(f"{main.state.status} {main.state.error_detail}")

        async def scenario():
            main.state = main.State()
            main.state.prefs["shortcut"] = True
            with unittest.mock.patch.object(main, "open_buttons", lambda: os.dup(ours.fileno())), \
                    unittest.mock.patch.object(main, "game_mode_steam", lambda: os.pidfd_open(os.getpid())):
                main.watch_buttons_if_wanted()
                theirs.send(bytes(64))  # not a report of the buttons
                await press("steam", "a")
                await asyncio.sleep(0.2)
                self.assertEqual((main.state.status, main.state.shortcut_starts), ("idle", 0))
                told = []
                with unittest.mock.patch.object(main, "publish", lambda: told.append(
                        (main.state.status, main.state.shortcut_held))):
                    await press("steam", "menu")
                    await until(lambda: main.state.status == "recording")
                # Held is told before anything else, and only until the buttons are up.
                self.assertEqual(told[0], ("idle", True))
                self.assertEqual([held for _, held in told].count(True), 1)
                self.assertFalse(main.watch_state()["shortcut_held"])
                self.assertEqual(main.watch_state()["shortcut_starts"], 1)
                # Another can be chosen meanwhile; what is pressed for that ends nothing.
                chosen = asyncio.create_task(main.Plugin().capture_shortcut())
                await asyncio.sleep(0.1)
                await press("steam", "menu")
                self.assertEqual((await chosen, main.state.status), ({"buttons": ["steam", "menu"]}, "recording"))
                await press("steam", "menu")
                await until(lambda: main.state.finished == 1 and main.state.status == "idle")
                # While one is chosen, the shortcut itself only names its buttons.
                chosen = asyncio.create_task(main.Plugin().capture_shortcut())
                await asyncio.sleep(0.1)
                await press("steam", "menu")
                self.assertEqual(await chosen, {"buttons": ["steam", "menu"]})
                self.assertEqual((main.state.status, main.state.shortcut_starts), ("idle", 1))
                # Off: nothing reads the buttons, and choosing still can.
                main.state.prefs["shortcut"] = False
                await until(main.state.buttons_task.done)
                chosen = asyncio.create_task(main.Plugin().capture_shortcut())
                await asyncio.sleep(0.1)
                await main.Plugin().cancel_shortcut_capture()
                self.assertEqual(await chosen, {"buttons": []})
                await until(main.state.buttons_task.done)
        asyncio.run(scenario())

    def test_choosing_waits_for_two_buttons(self):
        """The A that pressed the popup's button is in the reports read after it, from
        before it went down on: alone, it is not what was chosen."""
        async def chosen(*held):
            capture = main.ShortcutCapture()
            for names in held:
                capture.note(frozenset(names.split()))
            return capture.result.result() if capture.result.done() else None
        self.assertIsNone(asyncio.run(chosen("", "a", "a", "")))
        self.assertEqual(asyncio.run(chosen("", "a", "", "l4", "l4 r4", "r4", "")), ["l4", "r4"])
        self.assertEqual(asyncio.run(chosen("a", "", "steam", "steam a", "")), ["steam", "a"])
        self.assertIsNone(asyncio.run(chosen("", "l4", "l4 r4")))
        self.assertEqual(asyncio.run(chosen("", "a b x", "")), ["a", "b", "x"])

    def test_what_is_held_is_told_while_choosing(self):
        """For the popup to show, but for the A that pressed its button."""
        async def told(*held, late=0.0):
            states = []
            main.state = main.State()
            capture = main.state.shortcut_capture = main.ShortcutCapture()
            capture.began -= late
            with unittest.mock.patch.object(main, "publish", lambda: states.append(main.watch_state()["shortcut_pressed"])):
                for names in held:
                    capture.note(frozenset(names.split()))
            return states
        later = main.SHORTCUT_OPENER_SEC
        self.assertEqual(asyncio.run(told("", "a", "a", "", late=later)), [["a"], []])
        self.assertEqual(asyncio.run(told("", "menu", "steam menu", "menu", late=later)), [["menu"], ["steam", "menu"]])
        self.assertEqual(asyncio.run(told("", "a", "")), [])
        self.assertEqual(asyncio.run(told("", "a", "", "a", "")), [])  # as quick: still not told
        self.assertEqual(asyncio.run(told("", "a", "a r1", "")), [["r1", "a"]])
        self.assertEqual(asyncio.run(told("a", "", "steam", late=later)), [["steam"]])
        # The opener's own button is one like the others once it was let go.
        async def again():
            main.state = main.State()
            capture = main.ShortcutCapture()
            capture.note(frozenset())
            capture.note(frozenset("a"))
            capture.note(frozenset())
            capture.began -= later
            capture.note(frozenset("a"))
            return capture.pressed
        self.assertEqual(asyncio.run(again()), ["a"])
        # A controller lying there says that nothing is held all the while.
        async def beside():
            main.state = main.State()
            capture, shown = main.ShortcutCapture(), []
            capture.began -= later
            for controller, names in ((None, ""), ("pad", ""), ("pad", "x"), (None, ""), ("pad", "l1 x"), (None, ""), ("pad", ""), (None, "")):
                capture.note(frozenset(names.split()), controller)
                shown.append(capture.pressed)
            return shown, capture.result.result()
        self.assertEqual(asyncio.run(beside()), ([[], [], ["x"], ["x"], ["l1", "x"], ["l1", "x"], ["l1", "x"], ["l1", "x"]], ["l1", "x"]))
        self.assertEqual(main.watch_state()["shortcut_pressed"], [])  # none is being chosen

    def pads(self):
        """Event devices as pipes, so that Steam hears nothing of them, with what sysfs tells
        of them. plug(number, ...) gives what sends to one, press and value by code."""
        root = tempfile.mkdtemp(dir=self.temp.name)
        folder, listed, made = (os.path.join(root, part) for part in ("dev", "class", "made"))
        os.makedirs(folder)
        axes = {0x10: (0, -1, 1), 0x11: (0, -1, 1), 2: (0, 0, 1023), 5: (0, 0, 1023), 9: (0, 0, 255), 10: (0, 0, 255)}
        held = {}  # by name: what pad_state finds down

        plugged = []

        def close_all():
            for device in plugged:
                if device.fd is not None:
                    os.close(device.fd)
        self.addCleanup(close_all)

        class Plugged:
            def __init__(self, number, driver="xpad", vendor="045e", axes=(0, 1, 2, 3, 4, 5, 0x10, 0x11), keys=(0x130,)):
                self.path = os.path.join(folder, f"event{number}")
                if os.path.exists(self.path):
                    os.unlink(self.path)
                os.mkfifo(self.path)
                self.fd = os.open(self.path, os.O_RDWR | os.O_NONBLOCK)
                plugged.append(self)
                device = os.path.join(listed, f"event{number}", "device")
                shutil.rmtree(device, ignore_errors=True)
                os.makedirs(os.path.join(device, "id"))
                os.makedirs(os.path.join(device, "capabilities"))
                os.makedirs(os.path.join(device, "device"))
                os.makedirs(os.path.join(made, driver), exist_ok=True)
                os.symlink(os.path.join(made, driver), os.path.join(device, "device", "driver"))
                for part, text in (("id/vendor", vendor), ("name", "A Pad"),
                                   ("capabilities/key", self.words(keys)), ("capabilities/abs", self.words(axes))):
                    with open(os.path.join(device, part), "w") as file:
                        file.write(text + "\n")

            @staticmethod
            def words(codes):
                bits = sum(1 << code for code in codes)
                count = max(bits.bit_length() + 63, 64) // 64
                return " ".join(f"{bits >> 64 * word & (1 << 64) - 1:x}" for word in reversed(range(count)))

            def send(self, *events):
                os.write(self.fd, b"".join(main.INPUT_EVENT.pack(0, 0, *event) for event in events))

            def key(self, *codes, down=1):
                self.send(*((1, code, down) for code in codes), (0, 0, 0))

            def axis(self, code, value):
                self.send((3, code, value), (0, 0, 0))

            def unplug(self):
                os.unlink(self.path)
                os.close(self.fd)
                self.fd = None

        def state(fd, wanted):
            name = os.path.basename(os.readlink(f"/proc/self/fd/{fd}").removesuffix(" (deleted)"))
            return sum(1 << code for code in held.get(name, ())), {axis: axes[axis] for axis in wanted}

        patch = unittest.mock.patch.multiple(main, INPUT_FOLDER=folder, INPUT_CLASS=listed, pad_state=state,
                                             hear_only=lambda *_: None)
        patch.start()
        self.addCleanup(patch.stop)
        return Plugged, held

    def test_other_controllers_buttons_by_their_drivers(self):
        """Each driver has codes of its own for some; and what else a controller's device
        tells of is not taken for a button."""
        plug, held = self.pads()
        common = {0x13c: "steam", 0x13a: "view", 0x13b: "menu", 0x136: "l1", 0x137: "r1", 0x13d: "l3", 0x13e: "r3"}
        letters = {0x130: "a", 0x131: "b", 0x133: "x", 0x134: "y"}
        cases = {
            "xpad": (common | letters | {0x224: "l4", 0x225: "r4", 0x226: "l5", 0x227: "r5",
                                         0x2c4: "r4", 0x2c5: "r5", 0x2c6: "l4", 0x2c7: "l5"}, {2: "l2", 5: "r2"}),
            "playstation": (common | letters | {0x133: "y", 0x134: "x", 0x138: "l2", 0x139: "r2", 0x2c2: "l4",
                                                0x2c3: "r4", 0x2c0: "l5", 0x2c1: "r5"}, {2: "l2", 5: "r2"}),
            "nintendo": (common | {0x130: "b", 0x131: "a", 0x133: "x", 0x134: "y", 0x138: "l2", 0x139: "r2",
                                   0x220: "up", 0x221: "down", 0x222: "left", 0x223: "right"}, {}),
            # Xbox's over Bluetooth: Z and RZ are its right stick.
            "microsoft": (common | letters, {10: "l2", 9: "r2"}),
            # As are those of one without RX, whose triggers are keys alone.
            "hid-generic": (common | letters | {0x138: "l2", 0x139: "r2"}, {}),
        }
        there = {"nintendo": (0, 1, 3, 4), "microsoft": (0, 1, 2, 5, 9, 10, 0x10, 0x11),
                 "hid-generic": (0, 1, 2, 5, 0x10, 0x11)}
        for number, (driver, (keys, triggers)) in enumerate(cases.items()):
            with self.subTest(driver=driver):
                controllers = main.Pads()
                device = plug(number, driver, **({"axes": there[driver]} if driver in there else {}))
                with self.assertLogs(main.log, "INFO"):
                    controllers.look()
                self.assertEqual(list(controllers.open), [f"event{number}"])
                pad = controllers.open[f"event{number}"]

                def heard():
                    return [" ".join(sorted(names)) for names in pad.read()]
                self.assertEqual(heard(), [""])
                for code, name in keys.items():
                    device.key(code)
                    device.key(code, down=0)
                    self.assertEqual(heard(), ["", name, ""], hex(code))
                for code, name in triggers.items():
                    top = 1023 if code in (2, 5) else 255
                    for value in (top // 3, top, top // 3):
                        device.axis(code, value)
                    self.assertEqual(heard(), ["", "", name, ""])
                if driver != "nintendo":
                    for code, value in ((0x10, -1), (0x11, -1), (0x10, 0), (0x11, 1), (0x10, 1), (0x11, 0), (0x10, 0)):
                        device.axis(code, value)
                    self.assertEqual(heard(), ["", "left", "left up", "up", "down", "down right", "right", ""])
                # A stick, a scan code, and a key that is not on Steam Deck.
                device.send((3, 0, 30000), (4, 4, 589825), (1, 167, 1), (0, 0, 0))
                if not {2, 5} & set(triggers):
                    device.axis(2, 65535)
                self.assertEqual(set(heard()), {""})
                # Several at once are one change.
                device.key(0x13c, 0x13b)
                self.assertEqual(heard(), ["", "menu steam"])
                # More than the kernel keeps: what is held then is asked for.
                held[f"event{number}"] = (0x137,)
                device.send((0, 3, 0), (0, 0, 0))
                self.assertEqual(heard(), ["menu steam", "r1"])
                # What had come by then is older than that, before it and after.
                held[f"event{number}"] = ()
                device.send((0, 3, 0), (0, 0, 0), (1, 0x137, 1), (0, 0, 0))
                self.assertEqual(heard(), ["r1", ""])
                device.send((0, 3, 0), *((1, 0x136, n % 2) for n in range(100)), (1, 0x136, 1), (0, 0, 0))
                self.assertEqual(heard(), ["", ""])
                self.assertEqual(heard(), [""])
                device.unplug()
                self.assertRaises(OSError, heard)
                controllers.close_all()

    def test_controllers_come_and_go(self):
        """Nothing else is opened, a keyboard least of all; and an event device's name is
        used again."""
        plug, held = self.pads()
        controllers = main.Pads()
        self.addCleanup(controllers.close_all)
        plug(0, "atkbd", keys=(30, 31, 48))
        plug(1, vendor="28de")
        plug(2, "usbhid", keys=(0x110, 0x111))
        with unittest.mock.patch.object(main.os, "open", side_effect=AssertionError):
            controllers.look()
        self.assertEqual(controllers.open, {})
        first = plug(3)
        plug(4)
        held["event3"] = (0x130,)
        with self.assertLogs(main.log, "INFO"):
            controllers.look()
        self.assertEqual(sorted(controllers.open), ["event3", "event4"])
        pad = controllers.open["event3"]
        self.assertEqual(list(pad.read()), [{"a"}])  # held since before
        controllers.look()
        self.assertIs(controllers.open["event3"], pad)
        # A mouse gives its name to a controller, and one controller to the next.
        os.unlink(os.path.join(main.INPUT_FOLDER, "event2"))
        plug(5)  # so that the inode is another
        plug(2)
        held.clear()
        first.unplug()
        plug(3)
        with self.assertLogs(main.log, "INFO"):
            controllers.look()
        self.assertEqual(sorted(controllers.open), ["event2", "event3", "event4", "event5"])
        self.assertIsNot(controllers.open["event3"], pad)
        self.assertEqual(list(controllers.open["event3"].read()), [set()])

        def opened():
            links = (f"/proc/self/fd/{fd}" for fd in os.listdir("/proc/self/fd"))
            return sum(os.readlink(link).startswith(main.INPUT_FOLDER) for link in links if os.path.islink(link))
        plugged = opened()
        # Away at one look, and there at the next, as itself.
        path = os.path.join(main.INPUT_FOLDER, "event4")
        pad = controllers.open["event4"]
        os.rename(path, path + "-away")
        os.rename(path + "-away", os.path.join(self.temp.name, "away"))
        controllers.look()
        os.rename(os.path.join(self.temp.name, "away"), path)
        with self.assertLogs(main.log, "INFO"):
            controllers.look()
        self.assertIsNot(controllers.open["event4"], pad)
        self.assertEqual(opened(), plugged)
        # One whose files are not there yet is looked at again.
        plug(6)
        name = os.path.join(main.INPUT_CLASS, "event6", "device", "name")
        os.rename(name, name + "-later")
        controllers.look()
        self.assertNotIn("event6", controllers.open)
        os.rename(name + "-later", name)
        with self.assertLogs(main.log, "INFO"):
            controllers.look()
        self.assertIn("event6", controllers.open)
        fds = [pad.fd for pad in controllers.open.values()]
        controllers.close_all()
        for fd in fds:
            self.assertRaises(OSError, os.fstat, fd)

    def steam_pads(self):
        """hidraw devices as pipes, with what sysfs tells of them: plug(number, place, id)
        gives what sends a report to one."""
        root = tempfile.mkdtemp(dir=self.temp.name)
        folder, listed = os.path.join(root, "dev"), os.path.join(root, "class")
        os.makedirs(folder)
        os.makedirs(listed)
        plugged = []
        self.addCleanup(lambda: [os.close(fd) for fd in plugged])

        def plug(number, place, hid_id):
            path = os.path.join(folder, f"hidraw{number}")
            os.mkfifo(path)
            fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
            plugged.append(fd)
            device = os.path.join(root, "devices", place, f"{hid_id}.{number:04X}")
            os.makedirs(device)
            os.makedirs(os.path.join(listed, f"hidraw{number}"))
            os.symlink(device, os.path.join(listed, f"hidraw{number}", "device"))
            bus, vendor, product = hid_id.split(":")
            with open(os.path.join(device, "uevent"), "wb") as uevent:
                uevent.write(f"DRIVER=hid-steam\nHID_ID={bus}:0000{vendor}:0000{product}\nHID_NAME=Steam Ctrl (BT) SERIAL".encode()
                             + "기".encode()[:-1] + b"\n")

            def send(*report):
                os.write(fd, bytes(report).ljust(64, b"\0"))  # so that each read is one

            def gone():
                plugged.remove(fd)
                os.close(fd)
            send.gone = gone
            return send
        patch = unittest.mock.patch.multiple(main, HIDRAW_FOLDER=folder, HIDRAW_CLASS=listed)
        patch.start()
        self.addCleanup(patch.stop)
        return plug

    def test_which_devices_are_steam_controllers(self):
        plug = self.steam_pads()
        usb, bluetooth = "usb1/1-1/1-1:1.", "virtual/misc/uhid"
        theirs = [(usb + "0", "0003:28DE:1302"), (bluetooth, "0005:28DE:1303"),
                  *((usb + place, f"0003:28DE:{receiver}") for receiver in ("1304", "1305") for place in "25")]
        others = [(usb + "2", "0003:28DE:1205"), (usb + "0", "0003:28DE:1102"), (usb + "2", "0003:28DE:1142"),
                  (bluetooth, "0003:28DE:12F0"), (usb + "0", "0003:28DE:1301"), (usb + "2", "0003:28DE:1306"),
                  (usb + "2", "0003:045E:1302"), (bluetooth, "0018:2808:1015"),
                  *((usb + place, f"0003:28DE:{receiver}") for receiver in ("1304", "1305") for place in "016")]
        for number, (place, hid_id) in enumerate(theirs + others):
            plug(number, place, hid_id)
        controllers = main.Pads()
        self.addCleanup(controllers.close_all)
        with self.assertLogs(main.log, "INFO") as logs:
            controllers.look()
        self.assertEqual(sorted(controllers.open), sorted(f"hidraw{number}" for number in range(len(theirs))))
        self.assertNotIn("SERIAL", "".join(logs.output))
        before = dict(controllers.open)
        controllers.look()
        self.assertEqual(controllers.open, before)

    def test_a_steam_controllers_reports(self):
        """Byte and bit of each button as the kernel's hid-steam.c lists them."""
        plug = self.steam_pads()
        send = plug(0, "virtual/misc/uhid", "0005:28DE:1303")
        controllers = main.Pads()
        self.addCleanup(controllers.close_all)
        with self.assertLogs(main.log, "INFO"):
            controllers.look()
        pad = controllers.open["hidraw0"]

        def heard():
            return [" ".join(sorted(names)) for names in pad.read()]

        def buttons(kind, *places):
            report = bytearray(46)
            report[0:2] = kind, 7
            for byte, bit in places:
                report[byte] |= 1 << bit
            send(*report)
        listed = {
            "a": (2, 0), "b": (2, 1), "x": (2, 2), "y": (2, 3), "qam": (2, 4), "r3": (2, 5), "menu": (2, 6), "r4": (2, 7),
            "r5": (3, 0), "r1": (3, 1), "down": (3, 2), "right": (3, 3), "left": (3, 4), "up": (3, 5), "view": (3, 6), "l3": (3, 7),
            "steam": (4, 0), "l4": (4, 1), "l5": (4, 2), "l1": (4, 3), "r2": (4, 7), "l2": (5, 3),
        }
        self.assertEqual(set(listed), set(main.BUTTONS))
        self.assertEqual(heard(), [""])
        for kind in (0x42, 0x45, 0x47):
            for name, place in listed.items():
                buttons(kind, place)
                buttons(kind)
                self.assertEqual(heard(), ["", name, ""], hex(kind))
        # Touches of the sticks, the pads and the grips, and a pad's click, are no buttons.
        buttons(0x45, (4, 4), (4, 5), (4, 6), (5, 0), (5, 1), (5, 2), (5, 4), (5, 5))
        self.assertEqual(heard(), [""])
        # What is held is told at each look; the battery's report has nothing of it.
        buttons(0x42, listed["steam"], listed["r5"])
        send(0x43, *(255,) * 20)
        self.assertEqual(heard(), ["", "r5 steam"])
        self.assertEqual(heard(), ["r5 steam"])
        # Come to its receiver, and gone from it with them held.
        for kind in (0x46, 0x79):
            buttons(0x42, listed["steam"])
            send(kind, 2)
            self.assertEqual(heard()[-1], "steam")
            send(kind, 1)
            self.assertEqual(heard(), ["steam", ""])
        send.gone()
        self.assertRaises(OSError, heard)

    def test_the_shortcut_from_a_steam_controller(self):
        """Which may tell nothing while nothing changes, as from before it is looked at."""
        plug = self.steam_pads()
        send = plug(0, "virtual/misc/uhid", "0005:28DE:1303")
        pressed = []

        async def note(name="record"):
            pressed.append(name)

        async def scenario():
            main.state = main.State()
            main.state.prefs.update(replay_shortcut=True, replay_shortcut_buttons=["steam", "r5"])
            with unittest.mock.patch.multiple(main, open_buttons=lambda: None, shortcut_pressed=note, BUTTON_READ_SEC=0.02,
                                              game_mode_steam=lambda: os.pidfd_open(os.getpid())):
                main.watch_buttons_if_wanted()
                await asyncio.sleep(0.1)
                send(0x45, 0, 0, 0, 1)
                send(0x45, 0, 0, 1, 1)
                await asyncio.sleep(0.1)
                self.assertEqual((pressed, main.state.shortcut_held), (["replay"], True))
                send(0x45, 0)
                await asyncio.sleep(0.1)
                self.assertFalse(main.state.shortcut_held)
                chosen = asyncio.create_task(main.Plugin().capture_shortcut())
                await asyncio.sleep(0.1)
                send(0x45, 0, 0x90)
                send(0x45, 0)
                self.assertEqual(await asyncio.wait_for(chosen, 2), {"buttons": ["qam", "r4"]})
                await main.stop_watching_buttons()
        with self.assertLogs(main.log, "INFO"):
            asyncio.run(scenario())

    def test_what_the_kernel_is_asked_of_a_controller(self):
        """On this machine's own, which tells of nothing while Steam has it."""
        for name in sorted(os.listdir("/sys/class/input")):
            told = []
            try:
                for part in ("key", "abs"):
                    with open(f"/sys/class/input/{name}/device/capabilities/{part}") as file:
                        told.append(main.input_bits(file.read()))
            except OSError:
                continue
            keys, axes = told
            if name.startswith("event") and keys >> main.BTN_GAMEPAD & 1 and os.access(f"/dev/input/{name}", os.R_OK):
                break
        else:
            self.skipTest("no controller here")
        with unittest.mock.patch.object(main, "INPUT_FOLDER", "/dev/input"):
            pad = main.Pad(name, "", axes)
        self.addCleanup(pad.close)
        self.assertLessEqual({0x10, 0x11}, set(pad.axes))
        for axis, (value, lowest, highest) in main.pad_state(pad.fd, pad.axes)[1].items():
            self.assertTrue(lowest <= value <= highest and lowest < highest, axis)

    def test_the_shortcut_from_another_controller(self):
        """Its buttons all on one controller, and held until they are up on that one."""
        plug, _ = self.pads()

        def report(*names):
            bits = sum(1 << main.BUTTONS[name] for name in names)
            return bytes((1, 0, 9, 60)) + bytes(4) + bits.to_bytes(8, "little") + bytes(48)
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        ours.setblocking(False)
        guide, menu, right = 0x13c, 0x13b, 0x13e
        pressed = []

        async def note(name="record"):
            pressed.append(name)

        async def rest():
            theirs.send(report())  # the handheld's own go on telling that none is held
            await asyncio.sleep(0.07)

        async def scenario(own):
            pressed.clear()
            main.state = main.State()
            main.state.prefs["shortcut"] = True
            first, second = plug(1), plug(2, "playstation", vendor="054c")
            with unittest.mock.patch.multiple(
                    main, open_buttons=lambda: os.dup(ours.fileno()) if own else None, shortcut_pressed=note,
                    game_mode_steam=lambda: os.pidfd_open(os.getpid()), BUTTON_RETRY_SEC=0.1, BUTTON_READ_SEC=0.02):
                main.watch_buttons_if_wanted()
                await rest()
                # Half on each is not it.
                first.key(guide)
                second.key(menu)
                await rest()
                if own:
                    theirs.send(report("menu"))
                await rest()
                self.assertEqual((pressed, main.state.shortcut_held), ([], False))
                first.key(guide, down=0)
                second.key(menu, down=0)
                await rest()
                for device in (first, second):
                    device.key(guide)
                    device.key(menu)
                    await rest()
                    self.assertTrue(main.state.shortcut_held)
                    device.key(menu, down=0)
                    await rest()
                    self.assertTrue(main.state.shortcut_held)
                    device.key(guide, down=0)
                    await rest()
                    self.assertFalse(main.state.shortcut_held)
                self.assertEqual(pressed, ["record"] * 2)
                # With a third it is another.
                first.key(right)
                first.key(guide)
                first.key(menu)
                first.key(right, guide, menu, down=0)
                await rest()
                self.assertEqual(pressed, ["record"] * 2)
                # Chosen on one, while the others tell that none is held.
                chosen = asyncio.create_task(main.Plugin().capture_shortcut())
                await rest()
                second.key(0x134)  # its square
                await rest()
                second.key(guide)
                await rest()
                self.assertFalse(chosen.done())
                second.key(0x134, guide, down=0)
                self.assertEqual(await asyncio.wait_for(chosen, 2), {"buttons": ["steam", "x"]})
                await rest()
                # Held as the choosing is left, they are not a press of it.
                chosen = asyncio.create_task(main.Plugin().capture_shortcut())
                await rest()
                first.key(guide, menu)
                await rest()
                await main.Plugin().cancel_shortcut_capture()
                self.assertEqual(await chosen, {"buttons": []})
                await rest()
                self.assertEqual(pressed, ["record"] * 2)
                first.key(guide, menu, down=0)
                await rest()
                # Turned off while held, it holds nothing; and one that comes is heard.
                second.key(guide, menu)
                await rest()
                self.assertTrue(main.state.shortcut_held)
                second.unplug()
                await rest()
                self.assertFalse(main.state.shortcut_held)
                third = plug(3)
                await asyncio.sleep(0.2)
                third.key(guide, menu)
                await rest()
                self.assertEqual(pressed, ["record"] * 4)
                fds = [fd for fd in os.listdir("/proc/self/fd")
                       if os.path.exists(f"/proc/self/fd/{fd}") and main.INPUT_FOLDER in os.readlink(f"/proc/self/fd/{fd}")]
                await main.stop_watching_buttons()
                self.assertFalse(main.state.shortcut_held)
                left = [fd for fd in fds if os.path.exists(f"/proc/self/fd/{fd}")]
                self.assertEqual(len(fds) - len(left), 2)  # the first and the third
        for own in (True, False):
            with self.subTest(own=own), self.assertLogs(main.log, "INFO"):
                asyncio.run(scenario(own))

    def steam(self, desktop):
        """A stand-in for Steam, as started in that session."""
        os.makedirs(os.path.join(self.temp.name, ".steam"), exist_ok=True)
        process = subprocess.Popen(["sleep", "60"], env={**os.environ, "XDG_CURRENT_DESKTOP": desktop})
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        with open(os.path.join(self.temp.name, ".steam", "steam.pid"), "w") as file:
            file.write(f"{process.pid}\n")
        return process

    def test_buttons_are_read_while_steam_is_in_game_mode(self):
        """Through each change of the mode, told of them and asking nothing meanwhile."""
        opened = []

        def open_controller():
            opened.append(os.open("/dev/null", os.O_RDONLY))
            return opened[-1]

        def is_open(fd):
            try:
                os.fstat(fd)
            except OSError:
                return False
            return True

        async def until(check):
            for _ in range(200):
                if check():
                    return
                await asyncio.sleep(0.01)
            self.fail("not within 2 s")

        async def scenario():
            main.state = main.State()
            main.state.prefs["shortcut"] = True
            with unittest.mock.patch.object(main, "USER_HOME", self.temp.name), \
                    unittest.mock.patch.object(main, "open_buttons", open_controller), \
                    unittest.mock.patch.object(main, "read_buttons", lambda fd: ()), \
                    unittest.mock.patch.object(main, "BUTTON_RETRY_SEC", 60), \
                    unittest.mock.patch.object(main, "game_mode_steam", wraps=main.game_mode_steam) as asked:
                main.watch_buttons_if_wanted()
                await asyncio.sleep(0.1)
                self.assertEqual((opened, asked.call_count), ([], 1))
                game = self.steam("gamescope")
                await main.Plugin().get_state()
                await until(lambda: opened)
                main.state.shortcut_held = True
                game.kill()
                await until(lambda: not is_open(opened[0]))
                self.assertFalse(main.state.shortcut_held)
                await until(lambda: asked.call_count == 3)
                desktop = self.steam("KDE")
                await main.Plugin().get_state()
                await asyncio.sleep(0.1)
                self.assertEqual((len(opened), asked.call_count), (1, 4))
                desktop.kill()
                self.steam("gamescope")
                await main.Plugin().get_state()
                await until(lambda: len(opened) == 2)
                self.assertEqual(asked.call_count, 5)
                # Turned off while there is no Steam to wait for, it ends too.
                await main.stop_watching_buttons()
                self.assertFalse(is_open(opened[1]))
                self.steam("KDE")
                main.watch_buttons_if_wanted()
                await asyncio.sleep(0.05)
                await main.Plugin().set_shortcut(False)
                await until(main.state.buttons_task.done)
        asyncio.run(scenario())

    def test_a_controller_that_goes_away_is_looked_for_again(self):
        """Quietly."""
        opened = []

        def open_gone():
            read_fd, write_fd = os.pipe()
            os.close(write_fd)  # reads end, as a device that has gone
            opened.append(read_fd)
            return read_fd

        async def scenario():
            main.state = main.State()
            main.state.prefs["shortcut"] = True
            with unittest.mock.patch.object(main, "open_buttons", open_gone), \
                    unittest.mock.patch.object(main, "game_mode_steam", lambda: os.pidfd_open(os.getpid())), \
                    unittest.mock.patch.object(main, "BUTTON_RETRY_SEC", 0.03), \
                    self.assertLogs(main.log, "WARNING") as logs:
                main.watch_buttons_if_wanted()
                await asyncio.sleep(0.15)
                self.assertFalse(main.state.buttons_task.done())
                await main.stop_watching_buttons()
            self.assertGreater(len(opened), 1)
            self.assertEqual(len(logs.output), 1)
            for fd in opened:
                self.assertRaises(OSError, os.fstat, fd)
        asyncio.run(scenario())

    def test_list_mounts_save_folder(self):
        """Opening the list mounts the save folder's drive; while it is still
        missing, the thumbnails of its recordings stay."""
        media = os.path.join(self.temp.name, "media") + "/"
        chosen = os.path.join(media, "deck", "CARD")
        internal = os.path.join(self.temp.name, "videos")
        thumbs = main.THUMB_DIR
        main.THUMB_DIR = os.path.join(self.temp.name, "thumbnails")
        self.addCleanup(setattr, main, "THUMB_DIR", thumbs)
        self.addCleanup(setattr, main, "MEDIA_ROOTS", main.MEDIA_ROOTS)
        self.addCleanup(setattr, main, "mount_save_folder", main.mount_save_folder)
        main.MEDIA_ROOTS = (media,)
        place = main.thumb_folder(chosen)  # the card's own
        os.makedirs(place)
        thumb = os.path.join(place, "kept.jpg")
        open(thumb, "wb").close()
        mounted = []
        drive_in = [False]

        async def mount_save_folder(folder):
            mounted.append(folder)
            if drive_in[0]:
                os.makedirs(folder)
                subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=30:d=1",
                                                     "-c:v", "libx264", "-preset", "ultrafast",
                                                     os.path.join(folder, "Recording_20261207-020000_kms.mp4")], check=True)
                # A capture cut off when the drive was pulled out.
                leftover = os.path.join(folder, ".rec-20261207-030000")
                os.makedirs(leftover)
                subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=30:d=1",
                                                     "-c:v", "libx264", "-preset", "ultrafast",
                                                     os.path.join(leftover, "video.mkv")], check=True)
            return drive_in[0]

        main.mount_save_folder = mount_save_folder

        async def scenario():
            main.state = main.State()
            main.state.prefs["output_dir"] = chosen
            plugin = main.Plugin()
            try:
                missing = (await plugin.list_recordings())["items"]
                kept = os.path.exists(thumb)
                drive_in[0] = True
                # The list opens at once; the capture left there shows as being
                # recovered, then comes in as its recording.
                first = await plugin.list_recordings()
                listed = ([item["name"] for item in first["items"]], [item["name"] for item in first["recovering"]])
                for _ in range(100):
                    await asyncio.sleep(0.1)
                    if main.state.finished:
                        break
                after = await plugin.list_recordings()
                recovered = ([item["name"] for item in after["items"]], after["recovering"])
                # On the internal drive nothing is mounted.
                os.makedirs(internal)
                main.state.prefs["output_dir"] = internal
                await plugin.list_recordings()
                return missing, kept, listed, recovered
            finally:
                main.recording_server.stop()

        self.assertEqual(asyncio.run(scenario()), (
            [], True,
            (["Recording_20261207-020000_kms.mp4"], ["Recording_20261207-030000_recovered.mp4"]),
            (["Recording_20261207-030000_recovered.mp4", "Recording_20261207-020000_kms.mp4"], [])))
        self.assertEqual(mounted, [chosen, chosen])
        # Pruned once the folder was there: the stale thumbnail went.
        self.assertFalse(os.path.exists(thumb))

    def test_start_on_a_pulled_drive_still_mounted(self):
        """The save folder is there but its drive is not (its mount outlasts it
        for a moment): the recording does not start, and the drive is looked for."""
        chosen = os.path.join(self.temp.name, "card")
        os.makedirs(chosen)
        self.addCleanup(setattr, main, "MOUNTS_FILE", main.MOUNTS_FILE)
        self.addCleanup(setattr, main, "mount_save_folder", main.mount_save_folder)
        main.MOUNTS_FILE = os.path.join(self.temp.name, "mounts")
        with open(main.MOUNTS_FILE, "w", encoding="utf-8") as handle:
            handle.write(f"/dev/nvme0n1p8 / ext4 rw 0 0\n/dev/sdz9 {chosen} exfat rw 0 0\n")
        looked = []

        async def mount_save_folder(folder):
            looked.append(folder)
            return False

        main.mount_save_folder = mount_save_folder
        main.state = main.State()
        main.state.prefs["output_dir"] = chosen
        asyncio.run(main.start_recording())
        self.assertEqual((main.state.status, main.state.error), ("idle", "output_missing"))
        self.assertEqual(looked, [chosen])
        self.assertEqual(os.listdir(chosen), [])

        # Pulled out just after that check: the capture's first file finds its
        # folder gone with the mount. Told as the missing drive, not the file error.
        media = os.path.join(self.temp.name, "media") + "/"
        card = os.path.join(media, "deck", "CARD")
        os.makedirs(card)
        self.addCleanup(setattr, main, "MEDIA_ROOTS", main.MEDIA_ROOTS)
        self.addCleanup(setattr, main, "start_capture", main.start_capture)
        main.MEDIA_ROOTS = (media,)
        with open(main.MOUNTS_FILE, "w", encoding="utf-8") as handle:
            handle.write("/dev/nvme0n1p8 / ext4 rw 0 0\n")

        async def start_capture(method, work_dir, *args, **kwargs):
            shutil.rmtree(card)
            open(os.path.join(work_dir, "audio.log"), "ab")

        main.start_capture = start_capture
        main.state = main.State()
        main.state.prefs["output_dir"] = card
        asyncio.run(main.start_recording())
        self.assertEqual((main.state.status, main.state.error, main.state.error_detail), ("idle", "output_missing", card))

    def test_remount_after_drive_removed(self):
        """Mount Again mounts the save folder's drive and saves what was left there;
        without the drive the error says it was not found."""
        media = os.path.join(self.temp.name, "media") + "/"
        chosen = os.path.join(media, "deck", "CARD")
        self.addCleanup(setattr, main, "MEDIA_ROOTS", main.MEDIA_ROOTS)
        main.MEDIA_ROOTS = (media,)
        mounted = []

        async def mount_save_folder(folder, drive_in):
            mounted.append(folder)
            if drive_in:
                os.makedirs(os.path.join(folder, ".rec-20261207-010000"))
                subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=30:d=1",
                                                     "-c:v", "libx264", "-preset", "ultrafast",
                                                     os.path.join(folder, ".rec-20261207-010000", "video.mkv")], check=True)
            return drive_in

        saved = main.mount_save_folder
        self.addCleanup(setattr, main, "mount_save_folder", saved)

        async def scenario():
            main.state = main.State()
            main.state.prefs["output_dir"] = chosen
            main.state.output_present = False
            main.fail("drive_removed", chosen)
            # Not plugged in yet.
            main.mount_save_folder = lambda folder: mount_save_folder(folder, False)
            first = (await main.Plugin().remount_save_folder())["error"]
            main.mount_save_folder = lambda folder: mount_save_folder(folder, True)
            second = (await main.Plugin().remount_save_folder())["error"]
            for _ in range(100):
                await asyncio.sleep(0.1)
                if main.state.finished:
                    break
            # Already there: nothing to mount, the error just goes.
            main.fail("output_missing", chosen)
            third = await main.Plugin().remount_save_folder()
            return first, second, main.state.finished, third["error"], third["output_removable"]

        self.assertEqual(asyncio.run(scenario()), ("remount_failed", "", 1, "", True))
        self.assertEqual(mounted, [chosen, chosen])
        self.assertTrue(os.path.exists(os.path.join(chosen, "Recording_20261207-010000_recovered.mp4")))

    def test_drive_pulled_out_while_recording(self):
        """The save folder's drive goes away mid-recording: it stops at once, with its own error."""
        chosen = os.path.join(self.temp.name, "card")
        os.makedirs(chosen)
        saved_mounts = main.MOUNTS_FILE
        main.MOUNTS_FILE = os.path.join(self.temp.name, "mounts")
        self.addCleanup(setattr, main, "MOUNTS_FILE", saved_mounts)
        with open(main.MOUNTS_FILE, "w", encoding="utf-8") as handle:
            handle.write(f"/dev/nvme0n1p8 / ext4 rw 0 0\n/dev/sdz9 {chosen} exfat rw 0 0\n")
        # The folder is there, its device is not: pulled out, not yet unmounted.
        self.assertTrue(main.drive_gone(chosen))
        self.assertFalse(main.drive_gone(self.temp.name))

        async def scenario():
            main.state = main.State()
            main.state.prefs["output_dir"] = chosen
            with open(main.MOUNTS_FILE, "w", encoding="utf-8") as handle:
                handle.write("/dev/nvme0n1p8 / ext4 rw 0 0\n")
            await main.start_recording()
            self.assertEqual(main.state.status, "recording")
            work_dir = main.state.work_dir
            await asyncio.sleep(1)
            shutil.rmtree(chosen)
            for _ in range(50):
                await asyncio.sleep(0.1)
                if main.state.status == "idle":
                    break
            return main.state.status, main.state.error, main.state.finished, main.state.error_detail == work_dir

        self.assertEqual(asyncio.run(scenario()), ("idle", "drive_removed", 0, True))
        self.assertEqual(self.composite, [False])

        # Plugged in again: the next state the panel reads saves what was left there.
        async def back():
            self.assertEqual(main.state.output_present, False)
            main.notice_save_folder_back()
            self.assertEqual(main.state.output_present, False)
            leftover = os.path.join(chosen, ".rec-20261206-140000")
            os.makedirs(leftover)
            subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=30:d=1",
                                                 "-c:v", "libx264", "-preset", "ultrafast",
                                                 os.path.join(leftover, "video.mkv")], check=True)
            await main.Plugin().get_state()
            self.assertTrue(main.state.output_present)
            for _ in range(100):
                await asyncio.sleep(0.1)
                if main.state.finished:
                    break
            # Once: present stays True, and the next state starts nothing.
            main.notice_save_folder_back()
            return main.state.finished, os.path.basename(main.state.last_file), os.path.exists(leftover)

        self.assertEqual(asyncio.run(back()), (1, "Recording_20261206-140000_recovered.mp4", False))

    def test_pulled_drive_is_told_not_the_sound(self):
        """The sound stops a moment before the drive's device goes: only the drive is told of."""
        saved = main.drive_gone
        self.addCleanup(setattr, main, "drive_gone", saved)
        checks = []

        def gone(_folder):
            # Not yet at the first look after the sound stopped; gone at the next.
            if main.state.audio is None or main.state.audio.returncode is None:
                return False
            checks.append(1)
            return len(checks) > 1

        async def scenario():
            main.state = main.State()
            main.drive_gone = gone
            await main.start_recording()
            self.assertEqual(main.state.status, "recording")
            main.state.audio.kill()
            for _ in range(50):
                await asyncio.sleep(0.1)
                if main.state.status == "idle":
                    break
            return main.state.status, main.state.error, main.state.error_count

        self.assertEqual(asyncio.run(scenario()), ("idle", "drive_removed", 1))

    def test_capture_on_a_drive_is_written_through(self):
        """On a card or USB drive the capture folder is synced at the start and every few seconds."""
        chosen = os.path.join(self.temp.name, "media", "deck", "STICK")
        os.makedirs(chosen)
        saved = main.MEDIA_ROOTS, main.SYNC_EVERY_SEC, main.sync_capture
        self.addCleanup(lambda: setattr(main, "MEDIA_ROOTS", saved[0]) or setattr(main, "SYNC_EVERY_SEC", saved[1])
                        or setattr(main, "sync_capture", saved[2]))
        main.MEDIA_ROOTS = (os.path.join(self.temp.name, "media") + "/",)
        main.SYNC_EVERY_SEC = 1
        synced = []

        def counted(work_dir):
            synced.append(work_dir)
            saved[2](work_dir)

        main.sync_capture = counted

        async def scenario(folder):
            synced.clear()
            main.state = main.State()
            main.state.prefs["output_dir"] = folder
            await main.start_recording()
            self.assertEqual(main.state.status, "recording")
            work_dir = main.state.work_dir
            await asyncio.sleep(2.5)
            await main.finish_recording()
            return len(synced), set(synced) <= {work_dir}

        count, same = asyncio.run(scenario(chosen))
        self.assertTrue(same)
        # Once at the start, then about once a second here.
        self.assertGreaterEqual(count, 3)
        # The internal drive is left to the kernel.
        inside = os.path.join(self.temp.name, "inside")
        os.makedirs(inside)
        self.assertEqual(asyncio.run(scenario(inside))[0], 0)

    def test_free_space_is_the_save_folders(self):
        """None, not the internal drive's, while the save folder's card or USB drive is away."""
        self.addCleanup(setattr, main, "MEDIA_ROOTS", main.MEDIA_ROOTS)
        self.addCleanup(setattr, main, "MOUNTS_FILE", main.MOUNTS_FILE)
        main.MEDIA_ROOTS = (os.path.join(self.temp.name, "media") + "/",)
        main.MOUNTS_FILE = os.path.join(self.temp.name, "mounts")
        folder = os.path.join(self.temp.name, "media", "deck", "STICK")
        with open(main.MOUNTS_FILE, "w", encoding="utf-8") as handle:
            handle.write("/dev/nvme0n1p8 / ext4 rw 0 0\n")
        main.state = main.State()
        main.state.prefs["output_dir"] = folder
        self.assertIsNone(main.snapshot()["free_gb"])
        os.makedirs(folder)
        self.assertGreater(main.snapshot()["free_gb"], 0)
        # Pulled out, its mount still there.
        with open(main.MOUNTS_FILE, "a", encoding="utf-8") as handle:
            handle.write(f"/dev/sdz9 {folder} exfat rw 0 0\n")
        self.assertIsNone(main.snapshot()["free_gb"])
        # The default folder, before a first recording makes it.
        main.OUTPUT_DIR = os.path.join(self.temp.name, "none yet")
        main.state.prefs["output_dir"] = ""
        self.assertGreater(main.snapshot()["free_gb"], 0)

    def capture_on_a_drive(self, stamp):
        """A capture left in a save folder on a drive: (the folder, the capture's, the recording's path)."""
        self.addCleanup(setattr, main, "MEDIA_ROOTS", main.MEDIA_ROOTS)
        main.MEDIA_ROOTS = (os.path.join(self.temp.name, "media") + "/",)
        folder = os.path.join(self.temp.name, "media", "deck", "STICK")
        work_dir = os.path.join(folder, f".rec-{stamp}")
        os.makedirs(work_dir)
        subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=30:d=1", "-c:v", "libx264",
                                             "-preset", "ultrafast", os.path.join(work_dir, "video.mkv")], check=True)
        main.state = main.State()
        main.state.prefs["output_dir"] = folder
        return folder, work_dir, os.path.join(folder, f"Recording_{stamp}_recovered.mp4")

    def test_a_save_on_a_drive_is_written_through_first(self):
        """On a card or USB drive the recording is synced before its capture goes,
        and that it went after; the internal drive is left to the kernel."""
        folder, work_dir, output = self.capture_on_a_drive("20261215-040000")
        with RootWatch(self.temp.name) as watch:
            asyncio.run(main.recover_leftovers())
        self.assertEqual([command for _, command in watch.user_commands if command[0] in ("sync", "rm")],
                         [["sync", "--", os.path.join(work_dir, main.SAVE_PART)], ["sync", "--", folder],
                          ["rm", "-fd", "--", os.path.join(work_dir, "video.mkv"), work_dir], ["sync", "--", folder]])
        self.assertEqual((main.state.error, os.listdir(folder)), ("", [os.path.basename(output)]))

        inside = os.path.join(self.temp.name, "inside")
        os.makedirs(inside)
        shutil.copytree(folder, os.path.join(inside, ".rec-20261215-040100"))
        os.rename(os.path.join(inside, ".rec-20261215-040100", os.path.basename(output)),
                  os.path.join(inside, ".rec-20261215-040100", "video.mkv"))
        main.state.prefs["output_dir"] = inside
        with RootWatch(self.temp.name) as watch:
            asyncio.run(main.recover_leftovers())
        self.assertEqual(os.listdir(inside), ["Recording_20261215-040100_recovered.mp4"])
        self.assertNotIn("sync", [command[0] for _, command in watch.user_commands])

    def test_a_save_that_does_not_reach_the_drive_keeps_the_capture(self):
        """The sync fails: not told as saved, and the capture is there to save again.
        With the drive pulled out meanwhile that is said, and it is saved once back."""
        folder, work_dir, output = self.capture_on_a_drive("20261215-040000")
        run_user, drive_gone = main.run_user, main.drive_gone
        self.addCleanup(lambda: setattr(main, "run_user", run_user) or setattr(main, "drive_gone", drive_gone))

        def failing(pulled, what):
            async def run(command, timeout=10):
                if ends_with_plugin(command) != ["sync", "--", what]:
                    return await run_user(command, timeout)
                main.drive_gone = lambda path: pulled
                return 1, "sync: error syncing: Input/output error"
            main.run_user = run
            asyncio.run(main.recover_leftovers())
            main.run_user, main.drive_gone = run_user, drive_gone
            self.assertEqual(os.listdir(folder), [os.path.basename(work_dir)])
            self.assertTrue(os.path.getsize(os.path.join(work_dir, "video.mkv")))
            self.assertEqual((main.state.status, main.state.finished), ("idle", 0))
            return main.state.error, sorted(main.state.recover_failed)

        self.assertEqual(failing(False, os.path.join(work_dir, main.SAVE_PART)), ("save_failed", [work_dir]))
        # Already in its place: not left there as well, or it would be saved twice.
        self.assertEqual(failing(False, folder), ("save_failed", [work_dir]))
        self.assertIn("Input/output error", main.state.error_detail)
        main.state = main.State()
        main.state.prefs["output_dir"] = folder
        self.assertEqual(failing(True, os.path.join(work_dir, main.SAVE_PART)), ("drive_removed", []))
        self.assertIs(main.state.output_present, False)

        async def back():
            main.notice_save_folder_back()
            for _ in range(100):
                await asyncio.sleep(0.1)
                if main.state.finished:
                    break

        asyncio.run(back())
        self.assertEqual(os.listdir(folder), [os.path.basename(output)])

    def test_a_save_cut_short_leaves_no_part_of_it(self):
        """ffmpeg fails with some of the recording written (a full drive) or runs out
        of time: nothing of it in the list, its room free again, the capture kept."""
        folder, work_dir, output = self.capture_on_a_drive("20261215-050000")
        video = os.path.join(work_dir, "video.mkv")
        size = os.path.getsize(video)
        mux_cmd = main.mux_cmd
        self.addCleanup(setattr, main, "mux_cmd", mux_cmd)
        self.addCleanup(setattr, main, "SAVE_TIMEOUT_SEC", main.SAVE_TIMEOUT_SEC)
        for end in ("echo No space left on device; exit 1", "exec sleep 30"):
            made = []

            def cut_short(video, audio, part, *args, **named):
                made.append(part)
                return ["sh", "-c", f'head -c 1000 /dev/zero > "$0"; {end}', part]

            main.mux_cmd = cut_short
            main.SAVE_TIMEOUT_SEC = 0.2
            asyncio.run(main.recover_leftovers())
            self.assertEqual(made, [os.path.join(work_dir, main.SAVE_PART)])
            self.assertEqual((os.listdir(folder), os.listdir(work_dir)), ([os.path.basename(work_dir)], ["video.mkv"]))
            self.assertEqual((os.path.getsize(video), main.state.error, main.state.finished), (size, "save_failed", 0))
            self.assertEqual(main.list_recordings(), [])
        main.mux_cmd, main.SAVE_TIMEOUT_SEC = mux_cmd, 600
        # Once there is room it is saved, over what a save cut off by a restart left.
        with open(os.path.join(work_dir, main.SAVE_PART), "wb") as handle:
            handle.write(b"part")
        asyncio.run(main.recover_leftovers())
        self.assertEqual(os.listdir(folder), [os.path.basename(output)])
        self.assertGreater(os.path.getsize(output), size // 2)

    def test_a_long_save_has_the_time_it_needs(self):
        main.state = main.State()
        path = os.path.join(self.temp.name, "video.mkv")
        with open(path, "wb") as handle:
            handle.truncate(4 * 1024 ** 3)
        self.assertEqual(main.save_timeout(path, path + ".none"), main.SAVE_TIMEOUT_SEC + 4096)

        # What is asked of the video first, too: untold, it would be saved as another codec's, or
        # its sound not lined up.
        async def run_user(command, timeout=10):
            asked.append((command[command.index("-show_entries") + 1], timeout))
            return 0, ""

        async def save_step(command, timeout, name):
            raise RuntimeError("far enough")
        asked, sound = [], os.path.join(self.temp.name, "audio.mka")
        with open(sound, "wb") as handle:
            handle.write(b"sound")
        with unittest.mock.patch.multiple(main, run_user=run_user, save_step=save_step, remove_user_paths=lambda *_: None):
            with self.assertRaisesRegex(RuntimeError, "far enough"):
                asyncio.run(main.mux_recording(self.temp.name, "kms", length=1))
        self.assertEqual(asked, [(entry, main.save_timeout(path, sound)) for entry in ("stream=start_time", "stream=codec_name")])

    def test_captures_on_a_drive_pulled_out_are_not_taken_for_empty(self):
        """Its mount still there but nothing readable: left as they are, for when it is back."""
        folder, work_dir, _ = self.capture_on_a_drive("20261215-050100")
        empty = os.path.join(folder, ".rec-20261215-050200")
        os.makedirs(empty)
        file_has_data, drive_gone = main.file_has_data, main.drive_gone
        self.addCleanup(lambda: setattr(main, "file_has_data", file_has_data) or setattr(main, "drive_gone", drive_gone))
        main.file_has_data, main.drive_gone = lambda path: False, lambda path: True
        asyncio.run(main.recover_leftovers())
        self.assertEqual(sorted(os.listdir(folder)), sorted(map(os.path.basename, (work_dir, empty))))
        main.file_has_data, main.drive_gone = file_has_data, drive_gone
        asyncio.run(main.recover_leftovers())
        self.assertEqual(os.listdir(folder), ["Recording_20261215-050100_recovered.mp4"])

    def test_custom_save_folder(self):
        """Recordings go to the chosen folder; a bad or missing folder is refused, never created."""
        chosen = os.path.join(self.temp.name, "card")
        os.makedirs(chosen)
        prefs_file = main.PREFS_FILE
        main.PREFS_FILE = os.path.join(self.temp.name, "prefs.json")
        plugin = main.Plugin()

        async def record():
            await main.start_recording()
            status = main.state.status
            if status == "recording":
                await asyncio.sleep(1)
                await main.finish_recording()
            return status

        try:
            main.state = main.State()
            snap = asyncio.run(plugin.set_output_dir(chosen))
            self.assertEqual((snap["output_dir"], snap["output_dir_custom"]), (chosen, True))
            self.assertEqual(asyncio.run(record()), "recording")
            self.assertEqual(os.path.dirname(main.state.last_file), chosen)

            # Not a folder, or one the user cannot write to: refused, the choice stays.
            snap = asyncio.run(plugin.set_output_dir(os.path.join(self.temp.name, "nope")))
            self.assertEqual((snap["error"], snap["output_dir"]), ("output_invalid", chosen))
            snap = asyncio.run(plugin.set_output_dir("/usr"))
            self.assertEqual((snap["error"], snap["output_dir"]), ("output_invalid", chosen))

            # The chosen folder went away (card removed): no recording, nothing created.
            shutil.rmtree(chosen)
            main.state.error = ""
            self.assertEqual(asyncio.run(record()), "idle")
            self.assertEqual(main.state.error, "output_missing")
            self.assertFalse(os.path.exists(chosen))

            # Back to the default folder.
            snap = asyncio.run(plugin.set_output_dir(""))
            self.assertEqual((snap["output_dir"], snap["output_dir_custom"]), (main.OUTPUT_DIR, False))
        finally:
            main.PREFS_FILE = prefs_file

    def test_leftovers_found_in_default_folder_too(self):
        chosen = os.path.join(self.temp.name, "card")
        os.makedirs(chosen)
        work_dir = os.path.join(self.temp.name, ".rec-20261118-130000")
        os.makedirs(work_dir)
        subprocess.run(synthetic_video(os.path.join(work_dir, "video.mkv"), 2000)[:-1] + ["-t", "2", os.path.join(work_dir, "video.mkv")], check=True)
        main.state = main.State()
        main.state.prefs["output_dir"] = chosen
        asyncio.run(main.recover_leftovers())
        # Saved next to its capture folder, in the default folder.
        self.assertTrue(os.path.exists(os.path.join(self.temp.name, "Recording_20261118-130000_recovered.mp4")))

    def test_missing_microphone_is_reported(self):
        original = main.default_source

        async def no_source():
            return ""

        async def scenario():
            main.state = main.State()
            main.state.prefs["mic"] = True
            await main.start_recording()
            result = main.state.status, main.state.error, main.state.error_count
            self.assertFalse(main.snapshot()["mic_recorded"])  # on, but not in the recording
            await main.finish_recording()
            return result

        main.default_source = no_source
        try:
            self.assertEqual(asyncio.run(scenario()), ("recording", "mic_missing", 1))
        finally:
            main.default_source = original

    def test_a_lost_microphone_is_no_longer_shown(self):
        """Until the next recording, which has it again."""
        async def source():
            return "microphone"

        async def scenario():
            main.state = main.State()
            main.state.prefs["mic"] = True
            shown = [main.snapshot()["mic_recorded"]]
            await main.start_recording()
            shown.append(main.snapshot()["mic_recorded"])
            await asyncio.sleep(1.5)  # something of it to save
            main.state.mic.kill()
            await asyncio.sleep(2.5)
            shown.append(main.snapshot()["mic_recorded"])
            self.assertEqual((main.state.status, main.state.error), ("recording", "mic_stopped"))
            await main.finish_recording()
            await main.start_recording()
            shown.append(main.snapshot()["mic_recorded"])
            self.assertFalse(main.state.mic_lost)
            await main.finish_recording()
            shown.append(main.snapshot()["mic_recorded"])
            return shown

        with unittest.mock.patch.object(main, "default_source", source):
            self.assertEqual(asyncio.run(scenario()), [False, True, False, True, False])

    def test_lost_audio_is_reported(self):
        async def scenario():
            main.state = main.State()
            await main.start_recording()
            main.state.audio.kill()
            await asyncio.sleep(2.5)
            result = main.state.status, main.state.error
            await main.finish_recording()
            return result

        self.assertEqual(asyncio.run(scenario()), ("recording", "audio_stopped"))

    def test_timer_counts_from_video_start(self):
        """The card shows the capture during the start check, timed from the video spawn."""
        async def scenario():
            main.state = main.State()
            task = asyncio.create_task(main.start_recording())
            seen = None
            while not task.done():
                snap = main.snapshot()
                if snap["status"] == "starting" and snap["capturing"]:
                    seen = snap
                await asyncio.sleep(0.05)
            started = main.snapshot()
            await main.finish_recording()
            return seen, started, main.snapshot()

        seen, started, after = asyncio.run(scenario())
        self.assertIsNotNone(seen)
        # The card already shows the capture's own size and frame rate.
        self.assertEqual((seen["size"], seen["fps"]), (started["size"], 60))
        self.assertTrue(started["capturing"])
        self.assertGreaterEqual(started["elapsed"], main.START_CHECK_SEC)
        self.assertFalse(after["capturing"])
        self.assertEqual(after["elapsed"], 0)

    def test_kms_retries_early_exit(self):
        tries = []

        def flaky(output, kbps, fps=60, size=None):
            tries.append(output)
            if len(tries) == 1:
                return ["sh", "-c", "echo '[error] zerocopy: [Errno 5] Input/output error' >&2; exit 1"]
            return synthetic_video(output, kbps, fps)

        for _, tried in self.each_way(flaky, 1):
            self.assertEqual((self.record_a_second(), tried), (("", ""), ["kms", "kms"]))
        self.assertRegex(main.state.last_file, r"_kms\.mp4$")
        self.assertEqual(self.composite, [False])

    def test_static_screen_passes_start_check(self):
        """A still picture makes tiny packets; with FLUSH_ARGS they reach the file in time."""
        def static_screen(output, kbps, fps=60, size=None):
            return main.ffmpeg_base() + [
                "-re", "-vaapi_device", main.VAAPI_DEVICE, "-f", "lavfi", "-i", f"color=c=gray:s=1280x800:r={fps}",
                "-vf", "format=nv12,hwupload",
            ] + main.encode_args(kbps, fps) + ["-f", "matroska"] + main.FLUSH_ARGS + [output]

        for way, tried in self.each_way(static_screen):
            self.assertEqual(self.record_a_second(), ("", ""), way)
            self.assertEqual(tried[-1], way)  # no further

    def test_a_kms_start_without_a_picture_goes_over_to_pipewire(self):
        """One that runs but writes nothing, or, seen on one external display, only the file's
        header, and ignores SIGINT: killed at start, and recorded all the same."""
        def without_picture(says):
            def video(output, kbps, fps=60, size=None):
                if len(tried) > 1:
                    return synthetic_video(output, kbps, fps)
                return ["sh", "-c", f"trap '' INT; {says.format(shlex.quote(output))}sleep 60"]
            return video

        for says in ("", "head -c 620 /dev/zero > {}; printf 'frame=0\\nprogress=continue\\n' >&2; "):
            for _, tried in self.each_way(without_picture(says), 1):
                with self.subTest(says), self.assertLogs(main.log, "INFO") as logs:
                    began = time.monotonic()
                    self.assertEqual((self.record_a_second(), tried), (("", ""), ["kms", "pw"]))
                    self.assertLess(time.monotonic() - began, main.KMS_FIRST_DATA_SEC + main.START_CHECK_SEC + 4)
                    self.assertRegex(main.state.last_file, r"_pw\.mp4$")
                    entry = main.log_entries(log_text(logs.records))[-1]
                    self.assertEqual((entry["method"], entry["result"], entry["fallback"]),
                                     ("pw", "saved", {"way": "pipewire", "reason": {"code": "no_screen", "detail": ""}}))
                    self.assertEqual([name for name in os.listdir(self.temp.name) if name.startswith(".rec-")], [])

    def test_a_pipewire_start_without_a_picture_is_no_recording(self):
        """It runs, but nothing comes: GStreamer takes its place, and where nothing comes of that
        either the start fails, rather than the save. One that comes late is waited for."""
        # SIGINT is taken here: a shell that runs the tests with & has it ignored by what they start.
        waits = [sys.executable, "-c", "import signal, sys, time\nsignal.signal(signal.SIGINT, lambda *_: sys.exit())\n"
                 "print('frame=0\\nprogress=continue', file=sys.stderr, flush=True)\ntime.sleep(60)"]

        def silent(output, kbps, fps=60, size=None):
            return waits

        def late(output, kbps, fps=60, size=None):
            return ["sh", "-c", "sleep 1; exec " + shlex.join(synthetic_video(output, kbps, fps))]

        def record(pw, gst):
            with unittest.mock.patch.multiple(main, zerocopy_pw_cmd=from_the_stream(pw), pw_source_cmd=lambda *_: waits,
                                              pw_encode_cmd=from_gstreamer(gst), START_CHECK_SEC=0.2, KMS_FIRST_DATA_SEC=wait):
                return self.record_a_second(method="pw")
        wait = 1.2
        with self.assertLogs(main.log, "INFO") as logs:
            self.assertEqual(record(silent, synthetic_video), ("", ""))
        self.assertFalse(main.state.zerocopy and main.state.video)
        self.assertRegex(main.state.last_file, r"_pw\.mp4$")
        entry = main.log_entries(log_text(logs.records))[-1]
        self.assertEqual((entry["result"], entry["fallback"]), ("saved", {"way": "gst", "reason": {"code": "no_screen", "detail": ""}}))
        wait = 4
        with self.assertNoLogs(main.log, "ERROR"):
            self.assertEqual(record(late, not_starting), ("", ""))
        wait = 0.6
        saved = sorted(os.listdir(self.temp.name))

        async def scenario():
            main.state = main.State()
            main.state.prefs["method"] = "pw"
            await main.start_recording()
            self.assertEqual((main.state.status, main.state.error, main.state.error_detail), ("idle", "start_failed", main.PW_NO_FRAMES))
            self.assertEqual((main.state.started_at, main.state.finished, main.is_capturing()), (0.0, 0, False))
        ended, stopping = [], main.stop_process

        async def stop(process, *args, **kwargs):
            await stopping(process, *args, **kwargs)
            if process is not None:
                ended.append(process.returncode is not None)
        with unittest.mock.patch.multiple(main, zerocopy_pw_cmd=from_the_stream(silent), pw_source_cmd=lambda *_: waits, stop_process=stop,
                                          pw_encode_cmd=from_gstreamer(silent), START_CHECK_SEC=0.2, KMS_FIRST_DATA_SEC=wait), self.assertLogs(main.log, "INFO") as logs:
            asyncio.run(scenario())
        self.assertEqual(ended, [True] * 5)  # the stream's and its sound, GStreamer, ffmpeg and theirs
        self.assertEqual(sorted(os.listdir(self.temp.name)), saved)
        entry = main.log_entries(log_text(logs.records))[-1]
        self.assertEqual((entry["kind"], entry["code"], entry["reason"]), ("start", "start_failed", {"code": "no_screen", "detail": ""}))

    def test_a_stream_that_is_taken_is_not_joined(self):
        """As by Steam's own recording, which could crash of it (2027-01-01): KMS records in place
        of PipeWire, GStreamer only where that does not start either."""
        def recorded(*starts, method, taken=True, joined=not_starting):
            tried = []

            def of(name, video):
                return lambda *args: tried.append(name) or (video if name in starts else not_starting)(*args)
            with unittest.mock.patch.multiple(
                    main, STREAM_DUMP=["echo", DUMP % ('{"format": "NV12"}' if taken else "")], zerocopy_planes_cmd=from_the_planes(of("kms", synthetic_video)),
                    zerocopy_pw_cmd=from_the_stream(lambda *args: tried.append("pw") or joined(*args)), pw_source_cmd=lambda *_: ["sleep", "60"],
                    pw_encode_cmd=from_gstreamer(of("gst", synthetic_video))), self.assertLogs(main.log, "INFO") as logs:
                self.assertEqual(self.record_a_second(method=method), ("", ""))
            self.assertFalse(os.path.exists(main.RESTORE_FILE))
            entry = main.log_entries(log_text(logs.records))[-1]
            return tried, os.path.basename(main.state.last_file)[-7:-4].strip("_"), entry["fallback"]["way"], entry["fallback"]["reason"]["code"]

        def came(*_):  # between the look and the start
            return [sys.executable, "-c", f"import sys; sys.exit('[error] zerocopy: ' + {main.STREAM_TAKEN_ERROR!r})"]
        self.assertEqual(recorded("kms", method="pw"), (["kms"], "kms", "kms", "taken"))
        self.assertEqual(recorded("kms", method="pw", taken=False, joined=came), (["pw", "kms"], "kms", "kms", "taken"))
        self.assertEqual(recorded("gst", method="pw"), (["kms", "gst"], "pw", "gst", "taken"))
        self.assertEqual(recorded("gst", method="kms")[:3], (["kms", "gst"], "pw", "gst"))

    def test_whether_the_stream_is_taken(self):
        async def taken(*command):
            with unittest.mock.patch.object(main, "STREAM_DUMP", list(command)):
                self.assertIs(await main.stream_taken(), main.state.stream_taken)
                return main.state.stream_taken
        main.state = main.State()
        client = '{"id": 41, "type": "PipeWire:Interface:Client", "info": {"props": {}}}, {"id": 42}, '
        for output, told in ((DUMP % '{"mediaType": "video", "format": "NV12"}', True), (DUMP % "", False), ("[%s%s" % (client, (DUMP % "{\"format\": \"BGRx\"}")[1:]), True),
                             ("[]", False), ("", False), ("not JSON", False), ("[1]", False), ("{}", False)):
            self.assertIs(asyncio.run(taken("echo", output)), told, output)
        self.assertFalse(asyncio.run(taken("sh", "-c", f"echo '{DUMP % '{}'}'; exit 1")))
        self.assertFalse(asyncio.run(taken("/nonexistent/pw-dump")))

    def test_what_an_attempt_left_starts_no_other(self):
        """A capture that ended with some video written: the next one, KMS again or PipeWire,
        has started with a picture of its own, also where it says nothing of its frames."""
        path = os.path.join(self.temp.name, "video.mkv")
        waits = [sys.executable, "-c", "import signal, sys, time\nsignal.signal(signal.SIGINT, lambda *_: sys.exit())\ntime.sleep(60)"]
        writes = [sys.executable, "-c", waits[2].replace("\ntime", "\ntime.sleep(0.4)\nopen(sys.argv[1], 'wb').write(b'its own')\ntime"), path]

        async def start(method, *commands):
            coming = list(commands)

            async def start_video(_method, _path, log, *_, **__):
                return await main.spawn(coming.pop(0), log), None
            main.state = main.State()
            main.state.status = "starting"
            pathlib.Path(path).write_bytes(b"left there")
            with unittest.mock.patch.multiple(main, start_video=start_video, START_CHECK_SEC=0.1, KMS_FIRST_DATA_SEC=2, KMS_RETRY_DELAY_SEC=0):
                try:
                    video, *_ = await main.start_capture(method, self.temp.name, "", "", 1000, (320, 200))
                except RuntimeError as error:
                    return str(error), coming
                await main.stop_process(video)
                return "started", coming
        for method, told in (("pw", main.PW_NO_FRAMES), ("kms", main.KMS_NO_FRAMES)):
            with self.subTest(method):
                self.assertEqual(asyncio.run(start(method, waits)), (told, []))
                self.assertEqual(asyncio.run(start(method, writes)), ("started", []))
        # Left by the attempt just before.
        fails = ["sh", "-c", f'echo more > "$0"; echo "{main.KMS_PASSING_ERROR}" >&2; exit 1', path]
        self.assertEqual(asyncio.run(start("kms", fails, waits)), (main.KMS_NO_FRAMES, []))
        # A card with a fault as it was looked at first, for longer, or only later: whose the file is that
        # is there then cannot be told, but for what is written to it from there on.
        look = os.lstat
        goes_on = [sys.executable, "-c", waits[2].replace("time.sleep(60)", "while True: time.sleep(0.2); print(file=open(sys.argv[1], 'a'))"), path]
        for faults in ({1}, {1, 2, 3}, {2}):
            looks = []

            def faulty(looked, *args, **kwargs):
                if looked == path:
                    looks.append(looked)
                    if len(looks) in faults:
                        raise OSError(errno.EIO, os.strerror(errno.EIO), looked)
                return look(looked, *args, **kwargs)
            with self.subTest(faults=faults), unittest.mock.patch.object(main.os, "lstat", faulty):
                self.assertEqual(asyncio.run(start("pw", waits)), (main.PW_NO_FRAMES, []))
                looks.clear()
                self.assertEqual(asyncio.run(start("pw", goes_on)), ("started", []))

    def test_one_without_a_picture_is_not_waited_for_long(self):
        """A recorder that takes no notice of being asked to end: the next way starts soon."""
        deaf = [sys.executable, "-c", "import signal, sys, time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\n"
                "print('frame=0', file=sys.stderr, flush=True)\ntime.sleep(60)"]

        async def scenario():
            started = []

            async def start_video(_method, _path, log, *_, **__):
                started.extend([await main.spawn(deaf, log), await main.spawn(deaf, log)])
                return started
            main.state = main.State()
            main.state.status = "starting"
            with unittest.mock.patch.multiple(main, start_video=start_video, START_CHECK_SEC=0.4, KMS_FIRST_DATA_SEC=0.6, STALLED_STOP_SEC=0.3):
                began = time.monotonic()
                with self.assertRaisesRegex(RuntimeError, main.PW_NO_FRAMES):
                    await main.start_capture("pw", self.temp.name, "", "", 1000, (320, 200))
            self.assertLess(time.monotonic() - began, 4)
            self.assertEqual([process.returncode for process in started], [-signal.SIGKILL] * 2)
        asyncio.run(scenario())

    def test_what_a_recording_of_the_replays_says(self):
        """Ending is not ended: its files are not whole yet."""
        capture_log, told = main.ProcessLog(), []
        for what in ("recording", "ending", "recorded"):
            capture_log.take(f'[info] zerocopy: {what} {{"folder": "/v/.rec-1"}}')
            told.append(tuple(capture_log.recordings["/v/.rec-1"][key] for key in ("ending", "ended")))
        self.assertEqual(told, [(False, False), (True, False), (True, True)])
        self.assertEqual((capture_log.over, list(capture_log.lines)), (False, []))

    def test_process_log(self):
        """stderr is kept in memory: the last frame count, and the other lines without -progress's."""
        async def scenario():
            capture_log = main.ProcessLog()
            self.assertIsNone(capture_log.frames)
            process = await main.spawn(
                ["sh", "-c", "printf 'frame=0\\nprogress=continue\\n[error] first error\\n"
                             "[info]   Duration: N/A, start: 1796967462.150000, bitrate: N/A\\n"
                             "[h264_vaapi @ 0x1] [info] some setup\\nframe=42\\nfps=60\\n"
                             "stream_0_0_q=-0.0\\n[info]   Duration: N/A, start: 5.000000, bitrate: N/A\\n"
                             "[warning] last error\\n' >&2"], capture_log)
            await process.wait()
            await capture_log.drained()
            return capture_log

        capture_log = asyncio.run(scenario())
        self.assertEqual(capture_log.frames, 42)
        # The first input's start; info lines left out, the level taken off the rest.
        self.assertEqual(capture_log.start, 1796967462.15)
        self.assertEqual(capture_log.tail(), "first error\nlast error")
        self.assertEqual(capture_log.last_line(), "last error")

    def test_process_log_of_a_video_with_sound(self):
        """zerocopy.py's lines about the sound and the microphone it records too go to
        their own logs: neither their start nor their error passes for the video's."""
        async def scenario():
            sound, mic = main.ProcessLog(), main.ProcessLog()
            capture_log = main.ProcessLog({"sound": sound, "mic": mic})
            process = await main.spawn(
                ["sh", "-c", "printf '[info] sound: start: 100.250000\n[info] mic: start: 100.500000\n"
                             "[info] Input #0, zerocopy: start: 101.000000\nframe=7\nprogress=continue\n"
                             "[warning] mic: did not end in 3 s\n[error] sound: PulseAudio is gone\n"
                             "[error] zerocopy: sound: not a part of it\n' >&2"], capture_log)
            await process.wait()
            await capture_log.drained()
            return capture_log, sound, mic

        video, sound, mic = asyncio.run(scenario())
        self.assertEqual((video.start, sound.start, mic.start), (101.0, 100.25, 100.5))
        self.assertEqual((video.frames, sound.frames), (7, None))
        self.assertEqual((video.tail(), sound.tail(), mic.tail()),
                         ("zerocopy: sound: not a part of it", "PulseAudio is gone", "did not end in 3 s"))
        self.assertEqual((video.ended, sound.ended, mic.ended), (False, True, False))




# Without copies only where a test says so (Lifecycle.setUp, with stand-ins): zerocopy.py
# itself records in tests/test_zerocopy.py.
_zerocopy_wanted = main.zerocopy_wanted


# What pw-dump tells of gamescope's stream, by its "Format" (2027-01-01).
DUMP = '[{"id": 93, "type": "PipeWire:Interface:Node", "info": {"state": "running", "props": {"node.name": "gamescope"}, "params": {"Props": [{}], "Format": [%s]}}}]'


def setUpModule():
    main.zerocopy_wanted = lambda: False
    main.STREAM_DUMP = ["echo", "[]"]  # nor is what Steam records on this machine
    # A controller connected to this machine is not for the tests.
    main.INPUT_FOLDER = main.HIDRAW_FOLDER = "/nonexistent"


def tearDownModule():
    main.zerocopy_wanted = _zerocopy_wanted


# zerocopy.py as the replay runs it: it says what that says, and writes the clip (argv 2)
# where it is asked to. What it was started with and asked goes in its log (argv 1).
FAKE_REPLAY = """
import json, os, shutil, signal, sys, threading, time
log, clip = sys.argv[1:3]
def note(what):
    with open(log, "a") as file:
        file.write(json.dumps(what) + "\\n")
def end(*_):
    note("ended")
    os._exit(0)
signal.signal(signal.SIGINT, end)
note(sys.argv[3:])
print("[info] zerocopy: start: %.3f" % time.time(), file=sys.stderr)
if os.path.exists(log + ".fails"):
    sys.exit("[error] zerocopy: nothing on the screen")
def tell(what, level="info", **told):
    print("[%s] zerocopy: %s %s" % (level, what, json.dumps(told)), file=sys.stderr, flush=True)
def ended():  # the recording's files, whole
    global folder
    folder, was = None, folder
    if os.path.exists(log + ".silent"):
        return
    time.sleep(0.2)
    tell("recorded", folder=was, frames=60, seconds=1.0)
folder = None
if "--replay" not in sys.argv:  # a recording's own capture
    for name in os.listdir(clip):
        shutil.copy(os.path.join(clip, name), os.path.dirname(sys.argv[3]))
for line in sys.stdin:
    asked = json.loads(line)
    note(asked)
    if "tell" in asked:  # a test's
        print(asked["tell"], file=sys.stderr, flush=True)
    if "fail" in asked:  # a test's as well
        sys.exit("[error] zerocopy: " + asked["fail"])
    if asked.get("record"):
        if os.path.exists(log + ".silent"):
            continue
        if os.path.exists(log + ".full"):
            tell("recorded", "warning", folder=asked["record"], frames=0, seconds=0, error="writing the video: No space left on device")
            continue
        folder = asked["record"]
        for name in os.listdir(clip):
            shutil.copy(os.path.join(clip, name), folder)
        tell("recording", folder=folder, start=time.time())
    elif "record" in asked and folder:
        ended()
    if "save" in asked:
        time.sleep(0.2)
        try:
            for name in os.listdir(clip):
                shutil.copy(os.path.join(clip, name), asked["save"])
            print('[info] zerocopy: saved ' + json.dumps({"folder": asked["save"], "seconds": 1.0}), file=sys.stderr)
        except OSError as error:
            print('[warning] zerocopy: not saved ' + json.dumps({"folder": asked["save"], "error": str(error)}), file=sys.stderr)
"""


class ReplayChoices(unittest.TestCase):
    """How much the replay takes, and where it is kept."""
    GB = 10 ** 9

    def setUp(self):
        main.state = main.State()
        main.state.prefs.update(quality="preset_ultra", audio_kbps=160)

    def test_the_lengths(self):
        lengths, longest = main.REPLAY_SECONDS, main.REPLAY_LONGEST_SEC
        self.assertEqual(lengths[:10], (30, 60, 90, 120, 150, 180, 210, 240, 270, 300))
        self.assertEqual(lengths[10:], tuple(range(360, longest + 1, 60)))
        self.assertEqual(lengths[-1], longest)
        self.assertEqual(main.replay_view()["seconds"], list(lengths))

    def test_a_length_there_is_no_more_becomes_the_longest_up_to_it(self):
        longest = main.REPLAY_LONGEST_SEC
        with tempfile.TemporaryDirectory() as folder, \
                unittest.mock.patch.object(main, "PREFS_FILE", os.path.join(folder, "prefs.json")):
            for saved, seconds in ((300, 300), (longest, longest), (longest * 2, longest), (330, 300), (100, 90),
                                   (10, 30), (-5, 30), ("300", 30), (True, 30), (None, 30), (300.5, 30)):
                with self.subTest(saved=saved):
                    main.write_user_file(main.PREFS_FILE, json.dumps({"replay_seconds": saved}))
                    main.state = main.State()
                    main.load_prefs()
                    self.assertEqual(main.state.prefs["replay_seconds"], seconds)

    def test_a_clip_that_may_not_fit_a_fat32_save_folder_is_told(self):
        prefs = main.state.prefs
        prefs.update(quality="custom", custom_mbps=24, replay_store="auto")
        with unittest.mock.patch.multiple(main, memory_available=lambda: 4 * self.GB, ssd_room=lambda: 50 * self.GB):
            for on_fat, store, seconds, told in ((True, "auto", 1200, True), (True, "ssd", 1200, True),
                                                 # Half as much again as the bit rate set: 4.3 GB from 960 s.
                                                 (True, "ssd", 960, True), (True, "ssd", 900, False),
                                                 # Memory holds no such clip.
                                                 (True, "memory", 1200, False), (False, "ssd", 1200, False)):
                with self.subTest(on_fat, store=store, seconds=seconds), \
                        unittest.mock.patch.object(main, "on_fat", lambda path: on_fat):
                    prefs.update(replay_store=store, replay_seconds=seconds)
                    self.assertIs(main.replay_view()["fat32"], told)

    def test_what_it_takes(self):
        prefs = main.state.prefs
        for size, megabytes in (((1280, 800), (46, 91, 182, 456)), ((1920, 1080), (91, 181, 362, 906)),
                                ((2560, 1440), (121, 241, 482, 1206))):
            for seconds, expected in zip((30, 60, 120, 300), megabytes):
                prefs["replay_seconds"] = seconds
                self.assertEqual(round(main.replay_need(size) / 10 ** 6), expected, (size, seconds))
        prefs.update(mic=True, replay_seconds=300)
        self.assertEqual(main.replay_need((1280, 800)), 300 * (12000 + 320) * 125)
        prefs.update(quality="preset_default", video_codec="hevc")
        with unittest.mock.patch.multiple(main, _hevc_ok=True, _zerocopy_ok=True, zerocopy_wanted=lambda: True):
            self.assertEqual(main.replay_need((1280, 800)), 300 * (6000 + 320) * 125)
            # Room for a game in HDR, which PipeWire does not record.
            prefs["hdr_games"] = "hdr"
            with unittest.mock.patch.object(main, "_hdr10_ok", True):
                self.assertEqual(main.replay_need((1280, 800)), 300 * (9375 + 320) * 125)
                prefs["method"] = "pw"
                self.assertEqual(main.replay_need((1280, 800)), 300 * (6000 + 320) * 125)
        self.assertEqual(main.replay_need((1280, 800)), 300 * (7500 + 320) * 125)

    def test_how_each_place_suits(self):
        mb, room, memory = 10 ** 6, 100 * self.GB, 4 * self.GB
        for need, free, available, suits, place in (
                (256 * mb, room, memory, ("good", "possible", "good"), "memory"),
                (257 * mb, room, memory, ("caution", "good", "good"), "ssd"),
                (512 * mb, room, memory, ("caution", "good", "good"), "ssd"),
                (513 * mb, room, memory, ("bad", "good", "good"), "ssd"),
                # Too little on the SSD: memory, whatever that is.
                (100 * mb, 2199 * mb, memory, ("good", "bad", "good"), "memory"),
                (100 * mb, 2200 * mb, memory, ("good", "possible", "good"), "memory"),
                (300 * mb, 2 * self.GB, memory, ("caution", "bad", "caution"), "memory"),
                (900 * mb, 2 * self.GB, memory, ("bad", "bad", "bad"), "memory"),
                # Too little memory for others beside it.
                (100 * mb, room, 1099 * mb, ("good", "possible", "good"), "ssd"),
                (100 * mb, 0, 0, ("good", "bad", "good"), "memory")):
            with self.subTest(need=need, free=free, available=available):
                self.assertEqual(main.replay_places(need, free, available),
                                 (dict(zip(("memory", "ssd", "auto"), suits)), place))

    def test_the_room_it_starts_with(self):
        """What a full one takes on the SSD, however long: itself and the clip made of it, both
        half as large again, with some left."""
        for need, room in ((0, 2), (0.5, 3), (1, 4), (1.88, 6.64), (3.62, 11.86), (7.52, 23.56)):
            with self.subTest(need=need):
                self.assertAlmostEqual(main.replay_room(need * self.GB) / self.GB, room)

    def test_the_time_its_end_leaves_a_clip(self):
        for held, seconds in ((512 * 10 ** 6, 35.6), (15 * self.GB, 760)):
            self.assertAlmostEqual(main.clip_timeout({"bytes": held}), seconds)

    def test_what_saving_one_needs(self):
        prefs, mb = main.state.prefs, 10 ** 6
        limit = main.REPLAY_MEMORY_LIMIT
        need = main.replay_need((1280, 800))
        self.assertEqual(round(main.clip_room(need, limit) / mb), 137)
        self.assertEqual(round(main.clip_room(need, limit, 0.1) / mb), 14)
        prefs["replay_seconds"] = 300
        # No more than memory holds.
        self.assertEqual(main.clip_room(main.replay_need((1280, 800)), limit), 1024 * mb)
        for free, room in ((1024 * mb - 1, 1024 * mb), (1024 * mb, 0)):
            with self.subTest(free), unittest.mock.patch.multiple(main, memory_available=lambda: 4 * self.GB, ssd_room=lambda: free):
                self.assertEqual(main.replay_view()["clip_room"], room)

    def test_the_choice_and_its_limits(self):
        prefs = main.state.prefs
        with unittest.mock.patch.multiple(main, memory_available=lambda: 4 * self.GB, external_display=lambda: False,
                                          ssd_room=lambda: 50 * self.GB):
            for store, seconds, place, limit in (("auto", 30, "memory", 512 * 10 ** 6), ("auto", 300, "ssd", 912 * 10 ** 6),
                                                 ("memory", 300, "memory", 512 * 10 ** 6), ("ssd", 30, "ssd", 91.2 * 10 ** 6)):
                prefs.update(replay_store=store, replay_seconds=seconds)
                chosen = main.choose_keeping((1280, 800))
                self.assertEqual((chosen["place"], chosen["bytes"], chosen["seconds"]), (place, limit, seconds))
                view = main.replay_view()
                self.assertEqual((view["bytes"], view["size"]), (main.replay_need((1280, 800)), [1280, 800]))
            prefs.update(replay_seconds=300)
            view = main.replay_view()
            self.assertEqual((view["memory_seconds"], view["ssd_room"], view["ssd_hour"]),
                             (300, 2912 * 10 ** 6, 5472 * 10 ** 6))
            main.state.screen = (1920, 1080)
            self.assertEqual(main.replay_view()["memory_seconds"], 169)
            # The recording's size, not the screen's.
            prefs["max_height"] = 720
            self.assertEqual(main.replay_view()["size"], [1280, 720])
        with unittest.mock.patch.multiple(main, memory_available=lambda: 4 * self.GB, external_display=lambda: False,
                                          ssd_room=lambda: self.GB):
            prefs.update(replay_store="ssd", max_height=0)
            with self.assertRaises(RuntimeError) as refused:
                main.choose_keeping((1280, 800))
            self.assertEqual(main.log_reason(str(refused.exception))["code"], "space")
            prefs["replay_store"] = "auto"
            self.assertEqual(main.choose_keeping((1280, 800))["place"], "memory")

    def test_memory_available(self):
        self.assertGreater(main.memory_available(), 10 ** 8)

    def test_prefs(self):
        with tempfile.TemporaryDirectory() as folder, \
                unittest.mock.patch.object(main, "PREFS_FILE", os.path.join(folder, "prefs.json")):
            async def scenario():
                plugin = main.Plugin()
                main.state = main.State()
                self.assertEqual(main.state.prefs["replay_shortcut_buttons"], ["steam", "r5"])
                with unittest.mock.patch.object(main, "watch_buttons_if_wanted") as watch:
                    await plugin.set_replay_seconds(120)
                    await plugin.set_replay_seconds(45)
                    await plugin.set_replay_store("ssd")
                    await plugin.set_replay_store("tape")
                    await plugin.set_replay_shortcut(True)
                    watch.assert_called_once()
                # Neither shortcut takes the other's buttons.
                await plugin.set_replay_shortcut_buttons(["menu", "steam"])
                self.assertEqual(main.state.prefs["replay_shortcut_buttons"], ["steam", "r5"])
                await plugin.set_shortcut_buttons(["r5", "steam"])
                self.assertEqual(main.state.prefs["shortcut_buttons"], ["steam", "menu"])
                await plugin.set_replay_shortcut_buttons(["qam", "l4"])
                main.state = main.State()
                main.load_prefs()
                prefs = main.state.prefs
                self.assertEqual([prefs[name] for name in ("replay_seconds", "replay_store", "replay_shortcut",
                                                           "replay_shortcut_buttons")], [120, "ssd", True, ["qam", "l4"]])
                # The recording shortcut chosen before there was another has STEAM + R5.
                main.write_user_file(main.PREFS_FILE, json.dumps({"shortcut_buttons": ["steam", "r5"]}))
                main.state = main.State()
                main.load_prefs()
                self.assertEqual(main.state.prefs["shortcut_buttons"], ["steam", "r5"])
                self.assertEqual(main.state.prefs["replay_shortcut_buttons"], ["steam", "l5"])
                # On, it is as the plugin loads again.
                self.assertFalse(main.state.prefs["replay"])
                with unittest.mock.patch.object(main, "set_replay") as wanted:
                    for enabled in (True, False, True):
                        await plugin.set_replay(enabled)
                        wanted.assert_called_with(enabled)
                        main.state = main.State()
                        main.load_prefs()
                        self.assertIs(main.state.prefs["replay"], enabled)
            asyncio.run(scenario())


class ReplayGames(unittest.TestCase):
    """Until when what is kept is of a game that is gone (read_games)."""

    def forgotten(self, *lines):
        """state.forget_before after gamescope's lines, one a second from 1 on."""
        async def told():
            for now, (prop, apps) in enumerate(lines, 1):
                clock[0] = now
                yield f"{prop}(CARDINAL) = {apps}\n".encode()

        async def whole():
            main.state = main.State()
            main.state.viewer_app = 7
            with unittest.mock.patch.object(main.time, "time", lambda: clock[0]):
                await main.read_games(told())
        clock = [0]
        asyncio.run(whole())
        return main.state.forget_before

    def test_until_when(self):
        front, apps = main.FOCUSED_APP_PROP, main.APPS_PROP
        a, b = (front, "1"), (front, "2")
        for name, lines, before in (
                ("one game", [a, (apps, "769, 1")], None),
                ("its window comes anew", [a, (apps, "769, 1"), (apps, "769"), (apps, "769, 1")], None),
                ("another one started", [a, (apps, "769, 1"), b, (apps, "769, 1, 2")], None),
                ("closed for another one", [a, (apps, "769, 1"), (front, "769"), (apps, "769"), (apps, "769, 2"), b], 5),
                ("the other one of two", [a, (apps, "769, 1"), (apps, "769, 1, 2"), b, (front, "769"), (apps, "769, 2")], 4),
                ("the one in front of two", [a, (apps, "769, 1"), (apps, "769, 1, 2"), b, (apps, "769, 1"), a], 5),
                ("under Steam's menu", [a, (apps, "769, 1, 2"), (front, "769"), (apps, "769, 2")], 4),
                ("in front again", [a, (apps, "1, 2"), b, a, b, (apps, "2")], 5),
                ("never shown", [a, (apps, "769, 1, 2"), (apps, "769, 1")], None),
                ("the viewer", [a, (apps, "769, 1"), (front, "7"), (apps, "769, 1, 7"), a, (apps, "769, 1")], None),
                ("one after another", [a, (apps, "1"), (apps, "2"), b, (apps, "3")], 5)):
            with self.subTest(name):
                self.assertEqual(self.forgotten(*lines), before)

    def test_which_game_is_on_the_screen(self):
        """None while that is Steam or viewer.py; the app in front is another matter."""
        shown, seen = main.SHOWN_APP_PROP, []

        async def lines():
            for line in (f"{shown}:  not found.", f"{main.FOCUSED_APP_PROP}(CARDINAL) = 1", f"{shown}(CARDINAL) = 1", f"{main.FOCUSED_APP_PROP}(CARDINAL) = 769",
                         f"{shown}(CARDINAL) = 769", f"{shown}(CARDINAL) = 2", f"{shown}(CARDINAL) = 7", f"{shown}(CARDINAL) = 2", f"{shown}(CARDINAL) = 0"):
                shown_before = main.state.shown_game
                main.state.replay_wake.clear()
                yield line.encode()
                seen.append((main.state.shown_game, main.state.front_game))
                self.assertEqual(main.state.replay_wake.is_set(), main.state.shown_game != shown_before)  # it may be waited for

        async def whole():
            main.state = main.State()
            main.state.viewer_app = 7
            await main.read_games(lines())
        asyncio.run(whole())
        self.assertEqual(seen, [(None, None), (None, 1), (1, 1), (1, 1), (None, 1), (2, 1), (None, 1), (2, 1), (None, 1)])

    def test_pipewire_shows_a_game_as_soon_as_it_is_known(self):
        """The one in front is told of a moment before the one on the screen. With KMS only that
        one counts."""
        front, shown = main.FOCUSED_APP_PROP, main.SHOWN_APP_PROP

        def asked(method, *lines):
            async def told():
                for prop, app in lines:
                    yield f"{prop}(CARDINAL) = {app}".encode()

            async def whole():
                main.state = main.State()
                main.state.prefs.update(method=method, replay_game_only=True)
                video = unittest.mock.Mock(returncode=None)
                main.state.keeping = {"view": (video, method, "all" if method == "pw" else "hold")}
                await main.read_games(told())
                return [json.loads(call.args[0])["view"] for call in video.stdin.write.call_args_list]
            return asyncio.run(whole())
        self.assertEqual(asked("pw", (front, 1)), [1])
        self.assertEqual(asked("pw", (front, 1), (shown, 1), (front, 2)), [1])  # until that one is shown
        self.assertEqual(asked("pw", (front, 1), (shown, 1), (front, 2), (shown, 2)), [1, 2])
        self.assertEqual(asked("kms", (front, 1)), [])
        self.assertEqual(asked("kms", (front, 1), (shown, 1)), ["game"])

    def test_none_is_left(self):
        """It is over once none has come for a while: the next one is no other."""
        async def lines():
            for line in (f"{main.FOCUSED_APP_PROP}(CARDINAL) = 1", f"{main.APPS_PROP}(CARDINAL) = 769, 1", f"{main.APPS_PROP}(CARDINAL) = 769"):
                yield line.encode()
            await asyncio.sleep(0.05)
            self.assertEqual((main.state.game, main.state.games, main.state.front_game), (False, frozenset(), None))
            yield f"{main.APPS_PROP}(CARDINAL) = 769, 2".encode()

        async def whole():
            main.state = main.State()
            await main.read_games(lines())
        with unittest.mock.patch.object(main, "GAME_GONE_SEC", 0.01):
            asyncio.run(whole())
        self.assertEqual((main.state.game, main.state.forget_before), (True, None))

    def test_none_is_left_though_told_again_and_again(self):
        """Steam writes the list anew meanwhile: it is over as soon as it would be else, and
        a game that comes back is waited for from its next end on."""
        none, one = (f"{main.APPS_PROP}(CARDINAL) = {apps}".encode() for apps in ("769", "769, 1"))

        async def lines():
            yield one
            for _ in range(3):
                yield none
                await asyncio.sleep(0.06)
            yield one
            await asyncio.sleep(0.12)  # past GAME_GONE_SEC from the first
            self.assertTrue(main.state.game)
            for _ in range(6):
                yield none
                await asyncio.sleep(0.06)
            self.assertFalse(main.state.game)

        async def whole():
            main.state = main.State()
            await main.read_games(lines())
        with unittest.mock.patch.object(main, "GAME_GONE_SEC", 0.25):
            asyncio.run(whole())


def plugin_zip(version="1.2.1", name="Screen Recorder", folder="decky-screen-recorder", extra=(), leave_out="", encrypted=False):
    """A zip as build.py makes it, only smaller; extra: (name or ZipInfo, text) added."""
    files = {"main.py": "x = 1\n" * 500, "plugin.json": json.dumps({"name": name}), "package.json": json.dumps({"version": version}),
             "dist/index.js": "export {};"}
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive, warnings.catch_warnings():
        warnings.simplefilter("ignore")  # of a name given twice
        for path, text in files.items():
            if path != leave_out:
                archive.writestr(f"{folder}/{path}", text)
        for entry, text in extra:
            archive.writestr(entry, text)
        if encrypted:
            archive.filelist[0].flag_bits |= 1
    return data.getvalue()


def github_release(version="1.2.1", data=b"", asset=None, **changes):
    """GitHub's answer to releases/latest, what is read of it."""
    name = f"decky-screen-recorder-{version}.zip"
    return {"tag_name": f"v{version}", "draft": False, "prerelease": False, "body": "## Fixes\r\n- One", "assets": [
        {"name": "notes.txt"},
        {"name": name, "size": len(data) or 1000, "digest": f"sha256:{main.hashlib.sha256(data).hexdigest()}",
         "browser_download_url": f"https://github.com/gomburger/decky-screen-recorder/releases/download/v{version}/{name}", **(asset or {})}], **changes}


class Updates(unittest.TestCase):
    """A new version of the plugin: when it is looked for, and what Decky is given."""

    def setUp(self):
        folder, answers = tempfile.TemporaryDirectory(), tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(answers.cleanup)
        self.home, self.served = folder.name, answers.name
        os.mkdir(os.path.join(self.home, "plugins"))
        self.asked = []  # the addresses, in order
        self.answers = {}  # by address: (bytes, HTTP status, curl's exit status)
        for patch in (
                unittest.mock.patch.multiple(
                    main, USER_HOME=self.home, UPDATE_DIR=os.path.join(self.home, "cache", "update"), fetch_cmd=self.fetch_cmd,
                    PREFS_FILE=os.path.join(self.home, "prefs.json"), PLUGIN_DIR=os.path.join(self.home, "plugins", "decky-screen-recorder")),
                unittest.mock.patch.dict(os.environ, DECKY_PLUGIN_VERSION="1.2.0")):
            patch.start()
            self.addCleanup(patch.stop)
        main.state = main.State()

    def fetch_cmd(self, url, _limit, _seconds):
        self.asked.append(url)
        data, status, code = self.answers.get(url, (b"", "", 6))
        path = os.path.join(self.served, f"answer{len(self.asked)}")
        with open(path, "wb") as file:
            file.write(data)
        return ["sh", "-c", 'cat "$1"; printf %s "$2" >&2; exit "$3"', "sh", path, status, str(code)]

    def publish(self, data=None, status="200", code=0, **changes):
        """The latest release is this one now, with data its zip."""
        data = plugin_zip() if data is None else data
        release = github_release(data=data, **changes)
        self.answers[main.UPDATE_API] = (json.dumps(release).encode(), status, code)
        self.answers[release["assets"][1]["browser_download_url"]] = (data, "200", 0)
        return data

    def zips(self):
        return [name for name in os.listdir(main.UPDATE_DIR) if name.endswith(".zip")] if os.path.isdir(main.UPDATE_DIR) else []

    def test_versions(self):
        for installed, version, newer in (
                ("1.2.0", "1.2.1", True), ("1.2.0", "1.10.0", True), ("1.2.0", "2.0.0", True), ("1.2.0", "1.2.0", False),
                ("1.2.0", "1.1.9", False), ("1.10.0", "1.9.0", False), ("1.2.0-beta.1", "1.2.0", True), ("1.2.0-beta.1", "1.1.1", False),
                ("1.3.0-beta.1", "1.3.0-beta.2", True), ("1.3.0-beta.2", "1.3.0-beta.1", False), ("1.3.0-beta.2", "1.3.0-beta.10", True),
                ("1.3.0-beta.1", "1.3.0-beta.1", False), ("1.3.0-beta.9", "1.3.0-rc.1", True), ("1.3.0-beta", "1.3.0-beta.1", True),
                ("1.3.0-1", "1.3.0-beta", True), ("1.3.0-beta.2", "1.3.1-beta.1", True), ("1.3.0", "1.3.0-beta.9", False),
                ("1.2.0", "1.2.1-beta.1", True), ("", "1.2.1", False), ("dev", "1.2.1", False), ("1.2.0", "1.3", False), ("1.2.0", "1.2.1 ", False)):
            with self.subTest(installed=installed, version=version), unittest.mock.patch.dict(os.environ, DECKY_PLUGIN_VERSION=installed):
                self.assertEqual(main.newer(version), newer)

    def test_the_release(self):
        found = main.read_release(json.dumps(github_release(data=b"zip")).encode())
        self.assertEqual(found, {"version": "1.2.1", "notes": "## Fixes\n- One", "size": 3, "sha256": main.hashlib.sha256(b"zip").hexdigest(),
                                 "url": "https://github.com/gomburger/decky-screen-recorder/releases/download/v1.2.1/decky-screen-recorder-1.2.1.zip"})
        # What is no news needs nothing else to be right.
        self.assertIsNone(main.read_release(json.dumps(github_release("1.2.0", assets=[])).encode()))
        self.assertEqual(main.read_release(json.dumps(github_release(body=None)).encode())["notes"], "")
        one = github_release()["assets"][1]
        for name, release in (
                ("draft", github_release(draft=True)), ("pre-release", github_release(prerelease=True)), ("a beta's tag", github_release("1.2.1-beta.1")),
                ("no v", github_release(tag_name="1.2.1")), ("no zip", github_release(assets=[])), ("two of them", github_release(assets=[one, one])),
                ("another name", github_release(asset={"name": "decky-screen-recorder.zip"})), ("no digest", github_release(asset={"digest": None})),
                ("another digest", github_release(asset={"digest": "md5:" + "0" * 32})), ("cut digest", github_release(asset={"digest": "sha256:12"})),
                ("too large", github_release(asset={"size": main.UPDATE_ZIP_BYTES + 1})), ("no size", github_release(asset={"size": "3"})), ("empty", github_release(asset={"size": 0})),
                ("another place", github_release(asset={"browser_download_url": "https://github.com/other/decky-screen-recorder/releases/download/v1.2.1/decky-screen-recorder-1.2.1.zip"})),
                ("a list", []), ("a message", {"message": "Not Found"})):
            with self.subTest(name), self.assertRaises(main.UpdateError) as raised:
                main.read_release(json.dumps(release).encode())
            self.assertEqual(raised.exception.code, "invalid")
        with self.assertRaises(main.UpdateError):
            main.read_release(b"<html>")

    def test_the_highest_of_the_list(self):
        """With pre-releases: whichever is highest, whatever its place in the list."""
        beta = {"prerelease": True}
        for name, releases, version in (
                ("a beta", [github_release("1.3.0-beta.1", **beta), github_release("1.2.1")], "1.3.0-beta.1"),
                ("the tenth beta", [github_release(f"1.3.0-beta.{number}", **beta) for number in (9, 10, 2)], "1.3.0-beta.10"),
                ("the release after its betas", [github_release("1.3.0-beta.2", **beta), github_release("1.3.0"), github_release("1.3.0-beta.1", **beta)], "1.3.0"),
                ("a fix of an older one put out last", [github_release("1.2.1"), github_release("1.3.0-beta.1", **beta)], "1.3.0-beta.1"),
                ("a release put out as a beta", [github_release("1.3.0", **beta)], "1.3.0"),
                ("a draft", [github_release("1.4.0", draft=True), github_release("1.2.1")], "1.2.1"),
                ("other tags", [github_release(tag_name="nightly"), github_release(tag_name="v9"), github_release(tag_name="1.9.0"), github_release("1.2.1")], "1.2.1"),
                ("nothing newer", [github_release("1.2.0"), github_release("1.2.0-beta.3", **beta)], None)):
            with self.subTest(name):
                found = main.read_release(json.dumps(releases).encode(), True)
                self.assertEqual(found and found["version"], version)
        for name, releases in (
                ("none", []), ("only a draft", [github_release(draft=True)]), ("one alone", github_release()), ("a message", {"message": "Not Found"}),
                ("no tag", [github_release(tag_name=None)]),
                # Not an older one instead without a word.
                ("the highest's zip is not there", [github_release("1.3.0-beta.1", assets=[], **beta), github_release("1.2.1")])):
            with self.subTest(name), self.assertRaises(main.UpdateError) as raised:
                main.read_release(json.dumps(releases).encode(), True)
            self.assertEqual(raised.exception.code, "invalid")

    def publish_beta(self):
        """1.3.0-beta.2 before 1.2.1, the latest release."""
        self.publish()
        data = plugin_zip("1.3.0-beta.2")
        releases = [github_release("1.3.0-beta.2", data=data, prerelease=True), github_release("1.3.0-beta.1", prerelease=True), github_release()]
        self.answers[main.UPDATE_LIST_API] = (json.dumps(releases).encode(), "200", 0)
        self.answers[releases[0]["assets"][1]["browser_download_url"]] = (data, "200", 0)

    def test_pre_releases_are_looked_for_where_wanted(self):
        self.publish_beta()
        plugin = main.Plugin()
        self.assertFalse(main.state.prefs["update_prereleases"])
        self.assertEqual(asyncio.run(plugin.check_update(True))["update"]["version"], "1.2.1")
        # Each change looks at once; the same again does not.
        for enabled, version in ((True, "1.3.0-beta.2"), (True, "1.3.0-beta.2"), (False, "1.2.1"), (False, "1.2.1"), (True, "1.3.0-beta.2")):
            view = asyncio.run(plugin.set_update_prereleases(enabled))
            self.assertEqual((view["prefs"]["update_prereleases"], view["update"]["version"], view["update"]["check_error"]), (enabled, version, ""))
        self.assertEqual(self.asked, [main.UPDATE_API, main.UPDATE_LIST_API, main.UPDATE_API, main.UPDATE_LIST_API])
        self.assertIn("/tag/v1.3.0-beta.2", asyncio.run(plugin.get_update_notes())["page"])
        # What Decky is given is that one too.
        given = asyncio.run(plugin.prepare_update("1.3.0-beta.2"))
        self.assertEqual((given["error"], given["version"], os.path.basename(given["path"])), ("", "1.3.0-beta.2", "decky-screen-recorder-1.3.0-beta.2.zip"))
        # Both are kept over a reload, and the pre-release only while it is wanted.
        for enabled, version in ((True, "1.3.0-beta.2"), (False, "")):
            main.state.prefs["update_prereleases"] = enabled
            main.save_prefs()
            main.state = main.State()
            main.load_prefs()
            main.load_found()
            self.assertEqual((main.state.prefs["update_prereleases"], main.state.update["version"]), (enabled, version))

    def test_a_pre_release_goes_with_the_choice_where_github_cannot_be_asked(self):
        self.publish_beta()
        plugin = main.Plugin()
        asyncio.run(plugin.set_update_prereleases(True))
        self.assertFalse(main.update_due())
        good = dict(self.answers)
        self.answers.clear()
        view = asyncio.run(plugin.set_update_prereleases(False))["update"]
        self.assertEqual((view["version"], view["checked"], view["check_error"]), ("", 0, "unreachable"))
        # It is not taken as looked for today, after a reload either.
        main.state = main.State()
        main.load_prefs()
        main.load_found()
        self.assertEqual((main.state.update["version"], main.update_due()), ("", True))
        # A release found stays.
        self.answers.update(good)
        asyncio.run(plugin.check_update(True))
        self.answers.clear()
        self.assertEqual(asyncio.run(plugin.set_update_prereleases(True))["update"]["version"], "1.2.1")

    def test_the_choice_changed_while_it_looks(self):
        """What the look under way finds by the choice before does not stay."""
        self.publish_beta()
        plugin = main.Plugin()

        async def whole():
            on = asyncio.create_task(plugin.set_update_prereleases(True))
            while not self.asked:
                await asyncio.sleep(0)
            await asyncio.gather(on, plugin.set_update_prereleases(False))
        asyncio.run(whole())
        self.assertEqual((main.state.prefs["update_prereleases"], main.state.update["version"], self.asked[-1]), (False, "1.2.1", main.UPDATE_API))

    def test_it_is_told_and_noted(self):
        self.publish()
        plugin = main.Plugin()
        with RootWatch(self.home) as watch:
            view = asyncio.run(plugin.check_update(True))["update"]
        self.assertEqual({**view, "checked": 0}, {"installed": "1.2.0", "version": "1.2.1", "checked": 0, "step": "", "check_error": "", "error": "", "busy": False})
        self.assertEqual(main.watch_state()["update"], "1.2.1")
        self.assertEqual(asyncio.run(plugin.get_update_notes()), {
            "version": "1.2.1", "notes": "## Fixes\n- One", "page": "https://github.com/gomburger/decky-screen-recorder/releases/tag/v1.2.1"})
        # Root writes only in its own folder, which is nobody else's.
        self.assertEqual({path for _, path in watch.writes if not main.inside(path, os.path.join(self.home, "cache"))}, set())
        self.assertEqual(stat.S_IMODE(os.stat(main.UPDATE_DIR).st_mode), 0o700)
        # Loaded anew, it is known, and not asked for again.
        main.state = main.State()
        main.load_found()
        self.assertEqual((main.state.update["version"], main.state.update["notes"], main.update_due()), ("1.2.1", "## Fixes\n- One", False))
        # Until it is the one installed.
        with unittest.mock.patch.dict(os.environ, DECKY_PLUGIN_VERSION="1.2.1"):
            main.state = main.State()
            main.load_found()
            self.assertEqual((main.state.update["version"], main.state.update["notes"], main.update_due()), ("", "", False))
        # What cannot be read is as nothing.
        for text in ("", "[]", '{"checked": "x", "version": "1.2.1", "notes": ""}', '{"checked": 1}'):
            with open(os.path.join(main.UPDATE_DIR, main.UPDATE_FOUND), "w") as file:
                file.write(text)
            main.state = main.State()
            with self.assertLogs(main.log, "WARNING"):
                main.load_found()
            self.assertEqual((main.state.update["version"], main.update_due()), ("", True))

    def test_why_not_is_told_where_it_was_asked(self):
        self.publish()
        good = self.answers[main.UPDATE_API]
        plugin = main.Plugin()
        for name, answer, code in (
                ("no network", (b"", "", 6), "unreachable"), ("too many asked", (b"{}", "403", 0), "limited"), ("the same", (b"{}", "429", 0), "limited"),
                ("GitHub is down", (b"", "502", 0), "unreachable"), ("not there", (b"{}", "404", 0), "invalid"), ("too large", (b"", "200", 63), "invalid"),
                ("cut short", (good[0][:100], "200", 0), "invalid"), ("more than asked for", (b" " * (main.UPDATE_ANSWER_BYTES + 2 ** 20), "200", 0), "invalid")):
            with self.subTest(name):
                self.answers[main.UPDATE_API] = answer
                main.state = main.State()
                self.assertEqual(asyncio.run(plugin.check_update(True))["update"]["check_error"], code)
                self.assertTrue(main.state.update["checked"] == 0)
                main.state = main.State()
                view = asyncio.run(plugin.check_update(False))["update"]
                self.assertEqual((view["check_error"], view["step"]), ("", ""))
        self.answers[main.UPDATE_API] = good
        main.state.update_check_error = "limited"
        self.assertEqual(asyncio.run(plugin.check_update(True))["update"]["check_error"], "")

    def test_a_look_that_finds_one_takes_back_what_went_wrong_before(self):
        self.publish()
        plugin = main.Plugin()
        asyncio.run(plugin.check_update(True))
        url = next(url for url in self.answers if url.endswith(".zip"))
        self.answers[url] = (b"", "", 6)
        with self.assertLogs(main.log, "WARNING"):
            self.assertEqual(asyncio.run(main.prepare_update("1.2.1")), {"error": "unreachable"})
        good, self.answers[main.UPDATE_API] = self.answers[main.UPDATE_API], (b"", "", 6)
        view = asyncio.run(plugin.check_update(True))["update"]
        self.assertEqual((view["check_error"], view["error"]), ("unreachable", "unreachable"))
        self.answers[main.UPDATE_API] = good
        view = asyncio.run(plugin.check_update(True))["update"]
        self.assertEqual((view["version"], view["check_error"], view["error"]), ("1.2.1", "", ""))

    def test_when_it_is_due(self):
        day, hour = main.UPDATE_EVERY_SEC, main.UPDATE_LOOK_SEC
        with unittest.mock.patch.object(main.time, "time", lambda: 10 ** 9), unittest.mock.patch.object(main.time, "monotonic", lambda: 10 ** 5):
            for name, wanted, ago, tried, due in (
                    ("never", True, 10 ** 9, None, True), ("just now", True, 0, 0, False), ("today", True, day - 1, None, False),
                    ("yesterday", True, day, hour, True), ("it failed just now", True, day, hour - 1, False), ("a clock that was ahead", True, -1, None, True),
                    ("turned off", False, 10 ** 9, None, False)):
                with self.subTest(name):
                    main.state.prefs["update_check"] = wanted
                    main.state.update["checked"] = 10 ** 9 - ago
                    main.state.update_tried = None if tried is None else 10 ** 5 - tried
                    self.assertEqual(main.update_due(), due)

    def test_the_choice_is_kept(self):
        self.assertTrue(main.state.prefs["update_check"])
        self.assertFalse(asyncio.run(main.Plugin().set_update_check(False))["prefs"]["update_check"])
        main.state = main.State()
        main.load_prefs()
        self.assertFalse(main.state.prefs["update_check"])

    def test_it_looks_by_itself(self):
        """Some time after loading and then again and again, but not over a game or a recording."""
        self.publish()
        games = [False]

        async def game_runs():
            return games[0]

        async def whole():
            watching = asyncio.create_task(main.watch_updates())

            async def rounds():
                await asyncio.sleep(0.08)
                return len(self.asked)
            try:
                main.state.status = "recording"
                self.assertEqual(await rounds(), 0)
                main.state.status, games[0] = "idle", True
                self.assertEqual(await rounds(), 0)
                games[0] = False
                self.assertEqual(await rounds(), 1)
                self.assertEqual(main.state.update["version"], "1.2.1")
                self.assertEqual(await rounds(), 1)  # not twice a day
                main.state.update["checked"] = 0
                main.state.prefs["update_check"] = False
                self.assertEqual(await rounds(), 1)
                main.state.prefs["update_check"] = True
                self.assertEqual(await rounds(), 2)
            finally:
                watching.cancel()
        with unittest.mock.patch.multiple(main, game_runs=game_runs, UPDATE_FIRST_SEC=0.001, UPDATE_LOOK_SEC=0.005):
            asyncio.run(whole())

    def test_the_panel_looks_only_when_it_is_time_to(self):
        self.publish()
        plugin = main.Plugin()
        main.state.status = "recording"
        asyncio.run(plugin.check_update(False))
        self.assertEqual(self.asked, [])
        main.state.status = "idle"
        asyncio.run(plugin.check_update(False))
        asyncio.run(plugin.check_update(False))
        self.assertEqual(len(self.asked), 1)
        asyncio.run(plugin.check_update(True))
        self.assertEqual(len(self.asked), 2)

    def test_whether_a_game_runs(self):
        async def told(_command, timeout):
            return answer
        with unittest.mock.patch.object(main, "run_user", told):
            for answer, runs in (((0, f"{main.APPS_PROP}(CARDINAL) = 769, 12\n"), True), ((0, f"{main.APPS_PROP}(CARDINAL) = 769\n"), False),
                                 ((0, f"{main.APPS_PROP}:  not found.\n"), False), ((1, ""), False)):
                with self.subTest(answer):
                    self.assertEqual(asyncio.run(main.game_runs()), runs)
            main.state.replay_wanted = main.state.game = True  # watch_games knows
            self.assertTrue(asyncio.run(main.game_runs()))

    def test_decky_is_given_what_was_checked(self):
        data = self.publish()
        with RootWatch(self.home) as watch:
            given = asyncio.run(main.Plugin().prepare_update("1.2.1"))
        path = os.path.join(main.UPDATE_DIR, "decky-screen-recorder-1.2.1.zip")
        self.assertEqual(given, {"error": "", "path": path, "name": "Screen Recorder", "version": "1.2.1", "sha256": main.hashlib.sha256(data).hexdigest()})
        self.assertEqual(pathlib.Path(path).read_bytes(), data)
        self.assertEqual((stat.S_IMODE(os.stat(path).st_mode), stat.S_IMODE(os.stat(main.UPDATE_DIR).st_mode)), (0o600, 0o700))
        self.assertEqual({path for _, path in watch.writes if not main.inside(path, os.path.join(self.home, "cache"))}, set())
        self.assertEqual((main.state.update_step, main.state.update_error), ("", ""))
        # Given up, and asked for again; gone once the plugin loads anew.
        self.assertEqual(asyncio.run(main.Plugin().prepare_update("1.2.1"))["error"], "")
        self.assertEqual(len(self.zips()), 1)
        main.load_found()
        self.assertEqual(self.zips(), [])

    def test_decky_is_given_nothing_else(self):
        inside = "decky-screen-recorder/"
        link = zipfile.ZipInfo(inside + "link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        good = plugin_zip()
        damaged = bytearray(good)
        damaged[60] ^= 0xFF  # in main.py's own bytes
        for name, data in (
                ("damaged", bytes(damaged)), ("cut short", good[:-30]), ("no zip", b"<html>"), ("another plugin", plugin_zip(name="Other")),
                ("another version", plugin_zip("1.2.2")), ("another folder", plugin_zip(folder="other")),
                ("two folders", plugin_zip(extra=[("other/a", "")])), ("a file beside it", plugin_zip(extra=[("a", "")])),
                ("out of it", plugin_zip(extra=[(inside + "../../a", "")])), ("from the root", plugin_zip(extra=[("/etc/a", "")])),
                ("a dot", plugin_zip(extra=[(inside + "./a", "")])), ("a backslash", plugin_zip(extra=[(inside + "..\\a", "")])),
                ("a link", plugin_zip(extra=[(link, "/etc/passwd")])), ("a name twice", plugin_zip(extra=[(inside + "main.py", "")])),
                ("no main.py", plugin_zip(leave_out="main.py")), ("no frontend", plugin_zip(leave_out="dist/index.js")),
                ("encrypted", plugin_zip(encrypted=True)), ("a list for a name", plugin_zip(name=["Screen Recorder"]))):
            with self.subTest(name):
                self.publish(data)
                with self.assertLogs(main.log, "WARNING"):
                    self.assertEqual(asyncio.run(main.prepare_update("1.2.1")), {"error": "invalid"})
                self.assertEqual((self.zips(), main.state.update_error, main.state.update_file, main.state.update_step), ([], "invalid", "", ""))
        # Folders have entries of their own in some zips.
        self.publish(plugin_zip(extra=[(inside, ""), (inside + "dist/", "")]))
        self.assertEqual(asyncio.run(main.prepare_update("1.2.1"))["error"], "")
        with unittest.mock.patch.object(main, "UPDATE_UNPACKED_BYTES", 100):
            self.assertEqual(asyncio.run(main.prepare_update("1.2.1"))["error"], "invalid")

    def test_another_file_than_github_has(self):
        self.publish()
        url = next(url for url in self.answers if url.endswith(".zip"))
        for name, answer, code in (("another", (plugin_zip(extra=[("decky-screen-recorder/a", "x")]), "200", 0), "invalid"),
                                   ("as long", (self.answers[url][0][:-1] + b"x", "200", 0), "invalid"),
                                   ("gone", (b"", "404", 0), "invalid"), ("the network", (self.answers[url][0][:50], "200", 56), "unreachable")):
            with self.subTest(name):
                self.answers[url] = answer
                self.assertEqual(asyncio.run(main.prepare_update("1.2.1")), {"error": code})
                self.assertEqual(self.zips(), [])

    def test_only_the_version_whose_notes_were_shown(self):
        self.publish(plugin_zip("1.2.2"), version="1.2.2")
        self.assertEqual(asyncio.run(main.prepare_update("1.2.1")), {"error": "changed"})
        self.assertEqual((main.state.update["version"], self.asked, main.state.update_error), ("1.2.2", [main.UPDATE_API], ""))
        self.publish(version="1.2.0")  # taken back
        self.assertEqual(asyncio.run(main.prepare_update("1.2.2")), {"error": "changed"})
        self.assertEqual(main.state.update["version"], "")

    def test_not_over_what_it_would_cut_short(self):
        self.publish()
        for name, value in (("status", "recording"), ("status", "saving"), ("replay_saves", {"a": None}), ("transfer", {"running": True})):
            with self.subTest(name, value=value):
                main.state = main.State()
                setattr(main.state, name, value)
                self.assertEqual((main.update_busy(), asyncio.run(main.prepare_update("1.2.1")), self.asked), (True, {"error": "busy"}, []))
        main.state = main.State()
        main.state.screenshots.shots.append(main.Shot(7, False))
        self.assertEqual((main.update_busy(), asyncio.run(main.prepare_update("1.2.1")), self.asked), (True, {"error": "busy"}, []))
        main.state = main.State()
        main.state.transfer = {"running": False}
        self.assertFalse(main.update_busy())
        # Begun while it was downloaded.
        keep = main.keep_zip

        def begun(*args):
            main.state.status = "recording"
            return keep(*args)
        with unittest.mock.patch.object(main, "keep_zip", begun):
            self.assertEqual((asyncio.run(main.prepare_update("1.2.1")), self.zips()), ({"error": "busy"}, []))

    def test_no_room(self):
        self.publish()
        with unittest.mock.patch.object(main, "UPDATE_SPARE_BYTES", 10 ** 18):
            self.assertEqual((asyncio.run(main.prepare_update("1.2.1")), self.zips()), ({"error": "space"}, []))

    def test_a_zip_that_cannot_be_kept(self):
        """Told as a lack of room only where that is why."""
        self.publish()
        for error, told in ((errno.ENOSPC, "space"), (errno.EDQUOT, "space"), (errno.EPERM, "unknown"), (errno.EROFS, "unknown")):
            with self.subTest(told), unittest.mock.patch.object(main, "make_private_dir", side_effect=OSError(error, os.strerror(error))):
                self.assertEqual((asyncio.run(main.prepare_update("1.2.1")), self.zips()), ({"error": told}, []))

    def test_what_decky_did_not_take_is_the_users(self):
        data = self.publish()
        self.assertEqual(asyncio.run(main.Plugin().hand_over_update()), {"path": ""})  # there is none
        asyncio.run(main.prepare_update("1.2.1"))
        downloads = os.path.join(self.home, "Downloads")
        chosen = os.path.join(self.home, "Chosen")
        for told, folder in (("", downloads), (self.home + "/", downloads), ("relative", downloads), (chosen, chosen)):
            with self.subTest(told=told):
                run = main.run_user_sync
                with RootWatch(downloads) as watch, unittest.mock.patch.object(
                        main, "run_user_sync", lambda command, *args, **options: (0, told + "\n") if command[0] == "xdg-user-dir" else run(command, *args, **options)):
                    path = asyncio.run(main.Plugin().hand_over_update())["path"]
                self.assertEqual((path, watch.writes, watch.root_commands), (os.path.join(folder, "decky-screen-recorder-1.2.1.zip"), [], []))
                self.assertEqual(pathlib.Path(path).read_bytes(), data)
        self.assertEqual(main.update_view()["error"], "decky")

    def test_curl_goes_nowhere_else(self):
        """Its own settings file is not read, only https is spoken, and root is not who asks."""
        unittest.mock.patch.stopall()
        command = main.fetch_cmd("https://a", 5, 7)
        self.assertEqual((command[:2], command[-2:]), (["/usr/bin/curl", "-q"], ["--", "https://a"]))
        for option, value in (("--proto", "=https"), ("--proto-redir", "=https"), ("--max-filesize", "5"), ("--max-time", "7"), ("--max-redirs", "3")):
            self.assertEqual(command[command.index(option) + 1], value)
        with unittest.mock.patch.object(main.os, "geteuid", lambda: 0):
            command = main.as_nobody(["curl"])
        self.assertEqual(command[:4], ["setpriv", "--reuid=65534", "--regid=65534", "--clear-groups"])
        self.assertEqual(command[-4:], ["setpriv", "--pdeathsig", "KILL", "curl"])

    def test_a_download_ends_with_the_plugin(self):
        async def whole():
            with unittest.mock.patch.object(main, "fetch_cmd", lambda *_: ["sh", "-c", 'echo $$ > "$1"; exec sleep 60', "sh", pid]):
                getting = asyncio.create_task(main.prepare_update("1.2.1"))
                while not os.path.exists(pid) or not os.path.getsize(pid):
                    await asyncio.sleep(0.01)
                getting.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await getting
            self.assertFalse(os.path.exists(f"/proc/{pathlib.Path(pid).read_text().strip()}"))
            self.assertEqual((main.state.update_step, main.state.update_lock.locked()), ("", False))
        pid = os.path.join(self.home, "pid")
        asyncio.run(whole())


class ReplayRuns(unittest.TestCase):
    """The replay through keep_replay, with FAKE_REPLAY for zerocopy.py."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.clip = os.path.join(temp.name, "clip")
        os.mkdir(cls.clip)
        subprocess.run(main.ffmpeg_base() + ["-f", "lavfi", "-i", "testsrc2=s=320x200:r=60:d=1", "-f", "lavfi", "-i",
                                             "sine=d=1", "-map", "0", "-c:v", "libx264", os.path.join(cls.clip, "video.mkv"),
                                             "-map", "1", "-c:a", "aac", os.path.join(cls.clip, "audio.mka")], check=True)
        with open(os.path.join(cls.clip, "starts.json"), "w") as file:
            json.dump({"video": 1000.0, "audio": 1000.0}, file)

    def setUp(self):
        Lifecycle.setUp(self)
        self.addCleanup(Lifecycle.tearDown, self)
        # Another file system than the save folder's, as an SSD is than a card.
        replay = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(replay.cleanup)
        self.asked_file = os.path.join(self.temp.name, "asked")

        async def nothing():
            return ""

        def command(output, width, height, kbps, fps, render_node):
            return [sys.executable, "-c", FAKE_REPLAY, self.asked_file, self.clip, output, f"{width}x{height}", str(kbps)]
        for patched in (
                unittest.mock.patch.multiple(
                    main, REPLAY_DIR=replay.name, REPLAY_FOLDERS={"memory": "/dev/shm", "ssd": replay.name},
                    REPLAY_SETTLE_SEC=0.1, REPLAY_SCREEN_SEC=0.1, REPLAY_WAKE_SEC=0.1, REPLAY_RETRY_SEC=0.1,
                    START_CHECK_SEC=0.3, zerocopy_wanted=lambda: True, _zerocopy_ok=True, _zerocopy_sound_ok=True, default_sink=nothing,
                    default_source=nothing, zerocopy_pw_cmd=command, external_display=lambda: False,
                    ssd_room=lambda: 10 ** 11, memory_available=lambda: 4 * 10 ** 9,
                    game_mode_steam=lambda: os.pidfd_open(os.getpid()), PREFS_FILE=os.path.join(self.temp.name, "prefs.json"),
                    GAME_GONE_SEC=0.3, BUTTON_RETRY_SEC=0.1, ensure_thumbnail=None),
                # Prints what xprop would of the apps in a file, one that is running here.
                unittest.mock.patch.dict(os.environ, {"PATH": self.fake_xprop() + ":" + os.environ["PATH"]}),
                unittest.mock.patch.object(main, "clean_env", lambda: dict(os.environ))):
            patched.start()
            self.addCleanup(patched.stop)

    def fake_xprop(self):
        folder = tempfile.mkdtemp(dir=self.temp.name)
        self.apps_file = os.path.join(folder, "apps")
        self.apps("769, 1091500")
        with open(os.path.join(folder, "xprop"), "w") as file:
            file.write(f"""#!{sys.executable}
import sys, time
assert sys.argv[1:] == ["-root", "-spy", "GAMESCOPE_FOCUSED_APP_GFX", "GAMESCOPE_FOCUSED_APP", "GAMESCOPE_FOCUSABLE_APPS"], sys.argv
last = front = None
while True:
    apps = open({self.apps_file!r}).read()
    if apps == "end":
        break
    if apps.split(", ")[-1] != front:  # the last one is in front
        front = apps.split(", ")[-1]
        print("GAMESCOPE_FOCUSED_APP_GFX(CARDINAL) = " + (front or "0"), flush=True)
        print("GAMESCOPE_FOCUSED_APP(CARDINAL) = " + (front or "0"), flush=True)
    if apps != last:
        print("GAMESCOPE_FOCUSABLE_APPS" + ("(CARDINAL) = " + apps if apps else ":  not found."), flush=True)
    last = apps
    time.sleep(0.02)
""")
        os.chmod(os.path.join(folder, "xprop"), 0o755)
        return folder

    def apps(self, apps):
        with open(self.apps_file + ".new", "w") as file:
            file.write(apps)
        os.replace(self.apps_file + ".new", self.apps_file)

    def asked(self):
        """What the captures were started with and asked, and their ends."""
        with open(self.asked_file) as file:
            return [json.loads(line) for line in file]

    def starts(self):
        return [entry for entry in self.asked() if isinstance(entry, list)]

    async def until(self, check, seconds=10):
        for _ in range(int(seconds / 0.02)):
            if check():
                return
            await asyncio.sleep(0.02)
        self.fail(f"{main.replay_state()} {main.state.status} {main.state.error} {main.state.error_detail}")

    def run_replay(self, scenario, **prefs):
        async def whole():
            main.state = main.State()
            main.state.prefs.update(method="pw", **prefs)
            main.set_replay(True)
            try:
                await scenario()
            finally:
                await main.finish_recording()  # one that a failed check left; the replay waits for it
                await main.stop_replay()
            self.assertIsNone(main.state.keeping)
            self.assertIsNone(main.state.video)
        asyncio.run(whole())

    def on(self):
        return main.replay_state() == "on"

    def recordings(self):
        return sorted(name for name in os.listdir(self.temp.name) if name.startswith("Recording_"))

    def test_clips_are_saved_while_it_goes_on(self):
        async def scenario():
            self.assertEqual(main.replay_state(), "waiting")
            await self.until(lambda: main.replay_state() == "starting")
            self.assertFalse(main.save_replay())  # nothing is kept yet
            await self.until(self.on)
            self.assertEqual((main.state.status, main.is_capturing()), ("idle", False))
            self.assertTrue(main.save_replay())
            self.assertFalse(main.save_replay())  # pressed twice
            self.assertTrue(main.watch_state()["replay_saving"])
            self.assertEqual(await main.remove_drive("sda"), "recording")
            with unittest.mock.patch.object(main.time, "strftime", lambda *_: "20300101-000000"):
                self.assertFalse(main.save_replay())  # twice as well, though over a clock's second
                main.state.replay_pressed -= main.REPLAY_APART_SEC
                self.assertTrue(main.save_replay())
                main.state.replay_pressed -= main.REPLAY_APART_SEC
            with unittest.mock.patch.object(main.time, "strftime", lambda *_: "20300101-000001"):
                self.assertFalse(main.save_replay())  # one after it, no third
            # Both are asked for at once, so that the second is of when it was.
            await self.until(lambda: len(self.asked()) == 3, 1)
            await self.until(lambda: not main.state.replay_saves)
            self.assertTrue(self.on())
            self.assertEqual((main.state.finished, main.state.error), (2, ""), main.state.error_detail)
            last.append(os.path.basename(main.state.last_file))
        last = []
        with RootWatch(self.temp.name) as watch:
            self.run_replay(scenario)
        self.assertEqual(watch.writes, [])
        self.assertEqual(watch.root_commands, [])
        names = self.recordings()
        self.assertEqual(len(names), 2)
        self.assertIn("Recording_20300101-000000_pw_replay.mp4", names)
        self.assertIn(last[0], names)  # whichever was done last: both were waited for at once
        for name in names:
            self.assertRegex(name, r"^Recording_\d{8}-\d{6}_pw_replay\.mp4$")
            self.assertRegex(name, main.RECORDING_NAME_RE)
            streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name", "-of", "csv=p=0",
                                      os.path.join(self.temp.name, name)], capture_output=True, text=True, check=True).stdout
            self.assertEqual(streams.split(), ["h264", "aac"])
        self.assertEqual(os.listdir(main.REPLAY_DIR), [])  # nothing is left of them
        self.assertEqual([name for name in os.listdir(self.temp.name) if name.endswith(".part")], [])
        start = self.starts()[0]
        self.assertEqual(start[0], "video.mkv")
        self.assertEqual(start[-4:], ["--replay", "30", str(512 * 10 ** 6), "/dev/shm"])

    def test_it_stands_back_for_a_recording(self):
        async def scenario():
            await self.until(self.on)
            main.save_replay()
            await self.record_apart()
            self.assertEqual((main.state.status, main.replay_state()), ("recording", "paused"), main.state.error_detail)
            self.assertIsNone(main.state.keeping)
            self.assertFalse(main.save_replay())
            await asyncio.sleep(1.5)
            self.assertEqual(len(self.starts()), 1)
            # What was asked for before it is saved all the same.
            await self.until(lambda: not main.state.replay_saves)
            await main.finish_recording()
            self.assertEqual((main.state.finished, main.state.error), (2, ""), main.state.error_detail)
            await self.until(self.on)
        self.run_replay(scenario)
        self.assertEqual(len(self.starts()), 2)
        self.assertEqual(self.asked()[-1], "ended")
        self.assertEqual([name.split("_", 2)[2] for name in self.recordings()], ["pw_replay.mp4", "kms.mp4"])

    # A recording made of the replay's capture (attach_recording).

    def told(self, line):
        """Have the capture say it."""
        return main.ask_zerocopy(main.state.video, tell=line)

    def recorded(self):
        """The folders recordings were asked for in, None for an end."""
        return [entry["record"] for entry in self.asked() if isinstance(entry, dict) and "record" in entry]

    async def record(self):
        await self.until(self.on)
        await main.start_recording()
        self.assertEqual((main.state.status, main.state.attached), ("recording", True), main.state.error_detail)

    def lengths(self):
        return [float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                      os.path.join(self.temp.name, name)], capture_output=True, text=True, check=True).stdout)
                for name in self.recordings()]

    def test_a_recording_is_made_of_it(self):
        """It goes on throughout, and clips are saved meanwhile."""
        fresh = main.State()
        fresh.reset_recording()
        names = ("work_dir", "started_at", "write_through", "sync_task", "starts_written", "monitor", "sleep_watch", "attached")

        async def scenario():
            await self.until(self.on)
            keeping, began = main.state.keeping, time.monotonic()
            await self.record()
            self.assertLess(time.monotonic() - began, 1)
            self.assertTrue(main.is_capturing())
            self.assertTrue(self.on())
            self.assertLess(main.snapshot()["elapsed"], time.monotonic() - began)
            self.assertEqual(main.state.starts_written, {})
            folder = main.state.work_dir
            self.assertEqual(self.recorded(), [folder])
            self.assertEqual(main.leftover_captures(), [])
            self.assertEqual(main.read_starts(folder), {"video": 1000.0, "audio": 1000.0})
            self.assertTrue(main.save_replay())
            await asyncio.sleep(1.3)
            self.assertEqual(main.read_starts(folder), {"video": 1000.0, "audio": 1000.0})  # not monitor_capture's
            self.assertFalse(main.settings_open())
            ended = asyncio.create_task(main.finish_recording())
            await self.until(lambda: main.state.ended == 1, 0.15)  # before its files are
            self.assertEqual((main.state.status, main.state.finished), ("saving", 1))
            self.assertTrue(self.on())
            await ended
            self.assertEqual((main.state.status, main.state.finished, main.state.replays_saved, main.state.error),
                             ("idle", 2, 1, ""), main.state.error_detail)
            self.assertRegex(main.state.last_file, r"_pw\.mp4$")
            self.assertEqual({name: getattr(main.state, name) for name in names}, {name: getattr(fresh, name) for name in names})
            self.assertIs(main.state.keeping, keeping)
            self.assertTrue(self.on())
            self.assertEqual(self.recorded(), [folder, None])
            # And once more.
            await self.record()
            await main.finish_recording()
            await asyncio.sleep(1.2)
            self.assertIs(main.state.keeping, keeping)
        with RootWatch(self.temp.name) as watch, self.assertLogs(main.log, "INFO") as logs, \
                unittest.mock.patch.object(main, "write_starts") as written:
            self.run_replay(scenario)
        written.assert_not_called()  # they are zerocopy.Recorded's
        self.assertEqual((watch.writes, watch.root_commands), ([], []))
        self.assertEqual(len(self.starts()), 1)
        self.assertEqual(len(self.recordings()), 3)
        for length in self.lengths():
            self.assertAlmostEqual(length, 1, delta=0.05)
        self.assertEqual([name for name in os.listdir(self.temp.name) if name.startswith(".rec")], [])
        entries = main.log_entries(log_lines(*(line.replace(":root:", " ").replace(f":{main.log.name}:", " ") for line in logs.output)))
        self.assertEqual([entry["kind"] for entry in entries], ["recording", "replay", "recording"])
        self.assertEqual([(entry["result"], entry["seconds"]) for entry in entries if entry["kind"] == "recording"],
                         [("saved", 1.0)] * 2)

    def test_two_saved_within_a_second_are_two(self):
        stamps = iter(["20300101-000000", "20300101-000000", "20300101-000001"])

        async def scenario():
            main.state = main.State()
            for name in ("one", "two"):
                shutil.copytree(self.clip, os.path.join(self.temp.name, name))
                await main.mux_recording(os.path.join(self.temp.name, name), "pw")
        with unittest.mock.patch.object(main.time, "strftime", lambda *_: next(stamps)):
            asyncio.run(scenario())
        self.assertEqual(self.recordings(), ["Recording_20300101-000000_pw.mp4", "Recording_20300101-000001_pw.mp4"])

    def beside_a_recording(self, change, anew, forgets=0, error="", hdr=False, wants=False, sizes=((1280, 800),), external=(False,)):
        """What changes meanwhile leaves the capture as it is; anew: it is begun anew once, after it."""
        async def size():
            return sizes[-1]

        async def game_wants_hdr():
            return wants

        async def scenario():
            await self.record()
            capture = main.state.video
            await change()
            await asyncio.sleep(2)
            self.assertIs(main.state.video, capture)
            self.assertEqual((main.state.status, self.recorded()), ("recording", [main.state.work_dir]))
            await main.finish_recording()
            self.assertEqual(main.state.finished, 1, main.state.error_detail)
            if anew:
                await self.until(lambda: len(self.starts()) == 2 and self.on())
            await asyncio.sleep(1.3)
            self.assertTrue(self.on())
            self.assertEqual(main.state.error, error)
        with unittest.mock.patch.multiple(
                main, display_size=size, external_display=lambda: external[-1], game_wants_hdr=game_wants_hdr,
                hdr_games=lambda: "hdr" if hdr else "sdr"):
            self.run_replay(scenario)
        self.assertEqual(len(self.starts()), 1 + anew)
        self.assertEqual(len([entry for entry in self.asked() if isinstance(entry, dict) and "forget" in entry]), forgets)

    def test_a_setting_changed_beside_a_recording(self):
        async def change():
            main.state.prefs["replay_seconds"] = 120
        self.beside_a_recording(change, 1)

    def test_hdr_turned_on_beside_a_recording(self):
        async def change():
            main.state.capture_log.game_is_hdr()
        self.beside_a_recording(change, 1, hdr=True, wants=True)

    def test_another_screen_beside_a_recording(self):
        sizes, external = [(1280, 800)], [False]

        async def change():
            sizes.append((1920, 1080))
            external.append(True)
        self.beside_a_recording(change, 1, sizes=sizes, external=external)

    def test_sound_that_stops_beside_a_recording(self):
        async def change():
            await self.told("[error] sound: the device is gone")
        self.beside_a_recording(change, 1, error="audio_stopped")

    def test_another_game_beside_a_recording(self):
        """What was kept of the one before is let go of at once; one in SDR is not kept in HDR."""
        async def change():
            self.apps("769, 42")

        async def from_hdr():
            main.state.video_codec = "hdr10"
            self.apps("769, 43")
        for change, anew in ((change, 0), (from_hdr, 1)):
            with self.subTest(anew=anew):
                self.apps("769, 1091500")
                self.beside_a_recording(change, anew, forgets=1)
                os.remove(self.asked_file)

    def test_turned_off_and_on_beside_a_recording(self):
        """What there was meanwhile is not kept."""
        async def change():
            main.set_replay(False)
            self.assertEqual(main.replay_state(), "off")
            await self.until(lambda: main.state.keeping.get("away"))
            main.set_replay(True)
        self.beside_a_recording(change, 0, forgets=1)

    def test_what_begins_anew_makes_no_recording(self):
        """Found as the recording starts, before the replay's watch: a capture of its own."""
        async def scenario():
            await self.until(self.on)
            with unittest.mock.patch.object(main, "replay_over", never), \
                    unittest.mock.patch.object(main, "zerocopy_pw_cmd", main.zerocopy_pw_cmd):
                main.state.replay_wake.set()
                await asyncio.sleep(0.05)
                change()
                await main.start_recording()
                self.assertEqual((main.state.status, main.state.attached, main.state.keeping), ("recording", False, None))
                self.assertEqual(self.recorded(), [])
                await main.finish_recording()
            self.assertEqual((main.state.finished, main.state.error), (1, ""), main.state.error_detail)

        async def never():
            return None

        async def wants():
            return hdr[-1]

        def settings():
            main.state.prefs["fps"] = 30

        def asleep():
            main.state.slept_before -= 60

        def sound():
            main.state.audio_log.ended = True

        def turned_on():
            main.state.capture_log.game_is_hdr()
            hdr.append(True)

        def in_sdr():
            main.state.video_codec, main.state.forget_before = "hdr10", time.time()
        for change in (settings, asleep, sound, turned_on, in_sdr):
            hdr = [False]
            with self.subTest(change.__name__), unittest.mock.patch.multiple(
                    main, game_wants_hdr=wants, hdr_games=lambda: "hdr" if change is turned_on else "sdr"):
                self.run_replay(scenario)
            os.remove(self.asked_file)

    def test_a_game_that_ends_beside_its_recording(self):
        """The recording goes on, and nothing is kept of what is no game's."""
        async def scenario():
            await self.record()
            self.apps("769")
            await self.until(lambda: main.replay_state() == "waiting")
            self.assertFalse(main.save_replay())
            self.assertIsNotNone(main.state.keeping)
            await asyncio.sleep(1.2)
            back = time.time()
            self.apps("769, 42")
            await self.until(self.on)
            await self.until(lambda: "forget" in self.asked()[-1], 1)
            self.assertGreaterEqual(self.asked()[-1]["forget"], back)
            self.apps("769")
            await self.until(lambda: main.replay_state() == "waiting")
            self.assertEqual((main.state.status, self.asked().count("ended")), ("recording", 0))
            await main.finish_recording()
            await self.until(lambda: main.state.keeping is None)
            self.assertEqual((main.state.finished, main.state.error, main.replay_state()), (1, "", "waiting"))
        self.run_replay(scenario)
        self.assertEqual((len(self.starts()), self.asked()[-1]), (1, "ended"))

    def test_a_recording_that_ends_by_itself_ends_alone(self):
        """Its files met something, stopped by hand just after or not, or its drive was pulled out."""
        for gone, by_hand in ((False, False), (False, True), (True, False)):
            async def scenario():
                await self.record()
                if gone:
                    self.enterContext(unittest.mock.patch.object(main, "drive_gone", lambda folder: ".rec-" in folder))
                await self.told("[warning] zerocopy: recorded " + json.dumps(
                    {"folder": main.state.work_dir, "frames": 30, "seconds": 0.5, "error": "writing the video: No space left on device"}))
                if by_hand:
                    await self.until(lambda: main.state.capture_log.recordings[main.state.work_dir]["ended"], 0.5)
                    await main.finish_recording()
                await self.until(lambda: main.state.status == "idle")
                self.assertEqual(main.state.error, "drive_removed" if gone else "capture_stopped")
                if not gone:
                    self.assertEqual(main.log_reason(main.state.error_detail)["code"], "space")
                await asyncio.sleep(1.2)
                self.assertTrue(self.on())
            with self.subTest(gone=gone, by_hand=by_hand):
                self.run_replay(scenario)
                self.assertEqual((len(self.starts()), len(self.recordings())), (1, 1 + (by_hand or gone)))  # the last one's waits
                os.remove(self.asked_file)

    def test_a_recording_is_saved_as_it_ends_by_itself(self):
        """Before its files are ended, which takes a slow card long; not as the replay's capture says so of its own."""
        async def scenario():
            await self.record()
            await self.told("progress=end")
            await self.until(lambda: main.state.capture_log.over)
            await asyncio.sleep(1.2)
            self.assertEqual((main.state.status, len(self.recorded())), ("recording", 1))
            await self.told("[info] zerocopy: ending " + json.dumps({"folder": main.state.work_dir}))
            await self.until(lambda: main.state.status == "idle", 5)
            self.assertIsNone(self.recorded()[-1])
            self.assertEqual((main.state.error, main.state.finished), ("capture_stopped", 1), main.state.error_detail)
            self.assertTrue(self.on())
        self.run_replay(scenario)
        self.assertEqual((len(self.starts()), len(self.recordings())), (1, 1))

    def test_a_recording_that_does_not_start_on_it(self):
        """What its files meet is told, and the replay goes on; without an answer there
        is a new capture for it."""
        async def full():
            await self.until(self.on)
            open(self.asked_file + ".full", "w").close()
            await main.start_recording()
            self.assertEqual((main.state.status, main.state.error, main.state.attached), ("idle", "start_failed", False))
            self.assertEqual(main.log_reason(main.state.error_detail)["code"], "space")
            self.assertEqual([name for name in os.listdir(self.temp.name) if name.startswith(".rec")], [])
            await self.until(lambda: len(self.recorded()) == 2)
            self.assertIsNone(self.recorded()[1])  # its end too, or a replay of the game alone has all of the screen from here
            self.assertTrue(self.on())
            os.remove(self.asked_file + ".full")
            await asyncio.sleep(1.2)
            await self.record()  # another try
            await main.finish_recording()
            self.assertEqual((main.state.finished, len(self.starts())), (1, 1))

        async def silent():
            await self.until(self.on)
            open(self.asked_file + ".silent", "w").close()
            await main.start_recording()
            self.assertEqual((main.state.status, main.state.attached, main.state.keeping), ("recording", False, None))
            await main.finish_recording()
            self.assertEqual((main.state.finished, main.state.error), (1, ""), main.state.error_detail)
            os.remove(self.asked_file + ".silent")
            await self.until(self.on)
            self.assertEqual(len(self.starts()), 3)

        async def missing():
            await self.until(self.on)

            async def not_there():
                raise RuntimeError(main.OUTPUT_MISSING)
            with unittest.mock.patch.object(main, "save_folder", not_there):
                await main.start_recording()
            self.assertEqual((main.state.status, main.state.error), ("idle", "output_missing"))
            self.assertTrue(self.on())
            self.assertEqual(len(self.starts()), 1)
        for scenario in (full, silent, missing):
            with self.subTest(scenario.__name__), unittest.mock.patch.object(main, "ATTACH_SEC", 0.5):
                self.run_replay(scenario)
            os.remove(self.asked_file)

    def test_a_recording_is_saved_as_the_capture_of_both_ends(self):
        """Killed: the recording is saved first, and the replay begins anew, not turned off."""
        async def scenario():
            await self.record()
            main.state.video.kill()
            await self.until(lambda: main.state.finished == 1)
            self.assertEqual(main.state.error, "capture_stopped")
            await self.until(lambda: len(self.starts()) == 2 and self.on())
            self.assertTrue(main.state.replay_wanted)
        self.run_replay(scenario)
        self.assertEqual(len(self.recordings()), 1)

    def test_a_sleep_ends_a_recording_made_of_it(self):
        async def scenario():
            await self.record()
            main.state.slept_before -= 60
            await self.until(lambda: main.state.finished == 1)
            self.assertEqual(main.state.error, "slept")
            await self.until(lambda: len(self.starts()) == 2 and self.on())
        self.run_replay(scenario)

    def test_a_recordings_files_that_do_not_end(self):
        """Saved as they are, and the capture is begun anew."""
        async def scenario():
            await self.record()
            open(self.asked_file + ".silent", "w").close()
            await main.finish_recording()
            self.assertEqual((main.state.finished, main.state.error), (1, ""), main.state.error_detail)
            os.remove(self.asked_file + ".silent")
            await self.until(lambda: len(self.starts()) == 2 and self.on())
        with unittest.mock.patch.object(main, "DETACH_SEC", 0.3):
            self.run_replay(scenario)

    def test_a_recording_being_saved_holds_up_no_replay(self):
        """It ends with the game meanwhile, without what the recording is saved by; the
        plugin's end and what is to be recovered wait for that one."""
        async def step(command, timeout, name):
            saving.append(name)
            await asyncio.sleep(1)
            await save_step(command, timeout, name)
        save_step, saving = main.save_step, []

        async def scenario():
            await self.record()
            ending = asyncio.create_task(main.finish_recording())
            await self.until(lambda: saving)
            self.apps("769")
            await self.until(lambda: main.state.keeping is None, 1.5)
            self.assertEqual((main.state.status, main.state.finished), ("saving", 0))
            left = os.path.join(self.temp.name, ".rec-20260101-000000")
            shutil.copytree(self.clip, left)
            await asyncio.gather(main.recover_leftovers(), main.Plugin()._unload())
            self.assertTrue(ending.done())
            self.assertEqual((main.state.finished, main.state.error), (2, ""), main.state.error_detail)
            self.assertFalse(os.path.exists(left))
        with unittest.mock.patch.object(main, "save_step", step):
            self.run_replay(scenario)
        self.assertEqual([name.split("_", 2)[2] for name in self.recordings()], ["recovered.mp4", "pw.mp4"])

    def test_a_drive_filling_up_is_left_to_the_recording(self):
        """What is kept there goes, now and then; not where the recording is on another."""
        async def scenario():
            await self.record()
            room.append(main.REPLAY_ROOM_FOR_RECORDING - 1)
            main.state.keeping["since"] -= 100
            if together:
                await self.until(lambda: len(forgets()) == 2, 5)
                self.assertGreater(forgets()[1] - forgets()[0], 1.4)
            else:
                await asyncio.sleep(2.5)
                self.assertEqual(forgets(), [])
            self.assertEqual(time.monotonic() - main.state.keeping["since"] < 5, together)
            self.assertTrue(self.on())
            room.append(10 ** 11)
            # And once it cannot keep any more, there is nothing to be saved.
            await self.told("[warning] zerocopy: keeping the replay: No space left on device, the recording goes on")
            await self.until(lambda: main.replay_state() == "paused")
            self.assertFalse(main.save_replay())
            await main.finish_recording()
            self.assertEqual((main.state.finished, main.state.error), (1, ""), main.state.error_detail)

        def forgets():
            return [entry["forget"] for entry in self.asked() if isinstance(entry, dict) and "forget" in entry]
        for together in (True, False):
            room = [10 ** 11]
            with self.subTest(together=together), unittest.mock.patch.multiple(
                    main, ssd_room=lambda: room[-1], same_device=lambda path, folder: together, REPLAY_CLEAR_SEC=1.5):
                self.run_replay(scenario, replay_store="ssd")
            os.remove(self.asked_file)

    def test_a_recordings_microphone_beside_the_replay(self):
        """Turned on for both: the replay's clips have it in their own folders."""
        plugin, devices = main.Plugin(), ["mic"]

        async def source():
            return devices[0] if devices else ""

        async def scenario():
            await self.record()
            self.assertTrue((await plugin.set_mic(True))["prefs"]["mic"])
            self.assertTrue(main.snapshot()["mic_recorded"])
            await main.finish_recording()
            self.assertEqual(main.state.error, "")
            # On, without a device as the replay began: told at the next recording.
            devices.clear()
            main.state.prefs["replay_seconds"] = 120
            await self.until(lambda: len(self.starts()) == 2 and self.on())
            self.assertEqual(main.state.error, "mic_missing")
            main.state.error = ""
            await self.record()
            self.assertEqual(main.state.error, "mic_missing")
            await main.finish_recording()
        with unittest.mock.patch.object(main, "default_source", source):
            self.run_replay(scenario)
        self.assertEqual([entry["mic"] for entry in self.asked() if isinstance(entry, dict) and "mic" in entry], [["mic", "mic.mka"]])

    def test_a_recording_of_it_has_what_was_plugged_in_since(self):
        """A microphone is turned on in the replay's capture; without a sound output as
        that began, the recording is a capture of its own."""
        sources, sinks = [], []

        async def source():
            return sources[0] if sources else ""

        async def sink():
            return sinks[0] if sinks else ""

        async def scenario():
            await self.until(self.on)
            self.assertEqual(main.state.error, "mic_missing")
            sources.append("mic")
            await self.record()
            self.assertEqual((main.state.error, main.snapshot()["mic_recorded"]), ("", True))
            await main.finish_recording()
            self.assertEqual((main.state.error, len(self.starts())), ("", 1))
            sinks.append("sink")
            await main.start_recording()
            self.assertEqual((main.state.status, main.state.attached), ("recording", False), main.state.error_detail)
            self.assertEqual(len(self.starts()), 2)
            await main.finish_recording()
            # The replay's next capture has it, and is recorded from again.
            await self.until(lambda: len(self.starts()) == 3 and self.on())
            await self.record()
            await main.finish_recording()
        with unittest.mock.patch.multiple(main, default_source=source, default_sink=sink):
            self.run_replay(scenario, mic=True)
        self.assertEqual([entry["mic"] for entry in self.asked() if isinstance(entry, dict) and "mic" in entry], [["mic", "mic.mka"]])
        self.assertEqual(["sink.monitor" in start for start in self.starts()], [False, True, True])

    def test_a_microphone_turned_off_as_a_recording_looks_for_it_stays_off(self):
        looking, plugin = [], main.Plugin()

        async def source():
            if main.state.status == "recording":
                looking.append(True)
                await self.until(lambda: not main.state.prefs["mic"])
                return "mic"
            return ""

        async def scenario():
            await self.until(self.on)
            starting = asyncio.create_task(self.record())
            await self.until(lambda: looking)
            main.state.error = ""
            self.assertFalse((await plugin.set_mic(False))["prefs"]["mic"])
            await starting
            self.assertEqual((main.state.error, main.snapshot()["mic_recorded"]), ("", False))
            await main.finish_recording()
        with unittest.mock.patch.object(main, "default_source", source):
            self.run_replay(scenario, mic=True)
        self.assertEqual([entry["mic"] for entry in self.asked() if isinstance(entry, dict) and "mic" in entry], [None])

    def test_a_recording_made_of_it_has_the_colors_set_throughout(self):
        """"always", from its start to its end; as the replay has them before and after."""
        written = []

        async def change(props=None):
            return dict(props), {"prop": "0"}

        async def write(values):
            written.append(values["prop"])
            return True

        async def scenario():
            await self.until(self.on)
            colors = main.state.composite_colors = main.CompositeColors({"prop": "1"})
            await self.record()
            self.assertEqual(written, ["1"] if always else [])
            colors.want(True)
            colors.want(False)  # a menu comes and goes
            await colors.task
            self.assertEqual(written, ["1"] if always else [])
            colors.screen_changed({"prop": "2"})
            await colors.task
            self.assertEqual(written, ["1", "0", "2"] if always else [])
            await main.finish_recording()
            await colors.task
            self.assertEqual(written, ["1", "0", "2", "0"] if always else [])
        for always in (True, False):
            written.clear()
            with self.subTest(always=always), unittest.mock.patch.multiple(
                    main, original_color_change=change, write_panel=write):
                self.run_replay(scenario, original_colors="always" if always else "auto")

    def test_a_recordings_start_is_no_failure_of_it(self):
        """The watch wakes just as a recording ends the replay's capture, twice within the
        minute after which it would be turned off."""
        undo, over = main.undo_display, main.replay_over

        async def slow_undo():
            main.state.replay_wake.set()
            await asyncio.sleep(0.1)
            await undo()

        async def failing():
            result = await over()
            if result:
                raise AttributeError(result)
            return result

        async def scenario():
            for _ in range(2):
                await self.until(self.on)
                with unittest.mock.patch.object(main, "undo_display", slow_undo):
                    await self.record_apart()
                self.assertEqual(main.state.status, "recording", main.state.error_detail)
                await asyncio.sleep(0.3)
                self.assertEqual((main.state.replay_wanted, main.state.error), (True, ""), main.state.error_detail)
                await main.finish_recording()
            await self.until(self.on)
        for watch in (over, failing):
            with self.subTest(watch.__name__), unittest.mock.patch.object(main, "replay_over", watch):
                self.run_replay(scenario)

    def test_its_capture_is_of_no_recording(self):
        def of_recording():
            fresh = object.__new__(main.State)
            fresh.reset_recording()
            return {name: getattr(main.state, name) for name in vars(fresh)}, vars(fresh)

        async def scenario():
            await self.until(self.on)
            self.assertEqual(*of_recording())
            await self.record_apart()
            self.assertEqual(main.state.status, "recording", main.state.error_detail)
            self.assertTrue(main.state.work_dir)
            self.assertLess(main.snapshot()["elapsed"], 10)
            self.assertGreater(main.snapshot()["elapsed"], 0)
            self.assertIsNone(main.state.keeping)
            self.assertEqual(main.state.ended, 0)  # it would have the stop sound played
            await main.finish_recording()
            self.assertEqual(main.state.ended, 1)
            self.assertEqual(*of_recording())
            await self.until(self.on)
            self.assertEqual(*of_recording())
        self.run_replay(scenario)

    async def record_apart(self):
        """A recording that cannot be made of the replay's capture: with the other method."""
        with unittest.mock.patch.dict(main.state.prefs, method="kms"):
            await main.start_recording()

    def test_it_is_tried_again_once(self):
        async def scenario():
            await self.until(self.on)
            main.state.video.kill()
            await self.until(lambda: len(self.starts()) == 2 and self.on())
            self.assertEqual(main.state.error, "")
            open(self.asked_file + ".fails", "w").close()
            main.state.video.kill()
            await self.until(lambda: not main.state.replay_wanted)
            self.assertEqual(main.state.error, "replay_stopped")
            # Nor is it on again as the plugin loads.
            with open(main.PREFS_FILE) as file:
                self.assertFalse(json.load(file)["replay"])
            await self.until(main.state.replay_task.done)
            self.assertEqual(main.replay_state(), "off")
        self.run_replay(scenario)

    def test_one_that_cannot_start_is_turned_off(self):
        open(self.asked_file + ".fails", "w").close()

        async def scenario():
            await self.until(main.state.replay_task.done)
            self.assertEqual((main.replay_state(), main.state.error), ("off", "replay_stopped"))
            self.assertIn("nothing on the screen", main.state.error_detail)
        self.run_replay(scenario)
        self.assertEqual(len(self.starts()), 2)

    def test_not_through_ffmpeg(self):
        """Where only ffmpeg could record, it is turned off and nothing is started."""
        async def scenario():
            await self.until(main.state.replay_task.done)
            self.assertEqual((main.replay_state(), main.state.error), ("off", "replay_stopped"))
        for lacking in ("_zerocopy_ok", "_zerocopy_sound_ok"):
            with self.subTest(lacking), unittest.mock.patch.object(main, lacking, False), \
                    unittest.mock.patch.object(main, "spawn", side_effect=RuntimeError("started")) as spawn:
                self.run_replay(scenario)
                spawn.assert_not_called()

    def test_another_app_in_front_makes_it_no_sooner_once_more(self):
        """KMS may have nothing for a moment as another picture comes in front: tried again
        then, it would be recorded with PipeWire, or turned off."""
        tries, playing = [], main.zerocopy_pw_cmd

        def planes(output, _socket, _card, kbps, fps, _node, _hooks=(), _hdr=False, size=None):
            tries.append(time.monotonic())
            if tries[-1] - tries[0] < 1.6:
                return [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: nothing on the screen')"]
            return ["sh", "-c", 'echo frame=1 >&2; exec "$@"', "sh", *playing(output, *(size or (1280, 800)), kbps, fps, "")]

        async def scenario():
            main.state.prefs["method"] = "kms"
            await self.until(lambda: tries)
            await asyncio.sleep(0.6)
            for front in ("1091500, 769", "769, 1091500"):
                self.apps(front)
                await asyncio.sleep(0.1)
            await self.until(self.on)
            self.assertEqual((main.state.method, len(tries), main.state.error), ("kms", 2, ""))
            # Turned off, it does not wait for that.
            await main.stop_replay()
        with unittest.mock.patch.multiple(main, zerocopy_planes_cmd=planes, REPLAY_RETRY_SEC=1.8):
            self.run_replay(scenario)

    def test_turned_off_it_is_not_waited_for_to_be_tried_again(self):
        async def scenario():
            open(self.asked_file + ".fails", "w").close()
            await self.until(lambda: os.path.exists(self.asked_file))
            await asyncio.sleep(0.6)
            begun = time.monotonic()
            await main.stop_replay()
            self.assertLess(time.monotonic() - begun, 1)
            self.assertEqual(len(self.starts()), 1)
        with unittest.mock.patch.object(main, "REPLAY_RETRY_SEC", 20):
            self.run_replay(scenario)

    def test_a_change_of_the_settings_begins_it_anew(self):
        async def scenario():
            await self.until(self.on)
            main.state.prefs["replay_seconds"] = 120
            await self.until(lambda: len(self.starts()) == 2 and self.on())
            main.state.prefs["video_codec"] = "hevc"
            await self.until(lambda: len(self.starts()) == 3 and self.on())
            main.state.prefs["sounds"] = {}  # not one of its
            main.state.prefs["mic_mode"] = "separate"
            await asyncio.sleep(1.5)
            self.assertEqual(main.state.error, "")
        with unittest.mock.patch.object(main, "_hevc_ok", True):
            self.run_replay(scenario)
        self.assertEqual([start[-3] for start in self.starts()], ["30", "120", "120"])
        # Codec and bitrate; the room for it is taken by the same (choose_keeping).
        self.assertEqual([(start[start.index("--video-codec") + 1], start[2]) for start in self.starts()],
                         [("h264", "7500"), ("h264", "7500"), ("hevc", "6000")])

    def test_a_game_that_turns_hdr_on_begins_it_anew(self):
        """Where HDR is kept as such, once the game's property says so too."""
        prop, kept = ["0"], ["sdr"]

        async def read(name):
            return prop[0] if name == main.HDR_APP_PROP else "0"

        async def scenario():
            await self.until(self.on)
            main.state.capture_log.game_is_hdr()
            await asyncio.sleep(1.3)
            kept[0] = "hdr"
            await asyncio.sleep(1.3)
            self.assertEqual(len(self.starts()), 1)
            prop[0] = "1"
            await self.until(lambda: len(self.starts()) == 2 and self.on())
            await asyncio.sleep(1.3)
            self.assertEqual((len(self.starts()), main.state.error), (2, ""))
        with unittest.mock.patch.multiple(main, read_root_prop=read, hdr_games=lambda: kept[0]):
            self.run_replay(scenario)

    def test_the_microphone_is_turned_on_and_off_in_it(self):
        """What is kept stays, and the next one begins as it was left."""
        plugin, devices = main.Plugin(), []

        async def source():
            return devices[0] if devices else ""

        async def scenario():
            await self.until(lambda: main.state.lock.locked())
            devices.append("mic")
            # Asked for while it starts: turned on once it has.
            self.assertEqual(main.replay_state(), "starting")
            self.assertTrue((await plugin.set_mic(True))["prefs"]["mic"])
            self.assertTrue(self.on())
            self.assertTrue(main.snapshot()["mic_switchable"])
            self.assertFalse((await plugin.set_mic(False))["prefs"]["mic"])
            devices.clear()
            self.assertFalse((await plugin.set_mic(True))["prefs"]["mic"])
            self.assertEqual(main.state.error, "mic_missing")
            main.state.error = ""
            devices.append("other")
            self.assertTrue((await plugin.set_mic(True))["prefs"]["mic"])
            await asyncio.sleep(1.5)
            self.assertEqual(len(self.starts()), 1)
            main.state.prefs["replay_seconds"] = 120
            await self.until(lambda: len(self.starts()) == 2 and self.on())
            self.assertEqual(main.state.error, "")
        with unittest.mock.patch.object(main, "default_source", source):
            self.run_replay(scenario)
        self.assertEqual([entry["mic"] for entry in self.asked() if isinstance(entry, dict)],
                         [["mic", "mic.mka"], None, ["other", "mic.mka"]])
        first, second = self.starts()
        self.assertNotIn("--mic", first)
        self.assertEqual(second[second.index("--mic") + 1:][:2], ["other", "mic.mka"])

    def test_a_sleep_begins_it_anew(self):
        async def scenario():
            await self.until(self.on)
            main.state.slept_before -= 60
            self.assertFalse(main.save_replay())
            await self.until(lambda: len(self.starts()) == 2 and self.on())
            self.assertEqual(main.state.error, "")
        self.run_replay(scenario)

    async def fail_it(self, why):
        """The running capture ends by itself, saying why."""
        await self.until(self.on)
        video = main.state.video
        await main.ask_zerocopy(video, fail=why)
        await self.until(lambda: main.state.video is not video)

    def test_what_a_sleep_ends_is_no_failure(self):
        """The screen goes dark while the kernel still writes to a card (9 s and more), so
        the capture has ended by itself before the sleep; the watch hears of both at once,
        or of the sleep while it waits to try again. Twice within a minute."""
        end_replay, slept, beside = main.end_replay, [0], [True]

        async def ending(error=""):
            await end_replay(error)
            if error and beside[0]:
                slept[0] += 20

        async def scenario():
            for why in ("the screen has had no picture for a second", "the PipeWire stream ended"):
                for beside[0] in (True, True, False, False):
                    await self.fail_it(why)
                    if not beside[0]:
                        slept[0] += 20
            await self.until(self.on)
            self.assertEqual((main.state.replay_wanted, main.state.error), (True, ""), main.state.error_detail)
        asleep = main.time_asleep
        with unittest.mock.patch.object(main, "end_replay", ending), \
                unittest.mock.patch.object(main, "time_asleep", lambda: asleep() + slept[0]):
            self.run_replay(scenario)

    def test_a_dark_screen_is_waited_for(self):
        """Once it was recorded, or after a sleep, for as long as nothing is on it; not said
        in the log each time."""
        asleep, slept = main.time_asleep, [0]

        async def scenario():
            await self.until(self.on)
            open(self.asked_file + ".fails", "w").close()  # nothing on the screen
            if ends == "dark":
                await self.fail_it("the screen has had no picture for a second")
            else:
                slept[0] += 20
            before = len(self.starts())
            await self.until(lambda: len(self.starts()) >= before + 4)
            self.assertEqual((main.state.replay_wanted, main.state.error), (True, ""), main.state.error_detail)
            os.remove(self.asked_file + ".fails")
            await self.until(self.on)
            if ends == "dark":  # the screen is not, as it starts each time: a failure like others
                await self.fail_it("the screen has had no picture for a second")
                await self.until(lambda: not main.state.replay_wanted)
                self.assertEqual(main.state.error, "replay_stopped")
        for ends in ("dark", "asleep"):
            with self.subTest(ends), self.assertLogs(main.log, "WARNING") as logged, \
                    unittest.mock.patch.object(main, "time_asleep", lambda: asleep() + slept[0]):
                main.log.warning("at least one")
                self.run_replay(scenario)
            self.assertLessEqual(len([line for line in logged.output if "did not start" in line]), ends == "asleep")

    def test_only_a_dark_screen_is_waited_for(self):
        """Not what does not start after it ended otherwise, nor long after a sleep."""
        asleep, slept = main.time_asleep, [0]

        async def scenario():
            await self.until(self.on)
            if ends == "after a sleep":
                slept[0] += 20
                await self.until(lambda: len(self.starts()) == 2 and self.on())
                await asyncio.sleep(1.2)  # looked at once more
            open(self.asked_file + ".fails", "w").close()
            if ends == "killed":
                main.state.video.kill()
            else:
                main.state.prefs["fps"] = 30
            await self.until(lambda: not main.state.replay_wanted)
            self.assertEqual(main.state.error, "replay_stopped")
        for ends in ("killed", "after a sleep"):
            with self.subTest(ends), unittest.mock.patch.object(main, "time_asleep", lambda: asleep() + slept[0]):
                self.run_replay(scenario)
            os.remove(self.asked_file + ".fails")
            os.remove(self.asked_file)

    def test_what_kms_cannot_record_is_kept_with_pipewire(self):
        """At once for what will not pass; a dark screen is looked at again first, and as long as
        it is waited for, or PipeWire would go on once it is lit."""
        def planes(output, _socket_fd, _card, kbps, _fps, _render_node, _hooks, _hdr, size=None):
            tries.append(why[0])
            if why[0]:
                return [sys.executable, "-c", f"import sys; sys.exit('[error] zerocopy: {why[0]}')"]
            return ["sh", "-c", 'echo frame=1 >&2; exec "$@"', "sh", *main.zerocopy_pw_cmd(output, *(size or (1280, 800)), kbps, 60, "")]
        dark = "nothing on the screen"

        async def scenario():
            main.state.prefs["method"] = "kms"
            await self.until(self.on)
            self.assertEqual((main.state.method, main.state.chosen_method, main.state.error), (made, "kms", ""))
            self.assertEqual(tries, tried)
            if made == "pw":
                self.assertEqual(self.composite, [False] * len(tried))
                self.assertFalse(os.path.exists(main.RESTORE_FILE))
                return
            why[0] = dark
            await self.fail_it("the screen has had no picture for a second")
            await self.until(lambda: len(tries) >= 5)
            self.assertTrue(main.state.replay_wanted)
            why[0] = ""
            await self.until(self.on)
            self.assertEqual(main.state.method, "kms")
        for first, made, tried in (("a buffer of another kind (NV12)", "pw", 1), (dark, "pw", 2), ("", "kms", 1)):
            why, tries, tried = [first], [], [first] * tried
            self.composite.clear()
            with self.subTest(first), unittest.mock.patch.object(main, "zerocopy_planes_cmd", planes):
                self.run_replay(scenario)

    def replay_of_planes(self, scenario, before=lambda: None, fails=False, **prefs):
        """run_replay with KMS, FAKE_REPLAY in place of zerocopy.py on the planes. before: called as it is to start."""
        def planes(output, _socket_fd, _card, kbps, _fps, _render_node, _hooks, _hdr, size=None):
            before()
            if fails:
                return [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: a buffer of another kind (NV12)')"]
            return ["sh", "-c", 'echo frame=1 >&2; exec "$@"', "sh", *main.zerocopy_pw_cmd(output, *(size or (1280, 800)), kbps, 60, "")]

        async def kms():
            main.state.prefs["method"] = "kms"
            await scenario()
        with unittest.mock.patch.object(main, "zerocopy_planes_cmd", planes):
            self.run_replay(kms, **prefs)

    def views(self):
        """What the captures were told to show, the first as they were started."""
        told = [[entry[entry.index("--view") + 1]] if "--view" in entry else [None] for entry in self.starts()]
        return [view for each in told for view in each] + [entry["view"] for entry in self.asked() if isinstance(entry, dict) and "view" in entry]

    def test_the_game_alone(self):
        """Begun once the game is in front, and told at once of what is there in its place."""
        async def scenario():
            await self.until(lambda: main.state.game)
            await asyncio.sleep(0.3)
            view = main.replay_view()
            self.assertEqual((view["state"], view["behind"], os.path.exists(self.asked_file)), ("waiting", True, False))
            self.apps("769, 1091500")
            await self.until(self.on)
            view = main.replay_view()
            self.assertEqual((self.views(), view["behind"]), (["game"], False))
            seen = ["game"]
            for apps, told in (("1091500, 769", "hold"), ("769, 1091500", "game"), ("769, 1091500, 42", "game"), ("1091500, 42, 769", "hold")):
                self.apps(apps)
                seen.append(told)
                await self.until(lambda: self.views() == seen, 3)
            plugin = main.Plugin()
            # Off and on again, under Steam and under the game.
            await plugin.set_replay_game_only(False)
            self.apps("769, 1091500, 42")
            await self.until(lambda: main.state.shown_game == 42)
            await plugin.set_replay_game_only(True)
            await plugin.set_replay_game_only(True)
            await self.until(lambda: self.views() == [*seen, "all", "game"], 3)
            await asyncio.sleep(0.2)
            self.assertEqual((len(self.starts()), self.on(), main.state.error), (1, True, ""))
        self.apps("1091500, 769")
        self.replay_of_planes(scenario, replay_game_only=True)

    def test_the_game_leaves_as_the_replay_starts(self):
        async def scenario():
            await self.until(lambda: os.path.exists(self.asked_file) and len(self.views()) == 2)
            self.assertEqual(self.views(), ["game", "hold"])

        def leaves():
            main.set_shown_game(None)
        self.replay_of_planes(scenario, before=leaves, replay_game_only=True)

    def test_all_of_the_screen_unless_it_is_wanted(self):
        async def scenario():
            await self.until(self.on)
            self.apps("769, 1091500")
            await self.until(lambda: main.state.shown_game == 1091500)
            self.apps("1091500, 769")
            await self.until(lambda: main.state.shown_game is None)
            await asyncio.sleep(0.1)
            self.assertEqual(self.views(), ["all"])
        self.apps("1091500, 769")  # nor does it wait for the game
        self.replay_of_planes(scenario)

    def test_the_game_alone_with_pipewire(self):
        """By its number, which stays while Steam is in front."""
        async def scenario():
            await self.until(lambda: main.state.game)
            await asyncio.sleep(0.3)
            view = main.replay_view()
            self.assertEqual((view["state"], view["behind"], os.path.exists(self.asked_file)), ("waiting", True, False))
            self.apps("769, 1091500")
            await self.until(self.on)
            seen = ["1091500"]
            plugin = main.Plugin()
            for apps, shown, told in (("1091500, 769", None, []), ("769, 1091500", 1091500, []), ("769, 1091500, 42", 42, [42]), ("1091500, 42, 769", None, []),
                                      ("1091500, 769", None, []), ("769, 1091500", 1091500, [1091500]), ("1091500, 769", None, [])):
                self.apps(apps)
                await self.until(lambda: main.state.shown_game == shown and main.state.games == {int(app) for app in apps.split(", ")} - {769})
                await asyncio.sleep(0.05)
                seen += told
                self.assertEqual(self.views(), seen, apps)
            await plugin.set_replay_game_only(False)
            await plugin.set_replay_game_only(True)  # with Steam in front
            seen += ["all", 1091500]
            await self.until(lambda: self.views() == seen, 3)
            # The other one of two is closed: none is known until the first is in front again.
            self.apps("1091500, 769, 42")
            await self.until(lambda: main.state.front_game == 42)
            self.apps("1091500, 769")
            await self.until(lambda: main.state.front_game is None and main.state.shown_game is None)
            await plugin.set_replay_game_only(True)
            await asyncio.sleep(0.05)
            seen += [42]
            self.assertEqual(self.views(), seen)
            self.apps("769, 1091500")
            seen += [1091500]
            await self.until(lambda: self.views() == seen, 3)
            self.assertEqual((len(self.starts()), self.on(), main.state.error, main.state.method), (1, True, "", "pw"))
        self.apps("1091500, 769")
        self.run_replay(scenario, replay_game_only=True)

    def test_the_game_alone_with_pipewire_in_place_of_kms(self):
        async def scenario():
            await self.until(self.on)
            self.assertEqual((main.state.method, main.state.chosen_method, self.views()), ("pw", "kms", ["1091500"]))
            self.apps("1091500, 769")
            await self.until(lambda: main.state.shown_game is None)
            await main.Plugin().set_replay_game_only(False)
            await self.until(lambda: self.views() == ["1091500", "all"], 3)
        self.replay_of_planes(scenario, fails=True, replay_game_only=True)

    def test_a_stream_that_is_taken_is_not_joined(self):
        """KMS keeps the replay in place of PipeWire. Of the game alone it waits for that to be in front, as chosen KMS does."""
        dump = os.path.join(self.temp.name, "dump")

        def says(form):
            pathlib.Path(dump).write_text(DUMP % form)

        def planes(output, _socket_fd, _card, kbps, _fps, _render_node, _hooks, _hdr, size=None):
            if fails:
                return [sys.executable, "-c", "import sys; sys.exit('[error] zerocopy: a buffer of another kind (NV12)')"]
            return ["sh", "-c", 'echo frame=1 >&2; exec "$@"', "sh", *main.zerocopy_pw_cmd(output, *(size or (1280, 800)), kbps, 60, "")]

        async def kept():
            await self.until(self.on)
            self.assertEqual((main.state.method, self.views()), ("pw", ["1091500"]))
            self.apps("1091500, 769")
            await self.until(lambda: main.state.shown_game is None)
            says('{"format": "NV12"}')
            await self.fail_it("the PipeWire stream ended")
            await self.until(lambda: main.state.stream_taken)
            await asyncio.sleep(0.2)
            view = main.replay_view()
            self.assertEqual((view["state"], view["behind"], len(self.starts())), ("waiting", True, 1))
            self.apps("769, 1091500")
            await self.until(self.on)
            self.assertEqual((main.state.method, main.state.chosen_method, self.views(), main.state.error), ("kms", "pw", ["1091500", "game"], ""))
            # Anew once the other has ended: as chosen again.
            says("")
            await self.fail_it("the screen has had no picture for a second")
            await self.until(lambda: self.on() and main.state.method == "pw")
            self.assertEqual((main.state.stream_taken, self.views()[-1]), (False, "1091500"))

        async def neither():
            await self.until(lambda: not main.state.replay_wanted)
            self.assertEqual((main.state.error, main.state.error_detail), ("replay_stopped", main.STREAM_TAKEN_LINE))
        with unittest.mock.patch.multiple(main, STREAM_DUMP=["cat", dump], zerocopy_planes_cmd=planes):
            says("")
            self.apps("769, 1091500")
            with unittest.mock.patch.object(main, "REPLAY_STEADY_SEC", 0):
                fails = False
                self.run_replay(kept, replay_game_only=True)
            says('{"format": "NV12"}')
            fails = True
            self.run_replay(neither)

    def test_kms_in_place_of_pipewire_has_the_room_it_takes(self):
        """It may keep a game in HDR, at a higher bit rate, which PipeWire does not: where the
        replay is kept, its limit and what the panel tells are of that."""
        def planes(output, _socket_fd, _card, kbps, _fps, _render_node, _hooks, _hdr, size=None):
            return ["sh", "-c", 'echo frame=1 >&2; exec "$@"', "sh", *main.zerocopy_pw_cmd(output, *(size or (1280, 800)), kbps, 60, "")]
        gb, needs = 10 ** 9, {"pw": 300 * (12000 + 160) * 125, "kms": 300 * (15000 + 160) * 125}
        prefs = {"replay_seconds": 300, "hdr_games": "hdr", "quality": "preset_ultra"}

        def kept(method, place):
            async def scenario():
                await self.until(self.on)
                keeping, view = main.state.keeping, main.replay_view()
                self.assertEqual((main.state.method, keeping["method"], keeping["place"]), (method, method, place))
                self.assertEqual((keeping["need"], view["bytes"]), (needs[method], needs[method]))
                if main.state.prefs["replay_store"] == "auto":
                    self.assertEqual(view["auto_place"], place)
                self.assertEqual(keeping["bytes"], main.replay_limit(place, needs[method]))
            return scenario

        async def no_room():
            await self.until(lambda: not main.state.replay_wanted)
            self.assertEqual((main.state.error, main.log_reason(main.state.error_detail)["code"]), ("replay_stopped", "space"))
        for form, method in (("", "pw"), ('{"format": "NV12"}', "kms")):
            with self.subTest(method), unittest.mock.patch.multiple(
                    main, STREAM_DUMP=["echo", DUMP % form], zerocopy_planes_cmd=planes, _hdr10_ok=True, _hevc_ok=True,
                    memory_available=lambda: 4 * gb, ssd_room=lambda: 50 * gb, REPLAY_MEMORY_GOOD=500 * 10 ** 6):
                self.run_replay(kept(method, "memory" if method == "pw" else "ssd"), **prefs)
                # Room enough on the SSD for what PipeWire takes, and no more.
                with unittest.mock.patch.object(main, "ssd_room", lambda: main.replay_room(needs["pw"])):
                    self.run_replay(kept("pw", "ssd") if method == "pw" else no_room, replay_store="ssd", **prefs)

    def test_a_sleep_without_a_game_excuses_nothing_later(self):
        asleep, slept = main.time_asleep, [0]

        async def scenario():
            await self.until(self.on)
            self.apps("769")
            await self.until(lambda: main.replay_state() == "waiting" and not main.state.keeping)
            slept[0] += 20
            open(self.asked_file + ".fails", "w").close()
            self.apps("769, 42")
            await self.until(lambda: not main.state.replay_wanted)
            self.assertEqual(main.state.error, "replay_stopped")
            self.assertEqual(len(self.starts()), 3)
        with unittest.mock.patch.object(main, "time_asleep", lambda: asleep() + slept[0]):
            self.run_replay(scenario)

    def test_another_game_goes_on_without_the_one_before(self):
        """Closed and another one started before it counts as gone, or the other one of two:
        what is kept is let go of up to when it was in front last, and the capture goes on."""
        async def scenario():
            main.state.forget_before = time.time()  # from before it starts: nothing is kept yet
            await self.until(self.on)
            self.apps("769")
            await asyncio.sleep(0.1)
            self.apps("769, 1091500")  # the same one: a launcher's game
            await asyncio.sleep(1.2)
            self.assertEqual(forgets(), [])
            self.apps("769")
            await asyncio.sleep(0.1)
            began = time.time()
            main.state.keeping["since"] -= 100
            self.apps("769, 42")
            await self.until(lambda: len(forgets()) == 1, 1)
            self.assertTrue(began <= forgets()[0] <= time.time())
            self.assertLess(time.monotonic() - main.state.keeping["since"], 1)
            self.apps("769, 42, 43")
            await asyncio.sleep(0.5)
            switched = time.time()
            await asyncio.sleep(0.7)
            self.assertEqual(len(forgets()), 1)
            self.apps("769, 43")
            await self.until(lambda: len(forgets()) == 2, 1)
            self.assertLess(forgets()[1], switched)
            self.assertTrue(self.on())

        def forgets():
            return [entry["forget"] for entry in self.asked() if isinstance(entry, dict) and "forget" in entry]
        self.run_replay(scenario)
        self.assertEqual(len(self.starts()), 1)

    def test_another_game_after_one_in_hdr_begins_it_anew(self):
        """Kept in HDR, it would have a game in SDR in HDR; one in HDR goes on."""
        async def scenario():
            await self.until(self.on)
            main.state.video_codec = "hdr10"
            self.apps("769, 42")
            await self.until(lambda: any(isinstance(entry, dict) for entry in self.asked()))
            self.assertEqual(len(self.starts()), 1)
            hdr.clear()
            self.apps("769, 43")
            await self.until(lambda: len(self.starts()) == 2 and self.on())
            self.assertIsNone(main.state.forget_before)
        hdr = [1]

        async def wants():
            return bool(hdr)
        with unittest.mock.patch.object(main, "game_wants_hdr", wants):
            self.run_replay(scenario)

    def test_another_screens_size_begins_it_anew(self):
        sizes = [(1280, 800)]

        async def size():
            return sizes[-1]

        async def scenario():
            await self.until(self.on)
            with unittest.mock.patch.object(main, "external_display", lambda: True):
                await asyncio.sleep(1.5)
                self.assertEqual(len(self.starts()), 1)  # another one of the same size
            sizes.append((1920, 1080))
            await self.until(lambda: len(self.starts()) == 2 and self.on())
        with unittest.mock.patch.object(main, "display_size", size):
            self.run_replay(scenario)
        self.assertEqual([start[1] for start in self.starts()], ["1280x800", "1920x1080"])

    def test_little_memory_moves_it_to_the_ssd(self):
        async def scenario():
            await self.until(self.on)
            with unittest.mock.patch.object(main, "memory_available", lambda: 10 ** 9 - 1):
                await asyncio.sleep(2.5)
            self.assertTrue(self.on())
        for store, asked in (("auto", 1), ("memory", 0)):
            with self.subTest(store):
                self.run_replay(scenario, replay_store=store)
                moves = [entry for entry in self.asked() if isinstance(entry, dict)]
                self.assertEqual(moves, [{"keep": main.REPLAY_DIR, "bytes": 2 * main.replay_need((1280, 800))}] * asked)
                self.assertEqual(len(self.starts()), 1)
                os.remove(self.asked_file)

    def test_a_clip_waits_for_the_save_folder(self):
        folder = os.path.join(self.temp.name, "card", "clips")
        os.makedirs(folder)

        async def not_there(_):
            return False

        async def scenario():
            await self.until(self.on)
            os.rename(folder, folder + "-out")
            main.save_replay()
            await self.until(lambda: not main.state.replay_saves)
            self.assertEqual((main.state.error, main.state.finished, main.state.output_present), ("replay_waits", 0, False))
            waiting = main.leftover_captures()
            self.assertEqual([entry["status"] for entry in waiting], ["waiting"])
            self.assertTrue(waiting[0]["name"].endswith("_replay_recovered.mp4"))
            await main.recover_leftovers()  # not before it is back
            self.assertEqual((main.state.finished, main.state.error, main.state.recover_failed), (0, "replay_waits", set()))
            os.rename(folder + "-out", folder)
            main.notice_save_folder_back()
            await self.until(lambda: main.state.finished == 1)
            self.assertTrue(self.on())
            self.assertEqual(main.leftover_captures(), [])
        with unittest.mock.patch.multiple(main, mount_save_folder=not_there, MEDIA_ROOTS=(self.temp.name + "/card",)):
            self.run_replay(scenario, output_dir=folder)
        names = os.listdir(folder)
        self.assertEqual(len(names), 1)
        self.assertRegex(names[0], r"^Recording_\d{8}-\d{6}_replay_recovered\.mp4$")
        self.assertEqual(os.listdir(main.REPLAY_DIR), [])

    def test_a_long_clip_is_waited_for_as_it_ends(self):
        """The game ends while a clip is written, which takes longer than a capture's end."""
        async def scenario():
            await self.until(self.on)
            self.assertTrue(main.save_replay())
            await self.until(lambda: len(self.asked()) == 2)
            self.apps("769")
            await self.until(lambda: main.replay_state() == "waiting")
            await self.until(lambda: not main.state.replay_saves)
            self.assertEqual((main.state.finished, main.state.error), (1, ""), main.state.error_detail)
        with unittest.mock.patch.multiple(main, STOP_TIMEOUT_SEC=0.05, GAME_GONE_SEC=0):
            self.run_replay(scenario)

    def test_a_clip_still_being_written_is_not_taken(self):
        """The plugin was killed, and the capture it left writes on: what is there is no whole
        clip yet, or none at all."""
        clips = [os.path.join(main.REPLAY_DIR, f".rec-20300101-00000{n}_replay") for n in range(3)]
        for clip in clips:
            os.mkdir(clip)
        with open(os.path.join(self.clip, "video.mkv"), "rb") as file:
            video = file.read()
        for clip in (clips[0], clips[2]):
            with open(os.path.join(clip, "video.mkv"), "wb") as file:
                file.write(video[:len(video) // 2] if clip == clips[0] else video)
        writers = [os.open(clip, os.O_RDONLY) for clip in clips[:2]]  # the second is yet to be begun
        for fd in writers:
            fcntl.flock(fd, fcntl.LOCK_SH)

        async def scenario():
            main.state = main.State()
            self.assertEqual([main.being_written(clip) for clip in (*clips, "/nowhere")], [True, True, False, False])
            await main.recover_leftovers()
            await main.recover_leftovers()  # asked for again meanwhile, as by the list
            self.assertEqual((main.state.finished, sorted(os.listdir(main.REPLAY_DIR))),
                             (1, [os.path.basename(clip) for clip in clips[:2]]))
            self.assertTrue(main.clips_wait())
            self.assertEqual([entry["status"] for entry in main.leftover_captures()], ["recovering"])
            for clip in clips[:2]:
                shutil.copy(os.path.join(self.clip, "video.mkv"), clip)
            os.close(writers.pop(0))
            await asyncio.sleep(0.1)
            self.assertEqual(main.state.finished, 1)
            os.close(writers.pop(0))
            await self.until(lambda: main.state.finished == 3 and main.state.status == "idle")
            self.assertEqual((os.listdir(main.REPLAY_DIR), main.state.clips_awaited), ([], None))
        with unittest.mock.patch.object(main, "CLIP_LOOK_SEC", 0.02):
            asyncio.run(scenario())
        for name in self.recordings():
            frames = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries", "stream=nb_read_packets",
                                     "-of", "csv=p=0", os.path.join(self.temp.name, name)], capture_output=True, text=True).stdout
            self.assertEqual(frames.strip(), "60", name)

    def test_a_recording_still_being_written_is_not_taken(self):
        """As a clip; one being made now is not waited for."""
        left = os.path.join(self.temp.name, ".rec-20300101-000000")
        os.mkdir(left)
        with open(os.path.join(self.clip, "video.mkv"), "rb") as whole, open(os.path.join(left, "video.mkv"), "wb") as file:
            file.write(whole.read(5000))
        writer = os.open(left, os.O_RDONLY)
        fcntl.flock(writer, fcntl.LOCK_SH)

        async def scenario():
            main.state = main.State()
            main.state.status = "recording"
            await main.recover_leftovers()
            self.assertIsNone(main.state.clips_awaited)
            main.state.status = "idle"
            await main.recover_leftovers()
            self.assertEqual((main.state.finished, os.path.isdir(left)), (0, True))
            shutil.copy(os.path.join(self.clip, "video.mkv"), left)
            os.close(writer)
            await self.until(lambda: main.state.finished == 1 and main.state.status == "idle")
            self.assertFalse(os.path.exists(left))
        with unittest.mock.patch.object(main, "CLIP_LOOK_SEC", 0.02):
            asyncio.run(scenario())
        self.assertEqual(self.recordings(), ["Recording_20300101-000000_recovered.mp4"])

    def test_a_clip_too_large_for_fat32(self):
        """It goes to the default folder, and that is told; so does one that had to wait."""
        card, inside = os.path.join(self.temp.name, "card"), os.path.join(self.temp.name, "inside")
        os.mkdir(card)
        size = [0]

        async def scenario():
            await self.until(self.on)
            for main.FAT_FILE_LIMIT, folder, error in ((10 ** 9, card, ""), (1000, inside, "replay_elsewhere")):
                main.state.replay_pressed = 0.0
                size[0] += 1
                with unittest.mock.patch.object(main.time, "strftime", lambda *_: f"20300101-00000{size[0]}"):
                    self.assertTrue(main.save_replay())
                await self.until(lambda: not main.state.replay_saves)
                self.assertEqual((main.state.error, main.state.error_detail), (error, error and inside))
                self.assertEqual((main.state.finished, main.state.replays_saved), (size[0], size[0]))
                self.assertEqual(main.state.last_file, os.path.join(folder, f"Recording_20300101-00000{size[0]}_pw_replay.mp4"))
                self.assertTrue(os.path.isfile(main.state.last_file))
            left = os.path.join(main.REPLAY_DIR, ".rec-20300101-000009_replay")
            shutil.copytree(self.clip, left)
            main.state.error = ""
            await main.recover_leftovers()
            self.assertEqual((main.state.error, main.state.last_file),
                             ("replay_elsewhere", os.path.join(inside, "Recording_20300101-000009_replay_recovered.mp4")))
        with unittest.mock.patch.multiple(main, OUTPUT_DIR=inside, on_fat=lambda folder: folder == card,
                                          FAT_FILE_LIMIT=main.FAT_FILE_LIMIT), RootWatch(self.temp.name) as watch:
            self.run_replay(scenario, output_dir=card)
        self.assertEqual((watch.writes, watch.root_commands), ([], []))
        self.assertEqual((len(os.listdir(card)), len(os.listdir(inside)), os.listdir(main.REPLAY_DIR)), (1, 2, []))

    def test_a_recording_too_large_for_fat32(self):
        """Its MP4 is made in the default folder, not beside a capture that filled the card's one file;
        recovered as well. That and why it ended are told."""
        card, inside = os.path.join(self.temp.name, "card"), os.path.join(self.temp.name, "inside")
        os.mkdir(card)
        commands, synced = [], []
        full = ("capture_stopped", "zerocopy: writing the video: File too large")
        saving, running = main.save_step, main.run_user

        async def save_step(command, timeout, name):
            commands.append(command)
            await saving(command, timeout, name)

        async def run_user(command, *args, **kwargs):
            if command[0] == "sync":
                synced.append((command[-1], sorted(os.listdir(card))))
            return await running(command, *args, **kwargs)

        async def save(stamp, error=("", ""), **patches):
            """(error, its detail, the folder it was saved in, what is left on the card)."""
            main.state = main.State()
            main.state.prefs["output_dir"], main.state.work_dir = card, os.path.join(card, f".rec-{stamp}")
            shutil.copytree(self.clip, main.state.work_dir)
            commands.clear(), synced.clear()
            with unittest.mock.patch.multiple(main, **{"SAVE_PART": main.SAVE_PART, **patches}), \
                    unittest.mock.patch.object(main.time, "strftime", lambda *_: stamp), RootWatch(self.temp.name) as watch:
                await main.save_recording(*error, None, "kms")
            self.assertEqual((watch.writes, watch.root_commands), ([], []))
            return main.state.error, main.state.error_detail, os.path.dirname(main.state.last_file), sorted(os.listdir(card))

        async def scenario():
            # Told as ended by the limit only where that is what ended it.
            for stamp, ended, told in (("20300101-000001", full, "file_limit"), ("20300101-000002", ("", ""), "saved_elsewhere"),
                                       ("20300101-000003", ("slept", ""), "saved_elsewhere"), ("20300101-000009", ("capture_stopped", "gone"), "capture_stopped"),
                                       ("20300101-000010", ("capture_stopped", ""), "capture_stopped")):
                error, detail, folder, left = await save(stamp, ended)
                self.assertEqual((error, folder, left), (told, inside, []), stamp)
                self.assertEqual(detail, f"gone, {inside}" if ended[1] == "gone" else inside)
                self.assertFalse([part for command in commands for part in command[-2:] if part.startswith(card)], commands)
                self.assertEqual(synced, [(card, [])])  # that the capture is gone, on the card itself
                self.assertEqual(main.state.finished, 1)
            # Left by a version that could not save it.
            left = os.path.join(card, ".rec-20300101-000004")
            shutil.copytree(self.clip, left)
            with RootWatch(self.temp.name) as watch:
                await main.recover_leftovers()
            self.assertEqual((watch.writes, watch.root_commands), ([], []))
            self.assertEqual((main.state.error, main.state.error_detail, os.listdir(card)), ("saved_elsewhere", inside, []))
            self.assertEqual(main.state.last_file, os.path.join(inside, "Recording_20300101-000004_recovered.mp4"))
            self.assertEqual(sorted(os.listdir(inside)), [f"Recording_20300101-00000{number}_{method}.mp4"
                                                          for number, method in ((1, "kms"), (2, "kms"), (3, "kms"), (4, "recovered"), (9, "kms"))]
                             + ["Recording_20300101-000010_kms.mp4"])
            # One that fits stays, and so does one on a drive that is no FAT32, whatever ended it.
            for stamp, patches in (("20300101-000005", {"FAT_CAPTURE_LIMIT": 10 ** 9}), ("20300101-000006", {"on_fat": lambda _: False})):
                self.assertEqual((await save(stamp, full, **patches))[:3], ("capture_stopped", full[1], card))
                os.unlink(main.state.last_file)
                self.assertEqual((await save(stamp, ("slept", ""), **patches))[:3], ("slept", "", card))
                os.unlink(main.state.last_file)
            # No room inside: told, the capture kept, nothing half made.
            made = sorted(os.listdir(inside))
            error, detail, _, left = await save("20300101-000007", full, ssd_room=lambda: 5000)
            self.assertEqual((error, left, main.state.finished), ("save_failed", [".rec-20300101-000007"], 0))
            self.assertIn("No space left on device: saving it on the internal drive needs 1.0 GB free", detail)
            self.assertEqual((commands, sorted(os.listdir(inside)), main.state.parts), ([], made, set()))
            # Cut short in there by the plugin's end: deleted, as in the save folder.
            half = os.path.join(inside, ".Recording_20300101-000008_kms.mp4.part")
            open(half, "w").close()
            await main.remove_old_parts()
            self.assertFalse(os.path.exists(half))

        on_card = lambda path: path.startswith(card)
        with unittest.mock.patch.multiple(main, OUTPUT_DIR=inside, on_fat=on_card, on_removable=on_card, FAT_CAPTURE_LIMIT=1000,
                                          same_device=lambda path, folder: on_card(path) == on_card(folder), save_step=save_step,
                                          run_user=run_user):
            asyncio.run(scenario())

    def test_a_clip_that_cannot_be_saved(self):
        """Not captured: told, nothing left. Captured, and not saved: kept to be recovered."""
        async def scenario():
            await self.until(self.on)
            with unittest.mock.patch.object(self, "clip", None):
                main.save_replay()
                await asyncio.sleep(0)
            await self.until(lambda: not main.state.replay_saves)
            self.assertEqual(main.state.finished, 1)

            async def failing(command, timeout, name):
                if name == "dd":
                    open(next(part[3:] for part in command if part.startswith("of=")), "w").close()
                    raise RuntimeError("dd: No space left on device")
                await saving(command, timeout, name)
            saving = main.save_step
            with unittest.mock.patch.object(main, "save_step", failing), \
                    unittest.mock.patch.object(main.time, "strftime", lambda *_: "20300101-000000"):
                main.state.replay_pressed = 0.0
                main.save_replay()
                await self.until(lambda: not main.state.replay_saves)
            self.assertEqual(main.state.error, "replay_not_saved")
            self.assertEqual([entry["status"] for entry in main.leftover_captures()], ["recovering"])
            left = os.path.join(main.REPLAY_DIR, ".rec-20300101-000000_replay")
            self.assertEqual(sorted(os.listdir(left)), ["audio.mka", "starts.json", "video.mkv"])
            self.assertEqual([name for name in os.listdir(self.temp.name) if ".part" in name], [])
            # One that could not be recovered either can be deleted from the list.
            main.state.recover_failed.add(left)
            self.assertTrue(main.delete_leftover(os.path.basename(left)))
            self.assertFalse(os.path.exists(left))
            shutil.rmtree(self.clip + "-away", ignore_errors=True)
            os.rename(self.clip, self.clip + "-away")
            try:
                main.state.replay_pressed = 0.0
                main.save_replay()
                await self.until(lambda: not main.state.replay_saves)
            finally:
                os.rename(self.clip + "-away", self.clip)
            self.assertIn("No such file", main.state.error_detail)
            self.assertEqual(os.listdir(main.REPLAY_DIR), [])
            self.assertTrue(self.on())
        self.run_replay(scenario)

    def test_a_full_drive_leaves_the_scene(self):
        """Without room for the clip nothing is asked of zerocopy.py, which would let go of
        what it holds; it is saved once there is."""
        free = [0]

        async def scenario():
            await self.until(self.on)
            main.state.keeping["since"] -= 60
            for free[0] in (0, main.clip_room(main.replay_need((1280, 800)), main.REPLAY_MEMORY_LIMIT) - 1):
                main.state.error = ""
                self.assertGreater(main.replay_view()["clip_room"], 0)
                self.assertTrue(main.save_replay())
                await self.until(lambda: not main.state.replay_saves)
                self.assertEqual((main.state.error, main.state.finished), ("replay_not_saved", 0))
                self.assertEqual(main.log_reason(main.state.error_detail)["code"], "space")
                main.state.replay_pressed = 0.0
            self.assertEqual(len(self.asked()), 1)
            self.assertEqual(os.listdir(main.REPLAY_DIR), [])
            self.assertTrue(self.on())
            free[0] += 1
            self.assertEqual(main.replay_view()["clip_room"], 0)
            self.assertTrue(main.save_replay())
            await self.until(lambda: not main.state.replay_saves)
            self.assertEqual((main.state.finished, len(self.starts())), (1, 1), main.state.error_detail)
            # It holds only what came since: that needs less.
            free[0] //= 2
            main.state.replay_pressed = 0.0
            self.assertTrue(main.save_replay())
            await self.until(lambda: not main.state.replay_saves)
            self.assertEqual(main.state.finished, 2, main.state.error_detail)
        with unittest.mock.patch.object(main, "ssd_room", lambda: free[0]):
            self.run_replay(scenario, replay_store="memory")

    def test_what_starts_on_the_ssd_can_be_saved(self):
        """With just the room to start there, a full replay is saved, though its scenes took
        half as much again as the bit rate set."""
        free = [10 ** 11]

        async def scenario():
            await self.until(self.on)
            self.assertEqual(main.state.keeping["place"], "ssd")
            saved = 0
            # The last three: 5 minutes at 50 Mbps, 20 at 24 and at 50.
            for need in (5 * 10 ** 8, 10 ** 9, 19 * 10 ** 8, 3624 * 10 ** 6, 7524 * 10 ** 6):
                start = main.replay_room(need)
                for kept, enough in ((need, True), (need * 3 // 2, True), (start - need * 3 // 2 + 1, False)):
                    with self.subTest(need=need, kept=kept):
                        main.state.keeping.update(need=need, bytes=main.replay_limit("ssd", need), since=time.monotonic() - 400)
                        main.state.error, main.state.replay_pressed = "", 0.0
                        free[0] = start - kept
                        self.assertTrue(main.save_replay())
                        await self.until(lambda: not main.state.replay_saves)
                        saved += enough
                        self.assertEqual(main.state.error, "" if enough else "replay_not_saved", main.state.error_detail)
                        self.assertEqual(main.state.finished, saved)
        with unittest.mock.patch.object(main, "ssd_room", lambda: free[0]):
            self.run_replay(scenario, replay_store="ssd")

    def test_a_clip_being_copied_is_no_old_one(self):
        """The clean-up runs while a clip is copied to the save folder."""
        saving, seen = main.save_step, []

        async def step(command, timeout, name):
            await saving(command, timeout, name)
            if name == "dd":
                await main.remove_old_parts()
                seen.extend(entry for entry in os.listdir(self.temp.name) if entry.endswith(".part"))

        async def scenario():
            await self.until(self.on)
            main.save_replay()
            await self.until(lambda: not main.state.replay_saves)
            self.assertEqual((main.state.finished, main.state.error), (1, ""), main.state.error_detail)
            self.assertEqual(main.state.parts, set())
        with unittest.mock.patch.object(main, "save_step", step):
            self.run_replay(scenario)
        self.assertEqual(len(seen), 1)

    # The clip of an achievement (note_achievement).

    def backs(self):
        """What of the last seconds clips were asked for, None for all there is."""
        return [entry.get("back") for entry in self.asked() if isinstance(entry, dict) and "save" in entry]

    def test_achievements_soon_after_another_are_one_clip(self):
        """From 25 s before the first to 5 s after the last (here 0.6), with no sound of a
        button; the replay goes on with what it has."""
        async def scenario():
            plugin = main.Plugin()
            self.assertFalse(await plugin.achievement_reached())  # nothing is kept yet
            await self.until(self.on)
            self.assertTrue(await plugin.achievement_reached())
            since = main.state.keeping["since"]
            await asyncio.sleep(0.4)
            self.assertTrue(await plugin.achievement_reached())
            await asyncio.sleep(0.4)  # past the time of the first alone
            self.assertEqual((self.backs(), main.state.replay_saves), ([], {}))
            await self.until(lambda: main.state.replays_saved == 1, 3)
            self.assertAlmostEqual(self.backs()[0], 26, delta=0.15)
            self.assertEqual(main.state.keeping["since"], since)
            await asyncio.sleep(0.7)
            self.assertEqual(len(self.backs()), 1)
            self.assertTrue(await plugin.achievement_reached())
            await self.until(lambda: main.state.replays_saved == 2, 3)
            self.assertAlmostEqual(self.backs()[1], 25.6, delta=0.15)
            told = main.watch_state()
            self.assertEqual([told[key] for key in ("replay_requests", "finished", "error")], [0, 2, ""])
            self.assertEqual((len(self.starts()), self.on()), (1, True))
        with unittest.mock.patch.object(main, "ACHIEVEMENT_AFTER_SEC", 0.6):
            self.run_replay(scenario, replay_achievements=True)
        self.assertEqual(len(self.recordings()), 2)
        for name in self.recordings():
            self.assertRegex(name, main.RECORDING_NAME_RE)
        self.assertEqual(os.listdir(main.REPLAY_DIR), [])

    def test_achievements_that_keep_coming_wait_no_longer_than_the_first_is_kept(self):
        async def scenario():
            await self.until(self.on)
            main.state.keeping["seconds"] = 1.5
            first = time.monotonic()
            while not self.backs():
                self.assertLess(time.monotonic() - first, 1.6)
                main.note_achievement()
                await asyncio.sleep(0.05)
            self.assertAlmostEqual(self.backs()[0], 25 + 1.5 - 0.4, delta=0.15)
        with unittest.mock.patch.object(main, "ACHIEVEMENT_AFTER_SEC", 0.4):
            self.run_replay(scenario, replay_achievements=True)

    def test_an_achievement_is_in_the_clip_the_user_saves(self):
        async def scenario():
            plugin = main.Plugin()
            await self.until(self.on)
            self.assertFalse(main.note_achievement())  # not asked for
            await plugin.set_replay_achievements(True)
            self.assertTrue(main.note_achievement())
            self.assertTrue(main.save_replay())
            await asyncio.sleep(0.5)
            self.assertEqual(self.backs(), [None])
            self.assertTrue(main.note_achievement())
            await plugin.set_replay_achievements(False)  # turned off meanwhile
            await asyncio.sleep(0.5)
            self.assertEqual(self.backs(), [None])
            # One saved by itself keeps no button from saving, in the same second either.
            await plugin.set_replay_achievements(True)
            main.state.replay_pressed = 0.0
            main.note_achievement()
            main.save_achieved()
            self.assertTrue(main.save_replay())
            self.assertEqual(len(main.state.replay_saves), 2)
            await self.until(lambda: not main.state.replay_saves)
            self.assertEqual((main.state.finished, main.state.error), (3, ""), main.state.error_detail)
            self.assertEqual([back is None for back in self.backs()], [True, False, True])
        with unittest.mock.patch.object(main, "ACHIEVEMENT_AFTER_SEC", 0.3):
            self.run_replay(scenario)
        self.assertEqual(len(self.recordings()), 3)

    def test_an_achievement_outlives_a_save_there_is_no_room_for(self):
        """All of the replay takes more room than the clip of an achievement, which then comes by
        itself, when it was to; or at once where that is over, or the replay ends."""
        making, free = main.run_user, [10 ** 11]

        async def refused(command, *rest, **more):
            if command[0] == "mkdir" and "-p" not in command and not refusals:
                refusals.append(command[-1])
                await asyncio.sleep(0.4)
                return 1, "No space left on device"
            return await making(command, *rest, **more)

        async def without_room():
            keeping = main.state.keeping
            keeping.update(need=10 ** 9, bytes=2 * 10 ** 9, since=time.monotonic() - 400, seconds=300)
            free[0] = 10 ** 9  # 3 GB for all, a tenth of that for 25 s
            self.assertTrue(main.note_achievement())
            self.assertTrue(main.save_replay())
            await asyncio.sleep(0.1)
            self.assertEqual((main.state.error, self.backs(), main.state.replay_saves), ("replay_not_saved", [], {}))
            await asyncio.sleep(0.2)
            self.assertTrue(main.note_achievement())  # in the same clip
            await self.until(lambda: main.state.replays_saved == 1, 3)
            self.assertAlmostEqual(self.backs()[0], 25.8, delta=0.15)
            await asyncio.sleep(0.6)
            self.assertEqual(len(self.backs()), 1)

        async def another_one_meanwhile():
            self.assertTrue(main.note_achievement())
            self.assertTrue(main.save_replay())
            await asyncio.sleep(0.2)
            self.assertTrue(main.note_achievement())
            await self.until(lambda: main.state.replays_saved == 1, 3)
            self.assertAlmostEqual(self.backs()[0], 25.7, delta=0.15)
            await asyncio.sleep(0.6)
            self.assertEqual(len(self.backs()), 1)

        async def over():
            with unittest.mock.patch.object(main, "ACHIEVEMENT_AFTER_SEC", 0.1):
                self.assertTrue(main.note_achievement())
            self.assertTrue(main.save_replay())
            await asyncio.sleep(0.3)
            self.assertEqual((self.backs(), main.state.error), ([], ""))
            await self.until(lambda: main.state.replays_saved == 1, 3)
            self.assertAlmostEqual(self.backs()[0], 25.4, delta=0.15)

        async def turned_off():
            self.assertTrue(main.note_achievement())
            self.assertTrue(main.save_replay())
            await main.Plugin().set_replay_achievements(False)
            await asyncio.sleep(0.8)
            self.assertEqual((main.state.error, self.backs(), main.state.achieved), ("replay_not_saved", [], None))

        async def ended():
            self.assertTrue(main.note_achievement())
            self.assertTrue(main.save_replay())
            await asyncio.sleep(0.1)
            main.set_replay(False)
            await self.until(lambda: main.state.replays_saved == 1, 3)
            asked = self.asked()
            self.assertLess(next(n for n, entry in enumerate(asked) if isinstance(entry, dict) and "save" in entry), asked.index("ended"))
            self.assertEqual(len(self.backs()), 1)
        for change in (without_room, another_one_meanwhile, over, turned_off, ended):
            async def scenario():
                await self.until(self.on)
                await change()
            refusals, free[0] = [""] if change is without_room else [], 10 ** 11
            with self.subTest(change.__name__), unittest.mock.patch.multiple(
                    main, ssd_room=lambda: free[0], run_user=refused, ACHIEVEMENT_AFTER_SEC=0.5):
                self.run_replay(scenario, replay_achievements=True)
                self.assertEqual(os.listdir(main.REPLAY_DIR), [])
            os.remove(self.asked_file)

    def test_a_clip_takes_the_place_of_none(self):
        """The clock was set back: a clip of the same second is there, not saved yet, and a
        recording as well."""
        at, making = 1_800_000_000, main.run_user
        left = main.clip_folder(at)
        os.mkdir(left)
        pathlib.Path(left, "video.mkv").write_bytes(b"not saved yet")
        there = [pathlib.Path(self.temp.name, f"Recording_{main.clip_stamp(at + second)}_pw_replay.mp4") for second in range(4)]
        for path in there:
            path.write_bytes(b"another one")
        room = [0]

        async def user(command, *rest, **more):
            if command[:3] == ["mkdir", "-p", "--"] and others:
                other = pathlib.Path(others.pop())  # made by another just then
                other.mkdir()
                (other / "video.mkv").write_bytes(b"another's")
            return await making(command, *rest, **more)

        async def save():
            main.state.error, main.state.replay_pressed = "", 0.0
            self.assertTrue(main.save_replay())
            await self.until(lambda: not main.state.replay_saves)
            return main.state.error

        async def scenario():
            await self.until(self.on)
            with unittest.mock.patch.object(main.time, "time", lambda: at):
                self.assertEqual(await save(), "replay_not_saved")
                room[0] = 10 ** 11
                self.assertEqual(await save(), "")
                self.assertEqual(os.path.basename(main.state.last_file), there[2].name[:-4] + "_2.mp4")
                others.append(main.clip_folder(at + 3))
                self.assertEqual(await save(), "replay_not_saved")
        others = []
        with unittest.mock.patch.multiple(main, ssd_room=lambda: room[0], run_user=user):
            self.run_replay(scenario)
        self.assertEqual(sorted(os.listdir(main.REPLAY_DIR)), [os.path.basename(main.clip_folder(at + second)) for second in (0, 3)])
        self.assertEqual(pathlib.Path(left, "video.mkv").read_bytes(), b"not saved yet")
        self.assertEqual(pathlib.Path(main.clip_folder(at + 3), "video.mkv").read_bytes(), b"another's")
        self.assertEqual({path.read_bytes() for path in there}, {b"another one"})
        self.assertEqual(len(self.recordings()), 5)

    def test_an_achievement_is_saved_before_the_replay_ends(self):
        """At once, with what there is until then, whatever ends it or begins it anew."""
        async def game():
            self.apps("769")

        async def off():
            main.set_replay(False)

        async def settings():
            main.state.prefs["fps"] = 30
            main.state.replay_wake.set()

        async def recording():
            await self.record_apart()
            await main.finish_recording()

        async def end():
            await main.Plugin()._unload()
            self.assertEqual((main.state.replays_saved, main.state.replay_saves), (1, {}))  # by then
        for change in (game, off, settings, recording, end):
            with self.subTest(change.__name__):
                async def scenario():
                    await self.until(self.on)
                    self.assertTrue(main.note_achievement())
                    await change()
                    await self.until(lambda: main.state.replays_saved == 1, 5)
                    self.assertEqual(main.state.error, "", main.state.error_detail)
                    self.assertLess(self.backs()[0], 28)
                    asked = self.asked()
                    save = next(n for n, entry in enumerate(asked) if isinstance(entry, dict) and "save" in entry)
                    self.assertIn("ended", asked[save:])
                    self.assertNotIn("ended", asked[:save])
                self.apps("769, 1091500")
                self.run_replay(scenario, replay_achievements=True)
                os.remove(self.asked_file)

    def test_an_achievement_is_saved_before_another_games_scenes_are_alone(self):
        making = main.run_user

        async def slow(command, *rest, **more):  # the folder is made late: what is let go of waits
            if command[0] == "mkdir" and main.REPLAY_DIR in command[-1]:
                await asyncio.sleep(0.3)
            return await making(command, *rest, **more)

        async def scenario():
            await self.until(self.on)
            self.assertTrue(main.note_achievement())
            self.apps("769, 42")
            await self.until(lambda: any(isinstance(entry, dict) and "forget" in entry for entry in self.asked()), 3)
            self.assertEqual([key for entry in self.asked() if isinstance(entry, dict) for key in entry], ["save", "back", "forget"])
            await self.until(lambda: main.state.replays_saved == 1, 3)
            self.assertTrue(self.on())
        with unittest.mock.patch.object(main, "run_user", slow):
            self.run_replay(scenario, replay_achievements=True)

    def test_what_a_sleep_or_the_captures_end_leaves_is_no_clip(self):
        """Its picture and sound are not of the same time any more, or there is none."""
        slept, asleep = [0], main.time_asleep

        async def scenario():
            await self.until(self.on)
            self.assertTrue(main.note_achievement())
            slept[0] += 60
            self.assertFalse(main.note_achievement())
            self.assertIsNone(main.save_achieved())
            await self.until(lambda: len(self.starts()) == 2 and self.on())
            self.assertTrue(main.note_achievement())
            await self.fail_it("the encoder ended")
            await asyncio.sleep(0.2)
            self.assertEqual((self.backs(), main.state.achieved, main.state.error), ([], None, ""))
        with unittest.mock.patch.object(main, "time_asleep", lambda: asleep() + slept[0]):
            self.run_replay(scenario, replay_achievements=True)

    def test_an_achievement_on_the_ssd_needs_room_for_two_more(self):
        """The replay stays there beside its captures and the MP4."""
        free = [10 ** 11]

        async def scenario():
            await self.until(self.on)
            need = main.state.keeping["need"] = 10 ** 9
            main.state.keeping.update(bytes=2 * need, since=time.monotonic() - 400, seconds=300)
            for free[0], saved in ((2.9 * need * 25 / 300, 0), (3.1 * need * 25 / 300, 1)):
                main.state.error = ""
                main.note_achievement()
                main.save_achieved()
                await self.until(lambda: not main.state.replay_saves)
                self.assertEqual((main.state.replays_saved, main.state.error), (saved, "" if saved else "replay_not_saved"),
                                 main.state.error_detail)
        with unittest.mock.patch.object(main, "ssd_room", lambda: free[0]):
            self.run_replay(scenario, replay_store="ssd", replay_achievements=True)

    def test_only_while_a_game_runs(self):
        async def scenario():
            await asyncio.sleep(0.5)
            self.assertEqual((main.replay_state(), main.state.keeping), ("waiting", None))
            self.assertFalse(main.save_replay())
            self.apps("769, 1091500")
            await self.until(self.on)
            # The launcher goes and its game comes: what is kept stays.
            self.apps("769")
            await asyncio.sleep(0.15)
            self.apps("769, 413150")
            await asyncio.sleep(0.5)
            self.assertTrue(self.on())
            self.assertEqual(len(self.starts()), 1)
            # What was asked for is saved, though the game goes.
            main.save_replay()
            self.apps("769")
            await self.until(lambda: main.replay_state() == "waiting")
            await self.until(lambda: not main.state.replay_saves)
            self.assertEqual((main.state.finished, main.state.error), (1, ""), main.state.error_detail)
            self.assertEqual(self.asked()[-1], "ended")
            # What the frontend's sound and toast go by; the one refused above does not count.
            told = main.watch_state()
            self.assertEqual([told[key] for key in ("replay_requests", "replays_saved", "replay_saving")], [1, 1, False])
            self.assertEqual([main.snapshot()[key] for key in ("replay_requests", "replays_saved")], [1, 1])
            self.apps("2520, 769")
            await self.until(self.on)
            self.assertEqual(len(self.starts()), 2)
            self.assertTrue(main.state.replay_wanted)
        for none in ("769", "0", ""):
            with self.subTest(none):
                self.apps(none)
                if os.path.exists(self.asked_file):
                    os.remove(self.asked_file)
                self.run_replay(scenario)

    def test_a_game_that_ends_while_recording(self):
        """The recording goes on; the replay waits for the next game."""
        async def scenario():
            await self.until(self.on)
            await self.record_apart()
            self.assertEqual((main.state.status, main.replay_state()), ("recording", "paused"), main.state.error_detail)
            self.apps("769")
            await self.until(lambda: main.replay_state() == "waiting")
            self.assertEqual(main.state.status, "recording")
            await main.finish_recording()
            await asyncio.sleep(1.2)
            self.assertEqual((main.replay_state(), len(self.starts())), ("waiting", 1))
        self.run_replay(scenario)

    def test_the_list_of_apps_is_read_again(self):
        """xprop ended by itself: what it said does not stay, and it is asked again."""
        async def scenario():
            await self.until(self.on)
            self.apps("end")
            await self.until(lambda: main.replay_state() == "waiting")
            self.apps("769, 1091500")
            await self.until(self.on)
        self.run_replay(scenario)

    def test_it_waits_for_steam(self):
        """It ends with Steam, as for another mode, and goes on once Steam is back."""
        steams = [subprocess.Popen(["sleep", "60"])]

        def steam():
            return os.pidfd_open(steams[-1].pid) if steams[-1] else None

        async def scenario():
            await self.until(self.on)
            steams.append(None)
            steams[0].kill()
            await self.until(lambda: main.replay_state() == "waiting")
            await self.until(lambda: self.asked()[-1] == "ended")
            await asyncio.sleep(0.4)
            self.assertEqual((main.replay_state(), main.state.error, len(self.starts())), ("waiting", "", 1))
            steams.append(subprocess.Popen(["sleep", "60"]))
            await main.Plugin().get_state()  # what the frontend asks first
            await self.until(self.on)
        with unittest.mock.patch.object(main, "game_mode_steam", steam):
            try:
                self.run_replay(scenario)
            finally:
                for process in filter(None, steams):
                    process.kill()
                    process.wait()

    def test_nothing_is_left_running(self):
        """Turned off, xprop goes too."""
        async def scenario():
            await self.until(self.on)
            main.set_replay(False)
            await self.until(main.state.replay_task.done)
            self.assertFalse(main.state.game)
            left = subprocess.run(["pgrep", "-f", os.path.dirname(self.apps_file)], capture_output=True, text=True).stdout
            self.assertEqual(left, "")
        self.run_replay(scenario)

    def test_off_and_on_again_at_once(self):
        async def scenario():
            await self.until(self.on)
            main.set_replay(False)
            self.assertEqual(main.replay_state(), "off")
            main.set_replay(True)
            await self.until(self.on)
            main.set_replay(False)
            await self.until(main.state.replay_task.done)
            main.set_replay(True)
            await self.until(lambda: len(self.starts()) >= 2 and self.on())
        self.run_replay(scenario)

    def test_the_plugins_end_saves_what_was_asked_for(self):
        async def scenario():
            await self.until(self.on)
            main.save_replay()
            await main.Plugin()._unload()
            self.assertEqual((main.state.finished, main.replay_state()), (1, "off"))
        self.run_replay(scenario)
        self.assertEqual(len(self.recordings()), 1)

    def test_the_plugins_end_does_not_keep_a_recording_waiting_for_a_clip(self):
        """Decky gives the plugin 5 s: a clip on a slow drive can be saved later, but the
        screen is to be put back."""
        async def scenario():
            main.state = main.State()
            order = []

            async def saving():
                await asyncio.sleep(0.2)
                order.append("clip")

            async def finish(error=""):
                order.append("recording")
            main.state.replay_saves["a"] = asyncio.create_task(saving())
            with unittest.mock.patch.object(main, "finish_recording", finish):
                await main.Plugin()._unload()
            self.assertEqual(order, ["recording", "clip"])
        asyncio.run(scenario())

    def test_the_plugins_end_waits_for_no_player_and_no_copy(self):
        """A player that is paused reads no more, and keeps its connection; a copy's drive is slow."""
        path = os.path.join(self.temp.name, "Recording_20300101-000000_kms.mp4")
        with open(path, "wb") as file:
            file.truncate(200 << 20)

        async def scenario():
            main.state = main.State()
            order, told = [], asyncio.Event()

            async def cancel():
                order.append("cancel")
                await told.wait()

            async def finish(error=""):
                order.append("recording")
                told.set()
            base = await main.recording_server.start()
            reader, writer = await asyncio.open_connection("127.0.0.1", main.recording_server.port, limit=1024)
            writer.write(f"GET /{base.split('/')[3]}/{os.path.basename(path)} HTTP/1.1\r\n\r\n".encode())
            await reader.readexactly(500)
            await asyncio.sleep(0.2)
            with unittest.mock.patch.multiple(main, finish_recording=finish, cancel_transfer=cancel):
                await asyncio.wait_for(main.Plugin()._unload(), 2)
            self.assertEqual((sorted(order), main.recording_server.server), (["cancel", "recording"], None))
            writer.close()
        asyncio.run(scenario())

    def test_on_again_while_it_ends(self):
        async def scenario():
            ending = asyncio.Event()

            async def games():
                try:
                    await asyncio.Event().wait()
                finally:
                    ending.set()
                    await asyncio.sleep(0.05)
            main.state = main.State()
            with unittest.mock.patch.object(main, "watch_games", games):
                main.set_replay(True)
                await asyncio.sleep(0.01)
                main.set_replay(False)
                await ending.wait()
                main.set_replay(True)
                await asyncio.sleep(0.1)
                self.assertFalse(main.state.replay_task.done())
                main.set_replay(False)
                await asyncio.sleep(0.1)
                self.assertTrue(main.state.replay_task.done())
        asyncio.run(scenario())

    def test_the_screens_colors_are_not_changed_throughout(self):
        """"always" is "auto" for the replay, which may go on for hours; and the note under the
        setting is not picked from what it has set."""
        written = []

        async def write(name, value):
            written.append((name, value))
            return True

        async def capture(method, work_dir, *_args, **_kwargs):
            return await asyncio.create_subprocess_exec("sleep", "60", stdin=asyncio.subprocess.PIPE), None, None, None

        async def scenario():
            main.state = main.State()
            main.state.prefs.update(original_colors="always")
            main.state.replay_wanted = main.state.game = True
            main.state.capture_log = main.ProcessLog()
            self.assertIsNone(await main.start_replay())
            self.assertEqual(main.state.method, "kms")
            self.assertEqual((written, self.composite), ([], []))
            main.state.composite_colors.want(True)
            await main.state.composite_colors.task
            self.assertEqual(written, [("prop", "1")])
            main.state.original_note = "before"
            await main.refresh_original_note()
            self.assertEqual(main.state.original_note, "before")
            main.state.capture_log = main.ProcessLog()
            async with main.state.lock:
                await main.end_replay()
            self.assertEqual(written, [("prop", "1"), ("prop", "0")])
            self.assertEqual(self.composite, [False])
        with unittest.mock.patch.multiple(main, write_root_prop=write, start_capture=capture,
                                          original_color_props=lambda output_hdr=False: {"prop": "1"}):
            asyncio.run(scenario())

    def test_the_shortcut_saves_it(self):
        """Each shortcut does its own, held from the press until its buttons are up."""
        def report(*names):
            bits = sum(1 << main.BUTTONS[name] for name in names)
            return bytes((1, 0, 9, 60)) + bytes(4) + bits.to_bytes(8, "little") + bytes(48)
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        ours.setblocking(False)
        pressed = []

        async def note(name="record"):
            pressed.append(name)

        async def press(*names, let_go=True):
            for held in ((), names[:1], names) + ((names[:1], ()) if let_go else ()):
                theirs.send(report(*held))
            await asyncio.sleep(0.2)

        async def scenario():
            main.state = main.State()
            main.state.prefs.update(replay_shortcut=True)
            main.watch_buttons_if_wanted()
            await press("steam", "menu")  # the recording's is off
            await press("steam", "r5")
            self.assertEqual(pressed, ["replay"])
            main.state.prefs["shortcut"] = True
            await press("steam", "menu")
            await press("steam", "r5", let_go=False)
            self.assertEqual(pressed, ["replay", "record", "replay"])
            self.assertTrue(main.state.shortcut_held)
            await press()
            self.assertFalse(main.state.shortcut_held)
            await main.stop_watching_buttons()
        with unittest.mock.patch.multiple(main, open_buttons=lambda: os.dup(ours.fileno()), shortcut_pressed=note):
            asyncio.run(scenario())
        with unittest.mock.patch.object(main, "save_replay") as save:
            asyncio.run(main.shortcut_pressed("replay"))
            save.assert_called_once_with()


@functools.lru_cache(maxsize=None)
def avif_screenshot(transfer="smpte2084", scene="testsrc2"):
    """gamescope's picture of a game, small: HDR10's (its tags), or with another transfer an SDR one's."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "picture.avif")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"{scene}=s=64x48", "-frames:v", "1", "-vf",
                        f"format=gbrp10le,setparams=color_trc={transfer}:color_primaries=bt2020", "-c:v", "libaom-av1",
                        "-crf", "0", "-cpu-used", "8", "-still-picture", "1", path], check=True)
        return pathlib.Path(path).read_bytes()


def hdr_picture(path):
    """(matrix, pixel format, transfer, primaries, range) and every pixel's 10-bit red, green and blue."""
    about = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=color_space,pix_fmt,color_transfer,color_primaries,color_range",
                            "-of", "default=noprint_wrappers=1", path], capture_output=True, text=True, check=True).stdout
    about = dict(line.split("=", 1) for line in about.splitlines())
    pixels = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-frames:v", "1", "-vf", "scale=flags=accurate_rnd+full_chroma_int",
                             "-pix_fmt", "gbrp10le", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return (tuple(about[name] for name in ("color_space", "pix_fmt", "color_transfer", "color_primaries", "color_range")),
            struct.unpack(f"<{len(pixels) // 2}H", pixels))


class HdrScreenshots(unittest.TestCase):
    """One more picture of each screenshot of an HDR game (main.Screenshots). gamescope and
    Steam are played here: the threads one names, and the files both write, which are
    listened for as they are on the device."""
    STEAMS = b"Steam's own"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp, self.tmp, self.folder, self.ours = (
            os.path.join(temp.name, name) for name in ("", "tmp", "Pictures", "ours"))
        os.mkdir(self.tmp)
        os.mkdir(self.folder)
        self.picture = avif_screenshot()
        self.asked, self.files, self.in_gamescope, self.most = [], [], 0, 0  # what of ours it was asked for, how many at once
        self.takes = 0.03  # to write one
        self.rooms = []  # False: it has none for the next one asked for
        self.code = 0
        self.told, self.real_run = [], main.run_user
        patches = unittest.mock.patch.multiple(
            main, SCREENSHOT_DIR=self.ours, STEAM_TMP=self.tmp, PREFS_FILE=os.path.join(self.temp, "prefs.json"),
            STEAM_SHOT_SEC=0.4, SHOT_THREAD_SEC=0.15, SHOT_FILE_SEC=1, SHOT_HEARD_AFTER_SEC=0.05,
            run_user=self.run_user, publish=lambda: self.told.append(self.shots.told["what"]))
        patches.start()
        self.addCleanup(patches.stop)

    async def run_user(self, command, timeout=10):
        if command[0] != "gamescopectl":
            return await self.real_run(command, timeout)
        self.assertEqual((command[1], command[3]), ("screenshot", "1"))
        self.asked.append(time.monotonic())
        self.files.append(command[2])
        if self.code:
            return self.code, "no gamescope"
        if not self.rooms or self.rooms.pop(0):
            self.started.append(asyncio.create_task(self.gamescope(command[2])))
        return 0, ""

    async def gamescope(self, path):
        self.in_gamescope += 1
        self.most = max(self.most, self.in_gamescope)
        await asyncio.sleep(0.005)
        self.shots.thread_came()
        await asyncio.sleep(self.takes)
        pathlib.Path(path).write_bytes(self.picture)
        self.in_gamescope -= 1

    async def steam(self, name="steamAbc123.png", thread=True, signal="7_1_1.png", takes=0.03):
        """Steam's screenshot, from the thread to its word that it is done."""
        if thread:
            self.shots.thread_came()
        await asyncio.sleep(takes)
        with open(os.path.join(self.tmp, name), "wb") as file:
            file.write(self.STEAMS)
        await asyncio.sleep(0.02)
        if signal:
            pathlib.Path(self.folder, signal).write_bytes(self.STEAMS)
            self.shots.written(self.folder, signal)

    def play(self, scene, choice="avif", hdr=True):
        """scene(), with an HDR game in front, until all it takes is done with."""
        async def whole():
            main.state = main.State()
            main.state.prefs["hdr_screenshots"] = choice
            self.shots, self.started = main.state.screenshots, []
            self.shots.app = 7
            with unittest.mock.patch.object(self.shots, "open_threads", lambda: setattr(self.shots, "threads", 1)), \
                    unittest.mock.patch.object(self.shots, "close_threads", lambda: setattr(self.shots, "threads", None)):
                self.shots.listen(hdr)
                await scene()
                while self.shots.tasks or self.started and not all(task.done() for task in self.started):
                    await asyncio.sleep(0.01)
                self.assertEqual(os.listdir(self.ours), [], "left over")
                await self.shots.stop()
            self.assertIsNone(self.shots.files)
        asyncio.run(whole())

    def saved(self):
        """What is in Steam's folder besides its own, which are as it made them."""
        for folder in (self.folder, self.tmp):
            for name in os.listdir(folder):
                if "_hdr" not in name:
                    self.assertEqual(pathlib.Path(folder, name).read_bytes(), self.STEAMS, name)
        return sorted(name for name in os.listdir(self.folder) if "_hdr" in name)

    def assert_shown_as(self, picture, name="7_1_1_hdr.avif"):
        """In Steam's folder as name is gamescope's picture in YUV, which Windows can show too, its colors kept."""
        there = os.path.join(self.temp, "asked.avif")
        pathlib.Path(there).write_bytes(picture)
        about, pixels = hdr_picture(os.path.join(self.folder, name))
        self.assertEqual(about, ("bt2020nc", "yuv444p10le", "smpte2084", "bt2020", "pc"))
        before, was = hdr_picture(there)
        self.assertEqual((before[0], len(pixels)), ("gbr", 64 * 48 * 3))
        self.assertLessEqual(max(abs(a - b) for a, b in zip(was, pixels)), 4)

    def test_one_is_saved_beside_steams(self):
        with RootWatch(self.temp) as watch:
            self.play(self.steam)
        self.assertEqual(self.saved(), ["7_1_1_hdr.avif"])
        path = os.path.join(self.folder, "7_1_1_hdr.avif")
        self.assert_shown_as(self.picture)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
        self.assertEqual(len(self.asked), 1)  # not again for the thread of ours
        self.assertEqual(self.told, [])
        # What gamescope and Steam wrote, played here; the rest was the user's own processes.
        self.assertEqual({os.path.basename(path) for _, path in watch.writes},
                         {"steamAbc123.png", "7_1_1.png", *map(os.path.basename, self.files)})
        self.assertEqual(watch.root_commands, [])

    def test_a_name_there_already_is_left_alone(self):
        there = pathlib.Path(self.folder, "7_1_1_hdr.avif")
        there.write_bytes(b"another")
        self.play(self.steam)
        self.assertEqual(self.saved(), ["7_1_1_hdr.avif", "7_1_1_hdr_2.avif"])
        self.assertEqual(there.read_bytes(), b"another")

    def test_the_plugins_conversion(self):
        self.play(self.steam, choice="plugin")
        self.assertEqual(self.saved(), ["7_1_1_hdr.png"])
        code, output = main.run_user_sync(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height,pix_fmt",
                                           "-of", "csv=p=0", os.path.join(self.folder, "7_1_1_hdr.png")])
        self.assertEqual((code, output.strip()), (0, "png,64,48,rgb24"))

    def test_one_that_cannot_be_made_yuv_is_saved_as_it_is(self):
        with unittest.mock.patch.object(main, "SHOT_YUV_SCRIPT", 'echo half > "$2"; echo no encoder; exit 3'), \
                self.assertLogs(main.log, "WARNING") as logs:
            self.play(self.steam)
        self.assertEqual((self.saved(), self.told), (["7_1_1_hdr.avif"], []))
        self.assertEqual(pathlib.Path(self.folder, "7_1_1_hdr.avif").read_bytes(), self.picture)
        self.assertIn("in RGB: no encoder", log_text(logs.records))
        self.assertEqual(os.listdir(self.ours), [])

    def test_a_conversion_ends_with_the_plugin(self):
        """All of it: it would write into a folder that is cleaned up."""
        begun = os.path.join(self.temp, "begun")

        async def scene():
            await self.steam()
            while not os.path.exists(begun):
                await asyncio.sleep(0.01)
            late = asyncio.get_running_loop().time() + 0.8
            await self.shots.stop()
            await asyncio.sleep(late - asyncio.get_running_loop().time())
            self.assertEqual((os.listdir(self.ours), self.saved()), ([], []))
        with unittest.mock.patch.object(main, "SHOT_YUV_SCRIPT", f'echo > {begun}; (sleep 0.5; echo late > "$2") | cat'):
            self.play(scene)

    def test_a_conversion_ends_with_the_plugin_as_it_begins(self):
        """However far it has come: what it started is not left to go on, as it was where the
        plugin's own process was slow then."""
        async def scene():
            for steps in range(12):
                late = os.path.join(self.temp, f"late{steps}")
                conversion = asyncio.create_task(main.convert(["sh", "-c", '(sleep 0.3; echo > "$0") | cat', late]))
                for _ in range(steps):
                    await asyncio.sleep(0)
                    time.sleep(0.01)
                conversion.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await conversion
            await asyncio.sleep(0.6)
            self.assertEqual([name for name in os.listdir(self.temp) if name.startswith("late")], [])
        asyncio.run(scene())

    def test_a_conversion_that_takes_too_long(self):
        async def convert():
            begun = asyncio.get_running_loop().time()
            self.assertEqual(await main.convert(["sh", "-c", "sleep 5 | cat"]), "the conversion took too long")
            self.assertLess(asyncio.get_running_loop().time() - begun, 2)
        with unittest.mock.patch.object(main, "SHOT_CONVERT_SEC", 0.1):
            asyncio.run(convert())

    def test_one_in_yuv_already_is_left_as_it_is(self):
        """As gamescope may write them some day."""
        self.play(self.steam)
        # Made again it would be the same, but for an empty box at its end.
        self.picture = pathlib.Path(self.folder, "7_1_1_hdr.avif").read_bytes() + struct.pack(">I4s", 8, b"free")
        os.unlink(os.path.join(self.folder, "7_1_1_hdr.avif"))
        self.play(self.steam)
        self.assertEqual(pathlib.Path(self.folder, "7_1_1_hdr.avif").read_bytes(), self.picture)

    def test_its_brightness_is_told_on(self):
        """gamescope's picture tells how bright it gets, by which viewers map it."""
        plain, png, bright = (os.path.join(self.temp, name) for name in ("plain.avif", "bright.png", "bright.avif"))
        pathlib.Path(plain).write_bytes(self.picture)
        subprocess.run(["ffmpeg", "-v", "error", "-i", plain, "-pix_fmt", "rgb48be", png], check=True)
        subprocess.run(["avifenc", "-d", "10", "-y", "444", "--cicp", "9/16/0", "--clli", "1000,800", "-q", "100", "-s", "8", png, bright],
                       check=True, capture_output=True)
        told = struct.pack(">4s2H", b"clli", 1000, 800)
        self.assertNotIn(b"clli", self.picture)
        self.play(self.steam)
        self.assertNotIn(b"clli", pathlib.Path(self.folder, "7_1_1_hdr.avif").read_bytes())
        self.picture = pathlib.Path(bright).read_bytes()
        self.play(self.steam)
        self.assertIn(told, self.picture)
        self.assertIn(told, pathlib.Path(self.folder, "7_1_1_hdr_2.avif").read_bytes())
        self.assert_shown_as(self.picture, "7_1_1_hdr_2.avif")

    def test_the_highlights_are_kept_apart_from_the_recordings(self):
        """The screenshots' own choice, which can be changed while the recordings' cannot."""
        asked, shader = [], main.game_hdr_shader

        async def scene():
            main.state.status = "recording"
            for number, (enabled, recordings) in enumerate(((True, 203), (False, 300)), 1):
                main.state.prefs["hdr_paper_white"] = recordings
                await main.Plugin().set_hdr_screenshots_keep(enabled)
                await self.steam(f"steamAbc12{number}.png", signal=f"7_1_{number}.png")

        def told(paper_white=None):
            asked.append(paper_white)
            return shader(paper_white)
        with unittest.mock.patch.object(main, "game_hdr_shader", told), unittest.mock.patch.object(main, "snapshot", dict):
            self.play(scene, choice="plugin")
        self.assertEqual((self.saved(), asked), (["7_1_1_hdr.png", "7_1_2_hdr.png"], [300, 203]))
        for saved, kept in ((True, True), (False, False), ("yes", False)):
            main.state = main.State()
            main.state.prefs["hdr_screenshots_keep"] = saved
            main.save_prefs()
            main.state = main.State()
            main.load_prefs()
            self.assertIs(main.state.prefs["hdr_screenshots_keep"], kept)

    def test_a_conversion_that_fails_is_told(self):
        with unittest.mock.patch.object(main, "game_hdr_shader", lambda paper_white: "no shader"), self.assertLogs(main.log, "WARNING") as logs:
            self.play(self.steam, choice="plugin")
        self.assertEqual((self.saved(), self.told), ([], ["failed"]))
        self.assertIn("shader", log_text(logs.records))

    def test_a_picture_in_sdr_is_left_to_steam(self):
        self.picture = avif_screenshot("iec61966-2-1")
        self.play(self.steam)
        self.assertEqual((self.saved(), self.told), ([], []))

    def test_two_in_quick_succession(self):
        """Each with its own name, and never two of ours in gamescope at once."""
        self.takes = 0.1

        async def twice():
            first = asyncio.create_task(self.steam())
            await asyncio.sleep(0.04)
            await self.steam("steamDef456.png", signal="7_1_2.png")
            await first
        self.play(twice)
        self.assertEqual(self.saved(), ["7_1_1_hdr.avif", "7_1_2_hdr.avif"])
        self.assertEqual((len(self.asked), self.most, self.told), (2, 1, []))

    def test_one_that_fails_keeps_its_name_from_the_next(self):
        async def twice():
            self.code = 1
            await self.steam(signal="")
            self.code = 0
            await self.steam("steamDef456.png", signal="")  # there before Steam is done with the first
            for number in (1, 2):
                self.shots.written(self.folder, f"7_1_{number}.png")
        with self.assertLogs(main.log, "WARNING"):
            self.play(twice)
        self.assertEqual((self.saved(), self.told), (["7_1_2_hdr.avif"], ["failed"]))

    def test_each_failure_is_told_once(self):
        def gone():
            os.rmdir(self.folder)

        def silent():
            self.rooms = [False] * main.SHOT_TRIES

        def unreadable():
            self.picture = b"no picture"
        for name, wrong, reason in (("no folder", gone, "not a folder"), ("no room", silent, "took no picture"),
                                    ("no picture", unreadable, "cannot be read")):
            async def scene():
                wrong()
                await self.steam(signal="")
                self.shots.written(self.folder, "7_1_1.png")
            self.told.clear()
            with self.subTest(name), self.assertLogs(main.log, "WARNING") as logs:
                self.play(scene)
                self.assertEqual(self.told, ["failed"])
                self.assertIn(reason, log_text(logs.records))
            os.makedirs(self.folder, exist_ok=True)
            self.assertEqual(self.saved(), [])

    def test_no_room_just_yet_has_it_asked_for_again(self):
        self.rooms = [False]
        self.play(self.steam)
        self.assertEqual((self.saved(), len(self.asked), self.told), (["7_1_1_hdr.avif"], 2, []))

    def test_steams_word_that_it_begins_asks_for_none(self):
        async def scene():
            await self.shots.started(self.folder)
            self.assertEqual((self.asked, self.shots.shots), ([], []))
        self.play(scene)

    def test_where_the_thread_is_not_heard_of_steams_file_tells(self):
        self.play(lambda: self.steam(thread=False))
        self.assertEqual((self.saved(), len(self.asked)), (["7_1_1_hdr.avif"], 1))

    def test_one_that_is_not_steams_is_left_out(self):
        async def scene():
            self.shots.thread_came()
            pathlib.Path(self.tmp, "steamAbc123.txt").write_bytes(self.STEAMS)
            pathlib.Path(self.tmp, "xsteamAbc123.png").write_bytes(self.STEAMS)
        self.play(scene)
        self.assertEqual((len(self.asked), self.saved(), self.told), (1, [], []))

    def test_one_that_is_not_steams_does_not_stand_in_for_steams(self):
        """The recorder has gamescope take one too (zerocopy.Screenshot). The user's soon after is
        of its own moment, as Steam tells which thread was for it."""
        other, scenes = self.picture, [avif_screenshot(scene="smptehdbars"), avif_screenshot(scene="rgbtestsrc")]

        async def scene():
            self.shots.thread_came()
            await asyncio.sleep(0.1)
            for number, self.picture in enumerate(scenes):
                self.shots.thread_came()
                self.started.append(asyncio.ensure_future(self.shots.started(self.folder)))
                await self.steam(f"steamAbc12{number}.png", thread=False, signal=f"7_1_{number}.png")
        # The file is there before a thread that comes later than Steam's word would be.
        with unittest.mock.patch.multiple(main, STEAM_SHOT_SEC=1, SHOT_HEARD_AFTER_SEC=0.3):
            self.play(scene)
        self.assertEqual((self.saved(), len(self.asked), self.told), (["7_1_0_hdr.avif", "7_1_1_hdr.avif"], 3, []))
        self.assertNotIn(other, scenes)
        for number, picture in enumerate(scenes):
            self.assert_shown_as(picture, f"7_1_{number}_hdr.avif")

    def test_without_steams_name_it_is_the_time(self):
        for signal in ("", "../../.png", ".hidden.png", "a/b\n.png", None):
            async def scene():
                await self.steam(signal="")
                self.shots.written(self.folder, signal)
            with self.subTest(signal):
                self.play(scene)
                name, = self.saved()
                self.assertRegex(name, r"^7_\d{14}_hdr\.avif$")
                os.unlink(os.path.join(self.folder, name))

    def test_one_gamescope_dropped_is_asked_for_after_the_others(self):
        self.takes = 0.15

        async def scene():
            self.assertFalse(self.shots.at_work())
            first = asyncio.gather(self.shots.started(self.folder), self.steam(takes=0.3))
            await asyncio.sleep(0.1)
            await self.shots.started(self.folder)  # no thread comes of it
            self.assertEqual(len(self.asked), 1)
            await first
            self.steams_done = time.monotonic()
        self.play(scene)
        late, first = self.saved()[::-1] if self.saved()[0].startswith("7_1") else self.saved()
        self.assertEqual(first, "7_1_1_hdr.avif")
        self.assertRegex(late, r"^7_\d{14}_hdr\.avif$")
        self.assertEqual((len(self.asked), self.told, self.shots.told), (2, ["late"], {"count": 1, "what": "late", "file": late}))
        self.assertGreater(self.asked[1], self.steams_done - 0.03)  # Steam's was written, 0.02 s before its word

    def test_each_goes_where_steam_said_it_does(self):
        """Steam's folder is changed between two: the one before is not saved yet."""
        other = os.path.join(self.temp, "Other")
        os.mkdir(other)

        async def scene():
            await self.steam()
            self.assertTrue(main.update_busy())
            await self.shots.started(other)
        self.play(scene)
        self.assertFalse(main.update_busy())
        self.assertEqual((self.saved(), os.listdir(other)), (["7_1_1_hdr.avif"], []))
        os.unlink(os.path.join(self.folder, "7_1_1_hdr.avif"))
        self.takes = 0.15

        async def dropped():
            first = asyncio.gather(self.shots.started(self.folder), self.steam(takes=0.3))
            await asyncio.sleep(0.1)
            await self.shots.started(other)  # no thread comes of it, nor another word
            await first
        self.play(dropped)
        self.assertEqual(self.saved(), ["7_1_1_hdr.avif"])
        late, = os.listdir(other)
        self.assertRegex(late, r"^7_\d{14}_hdr\.avif$")

    def test_word_that_comes_late_is_of_no_dropped_one(self):
        """The thread is heard of before Steam's word that it begins, which the frontend passes on."""
        async def scene():
            picture = asyncio.create_task(self.steam(takes=0.2))
            await asyncio.sleep(0.1)
            await self.shots.started(self.folder)
            await picture
        self.play(scene)
        self.assertEqual((self.saved(), len(self.asked), self.told), (["7_1_1_hdr.avif"], 1, []))

    def test_the_game_leaves_meanwhile(self):
        async def scene():
            picture = asyncio.create_task(self.steam())
            await asyncio.sleep(0.01)
            self.shots.listen(False)
            self.assertIsNotNone(self.shots.files)
            self.shots.thread_came()  # of whatever is in front now
            await picture
            while self.shots.tasks:
                await asyncio.sleep(0.01)
            self.assertEqual((self.shots.files, self.shots.threads), (None, None))
        self.play(scene)
        self.assertEqual((self.saved(), len(self.asked)), (["7_1_1_hdr.avif"], 1))

    def test_steams_own_avif_is_taken_should_it_make_one(self):
        steams = avif_screenshot(scene="smptehdbars")

        async def scene():
            self.shots.steams_avif = True
            self.shots.thread_came()
            await asyncio.sleep(0.02)
            path = os.path.join(self.tmp, "steamAbc123.avif")
            pathlib.Path(path).write_bytes(steams)
            await asyncio.sleep(0.05)
            os.unlink(path)  # as Steam does
            self.shots.written(self.folder, "7_1_1.avif")
        self.play(scene)
        self.assertEqual((self.saved(), self.asked), (["7_1_1_hdr.avif"], []))
        self.assert_shown_as(steams)

    def listened(self, *lines, viewer=None):
        """Whether it listens after each of xprop's lines."""
        seen = []

        async def told():
            for prop, value in lines:
                yield (f"{prop}:  not found.\n" if value is None else f"{prop}(CARDINAL) = {value}\n").encode()
                seen.append(self.shots.files is not None)

        async def whole():
            main.state = main.State()
            main.state.viewer_app = viewer
            self.shots = main.state.screenshots
            with unittest.mock.patch.object(main.Screenshots, "open_threads", lambda shots: setattr(shots, "threads", 1)), \
                    unittest.mock.patch.object(main.Screenshots, "close_threads", lambda shots: setattr(shots, "threads", None)):
                await self.shots.read_props(told())
                self.assertEqual(self.shots.files is None, self.shots.threads is None)
                self.shots.listen(False)
            self.assertIsNone(self.shots.files)
        asyncio.run(whole())
        return seen

    def test_only_with_an_hdr_game_in_front(self):
        hdr, app = main.HDR_APP_PROP, main.FOCUSED_APP_PROP
        for name, lines, seen in (
                ("an HDR game", [(hdr, "1"), (app, "7")], [False, True]),
                ("an SDR game", [(hdr, "0"), (app, "7")], [False, False]),
                ("Steam", [(hdr, "1"), (app, "769")], [False, False]),
                ("the viewer", [(hdr, "1"), (app, "9")], [False, False]),
                ("nothing yet", [(hdr, None), (app, None)], [False, False]),
                ("it turns HDR on and off", [(hdr, "0"), (app, "7"), (hdr, "1"), (hdr, "0")], [False, False, True, False]),
                ("Steam's menu and back", [(hdr, "1"), (app, "7"), (app, "769"), (app, "7")], [False, True, False, True])):
            with self.subTest(name):
                self.assertEqual(self.listened(*lines, viewer=9), seen)

    def test_the_setting(self):
        """Nothing is watched with the default, nor once it is chosen again."""
        followed = []

        async def follow(props, read, over):
            followed.append(set(props))
            try:
                await asyncio.sleep(60)
            finally:
                followed.append("ended")

        async def whole():
            main.state = main.State()
            plugin, shots = main.Plugin(), main.state.screenshots
            self.shots = shots
            await shots.follow_setting()
            self.assertIsNone(shots.task)
            for choice, then in (("avif", 1), ("plugin", 1), ("nothing", 1), ("gamescope", 2)):
                await plugin.set_hdr_screenshots(choice)
                await asyncio.sleep(0.01)
                self.assertEqual(len(followed), then, choice)
            self.assertEqual(followed, [{main.HDR_APP_PROP, main.FOCUSED_APP_PROP}, "ended"])
            self.assertIsNone(shots.task)
            await plugin.set_hdr_screenshots("plugin")
            await asyncio.sleep(0.01)
            await plugin._unload()
            self.assertEqual(followed[-1], "ended")
        with unittest.mock.patch.object(main, "follow_root_props", follow), \
                unittest.mock.patch.object(main, "snapshot", dict):
            asyncio.run(whole())
        main.state = main.State()
        main.load_prefs()
        self.assertEqual(main.state.prefs["hdr_screenshots"], "plugin")

    def test_the_folder_is_looked_at_for_the_panel(self):
        """Why nothing can be saved in it, and nothing is made there."""
        async def problem(folder):
            return (await main.Plugin().screenshot_folder_problem(folder))["problem"]
        gone, closed = os.path.join(self.temp, "gone"), os.path.join(self.temp, "closed")
        os.mkdir(closed, 0o500)
        for folder, want in ((self.folder, ""), (self.folder + "/", ""), (gone, "missing"), (closed, "unwritable"),
                             ("", ""), ("Pictures", ""), (None, "")):
            self.assertEqual(asyncio.run(problem(folder)), want, folder)
        self.assertFalse(os.path.exists(gone))

    def test_the_kernel_tells_of_gamescopes_threads(self):
        """Its own events, as the thread takes the name; not another process's, nor another name."""
        name_thread = "import ctypes, threading; threading.Thread(target=lambda: ctypes.CDLL(None).prctl(15, b'%s')).start()"

        class Missing(socket.socket):
            def recvfrom(self, size):
                raise OSError(105, "No buffer space available")

        async def whole():
            main.state = main.State()
            shots = main.state.screenshots
            heard = []
            shots.thread_came = lambda: heard.append(1)
            python = await asyncio.create_subprocess_exec(sys.executable, "-i", "-q", stdin=subprocess.PIPE,
                                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            async def named(name):
                python.stdin.write((name_thread % name + "\n").encode())
                await python.stdin.drain()
                await asyncio.sleep(0.15)
                return len(heard)
            with unittest.mock.patch.object(main, "gamescope_processes", lambda: {python.pid}):
                shots.open_threads()
                self.assertIsNotNone(shots.threads)
                await asyncio.sleep(0.1)
                self.assertEqual(await named("gamescope-other"), 0)
                self.assertEqual(await named("gamescope-scrsh"), 1)
                # Some were missed: it listens anew.
                shots.close_threads()
                shots.threads = missing = Missing(socket.AF_NETLINK, socket.SOCK_DGRAM, main.NETLINK_CONNECTOR)
                with self.assertLogs(main.log, "WARNING"):
                    shots.read_threads()
                self.assertIsNot(shots.threads, missing)
                await asyncio.sleep(0.1)
                self.assertEqual(await named("gamescope-scrsh"), 2)
                shots.gamescopes = {1}
                self.assertEqual(await named("gamescope-scrsh"), 2)
                shots.close_threads()
                self.assertIsNone(shots.threads)
            python.kill()
            await python.wait()
        asyncio.run(whole())


if __name__ == "__main__":
    unittest.main()
