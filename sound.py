"""The game's sound or a microphone into a Matroska file, for zerocopy.py: recorded from
PulseAudio (PipeWire's) through libpulse and encoded by libavcodec in a thread, with the
FFmpeg libraries that zerocopy.py has loaded already. The plugin's ffmpeg sound captures
(main.audio_cmd, mic_cmd) are processes of their own, about 23 MiB each, nearly all of it
the libraries ffmpeg loads (2026-12-23). The files are the same.

When a sample was heard is not counted from the samples before it: a sound card's clock
is not the system's (16-27 ppm off, 29-44 ms in 30 minutes, 2026-12-14). Each piece's time
is when it came, less its own length and what waits behind it; placed() tells one that
only came late from one after a hole. Steam's player looks at no time but the first: it
plays what comes after a hole at once, and all that follows is early (0.15 s after an
external display was plugged in and out, 2026-12-23). So the file has no holes:
SoundEncoder keeps the samples in place by adding silence and taking samples out.

The latency libpulse tells is not used: its interpolation was up to 34 ms off in a
recording's first seconds, where the times of arrival were within 3 ms (2026-12-23).

FFmpeg's fields used here sit at the same offsets in 8.1 and 9.0, as zerocopy.py's do;
check() looks at them.
"""
import array
import collections
import ctypes as C
import math
import signal
import threading
import time

from zerocopy import AVERROR_EAGAIN, AVERROR_EOF, FRAME_PTS, Muxer, at

vp = C.c_void_p
RATE = 48000
CHANNELS = 2  # as ffmpeg's pulse input records, whatever the device has
# Samples in a piece.
PIECE = 1024
OPEN_WAIT_SEC = 0.5  # at most, for the device opened before (Recorder's after)
PAUSED_FILL_SEC = 1  # how often a paused recording gets its silence
ENCODERS = {"aac": b"aac", "opus": b"libopus"}  # main.AUDIO_ENCODERS
# Pieces kept back until it is known how late each came: 0.5 s. A busy computer hands them
# over that much late, and all at once then.
KEPT_BACK = RATE // 2 // PIECE
# Samples off their place: from FAR on made up for at once, with silence or by leaving
# some out; from NEAR on by one sample a piece (1 ms a second), which is not heard. The
# card's clock is made up for that way, the times' jitter not at all.
FAR, NEAR = RATE // 100, RATE // 500

# libavcodec and libavutil: AVCodecContext, AVFrame, AVChannelLayout.
CTX_SAMPLE_RATE, CTX_SAMPLE_FORMAT, CTX_CHANNEL_LAYOUT, CTX_FRAME_SIZE, CTX_INITIAL_PADDING = 344, 348, 352, 376, 396
FRAME_DATA, FRAME_LINESIZE, FRAME_SAMPLES, FRAME_FORMAT, FRAME_SAMPLE_RATE, FRAME_CHANNEL_LAYOUT = \
    0, 64, 112, 116, 180, 384
LAYOUT_CHANNELS, LAYOUT_BYTES = 4, 24
SAMPLE_NONE, SAMPLE_FLOAT, SAMPLE_FLOAT_PLANAR = -1, 3, 8  # AV_SAMPLE_FMT_NONE, FLT, FLTP
SAMPLE_FORMATS = {"aac": SAMPLE_FLOAT_PLANAR, "opus": SAMPLE_FLOAT}  # what each encoder takes
SAMPLE_BYTES = 4
# Of left + right, in a microphone's mono: what ffmpeg's -ac 1 makes for each encoder. It
# keeps the power for one that takes floats, and from clipping for one it gives integers.
MONO_GAIN = {"aac": math.sqrt(0.5), "opus": 0.5}

PA_CONTEXT_READY, PA_CONTEXT_FAILED = 4, 5  # and TERMINATED, 6
PA_STREAM_READY, PA_STREAM_FAILED = 2, 3  # and TERMINATED, 4
PA_CONTEXT_NOAUTOSPAWN = 1
PA_STREAM_ADJUST_LATENCY = 0x2000  # the device's buffer is for pieces of the size asked for
PA_SAMPLE_FLOAT32LE = 5
UNSET = 0xFFFFFFFF


class Spec(C.Structure):
    """pa_sample_spec."""
    _fields_ = [("format", C.c_int), ("rate", C.c_uint32), ("channels", C.c_uint8)]


