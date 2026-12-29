"""Tests of sound.py, the sound captures without an ffmpeg of their own. Run with:
python3 -m unittest tests.test_sound

They record a PulseAudio sink of their own that no one hears (module-null-sink).
"""

import array
import math
import os
import pathlib
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import unittest.mock
import wave

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import main  # noqa: E402
import sound  # noqa: E402
import zerocopy  # noqa: E402
from tests.test_zerocopy import decode_errors, null_sink, probe  # noqa: E402

SINK = f"screen_recorder_test_{os.getpid()}"


class Times(unittest.TestCase):
    """placed(): when each piece began."""

    PIECE_US = sound.PIECE * 1e6 / sound.RATE

    def off(self, count, true, came):
        """How far off each piece's time is, in ms, for pieces that began at true(n) and are
        told to have at came(n)."""
        samples = bytes(sound.PIECE * 8)
        times = [when for _, when in sound.placed((samples, came(n)) for n in range(count))]
        self.assertEqual(len(times), count)
        return [(when - true(n)) / 1000 for n, when in enumerate(times)]

    def test_pieces_that_come_late_stay_in_place(self):
        """Jitter, and a stall of 0.4 s after which all that waited comes at once: no hole."""
        rng = random.Random(1)
        late = [rng.expovariate(1 / 1000) + max(0, 400_000 - (n - 100) * self.PIECE_US if n >= 100 else 0)
                for n in range(300)]
        off = self.off(300, lambda n: n * self.PIECE_US, lambda n: n * self.PIECE_US + late[n])
        self.assertGreater(max(late), 390_000)
        self.assertLess(max(map(abs, off[:280])), 1)

    def test_the_sound_cards_clock_is_followed(self):
        """27 ppm slow for 30 minutes, 48 ms in all, with jitter."""
        rng = random.Random(1)
        off = self.off(84_000, lambda n: n * self.PIECE_US * 1.000027,
                       lambda n: n * self.PIECE_US * 1.000027 + rng.uniform(0, 1000))
        self.assertLess(max(map(abs, off)), 1)

    def test_a_hole_is_where_it_was(self):
        def true(n):
            return n * self.PIECE_US + (40_000 if n >= 100 else 0) + (300_000 if n >= 200 else 0)
        self.assertLess(max(map(abs, self.off(300, true, true))), 0.01)

    def test_a_server_gone_loses_no_piece(self):
        def pieces():
            yield from ((bytes(sound.PIECE * 8), n * self.PIECE_US) for n in range(30))
            raise RuntimeError("gone")
        got = []
        with self.assertRaisesRegex(RuntimeError, "gone"):
            for piece in sound.placed(pieces()):
                got.append(piece)
        self.assertEqual(len(got), 30)