class BufferAttr(C.Structure):
    """pa_buffer_attr."""
    _fields_ = [(name, C.c_uint32) for name in ("maxlength", "tlength", "prebuf", "minreq", "fragsize")]


def open_pulse():
    """libpulse, with the functions used here typed; OSError without it."""
    lib = C.CDLL("libpulse.so.0")
    for name, res, args in [
        ("pa_mainloop_new", vp, []), ("pa_mainloop_free", None, [vp]), ("pa_mainloop_get_api", vp, [vp]),
        ("pa_mainloop_iterate", C.c_int, [vp, C.c_int, vp]), ("pa_mainloop_wakeup", None, [vp]),
        ("pa_context_new", vp, [vp, C.c_char_p]), ("pa_context_unref", None, [vp]),
        ("pa_context_connect", C.c_int, [vp, C.c_char_p, C.c_int, vp]), ("pa_context_disconnect", None, [vp]),
        ("pa_context_get_state", C.c_int, [vp]), ("pa_context_errno", C.c_int, [vp]),
        ("pa_strerror", C.c_char_p, [C.c_int]),
        ("pa_stream_new", vp, [vp, C.c_char_p, vp, vp]), ("pa_stream_unref", None, [vp]),
        ("pa_stream_connect_record", C.c_int, [vp, C.c_char_p, vp, C.c_int]), ("pa_stream_disconnect", C.c_int, [vp]),
        ("pa_stream_get_state", C.c_int, [vp]), ("pa_stream_readable_size", C.c_size_t, [vp]),
        ("pa_stream_peek", C.c_int, [vp, C.POINTER(vp), C.POINTER(C.c_size_t)]), ("pa_stream_drop", C.c_int, [vp]),
    ]:
        function = getattr(lib, name)
        function.restype, function.argtypes = res, args
    return lib


def placed(pieces):
    """(samples, the first one's time in us) for a Source's pieces. A piece can come late
    but never early, so its time is the earliest that it or one of the next KEPT_BACK
    says, all counted from their samples; after a hole they are all later."""
    kept, before = collections.deque(), 0.0

    def first():
        samples, at, _ = kept[0]
        late = min(late for _, _, late in kept)
        kept.popleft()
        return samples, at + late

    try:
        for samples, heard in pieces:
            kept.append((samples, before, heard - before))
            before += len(samples) // (CHANNELS * SAMPLE_BYTES) * 1e6 / RATE
            if len(kept) > KEPT_BACK:
                yield first()
    except RuntimeError as error:  # the server is gone: what it told is still to be kept
        ended = error
    else:
        ended = None
    while kept:
        yield first()
    if ended is not None:
        raise ended


class Source:
    """A PulseAudio device being recorded, in pieces, for one thread; wake() is for others."""

    def __init__(self, pulse, device):
        self.pulse = pulse
        self.loop = self.context = self.stream = None
        self.stopped = threading.Event()
        self.lock = threading.Lock()  # wake() while the loop is freed
        try:
            self.loop = pulse.pa_mainloop_new()
            self.context = pulse.pa_context_new(pulse.pa_mainloop_get_api(self.loop), b"Screen Recorder")
            if not self.context or pulse.pa_context_connect(self.context, None, PA_CONTEXT_NOAUTOSPAWN, None) < 0:
                raise RuntimeError(f"PulseAudio: {self.why()}")
            self.until(lambda: pulse.pa_context_get_state(self.context) == PA_CONTEXT_READY)
            self.stream = pulse.pa_stream_new(self.context, b"record",
                                              C.byref(Spec(PA_SAMPLE_FLOAT32LE, RATE, CHANNELS)), None)
            wanted = BufferAttr(UNSET, UNSET, UNSET, UNSET, PIECE * CHANNELS * SAMPLE_BYTES)
            if not self.stream or pulse.pa_stream_connect_record(self.stream, device.encode(), C.byref(wanted),
                                                                 PA_STREAM_ADJUST_LATENCY) < 0:
                raise RuntimeError(f"PulseAudio: {self.why()}")
            self.until(lambda: pulse.pa_stream_get_state(self.stream) == PA_STREAM_READY)
        except BaseException:
            self.close()
            raise

    def why(self):
        code = self.pulse.pa_context_errno(self.context) if self.context else 0
        return self.pulse.pa_strerror(code).decode("utf-8", "replace")

    def turn(self):
        """What comes next from the server, waited for; RuntimeError once it is gone."""
        if self.pulse.pa_mainloop_iterate(self.loop, 1, None) < 0:
            raise RuntimeError("PulseAudio: the connection ended")
        if self.pulse.pa_context_get_state(self.context) >= PA_CONTEXT_FAILED or \
                (self.stream and self.pulse.pa_stream_get_state(self.stream) >= PA_STREAM_FAILED):
            raise RuntimeError(f"PulseAudio: {self.why()}")

    def until(self, reached):
        while not reached() and not self.stopped.is_set():
            self.turn()

    def pieces(self):
        """(samples as interleaved float bytes, the first one's time in monotonic us) until wake()."""
        pulse = self.pulse
        data, size = vp(), C.c_size_t()
        while True:
            self.until(lambda: pulse.pa_stream_readable_size(self.stream) not in (0, C.c_size_t(-1).value))
            if self.stopped.is_set():
                return
            if pulse.pa_stream_peek(self.stream, C.byref(data), C.byref(size)) < 0:
                raise RuntimeError(f"PulseAudio: {self.why()}")
            if not size.value:
                self.turn()
                continue
            samples = None
            if data.value:  # else a hole: no sound, only its length
                # All that waits has just been heard, this piece first.
                waiting = pulse.pa_stream_readable_size(self.stream) // (CHANNELS * SAMPLE_BYTES)
                heard = time.monotonic_ns() / 1000 - waiting * 1e6 / RATE
                samples = C.string_at(data, size.value)
            pulse.pa_stream_drop(self.stream)
            if samples:
                yield samples, heard

    def wake(self):
        """End pieces(), from another thread or before it is asked."""
        self.stopped.set()
        with self.lock:
            if self.loop:
                self.pulse.pa_mainloop_wakeup(self.loop)

    def close(self):
        pulse = self.pulse
        if self.stream:
            pulse.pa_stream_disconnect(self.stream)
            pulse.pa_stream_unref(self.stream)
        if self.context:
            pulse.pa_context_disconnect(self.context)
            pulse.pa_context_unref(self.context)
        with self.lock:
            if self.loop:
                pulse.pa_mainloop_free(self.loop)
            self.loop = self.context = self.stream = None


def type_frames(av):
    """libavutil's functions for frames of sound."""
    av.util.av_frame_get_buffer.argtypes = [vp, C.c_int]
    av.util.av_frame_make_writable.argtypes = [vp]
    av.util.av_channel_layout_copy.argtypes = [vp, vp]


def open_encoder(av, codec, channels, kbps):
    """An encoder's AVCodecContext, open."""
    u, c = av.util, av.codec
    encoder = c.avcodec_find_encoder_by_name(ENCODERS[codec])
    if not encoder:
        raise RuntimeError(f"FFmpeg has no {ENCODERS[codec].decode()}")
    context = vp(c.avcodec_alloc_context3(encoder))
    try:
        av.check(u.av_opt_set_int(context, b"b", kbps * 1000, 0), "the sound's bit rate")
        av.check(u.av_opt_set_int(context, b"ar", RATE, 0), "the sound's rate")
        av.check(u.av_opt_set(context, b"ch_layout", b"mono" if channels == 1 else b"stereo", 0), "the sound's channels")
        at(context.value, CTX_SAMPLE_FORMAT, C.c_int).value = SAMPLE_FORMATS[codec]
        av.check(c.avcodec_open2(context, encoder, None), ENCODERS[codec].decode())
    except BaseException:
        c.avcodec_free_context(C.byref(context))
        raise
    return context