class Encoding(unittest.TestCase):
    """SoundEncoder: samples into a file, without PulseAudio."""

    @classmethod
    def setUpClass(cls):
        cls.av = zerocopy.AV()

    def encode(self, output, pieces, codec="aac"):
        encoder = sound.SoundEncoder(self.av, output, codec, 160)
        rng = random.Random(1)
        noise = array.array("f", [rng.uniform(-.1, .1) for _ in range(sound.PIECE * 2)]).tobytes()
        for n in range(pieces):
            encoder.put(noise, n * sound.PIECE * 1e6 / sound.RATE)
        return encoder

    def test_it_can_be_used_here(self):
        self.assertEqual(sound.check(self.av), "")

    def test_encoders_are_the_plugins(self):
        self.assertEqual({codec: name.decode() for codec, name in sound.ENCODERS.items()}, main.AUDIO_ENCODERS)

    def beeps(self, codec, pieces, time_of, **more):
        """Where one-piece beeps, in every tenth piece, are in the file's samples alone, in
        ms after the first one: Steam's player looks at no other times. And where they
        should be."""
        with tempfile.TemporaryDirectory() as folder:
            output = os.path.join(folder, "sound.mka")
            encoder = sound.SoundEncoder(self.av, output, codec, 160, **more)
            for n in range(pieces):
                level = 0 if n % 10 else .5
                tone = [level * math.sin(2 * math.pi * 1000 * i / sound.RATE) for i in range(sound.PIECE)]
                encoder.put(array.array("f", [v for v in tone for _ in "LR"]).tobytes(), time_of(n))
            encoder.finish()
            self.assertEqual(decode_errors(output), "")
            times = [int(line.strip(",")) for line in probe(output, "packet=pts")]
            length = 1000 * (1024 if codec == "aac" else 960) / sound.RATE
            for n, when in enumerate(times):  # no holes for a player that does look at them
                self.assertAlmostEqual(when - times[0], n * length, delta=1.1)
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", output, "-ac", "1", "-f", "s16le", "-"],
                                 capture_output=True, check=True).stdout
        found, quiet = [], sound.RATE
        for i, value in enumerate(array.array("h", raw)):
            quiet += 1
            if abs(value) > 5000:
                if quiet > 1000:
                    found.append(i * 1000 / sound.RATE)
                quiet = 0
        return [at - found[0] for at in found], [time_of(n) / 1000 for n in range(0, pieces, 10)]

    def test_a_hole_is_filled(self):
        """What comes after a hole, a long one, and times that overlap is where it belongs."""
        def time_of(n):
            return n * sound.PIECE * 1e6 / sound.RATE + (
                2_500_000 if n >= 75 else 470_000 if n >= 55 else 500_000 if n >= 25 else 0)
        for codec, mono in (("aac", False), ("opus", False), ("aac", True)):
            with self.subTest(codec, mono=mono):
                found, true = self.beeps(codec, 100, time_of, mono=mono)
                self.assertEqual(len(found), len(true))
                for at, expected in zip(found, true):
                    self.assertAlmostEqual(at, expected, delta=1.5)

    def test_a_microphones_two_channels_are_made_one(self):
        """By libswresample as here, and here where it is not to be had or fails."""
        rng = random.Random(5)
        pieces = [array.array("f", [rng.uniform(-1, 1) for _ in range(2 * count)]) for count in (sound.PIECE, 1, 700, sound.PIECE)]
        for codec, gain in sound.MONO_GAIN.items():
            want = [[(left + right) * gain for left, right in zip(piece[0::2], piece[1::2])] for piece in pieces]
            lib = types.SimpleNamespace(util=self.av.util, codec=types.SimpleNamespace())
            mixed = sound.Mono(self.av, gain)
            self.assertTrue(mixed.context)
            broken = sound.Mono(self.av, gain)
            broken.lib = types.SimpleNamespace(swr_convert=lambda *args: -22, swr_free=self.av.codec.swr_free)
            missing = sound.Mono(lib, gain)
            self.assertFalse(missing.context)
            for name, mono in (("library", mixed), ("broken", broken), ("missing", missing)):
                with self.subTest(codec, by=name):
                    for piece, expected in zip(pieces, want):
                        made = mono(piece.tobytes())
                        self.assertEqual(len(made), len(expected))
                        self.assertLess(max(abs(a - b) for a, b in zip(made, expected)), 5e-7)
                    mono.close()
                    mono.close()
                    self.assertFalse(mono.context)

    def test_the_cards_clock_is_made_up_for_unheard(self):
        """A clock 500 ppm off, 10 ms in the end: a sample at a time, never silence."""
        for ppm in (500, -500):
            with self.subTest(ppm):
                added = []
                add = sound.SoundEncoder.add

                def noted(encoder, samples):
                    added.append(len(samples) // 2)
                    add(encoder, samples)
                with unittest.mock.patch.object(sound.SoundEncoder, "add", noted):
                    found, true = self.beeps("aac", 1000, lambda n: n * sound.PIECE * 1e6 / sound.RATE * (1 + ppm / 1e6))
                self.assertLessEqual({*added}, {sound.PIECE, sound.PIECE + (1 if ppm > 0 else -1)})
                self.assertGreater(len({*added}), 1)
                self.assertLess(max(abs(at - expected) for at, expected in zip(found, true)), 3.5)

    def test_a_full_drive_is_told(self):
        encoder = self.encode("/dev/full", 0)
        with self.assertRaises(RuntimeError) as caught:
            for n in range(2000):
                encoder.put(bytes(sound.PIECE * 8), n * 21333.3)
            encoder.finish()
        self.assertIn("writing the sound: No space left on device", str(caught.exception))
        self.assertEqual(main.log_reason(f"zerocopy: {caught.exception}")["code"], "space")
        encoder.close()

    def test_an_error_elsewhere_still_ends_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            output = os.path.join(folder, "sound.mka")
            self.encode(output, 30).close()
            self.assertEqual(decode_errors(output), "")
            self.assertTrue(probe(output, "stream_tags=DURATION")[0])  # in the trailer


class Recording(unittest.TestCase):
    """Recorder: a sink's monitor into a file."""

    @classmethod
    def setUpClass(cls):
        cls.av, cls.pulse = zerocopy.AV(), sound.open_pulse()
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.module = null_sink(SINK)
        cls.addClassCleanup(subprocess.run, ["pactl", "unload-module", cls.module], check=False)
        # Left and right unlike: a burst of noise a second, and a tone between them.
        rng, samples = random.Random(2), array.array("h")
        tone = array.array("h", [int(3000 * math.sin(n * 0.0654)) for n in range(48000)])
        for second in range(20):
            for n in range(48000):
                left = rng.randrange(-20000, 20000) if n < 1000 else 0
                samples.extend((left, tone[n] if 12000 <= n < 36000 else 0))
        cls.wav = os.path.join(cls.folder.name, "played.wav")
        with wave.open(cls.wav, "wb") as handle:
            handle.setnchannels(2)
            handle.setsampwidth(2)
            handle.setframerate(48000)
            handle.writeframes(samples.tobytes())

    def play(self):
        player = subprocess.Popen(["paplay", f"--device={SINK}", self.wav])
        self.addCleanup(player.wait)
        self.addCleanup(player.terminate)
        time.sleep(0.4)

    def recorder(self, name, codec="aac", mono=False, device=f"{SINK}.monitor", **more):
        output = os.path.join(self.folder.name, name)
        recorder = sound.Recorder(self.av, self.pulse, device, output, codec, 160, mono, **more)
        self.addCleanup(recorder.stop, 5)
        return recorder, output

    def test_the_file_is_as_ffmpegs(self):
        """Its stream, first times and loudness, for the game's sound and for a
        microphone's one channel."""
        self.play()
        made = []
        for codec in sound.ENCODERS:
            for mono in (False, True):
                recorder, ours = self.recorder(f"{codec}{mono}.mka", codec, mono)
                theirs = os.path.join(self.folder.name, f"{codec}{mono}-ffmpeg.mka")
                command = main.mic_cmd(f"{SINK}.monitor", theirs, True, main.audio_args(codec)) if mono else \
                    main.audio_cmd(SINK, theirs, main.audio_args(codec))
                ffmpeg = subprocess.Popen(command, stderr=subprocess.DEVNULL)
                made.append((codec, mono, recorder, ffmpeg, ours, theirs))
        time.sleep(3.5)
        for *_, recorder, ffmpeg, _, _ in made:
            self.assertTrue(recorder.stop(5))
            ffmpeg.send_signal(signal.SIGINT)
        stream = "stream=codec_name,profile,sample_fmt,sample_rate,channels,channel_layout,initial_padding," \
                 "start_time,time_base,extradata_size"
        for codec, mono, recorder, ffmpeg, ours, theirs in made:
            ffmpeg.wait()
            with self.subTest(codec=codec, mono=mono):
                self.assertEqual(recorder.error, "")
                self.assertEqual(probe(ours, stream), probe(theirs, stream))
                self.assertEqual(probe(ours, "packet=pts,duration,flags")[:2], probe(theirs, "packet=pts,duration,flags")[:2])
                self.assertTrue(probe(ours, "stream_tags=DURATION")[0])
                self.assertEqual(decode_errors(ours), "")
                levels = []
                for path in (ours, theirs):
                    # The tone's (500 Hz): one file may have a burst of noise more than the other.
                    out = subprocess.run(["ffmpeg", "-nostdin", "-i", path, "-af", "bandpass=f=500:width_type=h:w=20,"
                                          "volumedetect", "-f", "null", "-"], capture_output=True, text=True).stderr
                    levels.append(float(out.split("max_volume:")[1].split()[0]))
                self.assertAlmostEqual(levels[0], levels[1], delta=1)

    def test_times_are_real(self):
        """Bursts a second apart are a second apart in the file, which begins when it says
        and is as long as it was recorded."""
        self.play()
        recorder, output = self.recorder("times.mka")
        self.assertTrue(recorder.ready.wait(5))
        self.assertLess(abs(time.time() - recorder.start), 0.2)
        time.sleep(5.3)
        self.assertTrue(recorder.stop(5))
        ended = time.time()
        self.assertEqual(recorder.error, "")
        lines = probe(output, "packet=pts,duration")
        last = sum(int(part) for part in lines[-1].strip(",").split(",")[:2]) / 1000
        self.assertAlmostEqual(recorder.start + last, ended, delta=0.15)
        times = [int(line.split(",")[0]) for line in lines]
        # No holes: the packets keep to one line.
        off = [t - n * 1024 / 48 for n, t in enumerate(times)]
        self.assertLess(max(off[1:-1]) - min(off[1:-1]), 2)

    def test_a_microphone_is_opened_after_the_sound(self):
        """Its waking would hold the sound up; a sound that does not open holds it up no longer
        than OPEN_WAIT_SEC, and one that fails not at all."""
        opened, real = [], sound.Source

        def source(pulse, device):
            time.sleep({"never": 1, "broken": 0}.get(device, 0.3 if device.startswith("slow:") else 0))
            if device in ("never", "broken"):
                raise RuntimeError("PulseAudio: No such entity")
            made = real(pulse, device.removeprefix("slow:"))
            opened.append(device)
            return made
        monitor = f"{SINK}.monitor"
        with unittest.mock.patch.object(sound, "Source", source):
            for first, limit in ((f"slow:{monitor}", None), ("broken", 0.3), ("never", sound.OPEN_WAIT_SEC + 0.3)):
                with self.subTest(first=first):
                    opened.clear()
                    began = time.monotonic()
                    game, _ = self.recorder("first.mka", device=first)
                    mic, output = self.recorder("second.mka", device=monitor, after=game)
                    self.assertTrue(mic.opened.wait(5))
                    if limit is None:
                        self.assertEqual(opened, [first, monitor])
                    else:
                        self.assertLess(time.monotonic() - began, limit)
                    self.assertTrue(mic.ready.wait(5))
                    time.sleep(0.2)
                    self.assertTrue(mic.stop(5))
                    self.assertEqual(mic.error, "")
                    self.assertEqual(decode_errors(output), "")
                    game.stop(5)

    def test_paused_its_device_is_closed_and_the_file_silent(self):
        """What is heard after a pause is where it was heard, as if nothing had been left out."""
        def open_streams():
            told = subprocess.run(["pactl", "list", "source-outputs"], capture_output=True, text=True, check=True,
                                  env={**os.environ, "LC_ALL": "C"}).stdout
            return told.count(f'application.process.id = "{os.getpid()}"')
        self.play()
        steady, whole = self.recorder("steady.mka")
        recorder, output = self.recorder("paused.mka")
        self.assertTrue(steady.ready.wait(5) and recorder.ready.wait(5))
        time.sleep(1.5)
        self.assertEqual(open_streams(), 2)
        recorder.pause()
        off = time.time() - recorder.start
        time.sleep(2.3)
        self.assertEqual(open_streams(), 1)
        recorder.resume(f"{SINK}.monitor")
        on = time.time() - recorder.start
        time.sleep(2.5)
        recorder.pause()
        time.sleep(1.2)
        began = time.monotonic()
        self.assertTrue(recorder.stop(5) and steady.stop(5))
        self.assertLess(time.monotonic() - began, 0.5)
        self.assertEqual((recorder.error, steady.error), ("", ""))
        self.assertEqual(decode_errors(output), "")
        times = [int(line.split(",")[0]) for line in probe(output, "packet=pts")]
        off_line = [t - n * 1024 / 48 for n, t in enumerate(times)]
        self.assertLess(max(off_line[1:-1]) - min(off_line[1:-1]), 2)

        def bursts(path, start):
            """When the left channel's bursts begin, from the paused recording's start on."""
            pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-af", "pan=mono|c0=c0", "-f", "s16le", "-"],
                                 capture_output=True, check=True).stdout
            samples, found = array.array("h", pcm), []
            for n, sample in enumerate(samples):
                if abs(sample) > 3000 and (not found or n - found[-1] > 24000):
                    found.append(n)
            return [n / 48000 + start - recorder.start for n in found]
        every, heard = bursts(whole, steady.start), bursts(output, recorder.start)
        self.assertFalse([at for at in heard if off + 0.1 < at < on], heard)
        for late in (False, True):
            self.assertTrue([at for at in heard if (at > on) == late], heard)
        for at in heard[1:]:  # the first may have been cut into
            if at > on + 0.8 or at < off:
                self.assertLess(min(abs(at - other) for other in every), 0.01, (heard, every))

    def test_it_stops_at_once_without_sound(self):
        """Nothing plays: a monitor may tell nothing at all."""
        recorder, _ = self.recorder("silent.mka")
        time.sleep(0.3)
        began = time.monotonic()
        self.assertTrue(recorder.stop(5))
        self.assertLess(time.monotonic() - began, 0.5)
        self.assertEqual(recorder.error, "")
        began = time.monotonic()
        recorder, _ = self.recorder("none.mka")
        self.assertTrue(recorder.stop(5))  # before it is connected
        self.assertLess(time.monotonic() - began, 0.5)
        self.assertEqual(recorder.error, "")

    def test_a_device_gone_does_not_end_it(self):
        """The server moves the recording to another device, as it does ffmpeg's."""
        name = SINK + "_gone"
        module = null_sink(name)
        try:
            recorder, output = self.recorder("moved.mka", device=f"{name}.monitor")
            self.assertTrue(recorder.ready.wait(5))
            time.sleep(0.3)
        finally:
            subprocess.run(["pactl", "unload-module", module], check=False)
        time.sleep(0.7)
        self.assertTrue(recorder.stop(5))
        self.assertEqual(recorder.error, "")
        self.assertEqual(decode_errors(output), "")
        self.assertTrue(probe(output, "stream_tags=DURATION")[0])

    def test_a_server_gone_is_told_and_the_file_ended(self):
        self.play()
        recorder, output = self.recorder("gone.mka")
        self.assertTrue(recorder.ready.wait(5))
        time.sleep(0.5)
        with unittest.mock.patch.object(self.pulse, "pa_context_get_state", lambda context: sound.PA_CONTEXT_FAILED):
            recorder.thread.join(5)
        self.assertFalse(recorder.thread.is_alive())
        self.assertIn("PulseAudio", recorder.error)
        self.assertEqual(decode_errors(output), "")
        self.assertTrue(probe(output, "stream_tags=DURATION")[0])

    def test_killed_it_leaves_what_it_wrote(self):
        self.play()
        output = os.path.join(self.folder.name, "killed.mka")
        code = f"import sys, time; sys.path.insert(0, {str(ROOT)!r}); import sound, zerocopy; " \
               f"sound.Recorder(zerocopy.AV(), sound.open_pulse(), '{SINK}.monitor', {output!r}); time.sleep(60)"
        process = subprocess.Popen([sys.executable, "-c", code])
        time.sleep(3.5)
        process.kill()
        process.wait()
        self.assertEqual(decode_errors(output), "")
        self.assertGreater(len(probe(output, "packet=pts")), 60)  # up to the last closed cluster


if __name__ == "__main__":
    unittest.main()