class Mono:
    """(left + right) * gain of interleaved float bytes, as an array: by libswresample, or
    here where that cannot (45 times as long, 2026-12-27)."""

    def __init__(self, av, gain):
        self.gain, self.context, self.lib = gain, vp(), av.codec
        try:
            # libavcodec's own, found through it: its version is not to be known.
            alloc, matrix, init = (getattr(self.lib, "swr_" + name) for name in ("alloc_set_opts2", "set_matrix", "init"))
            self.lib.swr_convert.argtypes = [vp, vp, C.c_int, vp, C.c_int]
            self.lib.swr_free.argtypes = [vp]
            alloc.argtypes = [vp, vp, C.c_int, C.c_int, vp, C.c_int, C.c_int, C.c_int, vp]
            matrix.argtypes, init.argtypes = [vp, vp, C.c_int], [vp]
            av.util.av_channel_layout_default.argtypes = [vp, C.c_int]
            stereo, mono = (C.create_string_buffer(LAYOUT_BYTES) for _ in range(2))
            av.util.av_channel_layout_default(stereo, 2)
            av.util.av_channel_layout_default(mono, 1)
            if (alloc(C.byref(self.context), mono, SAMPLE_FLOAT, RATE, stereo, SAMPLE_FLOAT, RATE, 0, None) < 0
                    or matrix(self.context, (C.c_double * 2)(gain, gain), 2) < 0 or init(self.context) < 0):
                self.close()
        except AttributeError:
            self.context = vp()

    def __call__(self, samples):
        stereo = array.array("f", samples)
        count = len(stereo) // 2
        if self.context:
            mono = array.array("f", bytes(count * SAMPLE_BYTES))
            made = self.lib.swr_convert(self.context, C.byref(vp(mono.buffer_info()[0])), count,
                                        C.byref(vp(stereo.buffer_info()[0])), count)
            if made == count:
                return mono
            self.close()
        return array.array("f", [(left + right) * self.gain for left, right in zip(stereo[0::2], stereo[1::2])])

    def close(self):
        if self.context:
            self.lib.swr_free(C.byref(self.context))


class SoundEncoder:
    """Stereo samples, as they come, into an encoded file without holes, each where its
    time puts it. output: the file's path, or zerocopy.Replay.into's."""

    def __init__(self, av, output, codec, kbps, mono=False, what="sound"):
        self.av, self.mono, self.channels = av, Mono(av, MONO_GAIN[codec]) if mono else None, 1 if mono else CHANNELS
        self.planar = SAMPLE_FORMATS[codec] == SAMPLE_FLOAT_PLANAR
        u, c = av.util, av.codec
        type_frames(av)
        self.context = open_encoder(av, codec, self.channels, kbps)
        self.frame, self.packet = vp(u.av_frame_alloc()), vp(c.av_packet_alloc())
        self.muxer = None
        try:
            self.size = at(self.context.value, CTX_FRAME_SIZE, C.c_int).value
            at(self.frame.value, FRAME_SAMPLES, C.c_int).value = self.size
            at(self.frame.value, FRAME_FORMAT, C.c_int).value = SAMPLE_FORMATS[codec]
            at(self.frame.value, FRAME_SAMPLE_RATE, C.c_int).value = RATE
            av.check(u.av_channel_layout_copy(self.frame.value + FRAME_CHANNEL_LAYOUT,
                                              self.context.value + CTX_CHANNEL_LAYOUT), "the sound's channels")
            av.check(u.av_frame_get_buffer(self.frame, 0), "a frame of sound")
            self.muxer = output(av, self.context, RATE, at(self.context.value, CTX_INITIAL_PADDING, C.c_int).value,
                                what) if callable(output) else Muxer(av, self.context, output, RATE, what)
        except BaseException:
            self.close()
            raise
        self.waiting = array.array("f")  # samples short of a frame
        self.taken = self.sent = 0  # samples taken in, and given to the encoder
        self.leaving_out = False

    def put(self, samples, at_us):
        """A piece: interleaved stereo float bytes, and its first sample's time in us,
        counted from the first piece's."""
        piece = self.mono(samples) if self.mono else array.array("f", samples)
        off = round(at_us * RATE / 1e6) - self.taken  # above 0: there is a hole before it
        if abs(off) < FAR and not self.leaving_out:
            off = 0 if abs(off) < NEAR else 1 if off > 0 else -1
        held = len(piece)
        if off == 1:
            piece = piece[:self.channels] + piece  # its first sample twice, for no step to 0
        elif off < 0:
            piece = piece[-off * self.channels:]
        self.leaving_out = -off * self.channels > held  # the rest from the next piece
        self.silence(off if off > 1 else 0)
        self.add(piece)

    def fill(self, at_us):
        """Silence up to there, counted as put's."""
        self.silence(round(at_us * RATE / 1e6) - self.taken)

    def silence(self, samples):
        while samples > 0:
            now = min(samples, RATE)  # a long hole a second at a time
            self.add(array.array("f", bytes(now * self.channels * SAMPLE_BYTES)))
            samples -= now

    def add(self, samples):
        self.taken += len(samples) // self.channels
        together, frame = self.waiting + samples, self.size * self.channels
        whole = len(together) // frame * frame
        for first in range(0, whole, frame):
            self.send(together[first:first + frame])
        self.waiting = together[whole:]

    def send(self, samples):
        """A frame, or the last shorter one."""
        u, frame = self.av.util, self.frame.value
        self.av.check(u.av_frame_make_writable(self.frame), "a frame of sound")
        count = len(samples) // self.channels
        at(frame, FRAME_SAMPLES, C.c_int).value = count
        parts = [samples[channel::self.channels] for channel in range(self.channels)] if self.planar else [samples]
        for index, part in enumerate(parts):
            address, _ = part.buffer_info()
            C.memmove(at(frame, FRAME_DATA + 8 * index, vp).value, address, len(part) * SAMPLE_BYTES)
        at(frame, FRAME_PTS, C.c_int64).value = self.sent
        self.sent += count
        self.av.check(self.av.codec.avcodec_send_frame(self.context, self.frame), "encoding the sound")
        self.drain()

    def drain(self):
        c = self.av.codec
        while True:
            result = c.avcodec_receive_packet(self.context, self.packet)
            if result < 0:
                if result not in (AVERROR_EAGAIN, AVERROR_EOF):
                    self.av.check(result, "encoding the sound")
                return
            try:
                self.muxer.put(self.packet)
            finally:
                c.av_packet_unref(self.packet)

    def finish(self):
        """What is short of a frame, what the encoder holds, and the file ended."""
        if self.waiting:
            self.send(self.waiting)
        if self.sent:
            self.av.codec.avcodec_send_frame(self.context, None)
            self.drain()
        self.muxer.close()

    def close(self):
        """Ends the file as it is, if finish() has not; raises nothing."""
        if self.muxer is not None:
            try:
                self.muxer.close()
            except RuntimeError:
                pass
        if self.mono:
            self.mono.close()
        self.av.codec.av_packet_free(C.byref(self.packet))
        self.av.util.av_frame_free(C.byref(self.frame))
        self.av.codec.avcodec_free_context(C.byref(self.context))


class Recorder:
    """One sound, recorded into output in a thread of its own until stop().

    start: the first sample's real time in seconds, set by the time ready is; error: why
    it ended by itself, which ends no other recording. told(self) is called from the
    thread at both. after: another Recorder whose device is opened first (OPEN_WAIT_SEC):
    a microphone takes about 0.4 s to wake, and a sound opened along with it waited too.

    pause() closes the device, and resume() opens it or another one: silence between."""

    def __init__(self, av, pulse, device, output, codec="aac", kbps=160, mono=False, what="sound",
                 told=lambda recorder: None, after=None):
        self.what, self.told, self.after = what, told, after
        self.start, self.error = None, ""
        self.first = None  # start on the monotonic clock, in us
        self.opened = threading.Event()  # its device is, or never will be
        self.ready = threading.Event()  # started, or failed to
        self.source, self.stopping, self.paused = None, threading.Event(), False
        self.lock = threading.Lock()
        self.changed = threading.Condition(self.lock)  # stopping or paused has
        self.device = device
        self.settings = av, pulse, device, output, codec, kbps, mono
        self.thread = threading.Thread(target=self.run, daemon=True, name=what)
        self.thread.start()

    def run(self):
        # SIGINT and SIGTERM are for the main thread, which ends the recording.
        signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM))
        try:
            self.record(*self.settings)
        except Exception as error:  # whatever it is, the plugin has to be told that it ended
            self.error = str(error) or type(error).__name__
            self.told(self)
        finally:
            self.opened.set()
            self.ready.set()

    def record(self, av, pulse, device, output, codec, kbps, mono):
        encoder = SoundEncoder(av, output, codec, kbps, mono, self.what)
        source = None
        try:
            if self.after is not None:
                self.after.opened.wait(OPEN_WAIT_SEC)
            while device:
                source = Source(pulse, device)
                self.opened.set()
                with self.lock:
                    self.source = source
                    if self.stopping.is_set() or self.paused:
                        source.wake()
                for samples, when in placed(self.begun(source.pieces())):
                    encoder.put(samples, when - self.first)
                with self.lock:
                    self.source = None
                source.close()
                source = None
                device = self.next_device(encoder)
            encoder.finish()
        finally:
            with self.lock:
                self.source = None
            if source is not None:
                source.close()
            encoder.close()

    def next_device(self, encoder):
        """The one resume() gives, waited for with silence written as time goes on: all at
        once it would take the video's threads their time. "" once stopped."""
        while True:
            with self.lock:
                self.changed.wait_for(lambda: self.stopping.is_set() or not self.paused, PAUSED_FILL_SEC)
                if self.stopping.is_set():
                    return ""
                if not self.paused:
                    return self.device
            if self.first is not None:
                encoder.fill(time.monotonic_ns() / 1000 - self.first)

    def begun(self, pieces):
        """The pieces; the first one's time is the recording's start, told at once."""
        for samples, heard in pieces:
            if self.first is None:
                self.first = heard
                self.start = time.time() + (heard - time.monotonic_ns() / 1000) / 1e6
                self.ready.set()
                self.told(self)
            yield samples, heard

    def pause(self):
        with self.lock:
            self.paused = True
            if self.source is not None:
                self.source.wake()

    def resume(self, device):
        with self.lock:
            self.device, self.paused = device, False
            self.changed.notify_all()

    def stop(self, timeout=None):
        """End it; whether its file was ended within timeout."""
        with self.lock:
            self.stopping.set()
            self.changed.notify_all()
            if self.source is not None:
                self.source.wake()
        self.thread.join(timeout)
        return not self.thread.is_alive()


def check(av):
    """"" when sound can be recorded here, else why not. av: zerocopy.AV(), its versions
    known (zerocopy.check)."""
    try:
        open_pulse()
    except (OSError, AttributeError) as error:
        return f"no libpulse ({error})"
    u, c = av.util, av.codec
    type_frames(av)
    for codec, name in ENCODERS.items():
        encoder = c.avcodec_find_encoder_by_name(name)
        if not encoder:
            continue  # main.find_audio_encoders offers it only where there is one
        context = vp(c.avcodec_alloc_context3(encoder))
        try:
            unset = at(context.value, CTX_SAMPLE_FORMAT, C.c_int).value
            u.av_opt_set_int(context, b"ar", 12345, 0)
            u.av_opt_set(context, b"ch_layout", b"5.1", 0)
            if (unset, at(context.value, CTX_SAMPLE_RATE, C.c_int).value,
                    at(context.value, CTX_CHANNEL_LAYOUT + LAYOUT_CHANNELS, C.c_int).value) != (SAMPLE_NONE, 12345, 6):
                return "FFmpeg's AVCodecContext is not laid out as expected (sound)"
        finally:
            c.avcodec_free_context(C.byref(context))
        try:
            context = open_encoder(av, codec, CHANNELS, 160)
        except RuntimeError as error:
            return str(error)
        frame = vp(u.av_frame_alloc())
        try:
            size, padding = (at(context.value, offset, C.c_int).value for offset in (CTX_FRAME_SIZE, CTX_INITIAL_PADDING))
            if (size, 0 < padding <= size) != ({"aac": 1024, "opus": 960}[codec], True):
                return "FFmpeg's AVCodecContext is not laid out as expected (frame size)"
            if at(frame.value, FRAME_FORMAT, C.c_int).value != SAMPLE_NONE:
                return "FFmpeg's AVFrame is not laid out as expected (format)"
            at(frame.value, FRAME_SAMPLES, C.c_int).value = size
            at(frame.value, FRAME_FORMAT, C.c_int).value = SAMPLE_FORMATS[codec]
            u.av_channel_layout_copy(frame.value + FRAME_CHANNEL_LAYOUT, context.value + CTX_CHANNEL_LAYOUT)
            planes = CHANNELS if SAMPLE_FORMATS[codec] == SAMPLE_FLOAT_PLANAR else 1
            if u.av_frame_get_buffer(frame, 0) < 0 or not at(frame.value, FRAME_DATA + 8 * (planes - 1), vp).value or \
                    at(frame.value, FRAME_LINESIZE, C.c_int).value < size * SAMPLE_BYTES * CHANNELS // planes:
                return "FFmpeg's AVFrame is not laid out as expected (sound)"
        finally:
            u.av_frame_free(C.byref(frame))
            c.avcodec_free_context(C.byref(context))
    return ""
