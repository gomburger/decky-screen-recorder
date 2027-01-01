"""Screen Recorder for Decky: record game mode from the Quick Access menu.

Runs as root (flag "root" in plugin.json) because reading the screen through KMS needs
it (ScreenGrabber). Everything that does not need root runs as the desktop user, in a clean environment so
Decky's bundled libraries never leak into system tools.

Video and audio are always captured into files of their own and muxed afterwards.
zerocopy.py records them all; where it cannot, GStreamer and separate ffmpegs do.
"""

import asyncio
import collections
import contextlib
import ctypes
import errno
import fcntl
import functools
import gc
import hashlib
import hmac
import io
import json
import logging
import math
import os
import pwd
import re
import secrets
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

try:
    import decky  # Decky's own module, there only as Decky runs the plugin
except ImportError:
    decky = None

log = logging.getLogger("screen-recorder")

# The event that tells the frontend the state changed (src/backend.ts has the same name).
STATE_EVENT = "state_changed"

SETTINGS_DIR = os.environ.get("DECKY_PLUGIN_SETTINGS_DIR", "/tmp/screen-recorder-decky")
USER_HOME = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
# Where Decky keeps this plugin's log files, one for each time it was loaded.
LOG_DIR = os.environ.get("DECKY_PLUGIN_LOG_DIR", "")
PLUGIN_DIR = os.environ.get("DECKY_PLUGIN_DIR", os.path.dirname(os.path.abspath(__file__)))
PREFS_FILE = os.path.join(SETTINGS_DIR, "prefs.json")
# Display settings changed for a KMS capture, kept on disk until restored, so a
# crash of the plugin or of Decky does not leave them changed.
RESTORE_FILE = os.path.join(SETTINGS_DIR, "restore.json")
OUTPUT_DIR = os.path.join(USER_HOME, "Videos", "ScreenRecorder")

# The devices of the GPU driving the lit display (display_devices); these when
# none is found, as on Steam Deck, which has one GPU.
DEV_DRI_DIR = "/dev/dri"
KMS_DEVICE = "/dev/dri/card0"
VAAPI_DEVICE = "/dev/dri/renderD128"
FALLBACK_SIZE = (1280, 800)
SCREEN_READ_SEC = 5
FRAMERATE = 60
FRAMERATES = (60, 30)
START_CHECK_SEC = 1.5
# A KMS capture can also stall without exiting: on one external display one wrote only
# the file header, never a frame, ignored SIGINT and only a kill ended it, so the
# recording was lost at save. It reports its frame count on stderr (ProcessLog); none
# by this time after spawn means no frames. PipeWire's stream may not begin either.
KMS_FIRST_DATA_SEC = 4.0
PROGRESS_FRAME_RE = re.compile(r"^frame=\s*(\d+)$")
# The other "key=value" lines of -progress, left out of the log.
PROGRESS_LINE_RE = re.compile(r"^[a-z0-9_]+=\S*$")
# Captures print at info level with the level named (capture_base): the input's
# summary there holds when its first packet is, in the real time for
# PulseAudio ("Duration: N/A, start: 1796967462.150000, ..."). The other info
# lines are left out of the log, and the level taken off the rest.
INFO_LINE_RE = re.compile(r"\[(?:info|verbose|debug)\] ")
LOG_LEVEL_RE = re.compile(r"\[(?:panic|fatal|error|warning)\] ")
# zerocopy.py's force_composition: the recording goes on, so nothing else keeps it.
COMPOSITED_LINE_RE = re.compile(r"zerocopy: (.*): recording gamescope's composited picture from here$")
INPUT_START_RE = re.compile(r"\bstart: (\d+\.\d+)")
# zerocopy.py's lines about the sound and the microphone it records as well (zerocopy.Sounds).
PART_LINE_RE = re.compile(r"\[(\w+)\] (sound|mic): (.*)$")
# What became of a save asked of zerocopy.Replay, or of a recording: JSON with its folder.
REPLAY_LINE_RE = re.compile(r"\[\w+\] zerocopy: (saved|not saved|recording|ending|recorded) (\{.*\})$")
# It keeps nothing any more, as its drive is full, for as long as a recording is made of it.
KEPT_NO_MORE_RE = re.compile(r"zerocopy: keeping the replay: .*, the recording goes on$")
KMS_NO_FRAMES = "KMS capture got no frames"
PW_NO_FRAMES = "PipeWire capture got no frames"
# The chosen save folder is not there, and no unmounted drive holds it.
OUTPUT_MISSING = "save folder not found"
COMPOSITE_SETTLE_SEC = 0.3
# A KMS capture that ends as it starts goes over to PipeWire at once, but is tried again
# after the one error that passes, of the driver.
KMS_START_ATTEMPTS = 4
KMS_RETRY_DELAY_SEC = 0.5
KMS_PASSING_ERROR = os.strerror(errno.EIO)
STOP_TIMEOUT_SEC = 10
STALLED_STOP_SEC = 1  # of one that got no picture: there is nothing for it to finish
# Saving a capture writes about twice its size (+faststart moves the index to the
# front), which a slow card takes minutes for: the time each step of it has, and a
# second more for this much of the capture (save_timeout).
SAVE_TIMEOUT_SEC = 600
SAVE_MIN_BYTES_PER_SEC = 1024 ** 2
# The sound's codec and bitrate, for game sound and microphone alike. AAC is what
# every player and editor reads; Opus sounds better at the same rate, in MP4 too,
# though some editors cannot open it. The rates are all a small part of a file:
# 160 kbps is 1.2 MB a minute, against some 90 MB of 12 Mbps video.
AUDIO_ENCODERS = {"aac": "aac", "opus": "libopus"}
AUDIO_KBPS = (320, 256, 192, 160, 128)  # highest first, as the panel lists every choice
DEFAULT_AUDIO_KBPS = 160


def audio_args(codec="aac", kbps=DEFAULT_AUDIO_KBPS):
    return ["-c:a", AUDIO_ENCODERS[codec], "-b:a", f"{kbps}k"]


# The codecs this system's FFmpeg can encode (find_audio_encoders, once it has
# answered): one built without libopus would not start a capture at all with Opus.
# AAC is FFmpeg's own. None: not known yet, so none is held back.
_audio_codecs = None
AUDIO_ENCODER_RE = r"^ A\S* +{} "


async def find_audio_encoders():
    """Which of AUDIO_ENCODERS this FFmpeg has, from its list of encoders. Asked
    again on the next load if FFmpeg does not answer."""
    global _audio_codecs
    code, output = await run_user(["ffmpeg", "-hide_banner", "-encoders"])
    if code:
        log.warning("could not list FFmpeg's encoders: %s", output.strip()[-200:] or f"exit {code}")
        return
    found = [codec for codec, encoder in AUDIO_ENCODERS.items()
             if codec == "aac" or re.search(AUDIO_ENCODER_RE.format(re.escape(encoder)), output, re.M)]
    for codec in AUDIO_ENCODERS:
        if codec not in found:
            log.warning("FFmpeg has no %s encoder: %s sound is recorded as AAC", AUDIO_ENCODERS[codec], codec)
    _audio_codecs = found


def audio_codecs():
    return list(AUDIO_ENCODERS) if _audio_codecs is None else _audio_codecs


def audio_codec():
    """The chosen codec, or AAC where FFmpeg cannot encode it; the choice is kept
    for an FFmpeg that can."""
    prefs = getattr(state, "prefs", None) or {}
    codec = prefs.get("audio_codec", "aac")
    return codec if codec in audio_codecs() else "aac"


# The video's codec. H.264 is what every player and editor reads; HEVC looks the same in
# about a fifth less (HEVC_PERCENT) and costs a game as many frames. Only capture without
# copies makes it (zerocopy.VIDEO_ENCODERS); GStreamer's way stays H.264.
VIDEO_CODECS = ("h264", "hevc")
# Whether HEVC can be read once encoded here (find_video_codecs); None until it is known.
# On SteamOS 3.9 (VCN firmware 1.27) FFmpeg refuses every frame the encoder makes, though
# Steam plays them: no thumbnails, no editing, no recovery. On 3.10 (1.33) it reads all.
_hevc_ok = None
# What becomes of an HDR game's picture: "sdr" converts it for any screen and player, "hdr"
# keeps it as HDR10. That is HEVC in 10 bits whatever VIDEO_CODECS' choice, at bitrates of
# its own (HDR_PERCENT), and only where the screen's planes are read (zerocopy.VIDEO_ENCODERS'
# "hdr10").
HDR_GAMES = ("sdr", "hdr")
_hdr10_ok = None  # as _hevc_ok, for its 10 bits
HEVC_CHECK_FRAMES = 30
# Encoded as zerocopy.py does, and decoded: a line for each frame, and any error.
# $1: the render node, $2: the pixel format, $3: the profile.
HEVC_CHECK_SCRIPT = (
    'set -o pipefail; ffmpeg -nostdin -v error -vaapi_device "$1" -f lavfi -i testsrc2=s=640x400:r=60 '
    f'-frames:v {HEVC_CHECK_FRAMES} -vf "format=$2,hwupload" -c:v hevc_vaapi -profile:v "$3" -bf 0 -g 15 '
    '-f hevc pipe:1 | ffmpeg -v error -f hevc -i pipe:0 -f framecrc -')
HEVC_FRAME_RE = re.compile(r"^0, *\d+,")
# In MP4: the tag Apple's players ask for, with which the parameter sets belong in the
# file's header only, not before every keyframe too as the encoder has them.
HEVC_MP4_ARGS = ["-bsf:v", "filter_units=remove_types=32-34", "-tag:v", "hvc1"]


async def hevc_readable(what, pixels, profile):
    """Whether FFmpeg reads what the encoder makes so; None without an answer."""
    code, output = await run_user(["bash", "-c", HEVC_CHECK_SCRIPT, "bash", display_devices()[1], pixels, profile])
    if code == -1:
        log.warning("could not find out whether %s can be recorded: no answer", what)
        return None
    lines = [line for line in output.splitlines() if line.strip() and not line.startswith("#")]
    wrong = [line for line in lines if not HEVC_FRAME_RE.match(line)]
    if code == 0 and not wrong and len(lines) == HEVC_CHECK_FRAMES:
        return True
    log.info("%s is not offered: %s", what, wrong[0][:200] if wrong else f"exit {code}, {len(lines)} frames read")
    return False


async def find_video_codecs():
    """Whether to offer HEVC and HDR10 (_hevc_ok, _hdr10_ok), about 0.3 s each once per load.
    Asked again by the next recording set to one if there was no answer."""
    global _hevc_ok, _hdr10_ok
    if _hevc_ok is None:
        _hevc_ok = await hevc_readable("HEVC", "nv12", "main")
    if _hdr10_ok is None and _hevc_ok is not None:
        _hdr10_ok = _hevc_ok and await hevc_readable("HDR10", "p010", "main10")


def codecs_wanted():
    """Whether a setting depends on find_video_codecs."""
    return state.prefs["video_codec"] == "hevc" or state.prefs["hdr_games"] == "hdr"


def hdr_games_choices():
    return list(HDR_GAMES) if _hdr10_ok and planes_usable() else ["sdr"]


def hdr_games():
    """The chosen one of HDR_GAMES, or "sdr" where HDR cannot be recorded; the choice is kept."""
    games = state.prefs["hdr_games"]
    return games if games in hdr_games_choices() else "sdr"


def video_codecs():
    return list(VIDEO_CODECS) if _hevc_ok and _zerocopy_ok is not False and zerocopy_wanted() else ["h264"]


def video_codec():
    """The chosen codec, or H.264 where that cannot be recorded; the choice is kept."""
    codec = state.prefs["video_codec"]
    return codec if codec in video_codecs() else "h264"
# Matroska otherwise holds a static screen's tiny packets in memory for seconds:
# the file stayed empty, the start check took a working capture for a stalled one,
# and a capture that had to be killed lost everything. Write at least every second.
FLUSH_ARGS = ["-flush_packets", "1", "-cluster_time_limit", "1000"]
# Versions before 1.3.0 could record KMS through ffmpeg, whose values are full range though
# labeled limited; what one of them left behind is still relabeled as it is saved.
FULL_RANGE_RETAG = ["-bsf:v", "h264_metadata=video_full_range_flag=1", "-color_range", "pc"]
# In the folder of such a capture.
FULL_RANGE_MARK = "full-range"
# When each capture of a recording started, in the real time (ProcessLog.start),
# kept in its folder for mux_recording, a recovered capture's too.
STARTS_FILE = "starts.json"
# The template in the plugin folder; each recording gets a copy with the
# brightness settings filled in (deck_shader), handed to zerocopy.py in memory
# (start_zerocopy). DECK_SHADER_NAME and SHADER_NAME are where versions before
# 0.12.1 wrote them, in the settings folder; removed at load.
DECK_SHADER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shaders", "deck_hdr_to_sdr.glsl")
DECK_SHADER_NAME = "deck_hdr_to_sdr.glsl"
# The game's HDR peak brightness, in nits, chosen in the panel in 10-nit steps up
# to the display's own peak (display_hdr_peak); None follows it. The paper white is
# one of two choices (user, 2026-11-21): 203, the BT.2408 reference white and close
# to most games' default, or 300 with "Keep HDR Highlights" on, which records a little
# darker and keeps more of the highlights (white at 450, near gamescope's 480).
# Both apply to HDR games on an external HDR display and on a built-in HDR panel
# whose signal is known (hdr_settings_apply): Deck OLED's, or another handheld's.
HDR_PEAK_MIN = 400
HDR_PEAK_LIMITS = (100, 10000)
DISPLAY_PEAK_FALLBACK = 1000
PAPER_WHITES = [203, 300]
DEFAULT_PAPER_WHITE = 203
# The recording's white sits above the paper white, so the game's white is not
# already the brightest value and its highlights keep some room.
PAPER_WHITE_HEADROOM = 1.5
# With the highlights kept, the roll-off also begins earlier, though not below the reference
# white: from 203 nits up instead of 300 with a peak of 1000. What is brighter than 300 comes
# out a little darker for it, and 600-1000 nits in 9 steps of gray instead of 4 (user, 2026-12-30).
KEPT_HIGHLIGHTS_KNEE = 203
# The EDID gamescope gives games (GAMESCOPE_DISPLAY_EDID_PATH), with its own display
# profile applied: Deck OLED's panel EDID says 604 nits, this one 1000 like the
# profile (valve.steamdeck.oled.lua). It follows the display in use.
GAMESCOPE_EDID = os.path.join(USER_HOME, ".config", "gamescope", "edid.bin")


def hdr_white_nits(peak, paper_white):
    return min(paper_white * PAPER_WHITE_HEADROOM, peak)


def hdr_knee_nits(paper_white):
    """Where the roll-off begins; None as late as it can (knee_nits in the shaders)."""
    return None if paper_white == DEFAULT_PAPER_WHITE else KEPT_HIGHLIGHTS_KNEE


def edid_hdr_peak(data):
    """Max luminance in nits from an EDID's HDR static metadata block, if it has PQ."""
    for start in range(128, len(data) - 127, 128):
        block = data[start:start + 128]
        if block[0] != 0x02:
            continue
        end, at = min(block[2], 127), 4
        while 4 <= at < end:
            tag, length = block[at] >> 5, block[at] & 31
            if tag == 7 and length >= 4 and at + length < len(block) and block[at + 1] == 6:
                eotfs, max_code = block[at + 2], block[at + 4]
                if eotfs & 4 and max_code:
                    return 50 * 2 ** (max_code / 32)
            at += length + 1
    return None


def round_peak(nits):
    """10-nit steps; a value within 2 % of a hundred is that hundred (1015.2 -> 1000)."""
    hundred = round(nits / 100) * 100
    if hundred and abs(nits - hundred) <= hundred * 0.02:
        return int(hundred)
    return int(round(nits / 10) * 10)


_display_peak = {"key": None, "peak": None}


def display_hdr_peak():
    """The HDR peak of the display gamescope drives, in nits, or None without HDR."""
    try:
        info = os.stat(GAMESCOPE_EDID)
    except OSError:
        return None
    key = (info.st_mtime_ns, info.st_size)
    if _display_peak["key"] != key:
        try:
            nits = edid_hdr_peak(read_user_file(GAMESCOPE_EDID))
        except OSError:
            nits = None
        peak = round_peak(nits) if nits else None
        if peak is not None:
            peak = min(max(peak, HDR_PEAK_LIMITS[0]), HDR_PEAK_LIMITS[1])
        _display_peak.update(key=key, peak=peak)
    return _display_peak["peak"]


def hdr_settings_apply():
    """Whether the brightness settings are used: an external HDR display, or a built-in
    HDR panel whose signal is known (PQ, or gamma 2.2 with a known peak)."""
    if external_display():
        return display_hdr_peak() is not None
    return internal_pq() or g22_panel_nits() is not None


def hdr_peak_range():
    top = display_hdr_peak() or DISPLAY_PEAK_FALLBACK
    panel = g22_panel_nits()
    if not external_display() and panel:
        # A gamma 2.2 panel's buffer holds its own peak at most (deck_hdr_to_sdr.glsl);
        # rounded down, so the top is never above it (687.4 -> 680).
        top = min(top, int(panel // 10 * 10))
    return min(HDR_PEAK_MIN, top), top


def hdr_peak():
    """The peak to roll off from: the setting, within the display's range.

    A setting belongs to the top it was chosen under (hdr_peak_top): once the top
    changes (another display, a new EDID) it goes back to following the top.
    """
    low, high = hdr_peak_range()
    chosen = state.prefs["hdr_peak"]
    if chosen is not None and state.prefs["hdr_peak_top"] != high:
        state.prefs["hdr_peak"] = state.prefs["hdr_peak_top"] = None
        save_prefs()
        chosen = None
    return high if chosen is None else min(max(chosen, low), high)


# The same shader serves other handhelds whose panels gamescope drives as gamma
# 2.2, with their own peak (internal_hdr) and primaries (panel_colorimetry); one
# whose peak gamescope's profile doesn't give takes the template's 1000 nits. Elsewhere,
# an external HDR display or a built-in panel that takes PQ (internal_pq), gamescope
# sends HDR10, so the buffer is read as PQ with BT.2020 primaries, clipped to BT.709,
# and this shader turns that into gamma 2.2. gamescope's own PipeWire stream
# puts white at 480 nits and clips above (measured on both Deck OLED and an
# external monitor, 2026-11-18); for an HDR game the shader instead uses the
# brightness settings and rolls the highlights off, as on Deck OLED's panel
# (2026-11-21).
PQ_SHADER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shaders", "pq_to_sdr.glsl")
# SDR content on an HDR output sits at Steam's "SDR content brightness"
# (SDR_ON_HDR_PROP, a float), gamma 2.2: measured 2026-11-18 on an external
# monitor, the gray steps matched 203 * (v/255)^2.2 within 2-3%. The shader uses it
# as white and peak, so SDR content keeps its own levels.
SDR_ON_HDR_PROP = "GAMESCOPE_SDR_ON_HDR_CONTENT_BRIGHTNESS"
SDR_ON_HDR_DEFAULT_NITS = 203.0
SHADER_NAME = "pq_to_sdr.glsl"


# HDR conversion per mode (state.hdr): "deck" (a gamma 2.2 panel: Deck OLED or another
# handheld's), "external" (an HDR game on PQ: an external HDR output or a
# built-in panel that takes PQ) and "external_sdr" (SDR content on an external
# display in HDR mode, which carries everything as PQ, so read as plain SDR it came out
# gray and flat). hdr_shader has a shader for each.
# 1 while gamescope sends HDR to the display. Only used for external displays:
# Deck OLED's own panel reports 1 even while its buffer holds plain SDR, and other
# built-in panels may too (Legion Go 2 OLED's profile switches to PQ only for HDR
# content), so on a built-in panel only an HDR game takes the PQ path (hdr_mode).
HDR_OUTPUT_PROP = "GAMESCOPE_HDR_OUTPUT_FEEDBACK"
DRM_CLASS_DIR = "/sys/class/drm"
# Set by gamescope when the focused game renders in an HDR colorspace. Not
# HDR_OUTPUT_PROP: on Deck OLED's panel that is 1 even for SDR games and the
# Steam UI, whose buffer then holds plain SDR.
HDR_APP_PROP = "GAMESCOPE_COLOR_APP_WANTS_HDR_FEEDBACK"
FOCUSED_APP_PROP = "GAMESCOPE_FOCUSED_APP"
# The app whose picture is on the screen, also under Steam's menus: Steam's own once its
# home is. Written just before the picture changes.
SHOWN_APP_PROP = "GAMESCOPE_FOCUSED_APP_GFX"
# gamescope's PipeWire default: BT.601 matrix, limited range, sRGB-like picture.
PW_COLOR_FILTER = "setparams=range=tv:colorspace=smpte170m:color_primaries=bt709:color_trc=bt709"

METHODS = ("kms", "pw")
# "Keep Original Colors", the first by default: only while gamescope composites
# (CompositeColors), throughout, or never.
ORIGINAL_COLORS = ("auto", "always", "off")
MIC_MODES = ("mix", "separate")
DEFAULT_PRESET = "preset_default"

# Copied from the Steam client UI (steamui/sp.js): kbps per preset, per height.
# Heights below 1080 use the "800p" column, which Steam labels 720p.
PRESET_KBPS = {
    "preset_low": {800: 3750, 1080: 6000, 1440: 11000, 2160: 19000},
    "preset_medium": {800: 5600, 1080: 9000, 1440: 16500, 2160: 28500},
    "preset_default": {800: 7500, 1080: 12000, 1440: 22000, 2160: 38000},
    "preset_ultra": {800: 12000, 1080: 24000, 1440: 32000, 2160: 50000},
}
# HEVC's share of them, in percent, for pictures as good as H.264's by VMAF, PSNR and XPSNR:
# 16-28% less at medium and default (Cyberpunk 2077 at 1280x800, three scenes, 2026-12-25).
# Not at the highest, which is for quality: there it was 2-24%, too little to be sure of.
HEVC_PERCENT = {"preset_low": 80, "preset_medium": 80, "preset_default": 80, "preset_ultra": 100}
# HDR10's share of them: YouTube asks for as much more of HDR than of SDR, whose bitrates for
# 60 fps are the default ones (support.google.com/youtube/answer/1722171: 15 and 12 Mbps at
# 1080p, 30 and 24 at 1440p). Bright parts showed blocks at H.264's.
HDR_PERCENT = 125
DIMENSIONS_RE = re.compile(r"dimensions:\s+(\d+)x(\d+)")
# One or more 32-bit values, as xprop prints them: "NAME(CARDINAL) = 0, 1032730852".
ROOT_PROP_RE = re.compile(r"=\s*(\d+(?:\s*,\s*\d+)*)\s*$")
MURA_DISABLED_PROP = "GAMESCOPE_COLOR_MURA_CORRECTION_DISABLED"
# Steam's night mode: strength, hue, saturation (float bits); strength 0 is off.
NIGHT_MODE_PROP = "GAMESCOPE_COLOR_NIGHT_MODE"
# Steam's color temperature as a white point x, y (float bits); 0, 0 is the
# display's own white ("use native color temperature").
VIRTUAL_WHITE_PROP = "GAMESCOPE_DISPLAY_VIRTUAL_WHITE"
NATIVE_WHITE = "0,0"
GAMUT_WIDENESS_PROP = "GAMESCOPE_COLOR_SDR_GAMUT_WIDENESS"
# "Keep Original Colors": while a KMS capture runs, the panel-specific processing
# is switched off so the buffer holds the game's own colors. Mura correction off
# (Deck OLED only), and Steam's color vibrancy at Native, where sRGB values pass
# through unchanged: measured with the color test pattern on Deck OLED, the bars
# then matched a BT.709 tag exactly.
# Where Native sits on the vibrancy range (0-1) comes from the lit display's EDID
# gamut (native_wideness). Without an EDID, Steam's label set for the panel
# decides: 1 = sRGB..Native (wider than sRGB, Deck OLED), 2 = Native..sRGB..Boosted
# (narrower, Deck LCD); any other set (Min..Max) leaves it unknown.
NATIVE_WIDENESS = {1: 1.0, 2: 0.0}
# Used until the frontend reports Steam's label set.
PANEL_LABELSET = {"oled": 1, "lcd": 2}


def float_bits(value):
    return str(struct.unpack("I", struct.pack("f", value))[0])


# "Custom" quality: one bit rate in Mbps for every resolution, chosen on a slider.
CUSTOM_PRESET = "custom"
CUSTOM_MBPS_RANGE = (2, 50)
DEFAULT_CUSTOM_MBPS = 24
QUALITIES = tuple(PRESET_KBPS) + (CUSTOM_PRESET,)


def bitrate_for(preset, height, custom_mbps=DEFAULT_CUSTOM_MBPS, codec="h264"):
    if preset == CUSTOM_PRESET:
        return custom_mbps * 1000
    if preset not in PRESET_KBPS:
        preset = DEFAULT_PRESET
    step = next((threshold for threshold in (2160, 1440, 1080) if height >= threshold), 800)
    percent = {"hevc": HEVC_PERCENT[preset], "hdr10": HDR_PERCENT}.get(codec, 100)
    return PRESET_KBPS[preset][step] * percent // 100


# The tallest a recording may be, Steam's own recording's choices on SteamOS
# (gamerecording_video_maxheight, steamui/sp.js); 0 is no limit.
MAX_HEIGHTS = (0, 1440, 1200, 1080, 800, 720, 480)
# A handheld's own buttons, read beside Steam from the controller's hidraw device for
# the recording shortcut (watch_buttons): each one's bit in the report's bytes 8 to 15,
# as in the kernel's hid-steam.c. In the order a shortcut is shown.
BUTTONS = {
    "steam": 13, "qam": 50, "view": 12, "menu": 14,
    "l1": 3, "r1": 2, "l2": 1, "r2": 0, "l3": 22, "r3": 26,
    "l4": 41, "r4": 42, "l5": 15, "r5": 16,
    "a": 7, "b": 5, "x": 6, "y": 4,
    "up": 8, "down": 11, "left": 10, "right": 9,
}
# Steam has a use for STEAM and most buttons, none for this one.
DEFAULT_SHORTCUT = ("steam", "menu")

# Steam's recording sounds: at the start, at the end, and as a clip of the replay is saved.
SOUNDS = ("start", "stop", "replay")
# To save the replay; the second where the recording shortcut is the first. Steam uses
# neither with its button.
DEFAULT_REPLAY_SHORTCUTS = (("steam", "r5"), ("steam", "l5"))
SHORTCUT_SIZE = 2
HIDRAW_CLASS = "/sys/class/hidraw"
# Steam Deck's own controls, and those SteamOS shows Steam in their place on other
# handhelds: InputPlumber's deck-uhid, which reports as Steam Deck's do. Its product ids
# are 12F0 for most and 12FA to 12FF for some (src/drivers/steam_deck/mod.rs); those
# between are taken too, for handhelds to come.
CONTROLS_ID_RE = re.compile(r"^HID_ID=0003:000028DE:0000(1205|12F[0-9A-F])$", re.MULTILINE)
DECK_PRODUCT = "1205"
# The input report: 1, 0, 9 (ID_CONTROLLER_DECK_STATE), 64 bytes, about 250 a second.
BUTTON_REPORT = bytes((1, 0, 9))
BUTTON_REPORT_SIZE = 64
# Other controllers are read from their event devices: what each key is called here, as the
# kernel's xpad, hid-playstation and hid-nintendo tell of them. X and Y are 0x133 and 0x134
# but on PlayStation's, where those are the button at the top and the one on the left.
# Switch's go by what is written on them. The buttons at the back have had two sets of codes.
INPUT_FOLDER = "/dev/input"
INPUT_CLASS = "/sys/class/input"
VALVE = "28de"
BTN_GAMEPAD = 0x130  # also A
PAD_KEYS = {
    0x13c: "steam", 0x13a: "view", 0x13b: "menu",
    0x136: "l1", 0x137: "r1", 0x138: "l2", 0x139: "r2", 0x13d: "l3", 0x13e: "r3",
    0x224: "l4", 0x225: "r4", 0x226: "l5", 0x227: "r5",
    0x2c6: "l4", 0x2c4: "r4", 0x2c7: "l5", 0x2c5: "r5",
    BTN_GAMEPAD: "a", 0x131: "b", 0x133: "x", 0x134: "y",
    0x220: "up", 0x221: "down", 0x222: "left", 0x223: "right",
}
PAD_KEYS_OF = {  # by the driver
    "playstation": {0x133: "y", 0x134: "x", 0x2c2: "l4", 0x2c3: "r4", 0x2c0: "l5", 0x2c1: "r5"},
    "sony": {0x133: "y", 0x134: "x"},
    "nintendo": {BTN_GAMEPAD: "b", 0x131: "a"},
}
ABS_Z, ABS_RX, ABS_RZ, ABS_GAS, ABS_BRAKE, ABS_HAT0X, ABS_HAT0Y = 2, 3, 5, 9, 10, 16, 17
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT, SYN_DROPPED = 0, 3
INPUT_EVENT = struct.Struct("qqHHi")
INPUT_KEY_BYTES = 96
INPUT_ABS_INFO = struct.Struct("6i")  # value, minimum, maximum, ...
EVIOCGKEY = 0x80004518 | INPUT_KEY_BYTES << 16
EVIOCGABS = 0x80004540 | INPUT_ABS_INFO.size << 16
EVIOCSMASK = 0x40104593
# Steam Controller of 2026 has no event device while Steam has it (hid-steam.c), and is
# read as the handheld's own is: by its cable, over Bluetooth, and through its puck or
# Steam Machine's receiver, where interfaces 2 to 5 are a controller each.
HIDRAW_FOLDER = "/dev"
STEAM_PAD_ID_RE = re.compile(r"^HID_ID=000[35]:000028DE:0000(130[2-5])$", re.MULTILINE)
STEAM_PAD_RECEIVERS = ("1304", "1305")
STEAM_PAD_PLACE_RE = re.compile(r":1\.[2-5]/")
# Its reports of the buttons, 32 bits from byte 2 on, and those of a controller that has
# left its receiver, as SDL's SDL_hidapi_steam_triton.c tells of them.
STEAM_PAD_REPORTS = (0x42, 0x45, 0x47)
STEAM_PAD_WIRELESS, STEAM_PAD_GONE = (0x46, 0x79), 1
STEAM_PAD_BUTTONS = {
    "steam": 16, "qam": 4, "view": 14, "menu": 6,
    "l1": 19, "r1": 9, "l2": 27, "r2": 23, "l3": 15, "r3": 5,
    "l4": 17, "r4": 7, "l5": 18, "r5": 8,
    "a": 0, "b": 1, "x": 2, "y": 3,
    "up": 13, "down": 10, "left": 12, "right": 11,
}
# The kernel keeps the last 64 reports (0.25 s), so that reading them this often
# misses none; waking for each one costs five times the CPU.
BUTTON_READ_SEC = 0.05
# How often a controller that is not there is looked for.
BUTTON_RETRY_SEC = 2.0
CAPTURE_SHORTCUT_SEC = 8.0
# What began this soon after it was asked for may be the press that did: longer than BUTTON_READ_SEC.
SHORTCUT_OPENER_SEC = 0.15


def recording_size(size, max_height):
    """The video's size for a screen's: no taller than max_height, its shape kept, never
    larger. Even, as 4:2:0 wants it."""
    width, height = size
    if not max_height or height <= max_height:
        return size
    return round(width * max_height / height / 2) * 2, max_height


def parse_dimensions(text):
    match = DIMENSIONS_RE.search(text)
    if not match:
        return FALLBACK_SIZE
    return int(match.group(1)), int(match.group(2))


def encode_args(kbps, fps=FRAMERATE):
    return [
        "-c:v", "h264_vaapi", "-rc_mode", "VBR",
        "-b:v", f"{kbps}k", "-maxrate", f"{kbps * 3 // 2}k", "-bufsize", f"{kbps * 2}k",
        "-g", str(fps * 2),
    ]


def ffmpeg_base():
    return ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]


def capture_base():
    """ffmpeg_base for the sound and microphone captures: at info level,
    the level named, for when their input starts (ProcessLog.start); -nostats as
    that level would print the status line too."""
    return ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "level+info", "-nostats", "-y"]


def chosen_audio():
    """audio_args for the chosen codec and bitrate (audio_args() before any is)."""
    prefs = getattr(state, "prefs", None) or {}
    return audio_args(audio_codec(), prefs.get("audio_kbps", DEFAULT_AUDIO_KBPS))


def audio_cmd(sink, output, audio=None):
    return capture_base() + ["-f", "pulse", "-i", f"{sink}.monitor"] + (audio or chosen_audio()) + FLUSH_ARGS + [output]


def display_devices():
    """(KMS device, render node) of the GPU whose output is lit, looked up at each
    capture so it follows the display in use: card1 and renderD129 where a second
    GPU drives it. The fixed paths when nothing lit is found or its device file is
    missing; the render node alone falls back when that GPU lists none."""
    card = None
    try:
        names = sorted(os.listdir(DRM_CLASS_DIR))
    except OSError:
        names = []
    for name in names:
        if not name.startswith("card") or "-" not in name or "Writeback" in name:
            continue
        try:
            with open(os.path.join(DRM_CLASS_DIR, name, "enabled"), encoding="utf-8") as file:
                if file.read().strip() == "enabled":
                    card = name.split("-", 1)[0]
                    break
        except OSError:
            continue
    kms = os.path.join(DEV_DRI_DIR, card) if card else ""
    if not kms or not os.path.exists(kms):
        return KMS_DEVICE, VAAPI_DEVICE
    try:
        renders = sorted(name for name in os.listdir(os.path.join(DRM_CLASS_DIR, card, "device", "drm"))
                         if name.startswith("renderD"))
    except OSError:
        renders = []
    render = os.path.join(DEV_DRI_DIR, renders[0]) if renders else ""
    return kms, render if render and os.path.exists(render) else VAAPI_DEVICE


# The screen for zerocopy.py, the capture without copies: root reads which framebuffer
# each lit plane shows, and hands it to that capture (the user's) as DMA-BUFs, one
# request at a time on a socket pair. Only what is on screen goes there, and nothing is
# written. O_RDONLY keeps the capture from writing through a CPU mapping only: the kernel
# does not stop a GPU from drawing into an imported buffer. That gives the user nothing
# new: the buffer is the output of gamescope, which runs as the same user.
# Through libdrm: a framebuffer's handles are given to root only.
# What is said on the socket is zerocopy.py's (tests check).
PLANES_REQUEST = b"p"
# zerocopy.COMPOSITED and APART, which get no answer: whether gamescope composites.
PLANES_TOLD = {b"c": True, b"a": False}
PLANES_GAME_IS_HDR = b"h"  # zerocopy.GAME_IS_HDR, no answer either
# zerocopy.SCREEN_CHANGED, then SCREEN_MODE: another screen is lit, in this mode, or
# HDR was turned on or off for it; whether its output takes HDR10. Answered with the
# shaders for it.
PLANES_SCREEN_CHANGED = b"d"
SCREEN_MODE = struct.Struct("=2IB")
# The answer to PLANES_REQUEST: how many, then for each lit plane its id, the CRTC it
# is on, fb id, width, height, DRM fourcc, modifier, buffer planes, offsets[4] and
# pitches[4]; the fds in that order.
PLANES_COUNT = struct.Struct("<I")
PLANE_REPLY = struct.Struct("<IIIIIIQI4I4I")
DRM_CLIENT_CAP_UNIVERSAL_PLANES = 2


class _DrmPlaneRes(ctypes.Structure):
    _fields_ = [("count_planes", ctypes.c_uint32), ("planes", ctypes.POINTER(ctypes.c_uint32))]


class _DrmPlane(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint32) for name in ("count_formats",)] + [("formats", ctypes.c_void_p)] + [
        (name, ctypes.c_uint32) for name in ("plane_id", "crtc_id", "fb_id", "crtc_x", "crtc_y", "x", "y",
                                             "possible_crtcs", "gamma_size")]


class _DrmFB2(ctypes.Structure):
    _fields_ = [("fb_id", ctypes.c_uint32), ("width", ctypes.c_uint32), ("height", ctypes.c_uint32),
                ("pixel_format", ctypes.c_uint32), ("modifier", ctypes.c_uint64), ("flags", ctypes.c_uint32),
                ("handles", ctypes.c_uint32 * 4), ("pitches", ctypes.c_uint32 * 4), ("offsets", ctypes.c_uint32 * 4)]


@functools.lru_cache(maxsize=1)
def libdrm():
    lib = ctypes.CDLL("libdrm.so.2", use_errno=True)
    pointer = ctypes.c_void_p
    for name, res, args in [
        ("drmSetClientCap", ctypes.c_int, [ctypes.c_int, ctypes.c_uint64, ctypes.c_uint64]),
        ("drmModeGetPlaneResources", ctypes.POINTER(_DrmPlaneRes), [ctypes.c_int]),
        ("drmModeFreePlaneResources", None, [pointer]),
        ("drmModeGetPlane", ctypes.POINTER(_DrmPlane), [ctypes.c_int, ctypes.c_uint32]),
        ("drmModeFreePlane", None, [pointer]),
        ("drmModeGetFB2", ctypes.POINTER(_DrmFB2), [ctypes.c_int, ctypes.c_uint32]),
        ("drmModeFreeFB2", None, [pointer]),
        ("drmPrimeHandleToFD", ctypes.c_int, [ctypes.c_int, ctypes.c_uint32, ctypes.c_uint32,
                                             ctypes.POINTER(ctypes.c_int)]),
        ("drmCloseBufferHandle", ctypes.c_int, [ctypes.c_int, ctypes.c_uint32]),
    ]:
        function = getattr(lib, name)
        function.restype, function.argtypes = res, args
    return lib


class ScreenGrabber:
    """The framebuffers on a KMS device's planes."""

    def __init__(self, card):
        self.drm = libdrm()
        self.fd = os.open(card, os.O_RDWR | os.O_CLOEXEC)
        try:
            if self.drm.drmSetClientCap(self.fd, DRM_CLIENT_CAP_UNIVERSAL_PLANES, 1):
                raise OSError(ctypes.get_errno(), "no universal planes")
        except BaseException:
            os.close(self.fd)
            raise

    def close(self):
        os.close(self.fd)

    def planes(self):
        res = self.drm.drmModeGetPlaneResources(self.fd)
        if not res:
            raise OSError(ctypes.get_errno(), "no KMS planes")
        try:
            return [res.contents.planes[i] for i in range(res.contents.count_planes)]
        finally:
            self.drm.drmModeFreePlaneResources(res)

    def grab_planes(self):
        """(the reply to PLANES_REQUEST, DMA-BUF fds): every plane with a framebuffer
        on a CRTC. One that cannot be handed on is left out."""
        replies, fds = [], []
        for plane_id in self.planes():
            plane = self.drm.drmModeGetPlane(self.fd, plane_id)
            if not plane:
                continue
            fb_id, crtc_id = plane.contents.fb_id, plane.contents.crtc_id
            self.drm.drmModeFreePlane(plane)
            exported = self.export(fb_id) if fb_id and crtc_id else None
            if exported:
                replies.append(PLANE_REPLY.pack(plane_id, crtc_id, *exported[0]))
                fds += exported[1]
        return PLANES_COUNT.pack(len(replies)) + b"".join(replies), fds

    def export(self, fb_id):
        """(fb id, width, height, fourcc, modifier, buffer planes, offsets[4],
        pitches[4]) and the DMA-BUF fds of a framebuffer, or None."""
        info = self.drm.drmModeGetFB2(self.fd, fb_id)
        if not info:
            return None
        fds = []
        try:
            fb = info.contents
            handles = list(fb.handles)
            planes = sum(1 for handle in handles if handle)
            if not handles[0]:
                return None
            try:
                for handle in handles[:planes]:
                    out = ctypes.c_int(-1)
                    if self.drm.drmPrimeHandleToFD(self.fd, handle, os.O_RDONLY | os.O_CLOEXEC, ctypes.byref(out)):
                        raise OSError(ctypes.get_errno(), "framebuffer not exported")
                    fds.append(out.value)
            finally:
                # GetFB2 opened the handles for this file; several planes may share one.
                for handle in set(handles) - {0}:
                    self.drm.drmCloseBufferHandle(self.fd, handle)
            return (fb.fb_id, fb.width, fb.height, fb.pixel_format, fb.modifier, planes,
                    *fb.offsets, *fb.pitches), fds
        except OSError:
            for fd in fds:
                os.close(fd)
            return None
        finally:
            self.drm.drmModeFreeFB2(info)


def serve_screen(sock, grab_planes, composited=None, changed=None, game_hdr=None):
    """Answer zerocopy.py's requests on sock until it hangs up (a thread's work: it
    blocks). grab_planes() gives (the reply to PLANES_REQUEST, fds); the fds go with it
    and are closed here. composited(whether) hears what PLANES_TOLD says; changed(screen),
    SCREEN_MODE's (width, height, HDR) for PLANES_SCREEN_CHANGED, gives plane_shaders' list, empty to keep those it has.
    game_hdr() hears that an HDR game's picture came where there was none (PLANES_GAME_IS_HDR)."""
    with sock:
        while True:
            try:
                asked = sock.recv(16)
                if not asked:
                    return
            except OSError:
                return
            if asked in PLANES_TOLD:
                if composited is not None:
                    composited(PLANES_TOLD[asked])
                continue
            if asked == PLANES_GAME_IS_HDR:
                if game_hdr is not None:
                    game_hdr()
                continue
            if asked[:1] == PLANES_SCREEN_CHANGED:
                shaders = changed(SCREEN_MODE.unpack(asked[1:])) if changed is not None else []
                fds = [shader_memfd(text) for _, text, _ in shaders]
                try:
                    socket.send_fds(sock, [json.dumps([(kind, in_mode) for kind, _, in_mode in shaders]).encode()], fds)
                except OSError:
                    return
                finally:
                    for fd in fds:
                        os.close(fd)
                continue
            try:
                reply, fds = grab_planes()  # asked is PLANES_REQUEST
            except OSError as error:
                # zerocopy.py ends when the screen stays without one.
                log.warning("screen framebuffer: %s", error)
                reply, fds = PLANES_COUNT.pack(0), []
            try:
                socket.send_fds(sock, [reply], fds)
            except OSError:
                return
            finally:
                for fd in fds:
                    os.close(fd)


# What root keeps for itself: what is known of a new version (UPDATE_DIR). Versions before
# 1.3.0 had the shaders of the HDR recordings made through ffmpeg there as well.
ROOT_CACHE = "/var/cache/decky-screen-recorder"
OLD_SHADER_CACHE = os.path.join(ROOT_CACHE, "libplacebo")


def make_private_dir(folder):
    """Make folder; OSError unless it is a real folder of this process's user alone."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError(errno.EPERM, "not a private folder", folder)


def pw_source_cmd(width, height, fps=FRAMERATE):
    return [
        "gst-launch-1.0", "-e", "-q", "pipewiresrc", "target-object=gamescope",
        "do-timestamp=true", "keepalive-time=100", "!", "videorate", "!", "videoconvert", "!",
        "videoscale", "!",
        f"video/x-raw,format=NV12,width={width},height={height},framerate={fps}/1",
        "!", "fdsink", "fd=1",
    ]


def pw_encode_cmd(output, width, height, kbps, fps=FRAMERATE):
    return ffmpeg_base() + [
        "-vaapi_device", display_devices()[1], "-f", "rawvideo", "-pixel_format", "nv12",
        "-video_size", f"{width}x{height}", "-framerate", str(fps), "-i", "pipe:0",
        "-vf", f"{PW_COLOR_FILTER},format=nv12,hwupload",
    ] + encode_args(kbps, fps) + FLUSH_ARGS + [output]


def mic_cmd(source, output, mono=False, audio=None):
    channels = ["-ac", "1"] if mono else []
    return capture_base() + ["-f", "pulse", "-i", source] + channels + (audio or chosen_audio()) + FLUSH_ARGS + [output]


def mux_cmd(video, audio, output, mic=None, mic_mode="mix", full_range=False, repair=False, offsets=(0.0, 0.0),
            length=None, encode=None, hevc=False):
    """Mux video with game audio and/or microphone, mixed or as separate tracks.
    repair: encode the audio again rather than copy it. A capture left on a drive
    that was pulled out can hold garbage in its audio (another file's clusters,
    seen on exFAT), and the player stops for good at the first such packet; the
    decoder drops them instead.
    offsets: (audio, mic), seconds from the start of each to the video's first
    frame (track_offset), since every file here begins at 0 s: as much of the
    sound is left out, or below 0, it starts that much later. The sound is
    copied, cut to the sample all the same: the MP4's edit list skips what is
    left of its first audio frame (elst; Opus too), which FFmpeg and so Steam's player follow.
    length: the video's (video_length), which the sound is cut to: it is stopped a
    moment later, and what was heard after a sleep is as much later as that took
    (28.7 s told for 18.5, 2026-12-15). Not -shortest: a sound that ended early,
    its device or PulseAudio gone, cut the video there too.
    encode: audio_args for sound made again (mixed or repaired), by default the
    chosen ones; copied sound keeps the codec it was captured in.
    hevc: the video is (HEVC_MP4_ARGS)."""
    encode = encode or chosen_audio()
    # One that starts later than the video's end (below 0) has nothing to add.
    tracks = [(path, offset) for path, offset in zip((audio, mic), offsets)
              if path and (length is None or length + min(offset, 0) > 0)]
    mixed = len(tracks) == 2 and mic_mode == "mix"
    command = ffmpeg_base() + ["-i", video]
    for path, offset in tracks:
        if offset > 0:
            command += ["-ss", f"{offset:.3f}"]
        elif offset < 0:
            command += ["-itsoffset", f"{-offset:.3f}"]
        if length is not None:
            # Of sound begun later (-itsoffset), FFmpeg counts that in when it copies, and
            # only the sound itself when it decodes.
            command += ["-t", f"{length + (min(offset, 0) if mixed or repair else 0):.3f}"]
        command += ["-i", path]
    command += ["-map", "0:v"]
    if mixed:
        # Mixing needs one audio re-encode; video is still copied. Both made stereo:
        # with a mono microphone and -ss on the game, amix made all of it mono. It does
        # not look at when a sound starts either, so one that starts later gets silence
        # before it: a microphone, 0.3 s after the video, was heard as much too early.
        alike = "aresample=async=1:first_pts=0,aformat=channel_layouts=stereo"
        command += [
            "-filter_complex", f"[1:a]{alike}[game];[2:a]{alike}[mic];"
            "[game][mic]amix=inputs=2:duration=longest:normalize=0[a]",
            "-map", "[a]", "-c:v", "copy",
        ] + encode
    else:
        for index in range(len(tracks)):
            command += ["-map", f"{index + 1}:a"]
        command += ["-c:v", "copy"] + (encode if repair and tracks else ["-c:a", "copy"])
        if len(tracks) == 2:
            command += [
                # MP4 players read track names from handler_name.
                "-metadata:s:a:0", "title=Game", "-metadata:s:a:0", "handler_name=Game",
                "-metadata:s:a:1", "title=Microphone", "-metadata:s:a:1", "handler_name=Microphone",
                "-disposition:a:0", "default", "-disposition:a:1", "0",
            ]
    if full_range:
        command += FULL_RANGE_RETAG
    elif hevc:  # never both: only ffmpeg's captures are full range
        command += HEVC_MP4_ARGS
    return command + ["-movflags", "+faststart", "-f", "mp4", output]  # its name may be part_file's


def user_ids():
    """(uid, gid) of the desktop user, who owns USER_HOME (user_owner). Never
    root's: without such a user (a home folder of root's, as ~ is when Decky does
    not give DECKY_USER_HOME), PermissionError, so nothing meant to run as the
    user runs as root instead."""
    owner = user_owner()
    if owner is None:
        raise PermissionError(errno.EPERM, "no desktop user owns the home folder", USER_HOME)
    return owner[1], owner[2]


def clean_env():
    uid, _ = user_ids()
    runtime = f"/run/user/{uid}"
    return {
        "PATH": "/usr/local/bin:/usr/bin",
        "HOME": USER_HOME,
        "LANG": "C.UTF-8",
        "XDG_RUNTIME_DIR": runtime,
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus",
        "DISPLAY": ":0",
        "GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0",
    }


def as_user(command):
    if os.geteuid() != 0:
        return command
    uid, gid = user_ids()
    return ["setpriv", f"--reuid={uid}", f"--regid={gid}", "--init-groups"] + command


# The desktop user's folders: the save folders, the thumbnail cache and Decky's
# settings folder for the plugin all belong to the user, who can put a link
# anywhere in them. Root code never creates, writes, renames or deletes there
# itself: the user's own processes do (as_user), so a link sends them only where
# the user could write anyway. Root reads there only names, sizes and times, and
# small files through read_user_file.
USER_FILE_LIMIT = 64 * 1024
# Write stdin to $1 through a new temporary file in its folder ($2), never
# through a link: a link at $1 is replaced, not followed. 0644 as files the
# user writes are (mktemp makes 0600).
USER_WRITE_SCRIPT = (
    't=$(mktemp -p "$2" ".$3.XXXXXX") || exit 1\n'
    'if cat > "$t" && chmod 644 -- "$t" && mv -f -T -- "$t" "$1"; then exit 0; fi\n'
    'rm -f -- "$t"\n'
    'exit 1\n'
)


def user_owner():
    """(home, uid, gid) of the desktop user, or None. DECKY_USER_HOME comes from
    Decky (root), and /home belongs to root, so the user cannot swap it."""
    try:
        info = os.lstat(USER_HOME)
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid == 0:
        return None
    return os.path.normpath(USER_HOME), info.st_uid, info.st_gid


def plainly_inside(path, home, uid):
    """True when every folder from home down to the one holding path is a real
    folder (no link) owned by uid. Racy on its own; acting as the user is what
    makes a lost race harmless."""
    path = os.path.normpath(path)
    if path == home or os.path.commonpath([home, path]) != home:
        return False
    current = home
    for part in [""] + [p for p in os.path.relpath(os.path.dirname(path), home).split(os.sep) if p not in ("", ".")]:
        current = os.path.join(current, part) if part else current
        try:
            info = os.lstat(current)
        except OSError:
            return False
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid:
            return False
    return True


def user_folder_ok(folder):
    """Whether folder is a real folder of the desktop user: in the home folder,
    every folder down to it (plainly_inside); elsewhere the folder itself. Keeps
    a folder swapped for a link from sending the user's writes elsewhere."""
    owner = user_owner()
    if owner is None:
        return False
    home, uid, _ = owner
    folder = os.path.normpath(folder)
    if folder != home and inside(folder, home):
        return plainly_inside(os.path.join(folder, "x"), home, uid)
    try:
        info = os.lstat(folder)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_uid == uid


def run_user_sync(command, timeout=10, data=None, errors=True):
    """run_user for a thread, or where a few milliseconds' wait is fine; data
    goes to stdin. (returncode, output); without errors, stdout alone."""
    try:
        done = subprocess.run(
            as_user(command), env=clean_env(), input=data,
            stdin=subprocess.DEVNULL if data is None else None,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT if errors else subprocess.DEVNULL, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return -1, ""
    except OSError as error:
        return -1, str(error)
    return done.returncode, done.stdout.decode("utf-8", "replace")


def make_user_dir(folder):
    """Make folder (and its parents) as the user; True when it is a real folder of theirs."""
    if not os.path.isdir(folder):
        code, output = run_user_sync(["mkdir", "-p", "--", folder])
        if code != 0:
            log.warning("could not make %s: %s", folder, output.strip())
    return user_folder_ok(folder)


def write_user_file(path, data):
    """Write data (bytes or text) to path as the user, replacing it whole;
    True when written."""
    folder = os.path.dirname(path)
    if not make_user_dir(folder):
        log.warning("not written, %s is not a plain folder of the user", folder)
        return False
    if isinstance(data, str):
        data = data.encode("utf-8")
    code, output = run_user_sync(["sh", "-c", USER_WRITE_SCRIPT, "sh", path, folder, os.path.basename(path)],
                                 data=data)
    if code != 0:
        log.warning("could not write %s: %s", path, output.strip())
    return code == 0


def remove_user_paths(paths, tree=False, timeout=600, empty=False):
    """Delete files (or with tree, folders and all in them; with empty, folders that are
    empty by their turn) as the user; a link is removed itself, never what it points to.
    True when none is left."""
    paths = [path for path in paths if path]
    if not paths:
        return True
    code, output = run_user_sync(["rm", "-rf" if tree else "-fd" if empty else "-f", "--", *paths], timeout=timeout)
    if code != 0:
        log.warning("could not remove %s: %s", ", ".join(paths), output.strip())
    return not any(os.path.lexists(path) for path in paths)


def remove_old_path(path):
    """Delete something an older version left in the user's home folder, as the
    user, and only when every folder down to it is a real one of theirs."""
    owner = user_owner()
    if owner is None or not plainly_inside(path, owner[0], owner[1]):
        log.warning("not removed, not plainly inside the user's folder: %s", path)
        return False
    if not os.path.lexists(path):
        return True
    return remove_user_paths([path], tree=True)


# Decky takes the plugin out for an update too, and puts the new version in right after:
# the caches go only where its folder is still gone this long after.
UNINSTALLED_SEC = 30
UNINSTALLED_SCRIPT = 'sleep "$1"; [ -e "$2" ] && exit 0; shift 2; [ $# -eq 0 ] || rm -rf -- "$@"'


def remove_caches():
    """The thumbnails, the user's, and what is known of a new version, root's in a folder
    of root's, once the plugin is seen to be gone for good: by processes
    of their own, as this one ends before that. The replay's clips that are not saved yet
    stay, for the plugin to save once it is back."""
    cache, owner = os.path.dirname(THUMB_DIR), user_owner()
    thumbs = [cache]
    if clips_wait():
        thumbs = [path for path in (os.path.join(cache, name) for name in os.listdir(cache)) if path != REPLAY_DIR]
    thumbs = [path for path in thumbs if owner is not None and plainly_inside(path, owner[0], owner[1])]
    script = ["sh", "-c", UNINSTALLED_SCRIPT, "sh", str(UNINSTALLED_SEC), PLUGIN_DIR]
    commands = [script + [ROOT_CACHE]]
    if thumbs:
        commands.append(as_user(script + thumbs))
    for command in commands:
        try:
            subprocess.Popen(command, cwd="/", env={"PATH": "/usr/bin"}, start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            log.warning("could not remove the caches: %s", error)


def read_user_file(path, limit=USER_FILE_LIMIT, tail=False):
    """Read a small file from a folder the user controls: no link, no FIFO or
    device, at most limit bytes (tail: its last ones, of a longer file). Raises
    OSError otherwise."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "not a regular file", path)
        if tail:
            handle.seek(max(0, info.st_size - limit))
            return handle.read(limit)
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise OSError(errno.EFBIG, "file too large", path)
    return data


def output_dir():
    """The folder recordings are saved to: the chosen one, or OUTPUT_DIR."""
    return state.prefs.get("output_dir") or OUTPUT_DIR


async def check_output_dir(path):
    """Return "" if the desktop user can save recordings in path, else why not.

    Checked as the user, not as root: the final file is written by the user's
    ffmpeg, and root could write to folders the user cannot.
    """
    if not os.path.isdir(path):
        return "not a folder"
    code, _ = await run_user(["test", "-w", path, "-a", "-x", path], timeout=5)
    return "" if code == 0 else "not writable"


async def run_user(command, timeout=10):
    """Run a short command as the desktop user and return (returncode, stdout)."""
    process = await asyncio.create_subprocess_exec(
        *as_user(command), env=clean_env(),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return -1, ""
    return process.returncode, output.decode("utf-8", "replace")


class ProcessLog:
    """What capture processes print on stderr, kept in memory: the log files they
    once wrote were opened by root in the user's capture folder. zerocopy.py's
    progress comes the same way, as ffmpeg's -progress has it: frames is its last count,
    None before any. start: when the input's first packet is (INPUT_START_RE),
    None until it is said. composited: zerocopy.py went over to the composited screen
    (COMPOSITED_LINE_RE). game_hdr: the game has turned HDR on since. parts: the logs of what the process records besides the video,
    "sound" and "mic"; lines about those are theirs, and one with an error ends it (ended).
    saves: what became of the replay's saves by folder, its error or "" (REPLAY_LINE_RE).
    recordings: those made of the replay by folder: "start", the real time of the first
    frame, "ending" once it ends by itself, then "ended" with "frames" and "error", if any.
    keeps: False once KEPT_NO_MORE_RE. over: nothing more is recorded (zerocopy.say_over),
    though the process may take a slow card's time to end its file."""

    KEEP = 50

    def __init__(self, parts=None):
        self.lines = collections.deque(maxlen=self.KEEP)
        self.frames = None
        self.start = None
        self.composited = False
        self.game_hdr = False
        self.parts = parts or {}
        self.ended = False
        self.saves = {}
        self.recordings = {}
        self.keeps = True
        self.over = False
        self.tasks = set()

    def game_is_hdr(self):
        """From the thread that serves the screen (PLANES_GAME_IS_HDR)."""
        self.game_hdr = True

    def follow(self, stream):
        task = asyncio.create_task(self.read(stream))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def read(self, stream):
        while True:
            try:
                line = await stream.readline()
            except (ValueError, asyncio.LimitOverrunError):
                # A line past the stream's limit: drop what is there and go on.
                await stream.read(64 * 1024)
                continue
            if not line:
                return
            text = line.decode("utf-8", "replace").strip()
            part = self.parts and PART_LINE_RE.match(text)
            if part:
                level, name, rest = part.groups()
                self.parts[name].take(f"[{level}] {rest}")
                self.parts[name].ended |= level == "error"
            else:
                self.take(text)

    def take(self, text):
        frame = PROGRESS_FRAME_RE.match(text)
        save = REPLAY_LINE_RE.match(text)
        if frame:
            self.frames = int(frame.group(1))
        elif save:
            what, told = save.group(1), json.loads(save.group(2))
            if what in ("recording", "ending", "recorded"):
                self.recordings.setdefault(told["folder"], {}).update(told, ending=what != "recording", ended=what == "recorded")
            else:
                self.saves[told["folder"]] = told.get("error", "")
        elif INFO_LINE_RE.search(text):
            start = INPUT_START_RE.search(text)
            if start and self.start is None:
                self.start = float(start.group(1))
        elif text == "progress=end":
            self.over = True
        elif text and not PROGRESS_LINE_RE.match(text):
            text = LOG_LEVEL_RE.sub("", text)
            self.lines.append(text)
            if KEPT_NO_MORE_RE.match(text):
                self.keeps = False
                log.warning("%s", text)
            composited = COMPOSITED_LINE_RE.match(text)
            if composited:
                self.composited = True
                log.warning("recording the composited screen from here: %s", composited.group(1))

    async def drained(self):
        """Wait until the processes' output has all been read (they have ended)."""
        await asyncio.gather(*list(self.tasks), return_exceptions=True)

    def tail(self, count=10):
        return "\n".join(list(self.lines)[-count:])

    def last_line(self):
        return self.lines[-1][:200] if self.lines else ""


async def spawn(command, log, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                pass_fds=()):
    """Start a capture process, as the user. It is asked to finish, as
    stop_process does, if the plugin ends without stopping it (killed, out of
    memory): otherwise it would record until a reboot, into a folder the next load
    recovers. The signal is set by setpriv after any change of user, which clears it;
    it comes as the thread that started it ends, the event loop's."""
    command = ["setpriv", "--pdeathsig", "INT", *command]
    process = await asyncio.create_subprocess_exec(
        *as_user(command), env=clean_env(), stdin=stdin, stdout=stdout,
        stderr=asyncio.subprocess.PIPE, pass_fds=pass_fds,
    )
    log.follow(process.stderr)
    return process


async def stop_process(process, sig=signal.SIGINT, limit=None):
    """Ask a process to finish, and kill it only if it does not in limit seconds."""
    if process is None or process.returncode is not None:
        return
    process.send_signal(sig)
    await wait_or_kill(process, limit)


async def wait_or_kill(process, limit=None):
    if process is None:
        return
    try:
        await asyncio.wait_for(process.wait(), limit or STOP_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        log.warning("process %s ignored shutdown, killing", process.pid)
        process.kill()
        await process.wait()


def file_has_data(path):
    """Whether path is a file with something in it; a link is not followed. OSError where
    that cannot be told, as when a card has a fault, however short: not the same as none."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size > 0


def may_have_data(path):
    """file_has_data, and also where that cannot be told."""
    try:
        return file_has_data(path)
    except OSError:
        return True


UNREAD = "unread"


def file_mark(path):
    """What tells a file with something in it from the one there before it, or as it was
    before; None without one, UNREAD where that cannot be told."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        return UNREAD
    return (info.st_ino, info.st_size, info.st_mtime_ns) if stat.S_ISREG(info.st_mode) and info.st_size > 0 else None


# Playback in the panel: Steam's browser engine plays the MP4s, but a Steam page
# cannot open local files, so the backend serves recordings over HTTP on
# 127.0.0.1 only, behind a random token, and only Recording_*.mp4 files from the
# save folders. Ranges are supported, or the player cannot seek.
RECORDING_NAME_RE = re.compile(r"^Recording_[0-9A-Za-z_.-]+\.mp4$")
SERVE_CHUNK = 256 * 1024
REQUEST_LIMIT = 8192
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
# Album view: a frame from 20% into each recording (the first second is often the
# Quick Access menu closing), made only when the list is opened and kept in the
# user's cache folder with the recording's length, keyed by name, size and time.
# All of it as the user: ffprobe and ffmpeg read files from any card or drive,
# and the cache is the user's (versions before 0.12.1 kept it in the settings
# folder, OLD_THUMB_DIR, written by root; removed at load). The default save folder's
# are in THUMB_DIR itself; each other one's are in a folder of their own in it
# (thumb_folder), so that changing the save folder, or the card, keeps them. These go
# when unused for THUMB_PLACE_DAYS, or past the THUMB_PLACES used last.
THUMB_DIR = os.path.join(USER_HOME, ".cache", "decky-screen-recorder", "thumbnails")
OLD_THUMB_DIR = os.path.join(SETTINGS_DIR, "thumbnails")
THUMB_WIDTH = 320
THUMB_POSITION = 0.2
THUMB_JOBS = 2
THUMB_TIMEOUT_SEC = 20
THUMB_PLACES = 10
THUMB_PLACE_DAYS = 90
THUMB_PLACE_RE = re.compile(r"^[0-9a-f]{16}$")
DISKS_DIR = "/dev/disk/by-uuid"
thumb_lock = None
# One request at a time per recording: a card's thumbnail and the player's meta for
# the same file had two ffmpeg writing one JPEG. [lock, requests using it] by JPEG
# path; dropped when the last one is done.
thumb_file_locks = {}
# Bumped when the meta JSON gains fields; a cache of another version is probed
# again (without a new thumbnail). 2: width, height, fps. A file without video
# keeps version 2 without them, so it is not probed on every request.
META_VERSION = 2


def thumb_folder(folder):
    """Where the thumbnails of the recordings in folder are kept. A card or USB drive is
    known by its file system's UUID, as another can have its name, and so its path."""
    folder = os.path.realpath(folder)
    if folder == os.path.realpath(OUTPUT_DIR):
        return THUMB_DIR
    source, _, mounted_at = folder_mount(folder)
    uuid = disk_uuid(source)
    place = f"{uuid}/{os.path.relpath(folder, mounted_at)}" if uuid else folder
    return os.path.join(THUMB_DIR, hashlib.sha256(os.fsencode(place)).hexdigest()[:16])


def disk_uuid(device):
    """The UUID of the file system on device (/dev/sda1), or "" if unknown."""
    if not device.startswith("/dev/"):
        return ""
    device = os.path.realpath(device)
    try:
        return next((name for name in os.listdir(DISKS_DIR) if os.path.realpath(os.path.join(DISKS_DIR, name)) == device), "")
    except OSError:
        return ""


def thumb_paths(path, folder=None):
    """(jpeg, json) cache paths for a recording, changing when the file changes.
    folder: its thumb_folder, when known."""
    info = os.stat(path)
    key = f"{os.path.basename(path)[:-4]}.{info.st_size}.{int(info.st_mtime)}"
    base = os.path.join(folder or thumb_folder(os.path.dirname(path)), key)
    return base + ".jpg", base + ".json"


def parse_probe(output):
    """Length, size and frame rate from ffprobe's JSON. The frame rate is the one
    the recording was set to (r_frame_rate), not the average: before 0.13.0 KMS only got a
    frame when the screen changed, so that sits lower there (about 55)."""
    try:
        data = json.loads(output)
    except ValueError:
        data = {}
    info = {}
    try:
        info["duration"] = round(float(data["format"]["duration"]), 2)
    except (KeyError, TypeError, ValueError):
        info["duration"] = 0.0
    stream = (data.get("streams") or [{}])[0]
    if isinstance(stream.get("width"), int) and isinstance(stream.get("height"), int):
        info["width"], info["height"] = stream["width"], stream["height"]
    try:
        top, bottom = (int(part) for part in str(stream.get("r_frame_rate", "")).split("/"))
        if top > 0 and bottom > 0:
            info["fps"] = round(top / bottom, 2)
    except ValueError:
        pass
    if stream.get("color_transfer") == "smpte2084":
        info["hdr"] = True
    return info


async def probe_info(path):
    process = await asyncio.create_subprocess_exec(
        *as_user(["ffprobe", "-v", "error", "-select_streams", "v:0",
                  "-show_entries", "format=duration:stream=width,height,r_frame_rate,color_transfer", "-of", "json", path]),
        env=clean_env(), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), THUMB_TIMEOUT_SEC)
        return parse_probe(output)
    except asyncio.TimeoutError:
        if process.returncode is None:
            process.kill()
            await process.wait()
        return {"duration": 0.0}


def read_meta(meta):
    try:
        info = json.loads(read_user_file(meta))
    except (OSError, ValueError):
        return {}
    return info if isinstance(info, dict) else {}


def write_meta(meta, info):
    """As the user, through a temporary file, so a reader never sees half of it."""
    write_user_file(meta, json.dumps({**info, "version": META_VERSION}))


async def ensure_thumbnail(path):
    """Make the thumbnail and the length, size and frame rate of a recording unless
    cached; return (jpeg, info). A cache of another META_VERSION is probed again,
    without a new thumbnail."""
    jpeg, meta = thumb_paths(path)
    entry = thumb_file_locks.setdefault(jpeg, [asyncio.Lock(), 0])
    entry[1] += 1
    try:
        async with entry[0]:
            await make_thumbnail(path, jpeg, meta)
    finally:
        entry[1] -= 1
        if not entry[1]:
            thumb_file_locks.pop(jpeg, None)
    return (jpeg if os.path.exists(jpeg) else None), read_meta(meta)


# An HDR10 recording's frame for a JPEG: SDR's white as zerocopy.SDR_WHITE_NITS has it, and
# what is brighter rolled off.
THUMB_FROM_HDR = (",zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=mobius:desat=0,"
                  "zscale=t=bt709:m=bt709:r=tv,format=yuv420p")


async def make_thumbnail(path, jpeg, meta):
    global thumb_lock
    if thumb_lock is None:
        thumb_lock = asyncio.Semaphore(THUMB_JOBS)
    async with thumb_lock:
        cached = read_meta(meta) if os.path.exists(meta) else None
        if cached is not None and cached.get("version") == META_VERSION:
            # Done, or no video to take a frame from; a video whose frame is
            # missing (a timeout) gets another try.
            if os.path.exists(jpeg) or "width" not in cached:
                return
            info = cached
        elif cached is not None and os.path.exists(jpeg):
            await asyncio.to_thread(write_meta, meta, await probe_info(path))
            return
        else:
            info = await probe_info(path)
        folder = os.path.dirname(jpeg)
        if not await asyncio.to_thread(make_user_dir, folder):
            log.warning("no thumbnails, %s is not a plain folder of the user", folder)
            return
        if "width" in info:
            duration = info["duration"]
            position = f"{duration * THUMB_POSITION:.2f}" if duration > 0 else "0"
            process = await asyncio.create_subprocess_exec(
                *as_user(ffmpeg_base() + ["-ss", position, "-i", path, "-frames:v", "1",
                                          "-vf", f"scale={THUMB_WIDTH}:-2" + THUMB_FROM_HDR * info.get("hdr", False), "-q:v", "5", jpeg]),
                env=clean_env(), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            try:
                await asyncio.wait_for(process.wait(), THUMB_TIMEOUT_SEC)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
        await asyncio.to_thread(write_meta, meta, info)


# Cached files removed per rm, so a long list stays within the argument limit.
PRUNE_BATCH = 200


def prune_thumbnails(names):
    """Drop cached thumbnails of recordings that are gone from the save folder, whose
    names are given, or have changed, and those of save folders long unused. The
    user lists and deletes them; root only picks which (find -P does not follow
    a link given as the folder, so a cache swapped for one lists nothing)."""
    recordings = output_dir()
    folder = thumb_folder(recordings)
    keep = set()
    for name in names:
        try:
            keep.update(os.path.basename(path) for path in thumb_paths(os.path.join(recordings, name), folder))
        except OSError:
            continue
    stale = [os.path.join(folder, name) for name, _ in cached_names(folder) if name not in keep]
    for start in range(0, len(stale), PRUNE_BATCH):
        remove_user_paths(stale[start:start + PRUNE_BATCH])
    if folder != THUMB_DIR and user_folder_ok(folder):
        run_user_sync(["touch", "-c", "--", folder])  # used now
    places = sorted(((used, name) for name, used in cached_names(THUMB_DIR, folders=True) if THUMB_PLACE_RE.match(name)), reverse=True)
    oldest = time.time() - THUMB_PLACE_DAYS * 86400
    remove_user_paths([os.path.join(THUMB_DIR, name) for n, (used, name) in enumerate(places)
                       if n >= THUMB_PLACES or used < oldest], tree=True)


def cached_names(folder, folders=False):
    """(name, time changed) of what a folder of the cache holds: its folders, or all else."""
    if not user_folder_ok(folder):
        return []
    code, output = run_user_sync(["find", folder, "-mindepth", "1", "-maxdepth", "1",
                                   *([] if folders else ["!"]), "-type", "d", "-printf", "%T@ %f\\0"],
                                  timeout=30, errors=False)
    if code != 0:
        return []
    found = [entry.partition(" ") for entry in output.split("\0") if entry]
    return [(name, float(changed)) for changed, _, name in found if name and "/" not in name]


def delete_recording(name):
    """Delete a recording from the save folder; True if a file was removed."""
    path = find_recording(name)
    if path is None:
        return False
    try:
        jpeg, meta = thumb_paths(path)
    except OSError:
        log.exception("could not delete %s", path)
        return False
    if not remove_user_paths([path]):
        return False
    forget_recording(path, jpeg, meta)
    log.info("deleted %s", path)
    return True


def forget_recording(path, jpeg, meta):
    """After a recording left the save folder (deleted or moved): its cached
    thumbnail and the panel's last recording."""
    remove_user_paths([cached for cached in (jpeg, meta) if os.path.lexists(cached)])
    if state.last_file == path:
        state.last_file = ""


def find_recording(name):
    """Path of a recording by file name in the save folder, which is what the list shows, or
    None. In no other: with the card pulled out, a copy of the same name on the internal drive
    is another file, not to be deleted or moved in place of it."""
    if not RECORDING_NAME_RE.match(name or ""):
        return None
    path = os.path.join(output_dir(), name)
    return path if os.path.isfile(path) else None


def newest_last(name, info):
    """What recordings are in order by: when they were made, and those of the same time by
    name, its numbers as such. What was cut out of a recording has its time, and is after it
    (_cut, _cut_2, and _cut_10 after _cut_9)."""
    parts = re.split(r"(\d+)", os.path.splitext(name)[0])
    return int(info.st_mtime), [int(part) if index % 2 else part for index, part in enumerate(parts)]


def survey_recordings(folder):
    """The newest recording in folder, as a path ("" when it has none), how many
    there are, and their size together in bytes."""
    newest, latest, count, size = "", (), 0, 0
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if not RECORDING_NAME_RE.match(entry.name):
                    continue
                try:
                    info = entry.stat()
                except OSError:
                    continue
                count += 1
                size += info.st_size
                if (order := newest_last(entry.name, info)) > latest:
                    newest, latest = entry.path, order
    except OSError:
        return "", 0, 0
    return newest, count, size


def refresh_latest(items=None):
    """Looks for the newest recording again, and counts them; only when it can have changed.

    items, when given, is what list_recordings just returned (newest first), so
    the folder is not read a second time.
    """
    if items is None:
        state.latest_file, state.recordings, state.recordings_bytes = survey_recordings(output_dir())
    else:
        state.latest_file = os.path.join(output_dir(), items[0]["name"]) if items else ""
        state.recordings, state.recordings_bytes = len(items), sum(item["size"] for item in items)


def list_recordings():
    """All recordings in the current save folder, newest first. The list shows
    them a page at a time; the player steps through them all. Thumbnails of
    every one are kept (prune_thumbnails), not only of the newest."""
    folder = output_dir()
    items = []  # each with what it is in order by
    try:
        names = os.listdir(folder)
    except OSError:
        return items
    for name in names:
        if not RECORDING_NAME_RE.match(name):
            continue
        try:
            info = os.stat(os.path.join(folder, name))
        except OSError:
            continue
        items.append((newest_last(name, info), {"name": name, "size": info.st_size, "mtime": int(info.st_mtime)}))
    items.sort(key=lambda item: item[0], reverse=True)
    return [item for _, item in items]


# Copying or moving recordings to another folder (a microSD card, say), one job at
# a time, file by file; cutting out a part of one is such a job as well (start_trim).
# Each copy is the user's dd into a hidden ".part" file (copy_file), renamed when
# complete, so a stopped copy leaves nothing that looks finished;
# its progress is that file's size, read every TRANSFER_POLL_SEC. A move within
# one file system is a rename; across file systems it is a copy, then the original
# is deleted. A name already in the folder gets "_2", "_3", ...: the list only
# shows names that match RECORDING_NAME_RE, so "(2)" would hide it there.
TRANSFER_MODES = ("copy", "move")
TRANSFER_POLL_SEC = 0.5
# Kept free on the destination beyond the files themselves.
TRANSFER_SPARE_BYTES = 64 * 1024 ** 2


def transfer_name(folder, name):
    """name, or name with _2, _3, ... before .mp4, whichever is free in folder."""
    stem, ext = os.path.splitext(name)
    candidate, number = name, 1
    while os.path.lexists(os.path.join(folder, candidate)):
        number += 1
        candidate = f"{stem}_{number}{ext}"
    return candidate


def same_device(path, folder):
    try:
        return os.stat(path).st_dev == os.stat(folder).st_dev
    except OSError:
        return False


def transfer_view():
    """The job for the frontend, or None when there has been none. name: the last file made."""
    job = state.transfer
    if job is None:
        return None
    done = job["bytes_done"] + job["current_bytes"]
    return {
        "id": job["id"], "mode": job["mode"], "folder": job["folder"], "running": job["running"],
        "total": job["total"], "index": job["index"], "done": job["done"], "failed": job["failed"],
        "error": job["error"], "cancelled": job["cancel"], "name": job["name"], "percent": min(100, int(done * 100 / job["bytes_total"])) if job["bytes_total"] else 0,
    }


# Where SteamOS (udisks) mounts microSD cards and USB drives for the user.
MEDIA_ROOTS = ("/run/media/", "/media/")
MOUNTS_FILE = "/proc/self/mounts"


def unescape_mount(field):
    """A path from the mounts table, where spaces and the like are octal escapes."""
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), field)


def inside(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


# SteamOS mounts only ext4 cards and drives in game mode (steamos-automount.sh:
# Steam libraries need symlinks); recordings need none, so these are offered
# for mounting too.
MOUNTABLE_FSTYPES = {"exfat", "vfat", "ntfs", "ntfs3", "ext4", "btrfs", "f2fs"}
# udev hands only these to SteamOS's automount (99-holo-automount.rules).
DRIVE_NAME_RE = re.compile(r"^(mmcblk\d+(p\d+)?|sd[a-z]+\d*)$")


def unmounted_drives(devices):
    """Cards and USB drives that hold a file system but are not mounted, from
    lsblk's list: [{device, name, kind, size, fstype}]."""
    found = []
    for device in devices:
        name = device.get("name") or ""
        hotplug = device.get("hotplug") in (True, 1, "1", "true")
        if (not DRIVE_NAME_RE.match(name) or not hotplug or device.get("mountpoint")
                or device.get("mountpoints") not in (None, [], [None])
                or (device.get("fstype") or "") not in MOUNTABLE_FSTYPES):
            continue
        found.append({
            "device": device.get("path") or f"/dev/{name}",
            "name": device.get("label") or name,
            "kind": "sd" if name.startswith("mmcblk") else "usb",
            "size": int(device.get("size") or 0),
            "fstype": device["fstype"],
            "uuid": device.get("uuid") or "",
        })
    return found


def drive_for_folder(folder, unmounted):
    """The unmounted drive folder would be on once mounted, or None. udisks
    mounts a drive at /run/media/<user>/<label>, or its UUID without a label
    (SteamOS's older /run/media/<name> links point there too)."""
    for root in MEDIA_ROOTS:
        if not folder.startswith(root):
            continue
        parts = folder[len(root):].split("/")
        for drive in unmounted:
            names = {drive["name"], drive.get("uuid")} - {None, ""}
            if parts[0] in names or (len(parts) > 1 and parts[1] in names):
                return drive
    return None


async def mount_save_folder(folder):
    """Mount the card or USB drive the save folder is on, when game mode left
    it unmounted (exFAT, say); True when the folder is there afterwards."""
    drive = drive_for_folder(folder, unmounted_drives(await block_devices()))
    if drive is None:
        return False
    log.info("mounting %s for the save folder %s", drive["device"], folder)
    await mount_drive(drive["device"])
    return os.path.isdir(folder)


async def block_devices():
    """lsblk's block devices, flat, or [] when it cannot be read."""
    process = await asyncio.create_subprocess_exec(
        "lsblk", "-J", "-b", "-l", "-o", "PATH,NAME,LABEL,UUID,FSTYPE,SIZE,HOTPLUG,TYPE,MOUNTPOINT",
        env=clean_env(), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), 5)
        return json.loads(output or b"{}").get("blockdevices") or []
    except (asyncio.TimeoutError, ValueError):
        if process.returncode is None:
            process.kill()
            await process.wait()
        return []


async def udisks_mount(name, user):
    """Ask udisks to mount /dev/name for user, as SteamOS's automount does;
    the mount point, or "" when it failed."""
    process = await asyncio.create_subprocess_exec(
        "busctl", "call", "--allow-interactive-authorization=false", "--expect-reply=true", "--json=short",
        "org.freedesktop.UDisks2", f"/org/freedesktop/UDisks2/block_devices/{name}",
        "org.freedesktop.UDisks2.Filesystem", "Mount", "a{sv}", "3",
        "as-user", "s", user, "auth.no_user_interaction", "b", "true", "options", "s", "noatime",
        env=clean_env(), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        output, error = await asyncio.wait_for(process.communicate(), 30)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return ""
    if process.returncode != 0:
        log.error("mounting /dev/%s failed: %s", name, error.decode("utf-8", "replace").strip())
        return ""
    try:
        return json.loads(output)["data"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        return ""


# Owners trusted for the folders above a mount point (root; tests add their own).
TRUSTED_UIDS = {0}


def is_mount_point(info, parent_info):
    return info.st_dev != parent_info.st_dev


def open_up_mount_point(path):
    """Let everyone write at the top of a drive udisks just mounted (chmod 777),
    as SteamOS does, for one whose top belongs to root (ext4). Root does this
    itself, so only to a mount point under MEDIA_ROOTS: a real folder (no link),
    on another file system than the folder holding it, which like every folder
    above belongs to root and nobody else can write (/run/media/<user>, made by
    udisks). True when done."""
    path = os.path.normpath(path)
    if not os.path.isabs(path) or not any(path.startswith(root) for root in MEDIA_ROOTS):
        return False
    parent = os.path.dirname(path)
    current = parent
    try:
        while True:
            info = os.lstat(current)
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in TRUSTED_UIDS
                    or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)):
                return False
            if current == os.path.dirname(current):
                break
            current = os.path.dirname(current)
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        if not is_mount_point(os.fstat(fd), os.lstat(parent)):
            return False
        os.fchmod(fd, 0o777)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


async def mount_drive(device):
    """Mount a card or USB drive that list_drives offered as not mounted; its
    mount point, or "" when it could not be mounted."""
    offered = {drive["device"]: drive for drive in unmounted_drives(await block_devices())}
    if device not in offered:
        return ""
    name = os.path.basename(device)
    try:
        user = pwd.getpwuid(user_ids()[0]).pw_name
    except (KeyError, OSError):
        return ""
    path = await udisks_mount(name, user)
    if not path or not os.path.isdir(path):
        return ""
    # As SteamOS does: the user must be able to write at the top.
    if await check_output_dir(path) and not open_up_mount_point(path):
        log.warning("left %s as it is: not a mount point in a folder of root's", path)
    log.info("mounted %s (%s) at %s", device, offered[device]["fstype"], path)
    return path


# Safely removing a card or USB drive: udisks unmounts it, which first writes what
# the kernel still holds for it (minutes on a slow drive with much unwritten), then
# cuts a USB drive's power. Only the mounts under MEDIA_ROOTS are touched, and never
# by force: while a program has a file open there it is told as in use.
UDISKS = "org.freedesktop.UDisks2"
UNMOUNT_TIMEOUT_SEC = 600
# The player just closed, or a thumbnail being made, can still have a file open.
UNMOUNT_TRIES = 3
UNMOUNT_RETRY_SEC = 1
BLOCK_CLASS = "/sys/class/block"


def block_disk(name):
    """The whole disk a partition is on (sda for sda1), or name itself."""
    path = os.path.realpath(os.path.join(BLOCK_CLASS, name))
    return os.path.basename(os.path.dirname(path)) if os.path.exists(os.path.join(path, "partition")) else name


def disk_connection(name):
    """Which time of being plugged in name's disk is on, (disk, number), or None
    when the kernel does not count them."""
    disk = block_disk(name)
    try:
        with open(os.path.join(BLOCK_CLASS, disk, "diskseq"), encoding="ascii") as handle:
            return disk, handle.read().strip()
    except (OSError, ValueError):
        return None


def removable_mounts():
    """(device name, path) of each card's or USB drive's mount under MEDIA_ROOTS."""
    try:
        with open(MOUNTS_FILE, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        fields = line.split()
        if len(fields) < 2:
            continue
        source, path = unescape_mount(fields[0]), unescape_mount(fields[1])
        name = os.path.basename(source)
        if source == f"/dev/{name}" and DRIVE_NAME_RE.match(name) and path.startswith(MEDIA_ROOTS):
            found.append((name, path))
    return found


def removable_drives():
    """The cards and USB drives that can be removed, a disk each with all its
    mounted partitions: [{disk, kind, name, free, games}]. games: a Steam library
    is on it, whose games cannot run without it."""
    disks = {}
    for name, path in removable_mounts():
        disks.setdefault(block_disk(name), []).append(path)
    drives = []
    for disk, paths in sorted(disks.items()):
        try:
            free = sum(shutil.disk_usage(path).free for path in paths)
        except OSError:
            free = None  # pulled out, and not unmounted yet
        drives.append({
            "disk": disk, "kind": "sd" if disk.startswith("mmcblk") else "usb",
            "name": ", ".join(os.path.basename(path) for path in paths), "free": free,
            "games": any(os.path.isdir(os.path.join(path, *folder, "steamapps"))
                         for path in paths for folder in ((), ("SteamLibrary",))),
        })
    return drives


async def udisks_call(*args, timeout=30):
    """busctl with udisks: (its answer, "") or (None, what went wrong)."""
    process = await asyncio.create_subprocess_exec(
        "busctl", f"--timeout={timeout}", "--allow-interactive-authorization=false", "--json=short", *args,
        env=clean_env(), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        output, error = await asyncio.wait_for(process.communicate(), timeout + 5)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return None, "timed out"
    if process.returncode != 0:
        return None, error.decode("utf-8", "replace").strip() or f"busctl exit {process.returncode}"
    try:
        return json.loads(output or b"{}"), ""
    except ValueError:
        return None, "unreadable answer"


async def udisks_unmount(name):
    """Unmount /dev/name; "" or what went wrong."""
    return (await udisks_call(
        "call", UDISKS, f"/org/freedesktop/UDisks2/block_devices/{name}", f"{UDISKS}.Filesystem",
        "Unmount", "a{sv}", "1", "auth.no_user_interaction", "b", "true", timeout=UNMOUNT_TIMEOUT_SEC))[1]


def powers_off_alone(drive, disk):
    """Whether cutting a drive's power (udisks's properties of it) takes only that
    drive: not a card reader, whose slot would be dead until it is plugged in
    again (a dock's), nor one of several on the same USB device."""
    if not drive.get("CanPowerOff") or drive.get("ConnectionBus") != "usb":
        return False
    if any(kind.startswith("flash") for kind in drive.get("MediaCompatibility") or []):
        return False
    device = drive.get("SiblingId")
    if not device:
        return False
    try:
        names = os.listdir(BLOCK_CLASS)
    except OSError:
        return False
    return not any(os.path.realpath(os.path.join(BLOCK_CLASS, name)).startswith(device + "/")
                   for name in names if block_disk(name) != disk)


async def power_off(disk):
    """Cut an unmounted USB drive's power where that takes only it. It can be pulled
    out either way, so a failure is only logged."""
    answer, error = await udisks_call(
        "get-property", UDISKS, f"/org/freedesktop/UDisks2/block_devices/{disk}", f"{UDISKS}.Block", "Drive")
    path = answer.get("data") if answer else ""
    if path and path != "/":
        answer, error = await udisks_call(
            "call", UDISKS, path, "org.freedesktop.DBus.Properties", "GetAll", "s", f"{UDISKS}.Drive")
        drive = {key: value.get("data") for key, value in answer["data"][0].items()} if answer else {}
        if drive and not powers_off_alone(drive, disk):
            return
        if drive:
            error = (await udisks_call(
                "call", UDISKS, path, f"{UDISKS}.Drive", "PowerOff", "a{sv}", "1",
                "auth.no_user_interaction", "b", "true", timeout=60))[1]
    if error:
        log.warning("left %s powered: %s", disk, error)


async def remove_drive(disk):
    """Unmount all of a card or USB drive removable_drives offered, and cut its
    power; "" when it can be pulled out, else why not: "recording" (or saving),
    "transfer", "busy" (a program uses it), "gone" or "failed"."""
    if state.status != "idle" or state.lock.locked() or state.replay_saves:
        return "recording"
    if state.transfer is not None and state.transfer["running"]:
        return "transfer"
    # Held meanwhile: a recording started now begins once this is done.
    async with state.lock:
        names = list(dict.fromkeys(name for name, _ in removable_mounts() if block_disk(name) == disk))
        if not names:
            return "gone"
        connection = disk_connection(disk)
        for name in names:
            for attempt in range(UNMOUNT_TRIES):
                if attempt:
                    await asyncio.sleep(UNMOUNT_RETRY_SEC)
                error = await udisks_unmount(name)
                if "busy" not in error:
                    break
            if error:
                log.warning("could not unmount %s: %s", name, error)
                return "busy" if "busy" in error else "failed"
        if any(block_disk(name) == disk for name, _ in removable_mounts()):
            return "busy"  # mounted at a second place
        state.removed = connection
        await power_off(disk)
        log.info("%s (%s) can be pulled out", disk, ", ".join(names))
    notice_save_folder_back()
    publish()
    return ""


async def save_drive_removed(folder):
    """Whether the save folder's drive is still in (a card, say) but was removed
    with remove_drive: opening the list does not mount it again."""
    if state.removed is None:
        return False
    drive = drive_for_folder(folder, unmounted_drives(await block_devices()))
    return drive is not None and disk_connection(os.path.basename(drive["device"])) == state.removed


def drive_choices(start="", unmounted=()):
    """The drives a folder picker can start on: the internal one, and each
    microSD card or USB drive mounted for the user, with its free space. Each
    starts at start when start is on it (the last folder), else at its top
    (for the internal drive: the home folder). unmounted, from unmounted_drives,
    are passed on to be offered for mounting."""
    start = os.path.realpath(start) if isinstance(start, str) and start else ""
    drives = []
    try:
        with open(MOUNTS_FILE, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        lines = []
    for line in lines:
        fields = line.split()
        if len(fields) < 2:
            continue
        source, path = unescape_mount(fields[0]), unescape_mount(fields[1])
        if not path.startswith(MEDIA_ROOTS) or any(drive["path"] == path for drive in drives):
            continue
        try:
            free = shutil.disk_usage(path).free
        except OSError:
            continue
        drives.append({
            "path": path, "name": os.path.basename(path),
            "kind": "sd" if os.path.basename(source).startswith("mmcblk") else "usb",
            "free": free, "start": start if start and os.path.isdir(start) and inside(start, path) else path,
        })
    drives.sort(key=lambda drive: drive["path"])
    on_external = start and any(inside(start, drive["path"]) for drive in drives)
    try:
        internal_free = shutil.disk_usage(USER_HOME).free
    except OSError:
        internal_free = None
    return {
        "internal": {
            "path": USER_HOME, "free": internal_free,
            "start": start if start and os.path.isdir(start) and not on_external else USER_HOME,
        },
        "drives": drives,
        "unmounted": list(unmounted),
    }


# FAT32 holds no file of 4 GiB or more: a copy there failed only when it got
# that far, and a recording saved there stops at it.
FAT_FSTYPES = {"vfat", "msdos", "fat"}
FAT_FILE_LIMIT = 4 * 1024 ** 3 - 1
# A capture there larger than this (the 4 GB told of) is not made into its MP4 there: that
# is about as large, and sound encoded anew more so. What is left to the limit is for it.
FAT_CAPTURE_LIMIT = 4 * 10 ** 9
FAT_FULL = "File too large"  # what writing the capture says at the limit


def folder_mount(folder):
    """(source, file system type, path) of the mount that holds folder, or ("", "", "")."""
    try:
        folder = os.path.realpath(folder)
        with open(MOUNTS_FILE, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except (OSError, TypeError, ValueError):
        return "", "", ""
    best, found = "", ("", "", "")
    for line in lines:
        fields = line.split()
        if len(fields) < 3:
            continue
        path = unescape_mount(fields[1])
        if inside(folder, path) and len(path) >= len(best):
            best, found = path, (unescape_mount(fields[0]), fields[2], path)
    return found


def folder_fstype(folder):
    """The file system type of the mount that holds folder, or "" if unknown."""
    return folder_mount(folder)[1]


def drive_gone(folder):
    """Whether folder's card or USB drive was pulled out: the folder is gone,
    or its mount is still there but its device is not (until it is unmounted)."""
    if not os.path.isdir(folder):
        return True
    source = folder_mount(folder)[0]
    return source.startswith("/dev/") and not os.path.exists(source)


def on_fat(folder):
    return folder_fstype(folder) in FAT_FSTYPES


def transfer_start_dir():
    """Where the folder picker for a copy or move opens: the last folder while it
    is there (a card can be taken out), else the save folder."""
    folder = state.prefs.get("transfer_dir") or ""
    return folder if folder and os.path.isdir(folder) else output_dir()


async def check_transfer(names, folder, mode):
    """Paths to transfer, or an error code: why the job cannot start."""
    if mode not in TRANSFER_MODES or not isinstance(folder, str) or not folder:
        return "transfer_invalid"
    if not isinstance(names, list) or not names or not all(isinstance(name, str) for name in names):
        return "transfer_invalid"
    if state.transfer is not None and state.transfer["running"]:
        return "transfer_busy"
    folder = os.path.realpath(folder)
    paths = [path for path in dict.fromkeys(map(find_recording, names)) if path]
    # The default folder is one like any other while recordings are saved elsewhere.
    if folder == os.path.realpath(output_dir()):
        return "transfer_same_folder"
    if await check_output_dir(folder):
        return "transfer_not_writable"
    if not paths:
        return "transfer_invalid"
    written = [path for path in paths if mode == "copy" or not same_device(path, folder)]
    try:
        # A recording deleted meanwhile has no size.
        sizes = [os.path.getsize(path) for path in written]
    except OSError:
        return "transfer_invalid"
    if on_fat(folder) and any(size > FAT_FILE_LIMIT for size in sizes):
        return "transfer_too_large"
    needed = sum(sizes)
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return "transfer_not_writable"
    if needed and needed + TRANSFER_SPARE_BYTES > free:
        return "transfer_no_space"
    return paths


# Each block reaches the drive before the next is written (oflag=dsync). cp
# only filled the page cache: on a USB drive or card the copy showed 100 % and
# done while most of it was still being written, and a move to it deleted the
# original before that. Now the .part file's size is what is on the drive.
COPY_BLOCK = "8M"


async def part_file(target):
    """The hidden file beside target it is copied to first; the caller takes its name out
    of state.parts when done with it."""
    name = f".{os.path.basename(target)}.part"
    async with state.parts_lock:
        state.parts.add(name)
    return os.path.join(os.path.dirname(target), name)


async def remove_old_parts():
    """Delete what copies cut short (the plugin killed, a drive pulled out) left in the
    save folder, the default one, where mux_recording may make them, and the one recordings
    were last copied or moved to: files with exactly
    part_file's names, no links or folders, and not those being written now."""
    async with state.parts_lock:
        def old_parts(folder):
            found = []
            for name in os.listdir(folder):
                path = os.path.join(folder, name)
                if (name.startswith(".") and name.endswith(".part") and RECORDING_NAME_RE.fullmatch(name[1:-len(".part")])
                        and name not in state.parts and stat.S_ISREG(os.lstat(path).st_mode)):
                    found.append(path)
            return found
        parts = []
        for folder in filter(None, dict.fromkeys((output_dir(), OUTPUT_DIR, state.prefs["transfer_dir"]))):
            try:
                parts += await asyncio.to_thread(old_parts, folder)
            except OSError:
                continue
        if parts and await asyncio.to_thread(remove_user_paths, parts):
            log.info("removed what unfinished copies left: %s", ", ".join(parts))


async def copy_file(job, path, target):
    """Copy path to target as the user, or the part of it that is cut out (job's cut),
    through a hidden .part file, written through to the drive and with path's mtime.
    False if it failed or the job was cancelled; the .part file is gone either way."""
    folder = os.path.dirname(target)
    part = await part_file(target)
    cut = job.get("cut")
    command = (trim_cmd(path, part, *cut) if cut
               else ["dd", f"if={path}", f"of={part}", f"bs={COPY_BLOCK}", "oflag=dsync", "status=none"])
    process = await asyncio.create_subprocess_exec(
        *as_user(command), env=clean_env(),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    job["process"] = process
    if job["cancel"]:  # while there was none yet to end
        process.kill()
    said = asyncio.create_task(process.stderr.read())  # as it comes: a full pipe would hold it up
    try:
        while True:
            try:
                await asyncio.wait_for(asyncio.shield(process.wait()), TRANSFER_POLL_SEC)
                break
            except asyncio.TimeoutError:
                try:
                    job["current_bytes"] = os.path.getsize(part)
                except OSError:
                    pass
                publish()
        if process.returncode == 0 and cut and on_removable(folder):
            # dd has: pulled out soon, the drive would have nothing of it.
            code, output = await run_user(["sync", "--", part], timeout=save_timeout(part))
            if code != 0:
                log.error("could not write %s to its drive: %s", part, output.strip())
                return False
        if process.returncode == 0 and not job["cancel"] and not os.path.lexists(target):
            code, output = await run_user(["touch", "-c", "-r", path, "--", part])
            if code != 0:
                log.warning("could not keep the time of %s: %s", path, output.strip())
            # mv -n says 0 also when it left a file in the way alone: what is there counts.
            code, output = await run_user(["mv", "-n", "-T", "--", part, target], timeout=30)
            if os.path.lexists(part) or not os.path.lexists(target):
                log.error("could not rename %s: %s", part, output.strip())
                return False
            # The new name too, before the copy counts as done (and a move
            # deletes the original): pulled out by now, the drive may not have it.
            code, output = await run_user(["sync", "--", folder], timeout=120)
            if code != 0:
                log.error("could not write %s to its drive: %s", target, output.strip())
                await asyncio.to_thread(remove_user_paths, [target])
                return False
            return True
        if process.returncode and not job["cancel"]:
            log.error("%s %s failed: %s", "trimming" if cut else "copying", path, (await said).decode("utf-8", "replace").strip()[-500:])
        return False
    finally:
        job["process"] = None
        if process.returncode is None:
            process.kill()
            await process.wait()
        if os.path.lexists(part):
            await asyncio.to_thread(remove_user_paths, [part])
        state.parts.discard(os.path.basename(part))


async def move_file(path, target):
    """Rename path to target as the user, within one file system."""
    code, output = await run_user(["mv", "-n", "--", path, target], timeout=30)
    if code != 0 or os.path.exists(path) or not os.path.exists(target):
        log.error("moving %s failed: %s", path, output.strip())
        return False
    return True


async def run_transfer(job, paths):
    """Copy or move each of paths in turn, or cut out a part of one. Whatever goes wrong with one file
    counts as its failure; the job always ends, or no other could start."""
    try:
        for index, path in enumerate(paths):
            if job["cancel"]:
                break
            job.update(index=index, current_bytes=0)
            publish()
            ok, size = False, 0
            try:
                size = os.path.getsize(path) if os.path.exists(path) else 0
                name = os.path.basename(path)
                target = os.path.join(job["folder"], transfer_name(job["folder"], trim_name(name) if job["cut"] else name))
                jpeg, meta = thumb_paths(path) if os.path.exists(path) else ("", "")
                if job["mode"] == "move" and same_device(path, job["folder"]):
                    ok = await move_file(path, target)
                else:
                    ok = await copy_file(job, path, target)
                    if ok and job["mode"] == "move":
                        ok = await asyncio.to_thread(remove_user_paths, [path])
                if ok and job["mode"] == "move":
                    await asyncio.to_thread(forget_recording, path, jpeg, meta)
            except Exception:
                log.exception("could not %s %s", job["mode"], path)
                ok = False
            if ok:
                job["done"] += 1
                job["name"] = os.path.basename(target)
                log.info("%s %s to %s", {"move": "moved", "trim": "trimmed"}.get(job["mode"], "copied"), path, target)
            elif not job["cancel"]:
                job["failed"] += 1
                job["error"] = "transfer_failed"
            job["bytes_done"] += size
            job["current_bytes"] = 0
    finally:
        job.update(running=False, index=len(paths) if not job["cancel"] else job["index"])
        if job["mode"] != "copy":
            refresh_latest()
        publish()


def begin_transfer(paths, folder, mode, bytes_total, cut=None):
    state.transfer = {
        "id": (state.transfer["id"] + 1) if state.transfer else 1,
        "mode": mode, "folder": folder, "running": True, "cancel": False, "process": None,
        "total": len(paths), "index": 0, "done": 0, "failed": 0, "error": "", "name": "", "cut": cut,
        "bytes_total": bytes_total, "bytes_done": 0, "current_bytes": 0,
    }
    state.transfer_task = asyncio.create_task(run_transfer(state.transfer, paths))
    publish()


async def start_transfer(names, folder, mode):
    """Start copying or moving recordings; "" if it started, else an error code."""
    checked = await check_transfer(names, folder, mode)
    if isinstance(checked, str):
        return checked
    try:
        bytes_total = sum(os.path.getsize(path) for path in checked)
    except OSError:
        return "transfer_invalid"
    if state.transfer is not None and state.transfer["running"]:  # last: one may have begun meanwhile
        return "transfer_busy"
    folder = os.path.realpath(folder)
    state.prefs["transfer_dir"] = folder
    save_prefs()
    begin_transfer(checked, folder, mode, bytes_total)
    return ""


async def cancel_transfer():
    """Stop the job after its current file; that file's .part copy is removed."""
    job, task = state.transfer, state.transfer_task
    if job is None or not job["running"]:
        return
    job["cancel"] = True
    if job["process"] is not None and job["process"].returncode is None:
        job["process"].kill()
    if task is not None:
        await asyncio.gather(task, return_exceptions=True)


# A part of a recording as one of its own, beside it: a job as copying is, with a cut of
# (start, end). Copied packet by packet, which takes a moment, so that it can only start at
# a keyframe, two seconds apart: begun between two, the file would keep what is before,
# hidden but there for anyone to find.
TRIM_LEAST_SEC = 0.5
TRIM_SUFFIX_RE = re.compile(r"_cut(?:_\d+)*(?=\.mp4$)")  # a copy of _cut_2 may be _cut_2_2
# What a file says of its samples, in bytes: half an hour's takes 1 MB at most, eight for
# each frame, and of its keyframes 4 KB.
MP4_TABLE_LIMIT = 16 * 1024 ** 2
MP4_KEYS_LIMIT = 1024 ** 2


def mp4_table(handle, place, kind, layout, limit=MP4_TABLE_LIMIT):
    """The entries of a table box, each as layout has it, one by one; [] without any."""
    found = mp4_box(handle, *place, kind)
    if found is None:
        return []
    handle.seek(found[0] + 4)
    count = struct.unpack(">I", handle.read(4))[0]
    size = count * struct.calcsize(layout)
    if size > min(limit, found[1] - found[0] - 8):
        raise ValueError(f"{kind.decode()} is larger than its box, or than any recording's")
    return struct.iter_unpack(layout, handle.read(size)) if size else []


def values_at(samples, entries, summed):
    """Of a table that says (how many samples, the value of each): the value at each of
    samples, or summed what those before it have together; and what all have."""
    values, sample, total = [], 0, 0
    for count, value in entries:
        while len(values) < len(samples) and samples[len(values)] < sample + count:
            values.append(total + (samples[len(values)] - sample) * value if summed else value)
        sample, total = sample + count, total + count * value
    if len(values) < len(samples) or not total and summed:
        raise ValueError("fewer samples than keyframes")
    return values, total


def trim_points(path):
    """{"keys": the seconds a cut can start at, "duration": how long the video is}, from what
    the file says of itself at its start: ffprobe reads all of it for that, which takes
    long from a card. OSError or ValueError where that is not to be had."""
    with open_served(path) as handle:
        try:
            place = 0, os.fstat(handle.fileno()).st_size
            for kind in (b"moov", b"trak"):  # the video is the first track
                place = place and mp4_box(handle, *place, kind)
            media = place and mp4_box(handle, *place, b"mdia")
            header = media and mp4_box(handle, *media, b"mdhd")
            samples = media and mp4_box(handle, *media, b"minf")
            samples = samples and mp4_box(handle, *samples, b"stbl")
            if not header or not samples:
                raise ValueError("no video track")
            handle.seek(header[0])
            version = handle.read(4)[0]
            handle.seek(16 if version else 8, os.SEEK_CUR)
            scale = struct.unpack(">I", handle.read(4))[0]
            durations = mp4_table(handle, samples, b"stts", ">II")
            later = mp4_table(handle, samples, b"ctts", ">Ii")  # shown after they are decoded, with B-frames
            keys = [number - 1 for number, in mp4_table(handle, samples, b"stss", ">I", MP4_KEYS_LIMIT)]
            edits = mp4_box(handle, *place, b"edts")
            edits = edits and mp4_box(handle, *edits, b"elst")
            first = 0
            if edits:
                handle.seek(edits[0])
                version, count = struct.unpack(">B3xI", handle.read(8))
                entry = struct.unpack(">Qq4x" if version else ">Ii4x", handle.read(20 if version else 12))
                if count != 1 or entry[1] < 0:
                    raise ValueError("more than one edit")  # none of the plugin's has
                first = entry[1]
        except (struct.error, IndexError) as error:
            raise ValueError(f"cut short: {error}") from error
    if not scale or not keys:
        raise ValueError("no keyframes")
    decoded, total = values_at(keys, durations, True)
    shown = values_at(keys, later, False)[0] if later else [0] * len(keys)
    return {"keys": sorted((when + offset - first) / scale for when, offset in zip(decoded, shown)), "duration": total / scale}


def trim_name(name):
    """What is cut out of a recording is called, also of one that was cut out itself."""
    return TRIM_SUFFIX_RE.sub("", name)[:-len(".mp4")] + "_cut.mp4"


def trim_cmd(path, part, start, end):
    """All of its tracks from start, a keyframe, to end, None for all that follows."""
    length = [] if end is None else ["-t", f"{end - start:.6f}"]
    return ffmpeg_base() + ["-ss", f"{start:.6f}", "-i", path, *length, "-map", "0:v:0", "-map", "0:a?",
                            "-c", "copy", "-movflags", "+faststart", "-f", "mp4", part]


async def start_trim(name, start, end):
    """Start cutting a recording's part from the keyframe at or before start to end out, into
    its folder; "" if it started, else an error code. The recording stays as it is."""
    path = find_recording(name) if isinstance(name, str) else None
    if path is None or not all(type(value) in (int, float) and math.isfinite(value) for value in (start, end)):
        return "transfer_invalid"
    folder = os.path.dirname(path)
    try:
        points = await asyncio.to_thread(trim_points, path)
        size = os.path.getsize(path)
    except (OSError, ValueError) as error:
        log.warning("cannot trim %s: %s", path, error)
        return "transfer_invalid"
    end = min(end, points["duration"])
    if end - start < TRIM_LEAST_SEC:
        return "transfer_invalid"
    # As close to a keyframe as the frontend's own rounding: that one is meant.
    start = max((key for key in points["keys"] if key <= start + 0.001), default=points["keys"][0])
    if await check_output_dir(folder):
        return "transfer_not_writable"
    needed = int(size * (end - start) / points["duration"])  # about
    try:
        if needed + TRANSFER_SPARE_BYTES > shutil.disk_usage(folder).free:
            return "transfer_no_space"
    except OSError:
        return "transfer_not_writable"
    if state.transfer is not None and state.transfer["running"]:  # last: one may begin meanwhile
        return "transfer_busy"
    begin_transfer([path], folder, "trim", needed, (start, end if end < points["duration"] else None))
    return ""


def parse_range(header, size):
    """(start, end) inclusive for a single "bytes=" range, None for the whole file.

    Raises ValueError when the range cannot be satisfied.
    """
    match = RANGE_RE.match(header.strip()) if header else None
    if not match or size == 0:
        return None
    first, last = match.groups()
    if not first:
        if not last:
            raise ValueError(header)
        start, end = max(size - int(last), 0), size - 1
    else:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    if start >= size or start > end:
        raise ValueError(header)
    return start, end


def open_served(path):
    """Open a recording or a thumbnail to serve: root reads it, so only a plain
    file of the user's (no link, FIFO or device, not root's or another user's;
    files on exFAT and FAT cards belong to the user they are mounted for).
    Raises OSError otherwise."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != user_ids()[0]:
            raise OSError(errno.EPERM, "not a plain file of the user", path)
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


# In an SPS: BT.2020 colors, PQ, and BT.2020's YCbCr, eight bits each.
HDR10_COLORS = "".join(f"{value:08b}" for value in (9, 16, 9))


# Of one level of a file that are looked through: a recording has a dozen at most.
MP4_BOXES_LIMIT = 1000
# hvcC, in bytes: a recording's has about a hundred.
HEVC_CONFIG_LIMIT = 64 * 1024


def mp4_box(handle, start, end, kind):
    """(where what is in the first box of this kind from start on begins, where it ends), or None."""
    for _ in range(MP4_BOXES_LIMIT):
        if start + 8 > end:
            break
        handle.seek(start)
        size, found = struct.unpack(">I4s", handle.read(8))
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", handle.read(8))[0], 16
        if size < head:
            return None  # 0: up to the file's end, not in what is looked through here
        if found == kind:
            return start + head, min(start + size, end)
        start += size
    return None


def player_patch(handle, size):
    """{where: the byte to send there} that makes Steam's player show an HDR10 recording's
    colors as they are. It converts YCbCr with a matrix of its own for BT.2020, which turns
    orange yellow; told of BT.709's it is right within 2 degrees of hue. That is a bit of the
    SPS in the file's header (hvcC), which is the only one there is (HEVC_MP4_ARGS). The file
    itself stays as the standard has it."""
    try:
        place = 0, size
        for kind in (b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd"):
            place = mp4_box(handle, *place, kind)
            if place is None:
                return {}
        entry = mp4_box(handle, place[0] + 8, place[1], b"hvc1")  # the video is the first track
        config = entry and mp4_box(handle, entry[0] + 78, entry[1], b"hvcC")
        if not config or config[1] - config[0] > HEVC_CONFIG_LIMIT:
            return {}
        handle.seek(config[0])
        data = handle.read(config[1] - config[0])
        at, found = 23, []
        for _ in range(data[22]):
            kind, count = data[at] & 0x3f, int.from_bytes(data[at + 1:at + 3], "big")
            at += 3
            for _ in range(count):
                length = int.from_bytes(data[at:at + 2], "big")
                at += 2
                if kind == 33:  # SPS
                    bits = "".join(f"{byte:08b}" for byte in data[at:at + length])
                    if bits.count(HDR10_COLORS) != 1:
                        return {}
                    found.append(at * 8 + bits.index(HDR10_COLORS) + len(HDR10_COLORS) - 4)  # 9 is 1 and this bit
                at += length
        return {config[0] + bit // 8: data[bit // 8] & ~(0x80 >> bit % 8) for bit in found}
    except (struct.error, IndexError):
        return {}


def patched(chunk, start, patch):
    """chunk, of the file from start on, with player_patch's bytes."""
    for at, value in patch.items():
        if start <= at < start + len(chunk):
            chunk = chunk[:at - start] + bytes([value]) + chunk[at - start + 1:]
    return chunk


# HDR recordings in HDR, in a window of their own (viewer.py): the frontend makes a Steam
# shortcut that runs it, hidden in the library and used again, which goes with the plugin.
# What it shows, and what it says of how it ended, are files of the user's.
VIEWER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "viewer.py")
VIEWER_LIST = os.path.join(USER_HOME, ".cache", "decky-screen-recorder", "viewer.json")
VIEWER_RESULT = os.path.join(USER_HOME, ".cache", "decky-screen-recorder", "viewer-result.json")
VIEWER_UNSUPPORTED = 3
# Set by gamescope for a display that can, and by Steam where its HDR is on.
HDR_DISPLAY_PROPS = ("GAMESCOPE_DISPLAY_SUPPORTS_HDR", "GAMESCOPE_DISPLAY_HDR_ENABLED")
_viewer_ok = None  # until it is known


async def viewer_usable():
    """Whether viewer.py can show HDR here and now: this system's ffplay, and the display."""
    global _viewer_ok
    if _viewer_ok is None:
        code, output = await run_user(["/usr/bin/python3", "-I", VIEWER, "--check"])
        if code in (0, VIEWER_UNSUPPORTED):
            _viewer_ok = code == 0
        if code:
            log.info("HDR recordings are not shown in HDR: %s", output.strip()[-200:] or f"exit {code}")
            return False
    return _viewer_ok and [await read_root_prop(name) for name in HDR_DISPLAY_PROPS] == ["1", "1"]


async def start_viewer(name, at, app, words=None):
    """Get viewer.py ready to show the recording from at seconds on, as Steam's app, with words
    (viewer.WORDS) for its bar; what the shortcut is to run, or None where it cannot."""
    names = [item["name"] for item in list_recordings()]
    if name not in names or not await viewer_usable():
        return None
    shown = {"folder": output_dir(), "names": names, "index": names.index(name), "at": max(0.0, float(at)),
             "words": {str(key): str(word) for key, word in (words or {}).items()}, "result": VIEWER_RESULT}
    await asyncio.to_thread(remove_user_paths, [VIEWER_RESULT])
    if not await asyncio.to_thread(write_user_file, VIEWER_LIST, json.dumps(shown)):
        return None
    state.viewer_app = int(app)
    return {"exe": "/usr/bin/python3", "options": f'-I "{VIEWER}" "{VIEWER_LIST}"'}


def viewer_result():
    """The recording viewer.py showed last, and why it showed none, or ""."""
    try:
        told = json.loads(read_user_file(VIEWER_RESULT))
        name, error = str(told["name"]), str(told["error"])
        if told.get("bar"):
            log.warning("the HDR viewer had no seek bar: %s", str(told["bar"])[:200])
    except (OSError, ValueError, KeyError, TypeError):
        name, error = "", "it did not start"
        # Or was killed, with Steam's performance overlay hidden for it (viewer.py's overlay).
        run_user_sync(["env", "-C", "/", "mangohudctl", "set", "reload_config", "1"], timeout=5)
    if error:
        log.warning("an HDR recording could not be shown in HDR: %s", error[:200])
    remove_user_paths([VIEWER_LIST, VIEWER_RESULT])
    return {"name": name, "error": error}


async def game_wants_hdr():
    """Whether the game in front is in HDR; not viewer.py, whose window comes over one
    that is still what is kept. Looked for on both sides, as it may come or go between."""
    viewer = str(state.viewer_app)
    return (await read_root_prop(HDR_APP_PROP) == "1" and await read_root_prop(FOCUSED_APP_PROP) != viewer
            and await read_root_prop(HDR_APP_PROP) == "1")


class RecordingServer:
    """Serves recordings to the panel's player; started on first use."""

    def __init__(self):
        self.server = None
        self.port = 0
        self.token = secrets.token_urlsafe(16)

    async def start(self):
        if self.server is None:
            self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
            self.port = self.server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{self.port}/{self.token}/"

    def stop(self):
        """Not waited for: a player that is paused reads no more of what it asked for, and
        keeps its connection as long as it is open."""
        if self.server is not None:
            self.server.close()
            if hasattr(self.server, "abort_clients"):  # Python 3.13
                self.server.abort_clients()
            self.server = None

    async def handle(self, reader, writer):
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            if len(head) > REQUEST_LIMIT:
                return await self.reply(writer, 431)
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = (lines[0].split(" ") + ["", "", ""])[:3]
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    key, value = line.split(":", 1)
                    headers[key.strip().lower()] = value.strip()
            if method not in ("GET", "HEAD"):
                return await self.reply(writer, 405)
            parts = target.split("?", 1)[0].split("/")
            if len(parts) not in (3, 4) or parts[0] or not hmac.compare_digest(parts[1].encode("latin-1"), self.token.encode()):
                return await self.reply(writer, 404)
            kind = parts[2] if len(parts) == 4 else "video"
            path = find_recording(parts[-1])
            if path is None or kind not in ("video", "thumb", "meta"):
                return await self.reply(writer, 404)
            if kind == "video":
                return await self.send_file(writer, path, headers.get("range"), method == "HEAD")
            jpeg, info = await ensure_thumbnail(path)
            if kind == "meta":
                return await self.send_bytes(writer, json.dumps(info).encode(), "application/json")
            if jpeg is None:
                return await self.reply(writer, 404)
            await self.send_file(writer, jpeg, None, method == "HEAD", "image/jpeg")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError,
                ConnectionError, OSError):
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def reply(self, writer, status, extra=()):
        reasons = {404: "Not Found", 405: "Method Not Allowed", 416: "Range Not Satisfiable",
                   431: "Request Header Fields Too Large"}
        lines = [f"HTTP/1.1 {status} {reasons.get(status, '')}", "Content-Length: 0", "Connection: close", *extra]
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        await writer.drain()

    async def send_bytes(self, writer, body, content_type):
        # Read by fetch() from Steam's page, another origin; the token guards it.
        lines = ["HTTP/1.1 200 OK", f"Content-Type: {content_type}", f"Content-Length: {len(body)}",
                 "Access-Control-Allow-Origin: *", "Cache-Control: no-store", "Connection: close"]
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body)
        await writer.drain()

    async def send_file(self, writer, path, range_header, head_only, content_type="video/mp4"):
        try:
            handle = open_served(path)
        except OSError:
            return await self.reply(writer, 404)
        with handle:
            await self.send_open_file(writer, handle, range_header, head_only, content_type)

    async def send_open_file(self, writer, handle, range_header, head_only, content_type):
        size = os.fstat(handle.fileno()).st_size
        try:
            span = parse_range(range_header, size)
        except ValueError:
            return await self.reply(writer, 416, [f"Content-Range: bytes */{size}"])
        start, end = span if span else (0, size - 1)
        length = max(end - start + 1, 0)
        lines = [
            "HTTP/1.1 206 Partial Content" if span else "HTTP/1.1 200 OK",
            f"Content-Type: {content_type}",
            "Accept-Ranges: bytes",
            f"Content-Length: {length}",
            "Cache-Control: no-store",
            "Connection: close",
        ]
        if span:
            lines.append(f"Content-Range: bytes {start}-{end}/{size}")
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        await writer.drain()
        if head_only or length == 0:
            return
        patch = await asyncio.to_thread(player_patch, handle, size) if content_type == "video/mp4" else {}
        handle.seek(start)
        remaining = length
        while remaining > 0:
            chunk = await asyncio.to_thread(handle.read, min(SERVE_CHUNK, remaining))
            if not chunk:
                break
            writer.write(patched(chunk, end + 1 - remaining, patch))
            await writer.drain()
            remaining -= len(chunk)


recording_server = RecordingServer()


def time_asleep():
    """Seconds this computer has slept since it was started."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)


def default_prefs():
    """The settings before any is chosen; the panel marks these among the choices."""
    return {
        # KMS by default: everything on screen, cursor and overlays too.
        "method": "kms", "quality": DEFAULT_PRESET, "custom_mbps": DEFAULT_CUSTOM_MBPS,
        "original_colors": ORIGINAL_COLORS[0], "fps": FRAMERATE, "max_height": MAX_HEIGHTS[0],
        # H.264 by default: the one every player reads (VIDEO_CODECS).
        "video_codec": VIDEO_CODECS[0],
        # Converted by default: right on every screen (HDR_GAMES).
        "hdr_games": HDR_GAMES[0],
        # None: the display's own peak.
        # hdr_peak_top: the top of the range hdr_peak was chosen under.
        "hdr_peak": None, "hdr_peak_top": None, "hdr_paper_white": DEFAULT_PAPER_WHITE,
        # Mono by default: most headset and built-in microphones record one voice
        # into both channels anyway.
        "mic": False, "mic_mode": "mix", "mic_mono": True,
        # AAC by default: the one every player reads (AUDIO_ENCODERS).
        "audio_codec": "aac", "audio_kbps": DEFAULT_AUDIO_KBPS,
        # Close the Quick Access menu when recording starts (the frontend does).
        "close_on_start": False,
        # Steam's recording sounds, each by itself (the frontend plays them).
        "sounds": dict.fromkeys(SOUNDS, True),
        # A notification for each recording saved as asked (the frontend raises it);
        # one that ended by itself is always told.
        "saved_toast": True,
        # One more of each screenshot of an HDR game, besides Steam's: none by default.
        "hdr_screenshots": HDR_SCREENSHOTS[0],
        # Its own "Keep HDR Highlights": the recordings' cannot be changed while the replay runs.
        "hdr_screenshots_keep": False,
        # Look for a new version of the plugin once a day (watch_updates).
        "update_check": True,
        "update_prereleases": False,
        # Start and stop recording with two of the Deck's buttons.
        "shortcut": False, "shortcut_buttons": list(DEFAULT_SHORTCUT),
        # The instant replay, on while a game runs: how much it keeps, and where.
        "replay": False, "replay_seconds": REPLAY_SECONDS[0], "replay_store": "auto",
        # The game alone, without what gamescope and Steam put over it (view_wanted).
        "replay_game_only": False,
        # A clip of each achievement by itself (note_achievement).
        "replay_achievements": False,
        "replay_shortcut": False, "replay_shortcut_buttons": list(DEFAULT_REPLAY_SHORTCUTS[0]),
        # The tools at the end of the panel's settings are unfolded.
        "tools": False,
        # By method, why its last recordings were not made the usual way, and whether
        # the log view was opened since: {method: {"cause", "seen"}} (note_fallback).
        "fallbacks": {},
        # Where recordings go; empty means OUTPUT_DIR.
        "output_dir": "",
        # The folder recordings were last copied or moved to, where the picker opens.
        "transfer_dir": "",
    }


class State:
    def __init__(self):
        self.status = "idle"
        self.error = ""
        self.error_detail = ""
        self.error_count = 0
        self.last_file = ""
        # The newest recording in the save folder, how many are there and their size
        # together, for the panel's buttons. Looked up at start, after a save, a delete
        # or a folder change, as its drive comes or goes and when the list opens, not
        # on every poll.
        self.latest_file = ""
        self.recordings = 0
        self.recordings_bytes = 0
        self.finished = 0
        self.ended = 0  # recordings whose capture has stopped
        self.shortcut_starts = 0  # recordings the shortcut started
        self.replay_requests = 0  # clips of the replay asked for, however
        self.replays_saved = 0  # of finished, those
        self.shortcut_held = False  # pressed, and a button of it not let go yet
        self.buttons_task = None  # watch_buttons, while the shortcut is on or being chosen
        self.buttons_wake = asyncio.Event()  # for watch_buttons and watch_games to look anew
        self.shortcut_task = None  # what its last press does (shortcut_pressed)
        self.shortcut_capture = None  # the buttons being pressed to choose it (ShortcutCapture)
        # The replay is on, though its capture (keeping) waits for a game, or stands back
        # for a recording.
        self.replay_wanted = False
        self.replay_task = None  # keep_replay
        self.replay_wake = asyncio.Event()  # for it to look anew
        self.game = False  # one is running, as watch_games sees while the replay is on
        # Which ones; the one in front last, also under Steam's menu; when each of the
        # others was, last; and until when what is kept is of one that is gone (set_games).
        self.games = frozenset()
        self.front_game = None
        self.shown_game = None  # the one on the screen, None while that is Steam or viewer.py
        self.were_in_front = {}
        self.forget_before = None
        self.viewer_app = None  # viewer.py's in Steam, the last one: no game
        self.replay_saves = {}  # write_replay's tasks, by the clip's capture folder
        self.replay_asked = set()  # a future for each clip its capture has yet to write
        self.replay_lock = asyncio.Lock()  # one clip after another
        self.clips_awaited = None  # recover_when_written, for what a plugin that was killed left
        self.replay_stamp = 0  # the last clip's, in seconds (begin_clip)
        self.replay_pressed = 0.0  # when the last one was asked for by the user
        # The first achievement a clip is to come of, and the timer it comes with (note_achievement).
        self.achieved = None
        # What a capture changed of the display could not be put back: RESTORE_FILE has it
        # (restore_display), for notice_display_left.
        self.display_left = False
        self.replay_mic_told = False  # that it has no microphone, since it was turned on
        self.screen = FALLBACK_SIZE  # its size as last looked at (refresh_screen)
        self.screen_read = None  # when that was
        self.prefs = default_prefs()
        self.lock = asyncio.Lock()
        self.finish_lock = asyncio.Lock()  # until a recording is saved; taken before lock
        self.mic_lock = asyncio.Lock()  # set_mic, one at a time
        # Steam's color vibrancy label set, reported by the frontend when it changes,
        # so it has to outlive each recording.
        self.color_labelset = None
        # The "Keep Original Colors" description, from refresh_original_note;
        # None until it first runs.
        self.original_note = None
        # Whether the save folder was there when last looked at while idle
        # (notice_save_folder_back); None before that. False after its drive was
        # pulled out mid-recording.
        self.output_present = None
        # The drive removed last (remove_drive), as disk_connection tells it: until it
        # is plugged in anew, only what needs it mounts it again (save_drive_removed).
        self.removed = None
        # Capture folders recover_leftovers could not save, until one is saved
        # or deleted (leftover_captures).
        self.recover_failed = set()
        # Captures that are recordings now but could not be deleted: their folders, with
        # file_mark of the video (is_saved).
        self.saved = {}
        # The copy or move job (start_transfer) and its task; None before the first.
        self.transfer = None
        self.transfer_task = None
        # Names of the hidden files recordings are being copied to now (part_file), for
        # remove_old_parts to leave alone; none is added while that is at work.
        self.parts = set()
        self.parts_lock = asyncio.Lock()
        # The newer version found last, "" for none, its notes, and when that was, in real
        # time (load_found); when one was looked for last, found out or not (monotonic).
        self.update = {"checked": 0, "version": "", "notes": ""}
        self.update_tried = None
        self.update_lock = asyncio.Lock()  # find_update and prepare_update, one at a time
        self.update_step = ""  # "checking" or "getting", while they are at it
        self.update_check_error = ""  # why the last look asked for found nothing out
        self.update_error = ""  # why the last update did not go through
        self.update_file = ""  # its zip, verified (prepare_update)
        self.update_task = None  # watch_updates
        self.screenshots = Screenshots()
        self.reset_capture()
        self.reset_recording()

    def reset_recording(self):
        """What is of the recording, not of the capture it is made from."""
        self.work_dir = ""
        self.started_at = 0.0
        # Whether its files are written through every SYNC_EVERY_SEC (on a card
        # or USB drive), and the thread doing it now.
        self.write_through = False
        self.sync_task = None
        # The capture's start times as STARTS_FILE has them (write_starts).
        self.starts_written = {}
        self.mic_mode = "mix"
        self.monitor = None
        self.sleep_watch = None  # watch_sleep, until the recording is saved
        self.fallback_noted = False  # note_fallback has, for this recording
        # It is made of the replay's capture (attach_recording), which is neither ended nor
        # begun anew before it is.
        self.attached = False

    def reset_capture(self):
        """What is of the capture, the recording's or the replay's (keeping)."""
        self.video = None
        self.feeder = None  # GStreamer, which hands ffmpeg PipeWire's picture
        # What the video processes, the sound and the microphone print (ProcessLog).
        self.capture_log = None
        self.audio_log = None
        self.mic_log = None
        self.audio = None
        self.mic = None
        self.audio_lost = False
        self.mic_lost = False
        self.mic_recorded = False  # now, with a device; for the card's icon
        self.sound_missing = False  # there was no output to record as it began
        self.slept_before = time_asleep()  # as the capture started
        self.method = ""
        self.chosen_method = ""  # which the other takes the place of where it does not start
        self.stream_taken = False  # as stream_taken said last
        self.kbps = 0
        self.size = (0, 0)
        self.scaled_to = None  # the video's size, when not the screen's (limit_size)
        # What undo_display is to put back: whether composition may have been forced
        # (zerocopy.py does, for a picture it cannot read), and the panel settings before it.
        self.display_changed = False
        self.panel_saved = None
        # What the replay keeps and where, while this is its capture (start_replay):
        # {"seconds", "bytes", "place", "need" (replay_need), "since" (when what it holds
        # began), "settings", "external"}. While a recording is made of it also "anew", it is
        # to begin anew after that, "away", there was no game or it was turned off meanwhile,
        # and "cleared", when it was last let go of for room (replay_beside_recording).
        self.keeping = None
        # CompositeColors, when this capture sets original colors by it ("auto").
        self.composite_colors = None
        self.hdr = ""
        # Whether hdr_shader's last one maps the primaries itself (its gamut matrix, zerocopy_in_mode).
        self.hdr_wide = False
        # Its video comes from zerocopy.py (start_zerocopy).
        self.zerocopy = False
        self.video_codec = "h264"  # of VIDEO_CODECS, or "hdr10" (HDR_GAMES)
        # And it reads the screen's planes.
        self.planes = False
        self.screen_tasks = set()  # new_screen_colors, kept from being collected
        # The shaders it does that with (plane_shaders).
        self.plane_shaders = []
        self.fps = FRAMERATE


state = None


def load_prefs():
    try:
        saved = json.loads(read_user_file(PREFS_FILE))
    except (OSError, ValueError):
        return
    if not isinstance(saved, dict):
        return
    if saved.get("method") in METHODS:
        state.prefs["method"] = saved["method"]
    if saved.get("quality") in QUALITIES:
        state.prefs["quality"] = saved["quality"]
    custom = saved.get("custom_mbps")
    if isinstance(custom, int) and CUSTOM_MBPS_RANGE[0] <= custom <= CUSTOM_MBPS_RANGE[1]:
        state.prefs["custom_mbps"] = custom
    # The on/off setting before it (kms_original_color) is not carried over: off was
    # for what forcing composition cost, which no choice does now.
    if saved.get("original_colors") in ORIGINAL_COLORS:
        state.prefs["original_colors"] = saved["original_colors"]
    peak = saved.get("hdr_peak")
    if isinstance(peak, int) and not isinstance(peak, bool) and \
            HDR_PEAK_LIMITS[0] <= peak <= HDR_PEAK_LIMITS[1] and peak % 10 == 0:
        top = saved.get("hdr_peak_top")
        if isinstance(top, int) and not isinstance(top, bool):
            state.prefs["hdr_peak"], state.prefs["hdr_peak_top"] = peak, top
    if saved.get("hdr_paper_white") in PAPER_WHITES:
        state.prefs["hdr_paper_white"] = saved["hdr_paper_white"]
    if isinstance(saved.get("mic"), bool):
        state.prefs["mic"] = saved["mic"]
    if saved.get("mic_mode") in MIC_MODES:
        state.prefs["mic_mode"] = saved["mic_mode"]
    if saved.get("fps") in FRAMERATES:
        state.prefs["fps"] = saved["fps"]
    if saved.get("max_height") in MAX_HEIGHTS and not isinstance(saved["max_height"], bool):
        state.prefs["max_height"] = saved["max_height"]
    if saved.get("video_codec") in VIDEO_CODECS:
        state.prefs["video_codec"] = saved["video_codec"]
    if saved.get("hdr_games") in HDR_GAMES:
        state.prefs["hdr_games"] = saved["hdr_games"]
    if isinstance(saved.get("mic_mono"), bool):
        state.prefs["mic_mono"] = saved["mic_mono"]
    if saved.get("audio_codec") in tuple(AUDIO_ENCODERS):  # which a list from there can be compared with
        state.prefs["audio_codec"] = saved["audio_codec"]
    if saved.get("audio_kbps") in AUDIO_KBPS and not isinstance(saved["audio_kbps"], bool):
        state.prefs["audio_kbps"] = saved["audio_kbps"]
    if isinstance(saved.get("close_on_start"), bool):
        state.prefs["close_on_start"] = saved["close_on_start"]
    sounds = saved.get("sounds")
    if isinstance(sounds, bool):  # one switch for all of them, up to 1.0.1
        sounds = dict.fromkeys(SOUNDS, sounds)
    if isinstance(sounds, dict):
        state.prefs["sounds"].update(
            {sound: sounds[sound] for sound in SOUNDS if isinstance(sounds.get(sound), bool)})
    if isinstance(saved.get("saved_toast"), bool):
        state.prefs["saved_toast"] = saved["saved_toast"]
    if saved.get("hdr_screenshots") in HDR_SCREENSHOTS:
        state.prefs["hdr_screenshots"] = saved["hdr_screenshots"]
    if isinstance(saved.get("hdr_screenshots_keep"), bool):
        state.prefs["hdr_screenshots_keep"] = saved["hdr_screenshots_keep"]
    if isinstance(saved.get("update_check"), bool):
        state.prefs["update_check"] = saved["update_check"]
    if isinstance(saved.get("update_prereleases"), bool):
        state.prefs["update_prereleases"] = saved["update_prereleases"]
    if isinstance(saved.get("shortcut"), bool):
        state.prefs["shortcut"] = saved["shortcut"]
    if isinstance(saved.get("tools"), bool):
        state.prefs["tools"] = saved["tools"]
    if isinstance(saved.get("fallbacks"), dict):
        state.prefs["fallbacks"] = {
            method: {"cause": told["cause"], "seen": told.get("seen") is True}
            for method, told in saved["fallbacks"].items()
            if method in METHODS and isinstance(told, dict) and isinstance(told.get("cause"), str)}
    state.prefs["shortcut_buttons"] = shortcut_buttons(saved.get("shortcut_buttons")) or list(DEFAULT_SHORTCUT)
    if isinstance(saved.get("replay"), bool):
        state.prefs["replay"] = saved["replay"]
    if type(saved.get("replay_seconds")) is int:
        # The longest there is up to it: REPLAY_LONGEST_SEC may have been more.
        state.prefs["replay_seconds"] = max(
            (seconds for seconds in REPLAY_SECONDS if seconds <= saved["replay_seconds"]), default=REPLAY_SECONDS[0])
    if saved.get("replay_store") in REPLAY_STORES:
        state.prefs["replay_store"] = saved["replay_store"]
    if isinstance(saved.get("replay_game_only"), bool):
        state.prefs["replay_game_only"] = saved["replay_game_only"]
    if isinstance(saved.get("replay_achievements"), bool):
        state.prefs["replay_achievements"] = saved["replay_achievements"]
    if isinstance(saved.get("replay_shortcut"), bool):
        state.prefs["replay_shortcut"] = saved["replay_shortcut"]
    chosen = [shortcut_buttons(saved.get("replay_shortcut_buttons")), *map(list, DEFAULT_REPLAY_SHORTCUTS)]
    state.prefs["replay_shortcut_buttons"] = next(
        buttons for buttons in chosen if buttons and buttons != state.prefs["shortcut_buttons"])
    if isinstance(saved.get("output_dir"), str) and os.path.isabs(saved["output_dir"]):
        state.prefs["output_dir"] = saved["output_dir"]
    if isinstance(saved.get("transfer_dir"), str) and os.path.isabs(saved["transfer_dir"]):
        state.prefs["transfer_dir"] = saved["transfer_dir"]


def save_prefs():
    """As the user (write_user_file): the settings folder is theirs. A few
    milliseconds; called when a setting changes."""
    write_user_file(PREFS_FILE, json.dumps(state.prefs))


# Steam Deck models by DMI product name: the LCD panel is narrower than sRGB, so
# Native color vibrancy looks paler there, and it has no mura correction.
DECK_PANELS = {"Jupiter": "lcd", "Galileo": "oled"}


def deck_panel():
    try:
        with open("/sys/class/dmi/id/product_name", encoding="utf-8") as file:
            return DECK_PANELS.get(file.read().strip(), "")
    except OSError:
        return ""


DECK_PANEL = deck_panel()


def external_display():
    """True when an output other than the built-in panel (eDP) is lit."""
    try:
        names = os.listdir(DRM_CLASS_DIR)
    except OSError:
        return False
    for name in names:
        if not name.startswith("card") or "-" not in name or "-eDP-" in name or "Writeback" in name:
            continue
        try:
            with open(os.path.join(DRM_CLASS_DIR, name, "enabled"), encoding="utf-8") as file:
                if file.read().strip() == "enabled":
                    return True
        except OSError:
            continue
    return False


def hdr_mode():
    """Which HDR conversion fits the screen being captured."""
    if pq_output():
        return "external"
    # Gamma 2.2: Deck OLED's tone mapping, with that panel's peak where known.
    return "deck"


# Where gamescope looks for display profiles (gamescope.config.known_displays). A
# built-in HDR panel's output EOTF is set there: Deck OLED, Zotac Zone and
# OneXPlayer F1 OLED use gamma 2.2 up to the profile's max_content_light_level
# (1000, 993, 687), Legion Go 2 OLED PQ (gamescope 3.16, 2026-11-21). A panel with
# HDR in its EDID and no profile gets gamescope's default, PQ, like an external
# display. Gamma 2.2 panels get Deck OLED's tone mapping with their own peak and
# their own primaries (panel_colorimetry: the profile's, else the EDID's). Only
# Deck OLED was checked on a device.
# Read with read_user_file, as one of the folders is the user's.
PROFILE_LIMIT = 256 * 1024
GAMESCOPE_SCRIPT_DIRS = ("/usr/share/gamescope/scripts", "/etc/gamescope/scripts",
                         os.path.join(USER_HOME, ".config", "gamescope", "scripts"))


def edid_identity(edid):
    """(vendor, product code, model name) from an EDID base block, or None."""
    if len(edid) < 128 or edid[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return None
    code = (edid[8] << 8) | edid[9]
    vendor = "".join(chr(((code >> shift) & 31) + 64) for shift in (10, 5, 0))
    product = edid[10] | (edid[11] << 8)
    model = ""
    for at in range(54, 126, 18):
        if edid[at:at + 3] == b"\x00\x00\x00" and edid[at + 3] == 0xFC:
            model = edid[at + 5:at + 18].split(b"\n")[0].decode("ascii", "replace").strip()
    return vendor, product, model


def hdr_profiles(dirs=None):
    """The HDR display profiles gamescope has: (vendors, products, models, eotf, peak
    nits or None) per file. Read from the Lua text, so only the plain forms the shipped profiles use;
    a file with HDR off (fallbacks for docking) or mixed EOTFs is left out."""
    profiles = []
    for top in dirs or GAMESCOPE_SCRIPT_DIRS:
        for folder, _, files in os.walk(top):
            for name in sorted(files):
                if not name.endswith(".lua"):
                    continue
                try:
                    text = read_user_file(os.path.join(folder, name), PROFILE_LIMIT).decode("utf-8", "replace")
                except OSError:
                    continue
                eotfs = set(re.findall(r"eotf\s*=\s*gamescope\.eotf\.(\w+)", text))
                if not re.search(r"supported\s*=\s*true", text) or len(eotfs) != 1:
                    continue
                products = {int(value, 0) for value in
                            re.findall(r"product\s*==\s*(0x[0-9a-fA-F]+|\d+)", text)}
                peaks = {float(value) for value in
                         re.findall(r"max_content_light_level\s*=\s*([0-9.]+)", text)}
                profiles.append((set(re.findall(r'vendor\s*==?\s*"([^"]+)"', text)), products,
                                 set(re.findall(r'model\s*==?\s*"([^"]+)"', text)), eotfs.pop(),
                                 peaks.pop() if len(peaks) == 1 else None))
    return profiles


def profile_hdr(identity, profiles):
    """(eotf, peak nits) of the profile matching a panel (vendor and product or
    model), or None."""
    if not identity:
        return None
    vendor, product, model = identity
    for vendors, products, models, eotf, peak in profiles:
        if vendor in vendors and (product in products or model in models):
            return eotf, peak
    return None


def internal_panel_edid():
    try:
        names = sorted(os.listdir(DRM_CLASS_DIR))
    except OSError:
        return b""
    for name in names:
        if name.startswith("card") and "-eDP-" in name:
            try:
                with open(os.path.join(DRM_CLASS_DIR, name, "edid"), "rb") as handle:
                    edid = handle.read()
            except OSError:
                continue
            if edid:
                return edid
    return b""


@functools.lru_cache(maxsize=1)
def internal_hdr():
    """(eotf, peak nits) of the built-in panel in HDR: "gamma22" or "pq", or None
    without HDR. Deck OLED is known; elsewhere gamescope's profile for the panel
    decides, else PQ if its EDID offers it."""
    if DECK_PANEL == "oled":
        return "gamma22", float(DISPLAY_PEAK_FALLBACK)
    if DECK_PANEL:
        return None, None
    edid = internal_panel_edid()
    found = profile_hdr(edid_identity(edid), hdr_profiles())
    if found is not None:
        return found
    return ("pq", None) if edid_hdr_peak(edid) is not None else (None, None)


def internal_pq():
    """Whether the built-in panel takes PQ in HDR, as an external HDR display does."""
    return internal_hdr()[0] == "pq"


def g22_panel_nits():
    """The peak of a built-in gamma 2.2 HDR panel (1.0 in its buffer), or None."""
    eotf, peak = internal_hdr()
    return peak if eotf == "gamma22" and peak else None


def pq_output():
    """Whether the lit screen gets PQ while an HDR game runs."""
    return external_display() or internal_pq()


# sRGB/BT.709 primaries (x, y) and the triangle area they span on the xy chart.
SRGB_PRIMARIES = ((0.64, 0.33), (0.30, 0.60), (0.15, 0.06))
# A gamut within 2% of sRGB's area: Native there changes nothing visible (the
# description leaves out the color change).
WIDE_GAMUT_RATIO = 1.02


def is_wide_gamut(red):
    """gamescope's test for a wide-gamut display (BIsWideGamut, color_helpers.cpp,
    3.16.30.1): the red primary alone, not the area. Wide, Native is the top of the
    vibrancy range (0 is BT.709); otherwise the bottom (the top is "Boosted").
    A DCI-P3 EDID (red y 0.3203) or Adobe RGB (sRGB's red) is not wide here."""
    x, y = red
    return x > 0.650 and y < 0.320


def gamut_area(primaries):
    (rx, ry), (gx, gy), (bx, by) = primaries
    return abs(rx * (gy - by) + gx * (by - ry) + bx * (ry - gy)) / 2


def edid_primaries(edid):
    """Red, green and blue (x, y) from an EDID base block, or None, also where they are no
    colors to calculate with (xyz_from_rgb)."""
    if len(edid) < 35 or edid[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return None
    low1, low2, high = edid[25], edid[26], edid[27:35]

    def coord(index, low):
        return ((high[index] << 2) | low) / 1024

    primaries = ((coord(0, low1 >> 6 & 3), coord(1, low1 >> 4 & 3)),
                 (coord(2, low1 >> 2 & 3), coord(3, low1 & 3)),
                 (coord(4, low2 >> 6 & 3), coord(5, low2 >> 4 & 3)))
    return primaries if all(y for _, y in primaries) and gamut_area(primaries) else None


def edid_white(edid):
    """The white point (x, y) from an EDID base block, or None, as edid_primaries."""
    if len(edid) < 35 or edid[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return None
    low = edid[26]
    x, y = ((edid[33] << 2) | (low >> 2 & 3)) / 1024, ((edid[34] << 2) | (low & 3)) / 1024
    return (x, y) if y else None


BT2020_PRIMARIES = ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046))
D65_WHITE = (0.3127, 0.3290)


def matrix_inverse(m):
    (a, b, c), (d, e, f), (g, h, i) = m
    cof = ((e * i - f * h, c * h - b * i, b * f - c * e),
           (f * g - d * i, a * i - c * g, c * d - a * f),
           (d * h - e * g, b * g - a * h, a * e - b * d))
    det = a * cof[0][0] + b * cof[1][0] + c * cof[2][0]
    return tuple(tuple(value / det for value in row) for row in cof)


def matrix_product(a, b):
    return tuple(tuple(sum(a[row][k] * b[k][col] for k in range(3)) for col in range(3)) for row in range(3))


def xyz_from_rgb(primaries, white):
    """The normalised primary matrix: linear RGB with those primaries and white to
    XYZ, white at Y 1 (normalised_primary_matrix, gamescope's color_helpers)."""
    def xyz(x, y):
        return (x / y, 1.0, (1 - x - y) / y)
    columns = [xyz(*primary) for primary in primaries]
    rgb = tuple(tuple(columns[col][row] for col in range(3)) for row in range(3))
    inverse = matrix_inverse(rgb)
    w = xyz(*white)
    scale = [sum(inverse[row][k] * w[k] for k in range(3)) for row in range(3)]
    return tuple(tuple(rgb[row][col] * scale[col] for col in range(3)) for row in range(3))


def sdr_gamut_matrix(primaries, white):
    """BT.2020 linear RGB to the RGB of a display with those primaries and white.

    On an HDR output gamescope puts SDR content on a narrow-gamut display's own
    primaries at vibrancy 0 (buildSDRColorimetry), which "Keep Original Colors"
    sets there: the game's RGB values become that display's RGB, then BT.2020
    (calcColorTransform). This turns the BT.2020 back into those values, which are
    the game's own (sRGB). Its high-saturation blend goes to the same RGB since
    gamescope 3.16.30.2 (dest_from_native), so the matrix undoes it too."""
    return matrix_product(matrix_inverse(xyz_from_rgb(primaries, white)),
                          xyz_from_rgb(BT2020_PRIMARIES, D65_WHITE))


BT709_PRIMARIES = SRGB_PRIMARIES


def panel_gamut_matrix(primaries, white):
    """Linear BT.709 (D65) RGB from the RGB of a panel with those primaries and
    white, without adapting the white (as sdr_gamut_matrix)."""
    return matrix_product(matrix_inverse(xyz_from_rgb(BT709_PRIMARIES, D65_WHITE)),
                          xyz_from_rgb(primaries, white))


def panel_colorimetry(dirs=GAMESCOPE_SCRIPT_DIRS):
    """(primaries, white) gamescope puts an HDR game on for the lit gamma 2.2
    panel, as its DRM backend takes them: a matching display profile's colorimetry
    (Zotac Zone's, OneXPlayer F1 OLED's), else the EDID's (Deck OLED's profile sets
    none). None if the EDID has none or a profile's can't be read."""
    edid = lit_display_edid()
    if edid is None:
        return None
    profile = matching_profile(edid, dirs)
    if profile and profile[0] is not None:
        return profile[1]
    primaries, white = edid_primaries(edid), edid_white(edid)
    if not primaries or not white or gamut_area(primaries) <= 0:
        return None
    return primaries, white


SDR_LUT_EDGE = 17
# Below this the squeezed top cell holds too few output steps to stretch all the
# way: stretched only this far (2026-12-11: at 100 nits 0.13, about one 10-bit step).
SDR_LUT_MIN_SLOPE = 0.1


def pq_from_nits(nits):
    m1, m2, c1, c2, c3 = 2610 / 16384, 2523 / 32, 3424 / 4096, 2413 / 128, 2392 / 128
    y = (max(nits, 0.0) / 10000) ** m1
    return ((c1 + c2 * y) / (1 + c3 * y)) ** m2


def sdr_lut_top(white_nits):
    """(knee, slope) of the squeeze gamescope's SDR to PQ color LUT puts on SDR
    content's brightest values, None where it puts none.

    Its 1D shaper takes SDR to PQ up to the white at white_nits (Steam's SDR content
    brightness); its 17-point 3D LUT is laid out on that shaper's output, and the
    grid points past the white, found by inverting the shaper (calcColorTransform),
    clamp to the white. Between the last grid point below the white (knee, PQ) and
    the next, the output rises from the knee to the white as the input goes the
    whole cell, so values there come out slope (their share of the cell) as far
    above the knee: at 202.6 nits 255 recorded as 241 (2026-12-11, gamescope
    3.16.30.2, matched by computing its LUT)."""
    white = pq_from_nits(white_nits)
    knee = math.floor(white * (SDR_LUT_EDGE - 1)) / (SDR_LUT_EDGE - 1)
    slope = (white - knee) * (SDR_LUT_EDGE - 1)
    if not 0 < knee < 1 or slope >= 0.999:
        return None
    return knee, max(slope, SDR_LUT_MIN_SLOPE)


# Since this gamescope the saturated colors of SDR content take the same primaries
# as the rest (sdr_gamut_matrix); before, they went toward BT.2020's own.
SDR_NATIVE_BLEND_GAMESCOPE = (3, 16, 30, 2)


@functools.lru_cache(maxsize=1)
def gamescope_version():
    """gamescope's version as numbers ("3.16.30.2" -> (3, 16, 30, 2)), () if unknown."""
    code, output = run_user_sync(["gamescope", "--version"], timeout=10)
    found = re.search(r"gamescope version (\d+(?:\.\d+)*)", output) if code == 0 else None
    return tuple(int(part) for part in found.group(1).split(".")) if found else ()


def narrow_sdr_colorimetry(dirs=GAMESCOPE_SCRIPT_DIRS):
    """(primaries, white) gamescope takes SDR content on, at vibrancy 0 on an HDR
    output, for a narrow-gamut lit display whose colorimetry comes from its EDID;
    None otherwise (wide, a display profile's colorimetry, no EDID primaries or a
    gamescope that blends saturated colors elsewhere)."""
    edid = lit_display_edid()
    if edid is None or profile_wide(edid, dirs) is not None:
        return None
    primaries, white = edid_primaries(edid), edid_white(edid)
    if not primaries or not white or is_wide_gamut(primaries[0]) or gamut_area(primaries) <= 0:
        return None
    if gamescope_version() < SDR_NATIVE_BLEND_GAMESCOPE:
        return None
    return primaries, white


def active_gamut_ratio():
    """The lit display's EDID gamut area relative to sRGB, or None if unknown."""
    try:
        names = sorted(os.listdir(DRM_CLASS_DIR))
    except OSError:
        return None
    for name in names:
        if not name.startswith("card") or "-" not in name or "Writeback" in name:
            continue
        folder = os.path.join(DRM_CLASS_DIR, name)
        try:
            with open(os.path.join(folder, "enabled"), encoding="utf-8") as file:
                if file.read().strip() != "enabled":
                    continue
            with open(os.path.join(folder, "edid"), "rb") as file:
                primaries = edid_primaries(file.read())
        except OSError:
            continue
        if primaries and gamut_area(primaries) > 0:
            return gamut_area(primaries) / gamut_area(SRGB_PRIMARIES)
    return None


def lit_display_edid():
    """The lit display's EDID (not Writeback), or None if none is lit or readable."""
    try:
        names = sorted(os.listdir(DRM_CLASS_DIR))
    except OSError:
        return None
    for name in names:
        if not name.startswith("card") or "-" not in name or "Writeback" in name:
            continue
        folder = os.path.join(DRM_CLASS_DIR, name)
        try:
            with open(os.path.join(folder, "enabled"), encoding="utf-8") as file:
                if file.read().strip() != "enabled":
                    continue
            with open(os.path.join(folder, "edid"), "rb") as file:
                return file.read()
        except OSError:
            continue
    return None


@functools.lru_cache(maxsize=4)
def colorimetry_profiles(dirs=GAMESCOPE_SCRIPT_DIRS):
    """The display profiles: (vendors, products, models, score, wide, colorimetry)
    per file.
    score is the highest a matches function returns: gamescope takes the matching
    profile that scores highest (Deck OLED's 5100 over Deck LCD's 5000, which
    lists the same model). wide is is_wide_gamut of the profile's red primary, or
    None when it sets no colorimetry (or tables that disagree): then the EDID's.
    colorimetry is its (primaries, white) where wide is set and each of r, g, b
    and w appears once, else None. Read from the Lua text like hdr_profiles. Cached: the panel polls every
    second, and profiles change with updates."""
    profiles = []
    for top in dirs:
        for folder, _, files in os.walk(top):
            for name in sorted(files):
                if not name.endswith(".lua"):
                    continue
                try:
                    text = read_user_file(os.path.join(folder, name), PROFILE_LIMIT).decode("utf-8", "replace")
                except OSError:
                    continue
                scores = [int(value) for value in re.findall(r"\breturn\s+(\d+)", text)]
                if "matches" not in text or not scores:
                    continue
                points = {key: re.findall(rf"\b{key}\s*=\s*\{{\s*x\s*=\s*([0-9.]+)\s*,\s*y\s*=\s*([0-9.]+)", text)
                          for key in "rgbw"}
                reds = {is_wide_gamut((float(x), float(y))) for x, y in points["r"]}
                wide = reds.pop() if re.search(r"\bcolorimetry\s*=", text) and len(reds) == 1 else None
                colorimetry = None
                if wide is not None and all(len(set(points[key])) == 1 for key in "rgbw"):
                    r, g, b, w = (tuple(float(value) for value in points[key][0]) for key in "rgbw")
                    colorimetry = ((r, g, b), w)
                products = {int(value, 0) for value in
                            re.findall(r"product\s*==\s*(0x[0-9a-fA-F]+|\d+)", text)}
                profiles.append((set(re.findall(r'vendor\s*==?\s*"([^"]+)"', text)), products,
                                 set(re.findall(r'model\s*==?\s*"([^"]+)"', text)), max(scores), wide,
                                 colorimetry))
    return tuple(profiles)


def matching_profile(edid, dirs=GAMESCOPE_SCRIPT_DIRS):
    """(wide, colorimetry) of the best matching display profile for this EDID's
    display (colorimetry_profiles), or None when none matches."""
    identity = edid_identity(edid)
    if not identity:
        return None
    vendor, product, model = identity
    matching = [(score, wide, colorimetry)
                for vendors, products, models, score, wide, colorimetry in colorimetry_profiles(tuple(dirs))
                if vendor in vendors and (product in products or model in models)]
    return max(matching, key=lambda found: found[0])[1:] if matching else None


def profile_wide(edid, dirs=GAMESCOPE_SCRIPT_DIRS):
    """is_wide_gamut of the colorimetry the best matching display profile sets for
    this EDID's display, or None when none matches or sets one."""
    profile = matching_profile(edid, dirs)
    return profile[0] if profile else None


def lit_display_wide(dirs=GAMESCOPE_SCRIPT_DIRS):
    """Whether gamescope treats the lit display as wide gamut, or None if no display
    is lit. Its colorimetry comes, as in gamescope's DRM backend, from a matching
    display profile, else the EDID's primaries, else BT.709 (not wide)."""
    edid = lit_display_edid()
    if edid is None:
        return None
    wide = profile_wide(edid, dirs)
    if wide is not None:
        return wide
    primaries = edid_primaries(edid)
    return is_wide_gamut(primaries[0]) if primaries else False


def native_wideness():
    """Where Native sits on the vibrancy range for the lit display, or None.

    Decided like gamescope (lit_display_wide), so it follows a switch to another
    screen; the label set Steam reported (or the Deck model) is the fallback. On an
    external monitor with an sRGB EDID the internal panel's 1.0 meant "Boosted"
    there and raised a 75% red from 191 to 212 (2026-11-19); a wide external
    monitor records its original colors at 1.0, a narrow one at 0 (2026-12-04).
    """
    wide = lit_display_wide()
    if wide is not None:
        return 1.0 if wide else 0.0
    labelset = color_labelset()
    return NATIVE_WIDENESS[labelset] if labelset is not None else None


def color_labelset():
    if state.color_labelset in NATIVE_WIDENESS:
        return state.color_labelset
    return PANEL_LABELSET.get(DECK_PANEL)


def original_color_props(output_hdr=False):
    """The panel settings "Keep Original Colors" changes here; empty if none apply."""
    if output_hdr:
        # External display in HDR mode: colorimetric (0.0) puts SDR colors into
        # the BT.2020 output exactly. Toward "native" gamescope stretches them to
        # the display's EDID gamut, which on a monitor with a wrong EDID turned
        # red, green and blue into other hues.
        return {GAMUT_WIDENESS_PROP: float_bits(0.0)}
    props = {}
    if DECK_PANEL == "oled" and not external_display():
        props[MURA_DISABLED_PROP] = "1"
    native = native_wideness()
    if native is not None:
        props[GAMUT_WIDENESS_PROP] = float_bits(native)
    return props


def bits_float(value):
    """A 32-bit root property value as the float it holds, or None."""
    try:
        return struct.unpack("f", struct.pack("I", int(value)))[0]
    except (TypeError, ValueError, struct.error):
        return None


def original_color_note(output_hdr=False, wideness=None):
    """Which description fits what recording changes, as the screen is now.

    output_hdr: an external display takes HDR (vibrancy goes to 0, not Native).
    wideness: the vibrancy property now (its bits), if read. When it already
    holds the value recording sets, the screen does not turn paler or more vivid.
    Keys: "oled" and "oled.plain" (built-in OLED, with mura), "pale", "vivid",
    "plain", "hdr" and "hdr.plain"; "" when nothing applies. "pale" and "plain"
    end in ".srgb" when Steam labels the value recording sets "sRGB", not
    "Native": an sRGB monitor whose slider reads sRGB..Native (label set 1) still
    takes 0 (native_wideness), its sRGB end.
    """
    props = original_color_props(output_hdr)
    if not props:
        return ""
    target = bits_float(props.get(GAMUT_WIDENESS_PROP))
    current = bits_float(wideness)
    changed = target is not None and (current is None or abs(current - target) > 0.001)
    if output_hdr:
        return "hdr" if changed else "hdr.plain"
    if MURA_DISABLED_PROP in props:
        # Native is the top of the range on Deck OLED.
        return "oled" if changed else "oled.plain"
    srgb = ".srgb" if target == 0.0 and color_labelset() == 1 else ""
    ratio = active_gamut_ratio()
    if not changed or (ratio is not None and abs(ratio - 1) <= WIDE_GAMUT_RATIO - 1):
        # Already there, or an sRGB display: Native changes nothing visible.
        return "plain" + srgb
    if current is not None:
        return "vivid" if target > current else "pale" + srgb
    return "vivid" if target == 1.0 else "pale" + srgb


async def refresh_original_note():
    """Pick the description again while idle on KMS: the display, its HDR mode
    and the vibrancy Steam has set can each change. While recording, the
    properties hold what recording set, so the note picked before stays."""
    if state.status != "idle" or state.prefs["method"] != "kms":
        return
    if state.panel_saved or (state.composite_colors and state.composite_colors.saved is not None):
        return  # set by the replay
    output_hdr = external_display() and await read_root_prop(HDR_OUTPUT_PROP) == "1"
    wideness = await read_root_prop(GAMUT_WIDENESS_PROP)
    state.original_note = original_color_note(output_hdr, wideness)


def planes_usable():
    """Whether KMS can read the screen's planes, as far as known: only checked by a
    recording (zerocopy_supported, _planes_unreadable)."""
    return (_zerocopy_ok is not False and zerocopy_wanted()
            and (not _planes_unreadable or display_devices()[0] not in _planes_unreadable))


def free_gb():
    """Free space in the save folder; None when it is on a card or USB drive that is
    not there. The default folder may not be made yet: the home folder's drive then."""
    folder = output_dir()
    if folder.startswith(MEDIA_ROOTS) and drive_gone(folder):
        return None
    try:
        target = folder if os.path.isdir(folder) else USER_HOME
        return round(shutil.disk_usage(target).free / 1024 ** 3, 1)
    except OSError:
        return None


def is_capturing():
    # The video is already being written while the start check runs.
    return state.status in ("starting", "recording") and state.started_at > 0


_last_seq = 0


def next_seq():
    """A number that only grows, also across a restart of the backend, so the
    frontend can drop a state older than one it has seen."""
    global _last_seq
    _last_seq = max(_last_seq + 1, time.monotonic_ns() // 1000)
    return _last_seq


def events_sent():
    """Whether state changes are sent as events: only with Decky's emit."""
    return getattr(decky, "emit", None) is not None


def watch_state():
    """What the frontend's watch and list icon read: the event's content."""
    return {
        "seq": next_seq(),
        "status": state.status,
        "capturing": is_capturing(),
        "finished": state.finished,
        "ended": state.ended,
        "last_file": state.last_file,
        "error": state.error,
        "error_count": state.error_count,
        "method": state.prefs["method"],
        "sounds": state.prefs["sounds"],
        "saved_toast": state.prefs["saved_toast"],
        "close_on_start": state.prefs["close_on_start"],
        "shortcut_starts": state.shortcut_starts,
        "replay_requests": state.replay_requests,
        "replays_saved": state.replays_saved,
        "shortcut_held": state.shortcut_held,
        "shortcut_pressed": state.shortcut_capture.pressed if state.shortcut_capture is not None else [],
        "transfer": transfer_view(),
        "replay": replay_state(),
        "replay_saving": bool(state.replay_saves),
        "original_colors": state.prefs["original_colors"],
        "update": state.update["version"],
        "screenshot": state.screenshots.told,
    }


_publishing = set()  # emit tasks still running, so they are not collected


def published(task):
    _publishing.discard(task)
    if not task.cancelled() and task.exception() is not None:
        log.warning("could not send the state event: %s", task.exception())


def publish():
    """Send the state as it is now, without waiting. Called on the event loop
    wherever it changes; a failure never reaches the recording."""
    if not events_sent():
        return
    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(decky.emit(STATE_EVENT, watch_state()))
    except Exception as error:
        log.warning("could not send the state event: %s", error)
        return
    _publishing.add(task)
    task.add_done_callback(published)


def snapshot():
    capturing = is_capturing()
    preset = state.prefs["quality"]
    return {
        "seq": next_seq(),
        # False: no events, so the frontend asks as often as before.
        "events": events_sent(),
        "status": state.status,
        "error": state.error,
        "error_detail": state.error_detail,
        "error_count": state.error_count,
        "last_file": state.last_file,
        "latest_file": state.latest_file,
        "recordings": state.recordings,
        "recordings_bytes": state.recordings_bytes,
        "finished": state.finished,
        "ended": state.ended,
        "shortcut_starts": state.shortcut_starts,
        "replay_requests": state.replay_requests,
        "replays_saved": state.replays_saved,
        "shortcut_held": state.shortcut_held,
        # The buttons a shortcut can have, whatever is connected now: a controller may come.
        "buttons": list(BUTTONS),
        # What is recorded with, where the chosen cannot be.
        "prefs": {**state.prefs, "video_codec": video_codec(), "hdr_games": hdr_games(), "audio_codec": audio_codec()},
        "video_codecs": video_codecs(),
        "hdr_games_choices": hdr_games_choices(),
        "preview_kbps": {str(h): bitrate_for(preset, h, state.prefs["custom_mbps"], video_codec()) for h in (800, 1080)},
        "custom_mbps_range": list(CUSTOM_MBPS_RANGE),
        "max_heights": list(MAX_HEIGHTS),
        "audio_codecs": audio_codecs(),
        "audio_kbps_choices": list(AUDIO_KBPS),
        "defaults": default_prefs(),
        "kbps": state.kbps,
        "hdr": state.hdr,
        "hdr10": capturing and state.video_codec == "hdr10",
        "fps": state.fps,
        "size": list(state.size),
        "capturing": capturing,
        "mic_switchable": mic_switchable(),
        # Not where it is on but has no device, or has failed.
        "mic_recorded": capturing and state.mic_recorded,
        "elapsed": round(time.monotonic() - state.started_at, 2) if capturing else 0,
        "free_gb": free_gb(),
        "original_color": original_color_note() if state.original_note is None else state.original_note,
        "planes_usable": planes_usable(),
        "hdr_settings": hdr_settings_apply(),
        "hdr_peak_range": list(hdr_peak_range()),
        "hdr_peak": hdr_peak(),
        "paper_whites": PAPER_WHITES,
        # The panel's dot on the way to the log view.
        "fallback_unseen": fallback_unseen(),
        "output_dir": output_dir(),
        "output_dir_custom": bool(state.prefs.get("output_dir")),
        # Recordings past 4 GiB cannot be saved there (FAT_FILE_LIMIT).
        "output_fat32": on_fat(output_dir()),
        # On a card or USB drive: Mount Again can help when it is missing.
        "output_removable": output_dir().startswith(MEDIA_ROOTS),
        # A card or USB drive is mounted, which Safely Remove can take out.
        "drives_mounted": bool(removable_mounts()),
        "transfer": transfer_view(),
        "transfer_start": transfer_start_dir(),
        "replay": replay_view(),
        "update": update_view(),
        "screenshot": state.screenshots.told,
    }


def fail(code, detail=""):
    state.error = code
    state.error_detail = detail
    state.error_count += 1
    log.error("%s: %s", code, detail)
    publish()


async def display_size():
    code, output = await run_user(["xdpyinfo"], timeout=5)
    return parse_dimensions(output) if code == 0 else FALLBACK_SIZE


async def default_sink():
    code, output = await run_user(["pactl", "get-default-sink"], timeout=5)
    return output.strip() if code == 0 else ""


async def default_source():
    """Return the default microphone, ignoring speaker monitors."""
    code, output = await run_user(["pactl", "get-default-source"], timeout=5)
    source = output.strip() if code == 0 else ""
    return "" if source.endswith(".monitor") else source


async def refresh_screen():
    """state.screen, for what the panel tells of the replay: every few seconds, as it
    asks every second."""
    if state.screen_read is None or time.monotonic() - state.screen_read > SCREEN_READ_SEC:
        state.screen_read = time.monotonic()
        state.screen = await display_size()


def limit_size(screen):
    """(the video's size, its bit rate) for this screen under the settings."""
    size = recording_size(screen, state.prefs["max_height"])
    state.scaled_to = size if size != screen else None
    return size, bitrate_for(state.prefs["quality"], size[1], state.prefs["custom_mbps"], state.video_codec)


async def set_composite_force(enabled):
    """Whether that went."""
    code, output = await run_user(["gamescopectl", "composite_force", "1" if enabled else "0"])
    if code != 0:
        log.warning("composite_force failed: %s", output.strip())
    return code == 0


async def read_root_prop(name):
    code, output = await run_user(["xprop", "-root", name], timeout=5)
    match = ROOT_PROP_RE.search(output.strip()) if code == 0 else None
    # Several values come back comma-separated without spaces, as write_root_prop takes them.
    return ",".join(part.strip() for part in match.group(1).split(",")) if match else None


async def write_root_prop(name, value):
    """Set a 32-bit root property, or remove it when value is None; whether it is then."""
    if value is None:
        command = ["xprop", "-root", "-remove", name]
    else:
        values = str(value).split(",")
        command = ["xprop", "-root", "-f", name, "32" + "c" * len(values), "-set", name, ",".join(values)]
    code, output = await run_user(command, timeout=5)
    if code != 0:
        log.warning("could not update %s: %s", name, output.strip())
    return code == 0


def shader_text(template, peak_nits, white_nits, panel_nits=None, gamut=None, lut_top=None, knee_nits=None):
    """A shader template from the plugin folder with a recording's levels filled in;
    gamut: a 3x3 matrix (rows) for the PQ shader's, sdr_gamut_matrix; lut_top: its
    (knee, slope), sdr_lut_top; knee_nits: hdr_knee_nits."""
    with open(template, encoding="utf-8") as handle:
        text = handle.read()
    if panel_nits:
        text = re.sub(r"const float panel_nits = [0-9.]+;", f"const float panel_nits = {panel_nits:.1f};", text)
    text = re.sub(r"const float peak_nits = [0-9.]+;", f"const float peak_nits = {peak_nits:.1f};", text)
    text = re.sub(r"const float white_nits = [0-9.]+;", f"const float white_nits = {white_nits:.1f};", text)
    if knee_nits:
        text, count = re.subn(r"const float knee_nits = 10000\.0;", f"const float knee_nits = {knee_nits:.1f};", text)
        if count != 1:
            raise ValueError(f"no knee in {template}")
    if gamut:
        columns = ", ".join(f"{gamut[row][col]:.6f}" for col in range(3) for row in range(3))
        text, count = re.subn(r"const mat3 gamut = mat3\(1\.0\);", f"const mat3 gamut = mat3({columns});", text)
        if count != 1:
            raise ValueError(f"no gamut matrix in {template}")
    if lut_top:
        for name, value in zip(("lut_knee", "lut_slope"), lut_top):
            text, count = re.subn(rf"const float {name} = 1\.0;", f"const float {name} = {value:.6f};", text)
            if count != 1:
                raise ValueError(f"no {name} in {template}")
    return text


def deck_shader(peak_nits, white_nits, panel_nits=None, gamut=None, knee_nits=None):
    """The gamma 2.2 panel shader with this recording's levels; panel_nits is the
    panel's peak (Deck OLED's 1000 in the template, kept where it is unknown).
    gamut: panel_gamut_matrix, whose input is then the panel's RGB (zerocopy_in_mode wide)."""
    return shader_text(DECK_SHADER, peak_nits, white_nits, panel_nits, gamut=gamut, knee_nits=knee_nits)


def panel_pq_shader(panel_nits, colorimetry):
    """HDR10 from the buffer of a gamma 2.2 panel with that peak: for zerocopy.hdr10_shaders,
    whose pq_oetf it uses. colorimetry: panel_colorimetry; None reads it as BT.2020."""
    gamut = matrix_product(matrix_inverse(xyz_from_rgb(BT2020_PRIMARIES, D65_WHITE)),
                           xyz_from_rgb(*(colorimetry or (BT2020_PRIMARIES, D65_WHITE))))
    columns = ", ".join(f"{gamut[row][col]:.6f}" for col in range(3) for row in range(3))
    return f"""vec4 hook() {{
    vec3 light = pow(max(HOOKED_texOff(0).rgb, 0.0), vec3(2.2)) * {panel_nits:.1f} / 10000.0;
    return vec4(pq_oetf(max(mat3({columns}) * light, 0.0)), 1.0);
}}
"""


def pq_shader(white_nits, peak_nits=None, gamut=None, lut_top=None, knee_nits=None):
    """The PQ shader with this recording's levels.

    Without peak_nits the peak is the white, which clips there (SDR content).
    gamut: sdr_gamut_matrix for SDR on a narrow-gamut display, whose input is then
    BT.2020 (zerocopy_in_mode wide). lut_top: sdr_lut_top, for SDR content.
    """
    peak_nits = white_nits if peak_nits is None else peak_nits
    return shader_text(PQ_SHADER, peak_nits, white_nits, gamut=gamut, lut_top=lut_top, knee_nits=knee_nits)


async def hdr_shader(hdr):
    """The shader an HDR mode reads, with this recording's levels; "" for none.
    Sets state.hdr_wide for it."""
    state.hdr_wide = False
    if hdr in ("external", "deck"):
        # An HDR game: from the game's peak down to 1.5 x its paper white.
        peak = hdr_peak()
        white, knee = hdr_white_nits(peak, state.prefs["hdr_paper_white"]), hdr_knee_nits(state.prefs["hdr_paper_white"])
        if hdr == "external":
            return pq_shader(white, peak_nits=peak, knee_nits=knee)
        gamut = None
        colorimetry = await asyncio.to_thread(panel_colorimetry)
        if colorimetry:
            gamut = panel_gamut_matrix(*colorimetry)
            state.hdr_wide = True
            log.info("HDR colors from the panel's primaries %s, white %s", *colorimetry)
        return deck_shader(peak, white, panel_nits=g22_panel_nits(), gamut=gamut, knee_nits=knee)
    if hdr == "external_sdr":
        gamut = None
        if state.prefs["original_colors"] != "off":
            # Original colors set vibrancy 0 there: a narrow display's own primaries.
            colorimetry = await asyncio.to_thread(narrow_sdr_colorimetry)
            if colorimetry:
                gamut = sdr_gamut_matrix(*colorimetry)
                state.hdr_wide = True
                log.info("SDR colors from a narrow display's primaries %s, white %s", *colorimetry)
        white = await read_float_prop(SDR_ON_HDR_PROP, SDR_ON_HDR_DEFAULT_NITS)
        return pq_shader(white, gamut=gamut, lut_top=sdr_lut_top(white))
    return ""


def shader_memfd(text):
    """A file in memory holding text, for zerocopy.py to read: nothing is written in the
    user's folders."""
    fd = os.memfd_create("screen-recorder-shader")
    try:
        data = text.encode("utf-8")
        while data:
            data = data[os.write(fd, data):]
        return fd
    except BaseException:
        os.close(fd)
        raise


async def read_float_prop(name, default):
    value = await read_root_prop(name)
    try:
        number = struct.unpack("f", struct.pack("I", int(value)))[0]
    except (TypeError, ValueError, struct.error):
        return default
    return number if 1.0 <= number <= 10000.0 else default


async def original_color_change(props=None):
    """(the values that switch off the panel processing, the ones to put back).

    Besides mura and vibrancy, night mode is turned off and the color temperature
    set to native, each only when Steam has it changed.
    """
    props = dict(original_color_props() if props is None else props)
    names = list(dict.fromkeys([NIGHT_MODE_PROP, VIRTUAL_WHITE_PROP, *props]))
    now = dict(zip(names, await asyncio.gather(*map(read_root_prop, names))))
    night, white = now[NIGHT_MODE_PROP], now[VIRTUAL_WHITE_PROP]
    if night and night.split(",")[0] != "0":
        props[NIGHT_MODE_PROP] = ",".join(["0"] + night.split(",")[1:])
    if white and any(value != "0" for value in white.split(",")):
        props[VIRTUAL_WHITE_PROP] = NATIVE_WHITE
    return props, {name: now[name] for name in props}


async def write_panel(values):
    """Whether all of them are set then."""
    return all(await asyncio.gather(*(write_root_prop(name, value) for name, value in (values or {}).items())))


async def use_original_colors(props=None):
    """Switch off the panel processing and return the values to put back."""
    change, saved = await original_color_change(props)
    await write_panel(change)
    return saved


class CompositeColors:
    """Original colors only while gamescope composites the screen, "auto" of
    ORIGINAL_COLORS: as its planes, the screen is recorded without the panel
    processing anyway, and the user keeps seeing it as they set it. Read and written
    at once (some 20 ms), as the frames until then keep the panel's colors. Empty
    props (original_color_props) leave this screen alone; the next may have some.
    throughout: "always", for a recording made of the replay's capture."""

    def __init__(self, props):
        self.props, self.loop = props, asyncio.get_running_loop()
        self.wanted, self.saved, self.task, self.closed = False, None, None, False
        self.outdated = False  # saved is of props before screen_changed
        self.always = False

    def told(self, composited):
        """What zerocopy.py says, in the thread that hears it."""
        try:
            self.loop.call_soon_threadsafe(self.want, composited)
        except RuntimeError:  # the plugin is unloading
            pass

    def want(self, composited):
        if self.closed:
            return
        self.wanted = composited
        self.start()

    def throughout(self, always):
        if not self.closed and always != self.always:
            self.always = always
            self.start()

    def screen_changed(self, props):
        """Another screen: these are its original colors."""
        if not self.closed:
            self.props, self.outdated = props, True
            self.start()

    def start(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.follow())

    async def follow(self):
        # One change at a time; a menu opened and closed meanwhile is caught up with.
        try:
            while True:
                outdated, self.outdated = self.outdated, False
                wanted = self.wanted or self.always
                if self.saved is not None and (outdated or not wanted):
                    if not await write_panel(self.saved):
                        self.outdated |= outdated
                        return  # still to put back, with the next change or at the end
                    self.saved = None
                    await asyncio.to_thread(note_display_change, None)
                elif self.saved is None and wanted and self.props:
                    change, self.saved = await original_color_change(self.props)
                    await asyncio.gather(write_panel(change), asyncio.to_thread(note_display_change, self.saved))
                else:
                    return
        except Exception:
            log.exception("could not change the panel colors")

    async def close(self):
        """No more changes; the values still to put back (restore_display)."""
        self.closed = True
        if self.task is not None:
            await self.task
        return self.saved


def note_display_change(panel_saved):
    """Record that composite_force is on, or may come on (and panel processing off),
    until restore_display runs; as the user, in their settings folder."""
    if not write_user_file(RESTORE_FILE, json.dumps({"composite_force": True, "panel": panel_saved})):
        log.error("could not record display changes")


async def restore_display(panel_saved):
    """Put the display back; whether that went. Where it did not, as gamescope has just ended,
    RESTORE_FILE stays, for restore_after_crash."""
    done = await write_panel(panel_saved)
    if not await set_composite_force(False) or not done:
        log.warning("the display settings are not put back yet")
        return False
    if os.path.lexists(RESTORE_FILE):
        await asyncio.to_thread(remove_user_paths, [RESTORE_FILE])
    return True


# read_user_file's for what the plugin did not write there: a link, no file, or far too much.
NOT_OURS_ERRNOS = (errno.ELOOP, errno.EINVAL, errno.ENXIO, errno.EFBIG)


async def restore_after_crash():
    """Undo display changes left by a capture that never got to clean up, or could not;
    whether none are left. What cannot be read just now is not gone: it says what the
    user's own values are, and stays for the next try."""
    try:
        pending = json.loads(read_user_file(RESTORE_FILE))
    except FileNotFoundError:
        return True
    except (OSError, ValueError) as error:
        if isinstance(error, OSError) and error.errno not in NOT_OURS_ERRNOS:
            log.warning("the display settings to put back cannot be read yet: %s", error)
            await set_composite_force(False)
            return False
        pending = {"composite_force": True}
    if not isinstance(pending, dict):
        pending = {"composite_force": True}
    log.warning("restoring display settings left by an interrupted capture")
    panel = pending.get("panel")
    legacy = pending.get("mura")
    if panel is None and isinstance(legacy, dict):
        panel = {MURA_DISABLED_PROP: legacy.get("value")}
    return await restore_display(panel if isinstance(panel, dict) else None)


DISPLAY_LEFT_LINE = "no KMS capture, as the display is not as it was before the last one yet"


def notice_display_left():
    """While state.display_left: try again what could not be put back. No capture changes the
    display before that has gone (open_capture). Asked with each state the panel reads, so
    as Steam starts too, which is when gamescope is there again."""
    if state.display_left and not state.lock.locked():
        asyncio.create_task(put_back_left())


async def put_back_left():
    async with state.lock:
        if state.display_left:
            state.display_left = not await restore_after_crash()


# The capture without copies (zerocopy.py).
# KMS: the user's Python draws what root hands it of the screen (ScreenGrabber,
# serve_screen) through the HDR shader into VAAPI surfaces and encodes them, and
# writes video.mkv. Each of the screen's planes is handed over
# (grab_planes) and blended there instead of by gamescope, so without composite_force:
# Cyberpunk 2077 loses 3.1% of its fps and not 5.9%, for 4% more of a CPU core (SDR,
# 2026-12-13), in HDR 4.3% and not 5.1%; a 60 fps HDR video on a 90 Hz screen keeps
# every frame, where up to half were repeated (2026-12-14). That is what the game
# drew, before the display's color processing: HDR10 or scRGB from an HDR game, made
# SDR like an external HDR display's picture, and SDR from any other on every display (one in
# HDR mode turns it into PQ itself, after the plane, 2026-12-14). When gamescope
# composites by itself (blur behind a Steam menu) the picture has the panel's
# settings, which "Keep Original Colors" is about, and goes through the shader for
# what that screen gets (plane_shaders). composite_force is left for a picture it meets
# that it cannot read (NV12).
# PipeWire: the same from gamescope's stream, without root or a shader; also what
# records where KMS cannot start (a driver without zerocopy.COLOR_PROPS, too). Where
# neither can, or with this file in the plugin's settings folder, GStreamer copies each
# frame through the CPU for ffmpeg to encode (with its sound 25% of a core, this
# 13%, 2026-12-13).
ZEROCOPY_OFF_MARK = "zerocopy-off"
ZEROCOPY_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "zerocopy.py")
# The system's: the plugin runs in Decky's own Python.
ZEROCOPY_PYTHON = "/usr/bin/python3"
# Imported, not run as a script, which Python compiles anew every time: so it is read
# from its bytecode in the zip (build.py), for 4.8 MiB less while recording (PipeWire,
# 2026-12-22). Its path and arguments follow as a script's do.
ZEROCOPY_START = ("import os, sys; del sys.argv[0]; sys.path.insert(0, os.path.dirname(sys.argv[0])); "
                  "import zerocopy; zerocopy.main()")
ZEROCOPY_RUN = [ZEROCOPY_PYTHON, "-I", "-c", ZEROCOPY_START, ZEROCOPY_SCRIPT]
# zerocopy.IN_*: what the buffer goes through before the shader.
ZEROCOPY_IN_NONE, ZEROCOPY_IN_GAMMA22, ZEROCOPY_IN_PQ = 0, 1, 2
# zerocopy.py --check's answer, kept once it is one (FFmpeg does not change under a
# running plugin): passed, or EXIT_UNSUPPORTED. A check that timed out or failed
# otherwise is asked again at the next recording.
_zerocopy_ok = None
ZEROCOPY_UNSUPPORTED = 3  # zerocopy.EXIT_UNSUPPORTED
# Whether zerocopy.py can record the sound as well (sound.py), as it said when
# _zerocopy_ok was kept; else ffmpeg does, beside it. That saves an ffmpeg's libraries,
# about 20 MiB, and as much again with a microphone.
_zerocopy_sound_ok = False
NO_SOUND_RE = re.compile(r"zerocopy: no sound here: (.*)")  # zerocopy.NO_SOUND
# zerocopy.py's words (Display) for a display driver that does not give what reading
# the planes needs. Kept for that KMS device while the plugin runs, so the next
# recordings go to PipeWire at once (open_capture); any
# other failure to start, such as nothing on the screen, is tried again.
PLANES_DRIVER_ERRORS = ("does not list its planes", "no KMS planes", "does not tell what its planes hold")
_planes_unreadable = {}  # KMS device -> zerocopy.py's line


def zerocopy_wanted():
    return not os.path.lexists(os.path.join(SETTINGS_DIR, ZEROCOPY_OFF_MARK))


async def zerocopy_supported():
    """Whether this system's FFmpeg is one zerocopy.py knows (and _zerocopy_sound_ok)."""
    global _zerocopy_ok, _zerocopy_sound_ok
    if _zerocopy_ok is not None:
        return _zerocopy_ok
    code, output = await run_user([*ZEROCOPY_RUN, "--check"])
    if code in (0, ZEROCOPY_UNSUPPORTED):
        _zerocopy_ok = code == 0
        no_sound = NO_SOUND_RE.search(output)
        _zerocopy_sound_ok = code == 0 and not no_sound
        if no_sound:
            log.warning("the sound is recorded by ffmpeg: %s", no_sound.group(1))
    if code:
        log.warning("capture without copies unavailable%s: %s",
                    "" if code == ZEROCOPY_UNSUPPORTED else " this time", output.strip()[-200:] or f"exit {code}")
    return code == 0


def zerocopy_in_mode(hdr, wide):
    """Deck OLED's buffer holds gamma 2.2, an HDR display's PQ, both read as BT.2020
    that becomes BT.709; with wide the shader's own matrix takes the buffer as it
    is (the panel's primaries on Deck OLED, a narrow display's SDR as BT.2020)."""
    if wide:
        return ZEROCOPY_IN_NONE
    return ZEROCOPY_IN_GAMMA22 if hdr == "deck" else ZEROCOPY_IN_PQ


def size_args(size):
    """zerocopy.py's --size for a video whose size is not the screen's."""
    return ["--size", "{}x{}".format(*size)] if size else []


def zerocopy_planes_cmd(output, socket_fd, card, kbps, fps, render_node, hooks=(), hdr=False, size=None):
    """zerocopy.py on the screen's planes, writing the Matroska file output itself. hooks: (zerocopy.HOOK_KINDS
    name, its shader's descriptor, its input); hdr: the game is HDR now."""
    command = [*ZEROCOPY_RUN, "--output", output, "--socket-fd", str(socket_fd),
               "--planes", card,
               "--kbps", str(kbps), "--fps", str(fps), "--render-node", render_node, *size_args(size)]
    for hook in hooks:
        command += ["--hook", *map(str, hook)]
    return command + ["--hdr"] * hdr


def game_hdr_shader(paper_white=None):
    """The shader for an HDR game's own picture, HDR10 whatever the screen takes: an
    external HDR display's, with this recording's levels (hdr_shader), or a screenshot's
    own paper white."""
    peak, paper_white = hdr_peak(), paper_white or state.prefs["hdr_paper_white"]
    return pq_shader(hdr_white_nits(peak, paper_white), peak_nits=peak, knee_nits=hdr_knee_nits(paper_white))


async def plane_shaders(output_hdr):
    """[(zerocopy.HOOK_KINDS name, shader, its input)] for all that a recording of the
    planes may meet, as a game can turn HDR on or off meanwhile: an HDR game's own
    picture, and what gamescope composites of such a game and, where the display takes
    HDR, of any other. output_hdr: an external display does. An HDR10 recording takes the
    game's own as it is, and makes HDR10 of what is composited where that is not already."""
    if state.video_codec == "hdr10":
        if output_hdr or hdr_mode() == "external":
            return [(kind, "", ZEROCOPY_IN_PQ) for kind in ("screen-hdr", "screen-sdr")[:1 + output_hdr]]
        colorimetry = await asyncio.to_thread(panel_colorimetry)
        return [("screen-hdr", panel_pq_shader(g22_panel_nits() or DISPLAY_PEAK_FALLBACK, colorimetry), ZEROCOPY_IN_NONE)]
    shaders = [("game-hdr", game_hdr_shader(), ZEROCOPY_IN_PQ)]
    screens = [("screen-hdr", "external" if output_hdr else hdr_mode())]
    if output_hdr:
        screens.append(("screen-sdr", "external_sdr"))
    for kind, mode in screens:
        text = await hdr_shader(mode)
        shaders.append((kind, text, zerocopy_in_mode(mode, state.hdr_wide)))
    return shaders


def zerocopy_pw_cmd(output, width, height, kbps, fps, render_node):
    """zerocopy.py on gamescope's PipeWire stream, writing output: as the user throughout."""
    return [*ZEROCOPY_RUN, "--output", output, "--pipewire", f"{width}x{height}",
            "--kbps", str(kbps), "--fps", str(fps), "--render-node", render_node]


def sound_args(work_dir, sink, source, mic_mono):
    """zerocopy.py's arguments to record what audio_cmd and mic_cmd would."""
    args = ["--sound", f"{sink}.monitor", os.path.join(work_dir, "audio.mka")] if sink else []
    if source:
        args += ["--mic", *mic_to(work_dir, source)]
    # Without a microphone too: it can be turned on later (switch_mic).
    args += ["--mic-mono"] * mic_mono
    return args + ["--audio-codec", audio_codec(), "--audio-kbps", str(state.prefs["audio_kbps"])]


def mic_to(work_dir, source):
    return [source, os.path.join(work_dir, "mic.mka")]


def video_args():
    peak = ["--hdr-peak", str(hdr_peak())] if state.video_codec == "hdr10" else []
    return ["--video-codec", state.video_codec, *peak]


def replay_args():
    """zerocopy.py's arguments to keep the last seconds and write no file, for the replay."""
    keeping = state.keeping
    return ["--replay", str(keeping["seconds"]), str(keeping["bytes"]), REPLAY_FOLDERS[keeping["place"]]] if keeping else []


async def spawn_replaying(command, log, method, **kwargs):
    """Start zerocopy.py, with what is for the replay where it is that one's capture."""
    view = view_wanted(method) or "all"
    if view == "hold":
        view = "game"  # and that at once after it (tell_view)
    video = await spawn([*command, *(["--view", str(view)] if state.keeping else []), *replay_args()], log,
                        stdin=asyncio.subprocess.PIPE, **kwargs)
    if state.keeping:
        state.keeping["view"] = video, method, view
        tell_view()  # what has changed meanwhile
    return video


async def start_zerocopy_pw(video_path, log, kbps, size, fps, sound=()):
    """Start zerocopy.py on the PipeWire stream. sound: sound_args."""
    command = zerocopy_pw_cmd(video_path, *size, kbps, fps, display_devices()[1])
    return await spawn_replaying([*command, *video_args(), *sound], log, "pw")


# zerocopy.py waits for them, its last picture standing still.
SCREEN_SHADERS_LIMIT_SEC = 2.0
# sysfs tells which output is lit a moment after the new mode can be seen: 3 of 8
# monitor changes were answered for the screen before (2026-12-14). gamescope's root
# properties change first, about 30 ms ahead of the mode.
LIT_OUTPUT_WAIT_SEC = 0.5


def lit_outputs_have(mode):
    """Whether the lit outputs (not Writeback) are ones with this mode (width, height)."""
    lit = []
    try:
        for name in os.listdir(DRM_CLASS_DIR):
            if not name.startswith("card") or "-" not in name or "Writeback" in name:
                continue
            folder = os.path.join(DRM_CLASS_DIR, name)
            with open(os.path.join(folder, "enabled"), encoding="utf-8") as file:
                if file.read().strip() != "enabled":
                    continue
            with open(os.path.join(folder, "modes"), encoding="utf-8") as file:
                lit.append("{}x{}".format(*mode) in file.read().split())
    except OSError:
        return False
    return bool(lit) and all(lit)


async def new_screen_shaders(screen):
    """plane_shaders for the screen lit now: SCREEN_MODE's (width, height, whether it
    takes HDR10 as KMS has it); its original colors follow."""
    mode, hdr = tuple(screen[:2]), screen[2]
    deadline = time.monotonic() + LIT_OUTPUT_WAIT_SEC
    while not await asyncio.to_thread(lit_outputs_have, mode):
        if time.monotonic() > deadline:  # a mode gamescope made up is in no list
            log.warning("no lit output has the new mode %dx%d", *mode)
            break
        await asyncio.sleep(0.005)
    external = await asyncio.to_thread(external_display)
    output_hdr = external and bool(hdr)
    # gamescope's properties, which the shaders and colors read too, change first.
    while external and (await read_root_prop(HDR_OUTPUT_PROP) == "1") != output_hdr:
        if time.monotonic() > deadline:
            log.warning("gamescope does not tell the screen's HDR as KMS does (%s)", "on" if output_hdr else "off")
            break
        await asyncio.sleep(0.005)
    shaders = await plane_shaders(output_hdr)
    task = asyncio.create_task(new_screen_colors(output_hdr))
    state.screen_tasks.add(task)
    task.add_done_callback(state.screen_tasks.discard)
    return shaders


async def new_screen_colors(output_hdr):
    """Original colors as this recording has them, for another screen: what was set
    for the one before is put back first, so the end restores the user's own."""
    async with state.lock:
        if not (state.status == "recording" or state.keeping) or not state.planes:
            return
        props = original_color_props(output_hdr)
        if state.composite_colors:
            state.composite_colors.screen_changed(props)
        elif state.prefs["original_colors"] == "always":
            if not await write_panel(state.panel_saved):
                return  # what it is now is not the user's
            state.panel_saved = await use_original_colors(props) if props else None
            note_display_change(state.panel_saved)


def screen_changed(loop, screen):
    """new_screen_shaders, from the thread that serves the screen."""
    try:
        shaders = asyncio.run_coroutine_threadsafe(new_screen_shaders(screen), loop).result(SCREEN_SHADERS_LIMIT_SEC)
    except Exception:  # or a time-out; the plugin may be unloading
        log.exception("no shaders for the new screen")
        return []
    log.info("the screen changed, recording goes on")
    return shaders


def serve_screen_until_done(sock, grabber, composited=None, changed=None, game_hdr=None):
    try:
        serve_screen(sock, grabber.grab_planes, composited, changed, game_hdr)
    finally:
        grabber.close()


async def start_zerocopy(video_path, log, kbps, fps, hdr, sound=()):
    """Start zerocopy.py on the screen's planes, which it records into video_path itself.
    root keeps only the KMS device, in a thread answering it. sound: sound_args."""
    card, render_node = display_devices()
    try:
        grabber = await asyncio.to_thread(ScreenGrabber, card)
    except OSError as error:
        raise RuntimeError(f"no KMS screen: {error}") from error
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET | socket.SOCK_CLOEXEC)
    serving = False
    shader_fds = []
    try:
        hooks = []
        for kind, text, in_mode in state.plane_shaders:
            shader_fds.append(shader_memfd(text))
            hooks.append((kind, shader_fds[-1], in_mode))
        command = zerocopy_planes_cmd(video_path, theirs.fileno(), card, kbps, fps, render_node, hooks,
                                      hdr in ("deck", "external"), state.scaled_to)
        video = await spawn_replaying([*command, *video_args(), *sound], log, "kms", pass_fds=(theirs.fileno(), *shader_fds))
        composited = state.composite_colors.told if state.composite_colors else None
        changed = functools.partial(screen_changed, asyncio.get_running_loop())
        threading.Thread(target=serve_screen_until_done, args=(ours, grabber, composited, changed, log.game_is_hdr), daemon=True,
                         name="screen-framebuffer").start()
        serving = True
        return video
    finally:
        theirs.close()
        for fd in shader_fds:
            os.close(fd)
        if not serving:
            ours.close()
            grabber.close()


async def start_video(method, video_path, log, kbps, size, hdr="", fps=FRAMERATE, sound=()):
    """Start the capture and return (video process, feeder process).
    sound: what zerocopy.py is to record as well (sound_args), with state.zerocopy only.

    zerocopy.py for both methods (start_zerocopy, start_zerocopy_pw); PipeWire without
    state.zerocopy is the user's gst feeding the user's ffmpeg, which writes video_path."""
    if state.zerocopy:
        if method == "kms":
            return await start_zerocopy(video_path, log, kbps, fps, hdr, sound), None
        return await start_zerocopy_pw(video_path, log, kbps, size, fps, sound), None
    read_fd, write_fd = os.pipe()
    try:
        feeder = await spawn(pw_source_cmd(*size, fps), log, stdout=write_fd)
        video = await spawn(pw_encode_cmd(video_path, *size, kbps, fps), log, stdin=read_fd)
    finally:
        os.close(read_fd)
        os.close(write_fd)
    return video, feeder


async def start_capture(method, work_dir, sink, source, kbps, size, mic_mono=False, hdr="",
                        fps=FRAMERATE):
    """Start audio, microphone and video together, retrying KMS from scratch if it exits early.
    Returns (video, feeder, audio, mic); their output is in state.capture_log,
    state.audio_log and state.mic_log. audio and mic are None where zerocopy.py records
    them as well."""
    attempts = KMS_START_ATTEMPTS if method == "kms" else 1
    inside = state.zerocopy and _zerocopy_sound_ok
    sound = sound_args(work_dir, sink, source, mic_mono) if inside else ()
    video_path = os.path.join(work_dir, "video.mkv")
    for attempt in range(1, attempts + 1):
        audio = mic = None
        before = file_mark(video_path)  # what a failed attempt, or the way before this one, left
        # Each attempt's own, so a count or an error of a failed one does not pass for this one.
        state.audio_log, state.mic_log = ProcessLog(), ProcessLog()
        capture_log = state.capture_log = ProcessLog(
            {"sound": state.audio_log, "mic": state.mic_log} if inside else None)
        if sink and not inside:
            audio = await spawn(audio_cmd(sink, os.path.join(work_dir, "audio.mka")), state.audio_log)
        elif not sink:
            log.warning("no default audio sink, recording video only")
        try:
            if source and not inside:
                mic = await spawn(mic_cmd(source, os.path.join(work_dir, "mic.mka"), mic_mono), state.mic_log)
            # The file starts here (a retry rewrites it), so the timer does too.
            if state.status == "starting":  # the replay's capture is of no recording
                state.started_at = time.monotonic()
            state.slept_before = time_asleep()
            publish()
            video, feeder = await start_video(method, video_path, capture_log, kbps,
                                              size, hdr, fps, sound)
        except BaseException as error:
            # Not even started: nobody else knows of the sound and the microphone.
            if isinstance(error, Exception):
                log.warning("capture attempt %d/%d failed:\n%s", attempt, attempts, error)
            state.started_at = 0.0
            await stop_process(audio)
            await stop_process(mic)
            raise
        await asyncio.sleep(START_CHECK_SEC)
        stalled = False

        def runs():
            return video.returncode is None and (feeder is None or feeder.returncode is None)
        # The replay's with PipeWire goes on without: it keeps what comes once there is a picture.
        if (method == "kms" or not state.keeping) and runs():
            def got_frames():
                # Without a reported count, data in the video file has to do: this attempt's.
                nonlocal before
                if capture_log.frames is not None:
                    return capture_log.frames > 0
                mark = file_mark(video_path)
                if before == UNREAD:
                    before = mark  # whose it is cannot be told: what is written from here on is this one's
                return mark not in (None, UNREAD, before)

            deadline = time.monotonic() + KMS_FIRST_DATA_SEC - START_CHECK_SEC
            while not got_frames() and runs() and time.monotonic() < deadline:
                await asyncio.sleep(0.2)
            stalled = runs() and not got_frames()
            if stalled and method == "kms":
                # Stuck inside the driver: it would ignore SIGINT, and holds nothing to keep.
                video.kill()
                await video.wait()
        if not stalled and runs():
            return video, feeder, audio, mic
        state.started_at = 0.0
        publish()
        limit = STALLED_STOP_SEC if stalled else None
        await stop_process(feeder, limit=limit)
        await stop_process(video, limit=limit)
        await stop_process(audio)
        await stop_process(mic)
        await capture_log.drained()
        if stalled:
            no_frames = KMS_NO_FRAMES if method == "kms" else PW_NO_FRAMES
            log.warning("capture attempt %d/%d: %s", attempt, attempts, no_frames)
            raise RuntimeError(no_frames)
        tail = capture_log.tail()
        log.warning("capture attempt %d/%d failed:\n%s", attempt, attempts, tail)
        if KMS_PASSING_ERROR not in tail:
            break
        if attempt < attempts:
            await asyncio.sleep(KMS_RETRY_DELAY_SEC)
    raise RuntimeError(state.capture_log.last_line() or "capture exited at start")


STREAM_TAKEN_LINE = "gamescope's PipeWire stream is another recording's already"
STREAM_TAKEN_ERROR = "the PipeWire stream is in another's format"  # zerocopy.py's
STREAM_DUMP = ["pw-dump", "gamescope"]  # the node of that name; "Format" is empty again once nobody takes it


async def stream_taken():
    """Whether something else, as Steam's own recording, takes gamescope's PipeWire stream. It
    is one for all, in the format the first asked for: Steam's is of no use to zerocopy.py, and
    Steam crashed as that joined it (2027-01-01). Whoever comes later takes ours as it is."""
    try:
        code, output = await run_user(STREAM_DUMP, timeout=5)
        nodes = [each.get("info") or {} for each in json.loads(output)] if code == 0 else []
        state.stream_taken = any((node.get("params") or {}).get("Format") for node in nodes)
    except (OSError, ValueError, AttributeError, TypeError):
        state.stream_taken = False
    return state.stream_taken


async def open_capture(method, work_dir, screen, replay=False, again=False):
    """Start recording the screen; returns the microphone's source. Without copies where that is
    possible: KMS reads the screen's planes, and only so; where it does not start PipeWire
    records, with nothing changed on the screen, and where that does not GStreamer hands over
    its picture. Where PipeWire is chosen and its stream is another's KMS records, and GStreamer
    if that does not start. An exception leaves what was changed on the screen to undo_display.
    For the replay, which keeps what state.keeping says, only without copies: ffmpeg writes files,
    it keeps nothing. again: it is tried again soon where there is nothing on the screen yet,
    with PipeWire it would stay once there is."""
    state.display_changed, state.panel_saved, state.composite_colors = False, None, None
    state.chosen_method = method
    without_copies = zerocopy_wanted() and await zerocopy_supported()
    if not zerocopy_wanted():
        log.info("capture without copies is turned off (%s)", ZEROCOPY_OFF_MARK)
    if replay and not (without_copies and _zerocopy_sound_ok):
        raise RuntimeError("capture without copies is not possible here")
    if without_copies and codecs_wanted():
        await find_video_codecs()
    sink = await default_sink()
    source = ""
    if state.prefs["mic"]:
        source = await default_source()
        if not source:
            log.warning("microphone enabled but no input device found")
    started = without_copies and method == "kms" and await open_planes(work_dir, screen, sink, source, replay, again)
    if without_copies and not started:
        taken = await stream_taken()
        if not taken:
            try:
                return await open_method("pw", True, work_dir, screen, sink, source, replay)
            except RuntimeError as error:
                taken = STREAM_TAKEN_ERROR in str(error)  # since it was looked at
                if replay and not taken:
                    raise
        if taken:
            log.warning(STREAM_TAKEN_LINE)
            started = method == "pw" and await open_planes(work_dir, screen, sink, source, replay, again)
            if replay and not started:
                raise RuntimeError(STREAM_TAKEN_LINE)
        else:
            log.warning("PipeWire capture without copies failed to start, falling back to GStreamer")
    return source if started else await open_method("pw", False, work_dir, screen, sink, source)


async def open_planes(work_dir, screen, sink, source, replay, again):
    """open_capture by KMS, whether it started; the screen is as before where it did not."""
    card = display_devices()[0]
    if state.display_left:  # as it is now is not how it is to be put back after this one
        state.display_left = not await restore_after_crash()
    if state.display_left:
        log.warning(DISPLAY_LEFT_LINE)
        return False
    if card in _planes_unreadable:
        log.warning("KMS capture from the planes skipped, as it failed before: %s", _planes_unreadable[card])
        return False
    if replay and state.keeping["method"] != "kms":  # in place of PipeWire, it may take more: HDR
        state.keeping.update(choose_keeping(screen, "kms"))
    try:
        await open_method("kms", True, work_dir, screen, sink, source, replay)
        return True
    except RuntimeError as error:
        told = next((line for line in state.capture_log.tail().splitlines()
                     if any(words in line for words in PLANES_DRIVER_ERRORS)), None)
        if told:
            _planes_unreadable[card] = told
        if again and screen_was_dark(str(error)):
            raise
        await undo_display()
    log.warning("KMS capture without copies failed to start, falling back to %s",
                "PipeWire" if state.chosen_method == "kms" else "GStreamer")
    return False


async def open_method(method, zerocopy, work_dir, screen, sink, source, replay=False):
    """open_capture by this method alone; zerocopy: without copies."""
    fps = state.prefs["fps"]
    # Only an external display: a built-in panel may report HDR output while
    # its buffer holds SDR (HDR_OUTPUT_PROP), so there only HDR games go to PQ.
    output_hdr = external_display() and await read_root_prop(HDR_OUTPUT_PROP) == "1"
    # hdr is "" for SDR, otherwise how the picture becomes SDR: with PipeWire gamescope
    # sends it so already.
    hdr = ""
    app_hdr = await read_root_prop(HDR_APP_PROP) == "1"
    if method != "kms":
        hdr = "gamescope" if app_hdr else ""
    elif output_hdr:
        hdr = "external" if app_hdr else "external_sdr"
    elif app_hdr:
        hdr = hdr_mode()
    state.zerocopy, state.planes = zerocopy, method == "kms"
    state.video_codec = video_codec() if zerocopy else "h264"
    # The replay goes on after viewer.py's window in front of the game has closed.
    if state.planes and hdr_games() == "hdr" and (await game_wants_hdr() if replay else app_hdr):
        state.video_codec = "hdr10"
    size, kbps = limit_size(screen)
    if state.planes:
        # Said before it is done. Composition is not forced here: for a
        # picture it cannot read, zerocopy.py forces it.
        note_display_change(None)
        state.display_changed = True
        # Nothing is changed where neither setting applies (unknown vibrancy
        # label set and no mura correction).
        original = original_color_props(output_hdr)
        # The replay's screen is not to stay changed for the hours it may go on.
        if state.prefs["original_colors"] == "auto" or replay and state.prefs["original_colors"] == "always":
            state.composite_colors = CompositeColors(original)
        elif state.prefs["original_colors"] != "off" and original:
            state.panel_saved = await use_original_colors(original)
            note_display_change(state.panel_saved)
        await asyncio.sleep(COMPOSITE_SETTLE_SEC)
        state.plane_shaders = await plane_shaders(output_hdr)
    # Shown on the card already while the start check runs.
    state.kbps, state.size, state.fps, state.hdr = kbps, size, fps, hdr
    state.video, state.feeder, state.audio, state.mic = await start_capture(
        method, work_dir, sink, source, kbps, size, state.prefs["mic_mono"], hdr, fps)
    state.method, state.mic_recorded, state.sound_missing = method, bool(source), not sink
    return source


async def undo_display():
    """The screen as it was before open_capture."""
    if state.composite_colors:
        state.panel_saved = await state.composite_colors.close()
        state.composite_colors = None
    if state.display_changed:
        state.display_left = not await restore_display(state.panel_saved)
        state.display_changed, state.panel_saved = False, None


def capture_words():
    """How it is recorded, for the log (LOG_RECORDING_RE)."""
    return "{} {}x{} {} fps {} kbps{}{}{}{}{}".format(
        state.method, *state.size, state.fps, state.kbps, "" if state.video_codec == "h264" else f" {state.video_codec}",
        f" {state.hdr}" if state.hdr else "",
        " without copies" if state.zerocopy else "", " from the planes" if state.planes else "",
        f" in place of {state.chosen_method}" if state.method != state.chosen_method else "")


async def save_folder():
    """output_dir(), which is there then; RuntimeError when it cannot be."""
    folder = output_dir()
    if state.prefs.get("output_dir"):
        # Never create a chosen folder: a missing card would put the
        # recording on the internal drive under its mount point. A
        # card or drive game mode did not mount is mounted first.
        # Its mount can outlast a pulled-out drive for a moment.
        if (not os.path.isdir(folder) or drive_gone(folder)) and not await mount_save_folder(folder):
            raise RuntimeError(OUTPUT_MISSING)
    else:
        await default_folder()
    return folder


async def default_folder():
    """OUTPUT_DIR, which is there then; RuntimeError when it cannot be made."""
    # Made by the user, who owns it: root makes nothing in their folders.
    code, output = await run_user(["mkdir", "-p", "--", OUTPUT_DIR])
    if code != 0:
        raise RuntimeError(f"could not make {OUTPUT_DIR}: {output.strip()}")
    return OUTPUT_DIR


# For the first frame of a recording made of the replay (6 to 26 ms, 2026-12-27), and for
# its end once its drive is gone. Otherwise the files take what is still to be written,
# up to zerocopy.py's MUX_QUEUE_BYTES; those of a recording by itself too (stop_capture).
ATTACH_SEC = 3
DETACH_GONE_SEC = 5
DETACH_SEC = 10 + 64
ATTACHED_LINE = "the replay goes on, with a recording made of it"


async def attachable(method, screen):
    """Whether a recording by method can be made of the replay's capture: it is as the recording's
    own would be, and not about to begin anew (replay_over)."""
    keeping = state.keeping
    if (replay_state() != "on" or method != state.chosen_method or state.video.returncode is not None
            or slept_while_recording() or keeping.get("anew") or keeping["settings"] != replay_settings()
            or state.audio_log.ended or state.mic_log.ended
            or recording_size(screen, state.prefs["max_height"]) != state.size
            or state.sound_missing and await default_sink()):  # there is one now
        return False
    return not (await hdr_has_come() or state.forget_before is not None and await hdr_has_gone())


async def attach_recording(work_dir):
    """Have the replay's capture make a recording in work_dir as well, whether it does.
    RuntimeError for what its files met: a new capture's would meet the same."""
    capture_log, video, colors = state.capture_log, state.video, state.composite_colors
    state.attached = True
    try:
        if colors and state.prefs["original_colors"] == "always":
            colors.throughout(True)
            await colors.task
        try:
            await ask_zerocopy(video, record=work_dir)
        except ConnectionError:
            return False
        limit = time.monotonic() + ATTACH_SEC
        while time.monotonic() < limit and video.returncode is None:
            told = capture_log.recordings.get(work_dir, {})
            if told.get("error"):
                raise RuntimeError(told["error"])
            if "start" in told:
                state.started_at = time.monotonic() - max(time.time() - told["start"], 0)
                return True
            await asyncio.sleep(0.01)
        return False
    finally:
        if not state.started_at:
            state.attached = False
            with contextlib.suppress(ConnectionError):
                await ask_zerocopy(video, record=None)  # or the replay of the game alone goes on with all of the screen
            capture_log.recordings.pop(work_dir, None)
            if colors:
                colors.throughout(False)


async def detach_recording(work_dir):
    """End the recording made of the replay's capture, which goes on: what became of it
    (ProcessLog.recordings), once its files are whole or nothing more comes of them."""
    capture_log, video = state.capture_log, state.video
    try:
        await ask_zerocopy(video, record=None)
    except ConnectionError:
        pass
    tell_ended()  # the stop sound comes after its end
    if state.composite_colors:
        state.composite_colors.throughout(False)
    limit = time.monotonic() + DETACH_SEC
    while not capture_log.recordings.get(work_dir, {}).get("ended") and time.monotonic() < limit:
        if video.returncode is not None:
            await capture_log.drained()
            break
        if drive_gone(work_dir):
            limit = min(limit, time.monotonic() + DETACH_GONE_SEC)
        await asyncio.sleep(0.02)
    told = capture_log.recordings.pop(work_dir, {})
    if not told.get("ended") and video.returncode is None:
        log.warning("the recording's files were not ended")
        state.keeping["anew"] = True
    return told


async def start_recording():
    async with state.lock:
        if state.status != "idle":
            return
        state.status = "starting"
        state.started_at = 0.0
        state.error = ""
        state.error_detail = ""
        publish()
        method = state.prefs["method"]
        work_dir = ""
        # The folder the capture folder goes in, once it is known to be there.
        parent = ""
        try:
            screen = await display_size()
            attached = await attachable(method, screen)
            if not attached:
                await end_replay()  # it goes on once this is saved (keep_replay)
            parent = target = await save_folder()
            work_dir = os.path.join(target, time.strftime(".rec-%Y%m%d-%H%M%S"))
            # Not -p: one already there (or a link in its place) is not used.
            code, output = await run_user(["mkdir", "--", work_dir])
            if code != 0:
                failed, work_dir = work_dir, ""
                raise RuntimeError(f"could not make {failed}: {output.strip()}")
            if on_removable(work_dir):
                # The folder itself first: without it nothing is found again.
                await asyncio.to_thread(sync_capture, work_dir)
            if attached and not await attach_recording(work_dir):
                log.warning("the replay's capture does not record, a new one does")
                attached = False
                await end_replay()
            if not attached:
                await open_capture(method, work_dir, screen)
        except Exception as error:
            log.exception("start failed")
            # A card or USB drive pulled out between the check above and the
            # capture's first files: its mount goes, and the capture folder with
            # it. Told as the missing drive it is, not as the file error it gave.
            pulled = bool(parent) and on_removable(parent) and drive_gone(parent)
            if state.keeping is None:  # else the replay goes on
                await undo_display()
            if work_dir:
                await asyncio.to_thread(remove_capture, work_dir)
            if str(error) == OUTPUT_MISSING or pulled:
                fail("output_missing", output_dir())
            else:
                fail("start_failed", str(error))
            state.status = "idle"
            publish()
            return
        state.mic_mode, state.work_dir = state.prefs["mic_mode"], work_dir
        state.write_through = on_removable(work_dir)
        if attached:
            log.info(ATTACHED_LINE)
        if not attached and (state.method == "kms" or capture_started()):  # zerocopy.Recorded writes its own
            await asyncio.to_thread(write_starts, work_dir)
        state.status = "recording"
        state.monitor = asyncio.create_task(monitor_capture())
        state.sleep_watch = asyncio.create_task(watch_sleep())
        publish()
        if mic_lacks():
            if attached:  # one may have come since the replay looked for it
                await switch_mic(True, mic_lacks)  # tells if none has
            else:
                fail("mic_missing")
        log.info("recording: %s", capture_words())
        await note_fallback()


# A capture on a card or USB drive is written through this often. The kernel
# keeps writes for up to 30 s (vm.dirty_expire_centisecs) before they reach the
# drive: a 10 s recording pulled out left not even its folder on an exFAT
# stick. Measured on one (2026-12-06): 65-74 ms per 7.5 MB, in a thread, with
# writes stalled at most 0.4 ms meanwhile.
SYNC_EVERY_SEC = 5


def on_removable(folder):
    """Whether folder is on a card or USB drive (mounted under /run/media)."""
    return os.path.realpath(folder).startswith(MEDIA_ROOTS)


def sync_capture(work_dir):
    """Write a capture folder's files, the folder and its parent through to the
    drive, so a pulled drive loses only what came after. As the user (sync
    with files fsyncs each): root opens nothing in the capture folder."""
    try:
        names = os.listdir(work_dir)
    except OSError:
        return
    paths = [os.path.join(work_dir, name) for name in sorted(names)] + [work_dir, os.path.dirname(work_dir)]
    code, output = run_user_sync(["sync", "--", *paths], timeout=60)
    if code != 0:
        log.debug("sync of %s: %s", work_dir, output.strip())


# How long a stopped sound process waits to be told of, for a drive pulled out.
SOUND_STOP_GRACE_SEC = 0.5
# More than this asleep ends a recording: the two clocks are read one after the other.
SLEPT_SEC = 1


def slept_while_recording():
    return time_asleep() - state.slept_before > SLEPT_SEC


# logind tells of a sleep before it comes (PrepareForSleep) and waits for the delay
# locks taken before, up to InhibitDelayMaxSec (5 s on Deck): the recording is stopped
# and saved then, ending where the sleep begins. A save that takes longer goes on after
# it. One not told of (the watch did not start) is found after it, as before.
SLEEP_SIGNAL_RE = re.compile(r"\.PrepareForSleep \(true,?\)")


def sleep_watch_cmds():
    """(what tells of a coming sleep, what holds it off), both as the user."""
    return (["gdbus", "monitor", "--system", "--dest", "org.freedesktop.login1",
             "--object-path", "/org/freedesktop/login1"],
            ["systemd-inhibit", "--what=sleep", "--mode=delay", "--who=Screen Recorder",
             "--why=Saving the recording", "cat"])


async def watch_sleep():
    """From the start of a recording until it is saved (finish_recording ends this)."""
    listen = hold = None
    try:
        listen_cmd, hold_cmd = sleep_watch_cmds()
        # Neither may outlive the plugin, however it ends (killed, out of memory), for
        # a hold left behind would delay every sleep until a reboot. The listener is
        # killed as this thread ends: the event loop's, the plugin's main thread. Set
        # as the user, for a change of user clears it.
        listen = await asyncio.create_subprocess_exec(
            *as_user(["setpriv", "--pdeathsig", "KILL", *listen_cmd]), env=clean_env(),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        # Listening first: a hold with no one to hear the sleep would only delay it.
        # The hold lasts as long as its stdin, whose other end only this process has
        # (no child is given it): it ends as the plugin does.
        hold = await asyncio.create_subprocess_exec(
            *as_user(hold_cmd), env=clean_env(), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        async for line in listen.stdout:
            if SLEEP_SIGNAL_RE.search(line.decode(errors="replace")):
                log.info("a sleep is coming: saving the recording")
                await finish_recording("slept")
                return
        log.warning("cannot hear of a sleep before it comes: the watch ended")
    except OSError as error:
        log.warning("cannot hear of a sleep before it comes: %s", error)
    finally:
        for process in (hold, listen):
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()


def sound_stopped(process, capture):
    """Whether a sound is no longer recorded: its process ended, or where zerocopy.py
    records it (no process), it said that it did."""
    return process.returncode is not None if process else capture is not None and capture.ended


def mic_switchable():
    """Whether the microphone can be turned on or off as it records: where zerocopy.py
    records it, and until it fails. The replay's as well."""
    recording = state.status == "recording" or replay_state() == "on"
    return (recording and not state.mic_lost
            and state.capture_log is not None and bool(state.capture_log.parts))


def mic_lacks():
    """Whether the microphone is wanted and not recorded."""
    return state.prefs["mic"] and not state.mic_recorded


async def switch_mic(enabled, still=lambda: True):
    """Turn it on or off in the recording, or the replay, which keeps what it has; whether
    that was asked of zerocopy.py. A recording's file begins where it is first turned on,
    which monitor_capture notes (write_starts). still: whether that is wanted once the
    device is found, for what does not wait its turn as set_mic does (mic_lock)."""
    source = await default_source() if enabled else ""
    if not mic_switchable() or not still():  # it may have ended meanwhile
        return False
    if enabled and not source:
        fail("mic_missing")
        return False
    try:
        # The replay names it alone: it goes in each clip's folder, and the recording's.
        folder = "" if state.keeping else state.work_dir
        await ask_zerocopy(state.video, mic=mic_to(folder, source) if enabled else None)
    except ConnectionError:
        return False
    state.mic_recorded = enabled
    log.info("microphone turned %s", "on" if enabled else "off")
    return True


async def monitor_capture():
    """Save what exists if the capture dies, for example when gamescope restarts.

    A sound that stops (sound_stopped) does not end the recording, but is reported. A
    sleep ends it: the video's clock stands still meanwhile, the sound's does not.
    """
    ticks = 0
    while state.status == "recording":
        await asyncio.sleep(1)
        if state.status != "recording":
            return
        ticks += 1
        if (state.write_through and ticks % SYNC_EVERY_SEC == 0
                and (state.sync_task is None or state.sync_task.done())):
            # In a thread, not awaited: a slow drive must not hold up the watch.
            state.sync_task = asyncio.create_task(asyncio.to_thread(sync_capture, state.work_dir))
        if state.work_dir and not state.attached and starts_changed():
            # PipeWire's first picture came only now, or a microphone was turned on. For
            # a recovered capture too.
            await asyncio.to_thread(write_starts, state.work_dir)
        await note_fallback()  # zerocopy.py may go over to the composited screen
        # The save folder's card or drive was pulled out: nothing more can be
        # written, and nothing can be saved until it is back.
        if state.work_dir and drive_gone(state.work_dir):
            await finish_recording("drive_removed")
            return
        if slept_while_recording():
            await finish_recording("slept")
            return
        audio_stopped = sound_stopped(state.audio, state.audio_log) and not state.audio_lost
        mic_stopped = sound_stopped(state.mic, state.mic_log) and not state.mic_lost
        if audio_stopped or mic_stopped:
            # A pulled-out drive ends the sound first, its device going a moment
            # later (34 ms on Deck): look again before telling of the sound.
            await asyncio.sleep(SOUND_STOP_GRACE_SEC)
            if state.status != "recording":
                return
            if state.work_dir and drive_gone(state.work_dir):
                await finish_recording("drive_removed")
                return
            if audio_stopped:
                state.audio_lost = True
                log.warning("sound stopped: %s", state.audio_log.tail() if state.audio_log else "")
                fail("audio_stopped")
            if mic_stopped:
                state.mic_lost, state.mic_recorded = True, False
                log.warning("microphone stopped: %s", state.mic_log.tail() if state.mic_log else "")
                fail("mic_stopped")
        if state.attached and state.capture_log.recordings.get(state.work_dir, {}).get("ending"):
            # Its files met something, which ends it alone; as for the sound, was it the drive?
            await asyncio.sleep(SOUND_STOP_GRACE_SEC)
            await finish_recording("drive_removed" if drive_gone(state.work_dir) else "capture_stopped")
            return
        feeder_gone = state.feeder is not None and state.feeder.returncode is not None
        over = not state.attached and state.capture_log is not None and state.capture_log.over
        if state.video is not None and (state.video.returncode is not None or feeder_gone or over):
            await finish_recording("capture_stopped")
            return


async def stop_capture():
    if state.feeder is not None:
        # gst first: EOS ends the stream and ffmpeg then sees end of input.
        await stop_process(state.feeder)
        await wait_or_kill(state.video)
    else:
        # zerocopy.py ends the files as those of a recording made of the replay (DETACH_SEC).
        behind = state.zerocopy and state.work_dir and not drive_gone(state.work_dir)
        await stop_process(state.video, limit=DETACH_SEC if behind else None)
    await stop_process(state.audio)
    await stop_process(state.mic)


async def close_capture(capture_log, stopped=lambda: None):
    """End the capture and put the screen back; stopped is called in between. What it was
    stays in state until reset_capture, its last words in capture_log."""
    try:
        await stop_capture()
        stopped()
    finally:
        await undo_display()
        await capture_log.drained()


def tell_ended():
    # Told now, not with "saving": the stop sound must not be recorded.
    state.ended += 1
    publish()


async def finish_recording(error=""):
    async with state.finish_lock:
        async with state.lock:
            if state.status != "recording":
                return
            state.status = "saving"
            publish()
            if not state.attached:
                await finish_captured(error)
        if state.attached:
            # Without state.lock: the replay goes on, and may need it.
            await finish_attached(error)
        if state.sleep_watch is not None and state.sleep_watch is not asyncio.current_task():
            state.sleep_watch.cancel()  # saved: a sleep may come
        state.reset_recording()
        refresh_latest()
        state.status = "idle"
        publish()


def how_it_ended(error):
    """error, or that a sleep ended it: by it, or by hand before monitor_capture looked."""
    return "slept" if error in ("", "capture_stopped") and slept_while_recording() else error


def log_frames(frames, took):
    # Frames written, at a steady rate: how long the video is.
    log.info("wrote %d frames in %.1f s (%.1f fps)", frames, took, frames / took if took > 0 else 0)


async def finish_captured(error):
    """End the recording's own capture and save it."""
    capture_log = state.capture_log or ProcessLog()
    slept, error = slept_while_recording(), how_it_ended(error)
    await close_capture(capture_log, tell_ended)
    detail = capture_log.last_line() if error and error != "slept" else ""
    if error:
        log.warning("capture ended (%s):\n%s", error, capture_log.tail())
    if capture_log.frames is not None and state.started_at:
        log_frames(capture_log.frames, time.monotonic() - state.started_at)
    length = capture_log.frames / state.fps if slept and capture_log.frames else None
    await save_recording(error, detail, length, state.method)
    await note_fallback(ended=True)
    state.reset_capture()


async def finish_attached(error):
    """End the recording made of the replay's capture and save it. The capture is the
    replay's alone again before that, and may end or begin anew meanwhile."""
    capture_log, method, fps, error = state.capture_log, state.method, state.fps, how_it_ended(error)
    took = time.monotonic() - state.started_at
    told = await detach_recording(state.work_dir)
    frames, detail = told.get("frames", 0), told.get("error", "")
    if frames and detail and not error:
        error = "capture_stopped"
    if error and error != "slept":
        detail = detail or capture_log.last_line()
        log.warning("the recording ended (%s): %s", error, detail)
    if frames:
        log_frames(frames, took)
    await note_fallback(ended=True)
    state.attached = False
    state.replay_wake.set()
    await save_recording(error, detail if error != "slept" else "", frames / fps if frames else None, method, starts=False)


async def save_recording(error, detail, length, method, starts=True):
    """Make the recording's file of what its capture wrote, and tell of error, why it
    ended, if it did by itself. length, method: mux_recording's. starts: STARTS_FILE is
    written here, not by the replay's capture."""
    work_dir = state.work_dir
    if error == "drive_removed" or (error and drive_gone(work_dir)):
        # What was written stays on the drive, saved when it is back
        # (notice_save_folder_back, recover_leftovers).
        state.output_present = False
        fail("drive_removed", work_dir)
        return
    try:
        if starts and starts_changed():
            await asyncio.to_thread(write_starts, work_dir)
        output = await mux_recording(work_dir, method, state.mic_mode, length=length)
        state.last_file = output
        state.finished += 1
        log.info("saved %s", output)
        folder = os.path.dirname(work_dir)
        if error == "capture_stopped" and FAT_FULL in detail and os.path.dirname(output) != folder:
            fail("file_limit", os.path.dirname(output))
        elif error in ("", "slept") and tell_elsewhere(output, folder, "saved_elsewhere"):
            pass  # where it is, also of one that a sleep ended, which is no surprise
        elif error:
            elsewhere = os.path.dirname(output) if os.path.dirname(output) != folder else ""
            fail(error, ", ".join(filter(None, (detail, elsewhere))))
        elif not starts:
            publish()  # now, while last_file is its own: the replay's clips are saved meanwhile
    except Exception as mux_error:
        log.exception("save failed")
        fail_save(mux_error, work_dir)


def fail_save(error, work_dir, into=None):
    """Tell that a capture could not be saved (into: mux_recording's); returns the
    error's code. With its drive pulled out meanwhile, it is saved once that is back,
    as one pulled out while recording (notice_save_folder_back)."""
    if drive_gone(into or work_dir):
        state.output_present = False
        fail("drive_removed", work_dir)
        return "drive_removed"
    fail("save_failed", f"{error} ({work_dir})")
    return "save_failed"


# What ffmpeg says for a packet its decoder refuses (8.x, and older versions).
DECODE_ERROR_RE = re.compile(r"Error (submitting packet to decoder|while decoding stream)")


def save_timeout(*paths):
    """Seconds each step of saving these files may take: a long capture on a slow
    card needs more than SAVE_TIMEOUT_SEC."""
    size = 0
    for path in paths:
        try:
            size += os.lstat(path).st_size
        except OSError:
            pass
    return SAVE_TIMEOUT_SEC + size / SAVE_MIN_BYTES_PER_SEC


async def audio_broken(path):
    """True when the decoder refuses some of an audio file's packets. Reads the
    whole file, which takes a moment, so only for recovered captures."""
    command = ffmpeg_base() + ["-i", path, "-map", "0:a", "-f", "null", "-"]
    _, output = await run_user(command, timeout=save_timeout(path))
    return bool(DECODE_ERROR_RE.search(output))


# One value by itself: as csv it has a comma after it in an HDR10 file, whose mastering data
# is another section.
PROBE_VALUE = "default=nokey=1:noprint_wrappers=1"


async def video_start(path, timeout=10):
    """When a video's first frame is, in seconds (0 when ffprobe cannot tell)."""
    code, output = await run_user(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                   "-show_entries", "stream=start_time", "-of", PROBE_VALUE, path], timeout)
    try:
        return max(float(output.strip().splitlines()[0]), 0.0) if code == 0 else 0.0
    except (IndexError, ValueError):
        return 0.0


async def is_hevc(path, timeout=10):
    """Whether a captured video is HEVC: asked of the file, as one recovered was recorded
    under settings no longer known."""
    code, output = await run_user(["ffprobe", "-v", "error", "-select_streams", "v:0",
                                   "-show_entries", "stream=codec_name", "-of", PROBE_VALUE, path], timeout)
    return code == 0 and output.strip().splitlines()[-1:] == ["hevc"]


async def video_length(path, timeout=10):
    """A captured video's length in seconds, from its first frame to its last one's
    end; None when ffprobe cannot tell. A capture cut short (a crash, a drive pulled
    out) does not say, and its packets are read through."""
    # quiet: what it says of a file cut short would be in the middle of the JSON.
    probe = ["ffprobe", "-v", "quiet", "-select_streams", "v:0", "-of", "json", "-show_entries"]
    try:
        code, output = await run_user([*probe, "stream=start_time:stream_tags=DURATION", path], timeout)
        stream = json.loads(output)["streams"][0]
        if "DURATION" in stream.get("tags", {}):
            hours, minutes, seconds = stream["tags"]["DURATION"].split(":")
            length = int(hours) * 3600 + int(minutes) * 60 + float(seconds) - float(stream.get("start_time", 0))
        else:
            code, output = await run_user([*probe, "packet=pts_time,duration_time", path], timeout)
            times = [(float(packet["pts_time"]), float(packet.get("duration_time", 0)))
                     for packet in json.loads(output)["packets"] if "pts_time" in packet]
            length = max(at + lasts for at, lasts in times) - min(times)[0]
    except (KeyError, IndexError, ValueError, TypeError):
        log.warning("the captured video's length is not known: %s", output.strip()[-200:])
        return None
    return length if length > 0 else None


def capture_started():
    """Whether the video capture has said when it started (write_starts). KMS has
    once recording; PipeWire without copies may wait for a first picture, and the
    GStreamer one never says."""
    return state.capture_log is not None and state.capture_log.start is not None


def capture_starts():
    """The real time each capture's input started at, as far as said."""
    logs = {"video": state.capture_log, "audio": state.audio_log, "mic": state.mic_log}
    return {name: capture.start for name, capture in logs.items() if capture and capture.start is not None}


def starts_changed():
    return capture_started() and capture_starts() != state.starts_written


def write_starts(work_dir):
    """STARTS_FILE: capture_starts."""
    starts = state.starts_written = capture_starts()
    if "video" not in starts:
        log.warning("no start time from the video capture, sound lined up by the file starts")
        return
    write_user_file(os.path.join(work_dir, STARTS_FILE), json.dumps(starts))


def read_starts(work_dir):
    try:
        starts = json.loads(read_user_file(os.path.join(work_dir, STARTS_FILE)))
    except (OSError, ValueError):
        return {}
    if not isinstance(starts, dict):
        return {}
    return {name: value for name, value in starts.items() if isinstance(value, (int, float))}


def track_offset(video_from, video_real, sound_real, kms):
    """Seconds from a sound file's start to the video's first frame (mux_cmd).
    video_from: the video file's start (after its input started, by the frames that
    ffmpeg's KMS capture dropped up to 1.2.0); video_real and sound_real: when
    their inputs started, in the real time (STARTS_FILE), None when not known.
    Without them, KMS video takes the sound to start with its input (as before
    0.12.2), and other video (PipeWire through GStreamer) with its first frame,
    though that sound starts about 45 ms later (2026-12-13)."""
    if video_real is not None and sound_real is not None:
        return video_real + video_from - sound_real
    return video_from if kms else 0.0


# A recording while it is made, in its capture folder.
SAVE_PART = "saved.mp4"


async def mux_recording(work_dir, method, mic_mode="mix", stamp=None, repair=False, length=None, into=None, suffix=""):
    """repair: for a recovered capture, encode the audio again (mux_cmd) when
    some of it is broken; copied as it is otherwise. length: as mux_cmd's, by
    default the captured video's. into: the recording's folder, by default the
    one work_dir is in, so that a recovered capture stays where it was recorded.
    suffix: after the method in the recording's name. Returns the recording's path: in
    OUTPUT_DIR instead when that folder is on FAT32 and the file too large for it."""
    video = os.path.join(work_dir, "video.mkv")
    audio = os.path.join(work_dir, "audio.mka")
    mic = os.path.join(work_dir, "mic.mka")
    if not file_has_data(video):
        raise RuntimeError("no video was captured")
    mark = file_mark(video)
    source = os.path.dirname(work_dir)
    # Looked at once, for all that follows: one that cannot be read now is not left out as
    # one never recorded is, its capture deleted then.
    with_audio = audio if file_has_data(audio) else None
    with_mic = mic if file_has_data(mic) else None
    captured = sum(os.lstat(path).st_size for path in (video, with_audio, with_mic) if path)
    if into is None and captured > FAT_CAPTURE_LIMIT and on_fat(source):
        if ssd_room() < captured + REPLAY_SSD_SPARE // 2:
            raise RuntimeError("No space left on device: saving it on the internal drive needs "
                               f"{(captured + REPLAY_SSD_SPARE // 2) / 10 ** 9:.1f} GB free")
        into = await default_folder()
    given, stamp = stamp, stamp or time.strftime("%Y%m%d-%H%M%S")
    name = f"Recording_{stamp}_{method}{suffix}.mp4"
    if not given and os.path.lexists(os.path.join(into or source, name)):
        # The one before it was saved within the same second: made of the replay, they start at once.
        await asyncio.sleep(1)
        return await mux_recording(work_dir, method, mic_mode, None, repair, length, into, suffix)
    full_range = os.path.exists(os.path.join(work_dir, FULL_RANGE_MARK))
    if repair:
        broken = [path for path in (with_audio, with_mic) if path and await audio_broken(path)]
        repair = bool(broken)
        if broken:
            log.info("broken audio, encoding it again: %s", ", ".join(broken))
    timeout = save_timeout(*filter(None, (video, with_audio, with_mic)))
    offsets = (0.0, 0.0)
    starts = read_starts(work_dir)
    if (method == "kms" or "video" in starts) and (with_audio or with_mic):
        video_from = await video_start(video, timeout)
        offsets = tuple(track_offset(video_from, starts.get("video"), starts.get(name), method == "kms")
                        for name in ("audio", "mic"))
        log.info("sound lined up with the video: %s (%s)", ", ".join(f"{offset:+.3f} s" for offset in offsets),
                 "start times" if "video" in starts else "file starts")
    if length is None and (with_audio or with_mic):
        length = await video_length(video, timeout)
    # Made in the capture folder: cut short (a full drive, one pulled out), it is not
    # left among the recordings, where it would not play.
    part = os.path.join(work_dir, SAVE_PART)
    if into and captured > FAT_CAPTURE_LIMIT and on_fat(source) and not same_device(work_dir, into):
        part = await part_file(os.path.join(into, name))  # it would not fit beside the capture either
    made = [part]
    command = mux_cmd(video, with_audio, part, with_mic, mic_mode, full_range, repair, offsets, length,
                      hevc=not full_range and await is_hevc(video, timeout))
    try:
        await save_step(command, timeout, "ffmpeg")
        if into and os.lstat(part).st_size > FAT_FILE_LIMIT and on_fat(into):
            # Each try would fail 4 GB on; the default folder is on the internal drive.
            into = await default_folder()
        folder = into or source
        removable, from_removable = on_removable(folder), on_removable(source)
        if into and not same_device(part, into):
            # Copied over under a hidden name first, as mv would write the recording itself.
            part = await part_file(os.path.join(into, name))
            made.append(part)
            await save_step(["dd", f"if={made[0]}", f"of={part}", f"bs={COPY_BLOCK}", "status=none"], timeout, "dd")
        if removable:
            # On the drive itself before its capture is deleted and it is told as saved:
            # pulled out 9 s after, a USB stick had none of it (2026-12-15).
            await save_step(["sync", "--", part], timeout, "sync")
        output = made[-1] = await put_in_place(part, folder, name, timeout)
        if removable:
            await save_step(["sync", "--", folder], timeout, "sync")
    except Exception:
        # The capture is left, to save again; what was made of it takes its room.
        await asyncio.to_thread(remove_user_paths, made)
        raise
    finally:
        state.parts.discard(f".{name}.part")
    if not await asyncio.to_thread(remove_capture, work_dir):
        state.saved[work_dir] = mark  # not to be saved again (is_saved)
    if from_removable:
        # Else a drive pulled out soon has the capture again, saved a second time.
        await run_user(["sync", "--", source], timeout=timeout)
    return output


PLACE_TRIES = 3


async def put_in_place(part, folder, name, timeout):
    """Move part into folder as name, or name with a number where there is one already, as
    after the clock was set back: its path then. Nothing is written over, nor what comes
    there meanwhile."""
    for _ in range(PLACE_TRIES):
        output = os.path.join(folder, transfer_name(folder, name))
        await save_step(["mv", "-n", "-T", "--", part, output], timeout, "mv")
        if not os.path.lexists(part):  # mv says nothing of one it left
            return output
    raise FileExistsError(f"{output} is there already")


# What ffmpeg says where a capture cannot be read on, as from a failing card: it ends the
# recording there, as if that was all, and exits with 0 (9.0). Of a capture cut short,
# as by a crash, it says "File ended prematurely".
READ_ERROR_RE = re.compile(r"\bRead error\b|Input/output error")


async def save_step(command, timeout, name):
    """Run one command of saving a capture as the user; RuntimeError when it fails. It is
    killed as the plugin ends, however it does: Decky kills the plugin 5 s after asking it
    to end, and a command left running would write into the file recover_leftovers makes
    next. Inside as_user, as setting the user clears the request."""
    code, message = await run_user(["setpriv", "--pdeathsig", "KILL", *command], timeout=timeout)
    if code != 0:
        raise RuntimeError(message.strip()[-200:] or f"{name} exited with {code}")
    if name == "ffmpeg" and READ_ERROR_RE.search(message):
        raise RuntimeError(f"the capture could not be read to its end: {message.strip()[-200:]}")


async def recover_leftovers():
    """Save capture folders left by a crash, so the recording is not lost, and clear away
    the copies it left unfinished."""
    await remove_old_parts()
    # The default folder too, in case the save folder changed since the crash. The
    # replay's clips wait in REPLAY_DIR for the save folder.
    folders = list(dict.fromkeys((output_dir(), OUTPUT_DIR, REPLAY_DIR)))
    found = []
    for folder in folders:
        try:
            found += [(name, folder) for name in captures_in(folder)]
        except OSError:
            continue
    # Taken now, one still being written would be cut short, and the rest of it deleted.
    unfinished = [os.path.join(folder, name) for name, folder in found if being_written(os.path.join(folder, name))]
    found = [(name, folder) for name, folder in found if os.path.join(folder, name) not in unfinished]
    # Those of a plugin that was killed; not the clips and the recording being made now.
    unfinished = [work_dir for work_dir in unfinished if work_dir not in state.replay_saves
                  and (state.status == "idle" or os.path.dirname(work_dir) == REPLAY_DIR)]
    if unfinished and state.clips_awaited is None:
        log.info("waiting for what is still being written: %s", ", ".join(unfinished))
        state.clips_awaited = asyncio.create_task(recover_when_written(unfinished))
    if not found:
        return
    async with state.finish_lock, state.lock:
        if state.status != "idle":
            return
        state.status = "saving"
        publish()
        try:
            for name, folder in found:
                work_dir = os.path.join(folder, name)
                into = None
                if folder == REPLAY_DIR and (work_dir in state.replay_saves or save_folder_gone()):
                    continue
                if is_saved(work_dir):
                    continue
                try:
                    if not file_has_data(os.path.join(work_dir, "video.mkv")):
                        # Empty, not only so because its drive was pulled out meanwhile.
                        if not drive_gone(folder) and only_captures(work_dir):
                            await asyncio.to_thread(remove_capture, work_dir)
                        continue
                    if folder == REPLAY_DIR:
                        into = await save_folder()
                    state.last_file = await mux_recording(
                        work_dir, "recovered", state.prefs["mic_mode"], name[len(".rec-"):], repair=True, into=into)
                    state.finished += 1
                    state.recover_failed.discard(work_dir)
                    log.info("recovered %s", state.last_file)
                    tell_elsewhere(state.last_file, into or folder, "replay_elsewhere" if into else "saved_elsewhere")
                except Exception as error:
                    log.exception("could not recover %s", work_dir)
                    if fail_save(error, work_dir, into) == "save_failed":
                        state.recover_failed.add(work_dir)
        finally:
            refresh_latest()
            state.status = "idle"
            publish()


async def ensure_save_folder(asked=True):
    """True when the save folder is there. A card or USB drive the folder is on
    is mounted first when game mode left it unmounted (exFAT, say), and what a
    capture left there starts being saved. Not waited for: a long capture on a
    slow drive takes minutes; the list shows it as being recovered meanwhile
    (leftover_captures). Not asked for, a drive the user removed is left so."""
    folder = output_dir()
    if os.path.isdir(folder) and not drive_gone(folder):
        return True
    if not asked and await save_drive_removed(folder):
        return False
    if not folder.startswith(MEDIA_ROOTS) or not await mount_save_folder(folder):
        return False
    if state.status == "idle":
        state.output_present = True
        asyncio.create_task(recover_leftovers())
    return True


# The folders start_recording and begin_clip make for their captures. Another of the user's
# may begin as they do.
LEFTOVER_NAME_RE = re.compile(r"\.rec-\d{8}-\d{6}(?:_replay)?", re.ASCII)


def captures_in(folder):
    """The names of the capture folders in folder, in order; not of links to one. OSError
    where folder cannot be read."""
    return sorted(name for name in os.listdir(folder) if LEFTOVER_NAME_RE.fullmatch(name)
                  and os.path.isdir(os.path.join(folder, name)) and not os.path.islink(os.path.join(folder, name)))


CAPTURE_FILES = {"video.mkv", "audio.mka", "mic.mka", FULL_RANGE_MARK, STARTS_FILE, SAVE_PART}
STARTS_PART_RE = re.compile(re.escape(f".{STARTS_FILE}.") + "[A-Za-z0-9]{6}")  # half written (USER_WRITE_SCRIPT)


def only_captures(work_dir):
    """Whether nothing is in a capture folder but what the plugin puts there, also half
    written (write_user_file): the rest is the user's, though the name is as ours. False
    where the folder is gone, saved by what recorded it before recover_leftovers' turn."""
    try:
        names = os.listdir(work_dir)
    except FileNotFoundError:
        return False
    return all(is_captures(work_dir, name) for name in names)


def is_captures(work_dir, name):
    """Whether this in a capture folder is a file of the capture's; the plugin makes no folder there."""
    path = os.path.join(work_dir, name)
    return ((name in CAPTURE_FILES or STARTS_PART_RE.fullmatch(name))
            and (os.path.islink(path) or not os.path.isdir(path)))


def is_saved(work_dir):
    """Whether this capture is a recording already, and only could not be deleted after: saved
    again it would be there twice, and once more each time the list is read. Another one in a
    folder of that name, as after the clock was set back, is not."""
    return work_dir in state.saved and file_mark(os.path.join(work_dir, "video.mkv")) in (state.saved[work_dir], UNREAD)


def remove_saved():
    """Try again to delete the captures that are recordings already."""
    for work_dir in list(state.saved):
        if not is_saved(work_dir) or remove_capture(work_dir):
            state.saved.pop(work_dir, None)


def remove_capture(work_dir):
    """Delete a capture folder, by the files the plugin puts there: another one in it stays,
    and the folder for that. True when nothing of the capture is left."""
    try:
        names = os.listdir(work_dir)
    except FileNotFoundError:
        return True
    except OSError as error:
        log.warning("could not remove %s: %s", work_dir, error)
        return False
    files = [name for name in names if is_captures(work_dir, name)]
    if len(files) < len(names):
        log.warning("%s is left, for what is not the capture's in it", work_dir)
    folder = [work_dir] if len(files) == len(names) else []
    return remove_user_paths([os.path.join(work_dir, name) for name in files] + folder, empty=True)


def leftover_captures():
    """Captures in the save folder still to be saved (recover_leftovers), and the
    replay's clips that are to go there, for the list, as the recordings they will
    become; not those being made now. Each is "recovering", "waiting" (recovery runs
    only while idle, and with the save folder there) or "failed" (it could not be
    saved; the list offers to delete it)."""
    names = []
    for folder in (output_dir(), REPLAY_DIR):
        try:
            names += [(name, folder) for name in captures_in(folder)]
        except OSError:
            continue
    found = []
    for name, folder in sorted(names, reverse=True):
        work_dir = os.path.join(folder, name)
        if (work_dir == state.work_dir or work_dir in state.replay_saves or is_saved(work_dir)
                or not may_have_data(os.path.join(work_dir, "video.mkv"))):
            continue
        waits = state.status not in ("idle", "saving") or (folder == REPLAY_DIR and save_folder_gone())
        status = "failed" if work_dir in state.recover_failed else "waiting" if waits else "recovering"
        found.append({"name": f"Recording_{name[len('.rec-'):]}_recovered.mp4", "folder": name, "status": status})
    return found


def delete_leftover(name):
    """Delete a capture the list shows as failed to recover; False otherwise."""
    if not isinstance(name, str) or not LEFTOVER_NAME_RE.fullmatch(name):
        return False
    work_dir = next((path for path in (os.path.join(folder, name) for folder in (output_dir(), REPLAY_DIR))
                     if path in state.recover_failed), "")
    if not os.path.lexists(work_dir):
        return False
    gone = remove_capture(work_dir) or not may_have_data(os.path.join(work_dir, "video.mkv"))
    if not gone:
        return False  # still there, to be tried again
    state.recover_failed.discard(work_dir)
    log.info("deleted the capture that could not be recovered: %s", work_dir)
    return True


def notice_save_folder_back():
    """While idle: when the save folder comes back (its drive plugged in again
    after it was pulled out, or after a start without it), save what a capture
    left there. What it holds is looked up again as it comes or goes. Asked with
    each state the panel reads."""
    if state.status != "idle":
        return
    folder = output_dir()
    present = os.path.isdir(folder) and not drive_gone(folder)
    if present and state.output_present is False:
        log.info("the save folder %s is back; saving what was left there", folder)
        asyncio.create_task(recover_leftovers())
    if present != state.output_present:
        refresh_latest()
    state.output_present = present


# ---- The instant replay: the last seconds, kept by zerocopy.Replay and saved when asked ----

# The longest it can be set to. What that takes is worked out from it (replay_room,
# clip_timeout), and the panel shows what is in REPLAY_SECONDS: half minutes, whole ones
# past 5.
REPLAY_LONGEST_SEC = 20 * 60
REPLAY_SECONDS = tuple(range(30, min(REPLAY_LONGEST_SEC, 300) + 1, 30)) + tuple(range(360, REPLAY_LONGEST_SEC + 1, 60))
REPLAY_STORES = ("memory", "auto", "ssd")
# Where the last seconds are kept on the SSD, and a clip's capture folder is until it is a
# recording: on the internal drive whatever the save folder is, so that a card or USB
# drive is written once (mux_recording), and is not needed until then.
REPLAY_DIR = os.path.join(USER_HOME, ".cache", "decky-screen-recorder", "replay")
REPLAY_FOLDERS = {"memory": "/dev/shm", "ssd": REPLAY_DIR}
# What memory is right for, and the most it is given: the oldest go first above that. A
# heavy game (Cyberpunk 2077) leaves some 3.1 to 3.5 GB of 11.8 (2026-12-15).
REPLAY_MEMORY_GOOD = 256 * 10 ** 6
REPLAY_MEMORY_LIMIT = 512 * 10 ** 6
# With less than this left to others, "auto" keeps on the SSD from then on.
REPLAY_MEMORY_SPARE = 10 ** 9
# The SSD has to have this much besides twice the replay: a clip is written beside it. Of
# a long one, three times the replay and half of this, which is more (replay_room).
REPLAY_SSD_SPARE = 2 * 10 ** 9
# A clip's captures are written there at some 150 MB/s, from memory or the SSD; it is given
# up only when it is far slower (clip_timeout).
CLIP_MIN_BYTES_PER_SEC = 20 * 10 ** 6
CLIP_LOOK_SEC = 1  # between looks at one that a capture left by a killed plugin still writes
REPLAY_SAVES = 2  # the clip being saved, and one more after it
REPLAY_APART_SEC = 1  # a clip begins where the one before it ended: no shorter ones
# What the clip of an achievement has of before it, and after it.
ACHIEVEMENT_BEFORE_SEC = 25
ACHIEVEMENT_AFTER_SEC = 5
# The settings it is recorded with: it begins anew when one changes (replay_over).
REPLAY_SETTINGS = ("method", "video_codec", "quality", "custom_mbps", "fps", "max_height", "audio_codec", "audio_kbps", "mic_mono",
                   "hdr_games", "hdr_peak", "hdr_paper_white", "replay_seconds", "replay_store")
REPLAY_SETTLE_SEC = 1  # for more changes to come
REPLAY_SCREEN_SEC = 2  # for another display's size to be known
# On the SSD beside a recording that goes there too: with less room than this left, it is
# let go of, and again this often.
REPLAY_ROOM_FOR_RECORDING = 10 ** 9
REPLAY_CLEAR_SEC = 10
REPLAY_WAKE_SEC = 3    # for the display to be back after a sleep
# Ended by itself or not started, it is tried again once after this, unless it had
# failed within the time after that already.
REPLAY_RETRY_SEC = 3
REPLAY_STEADY_SEC = 60
# What a capture says when nothing is on the screen, as before and after a sleep.
DARK_SCREEN_ERRORS = ("nothing on the screen", "has had no picture for a second")
# The apps with a window that can be shown, as gamescope lists them: Steam, and a game
# from its first window on, also while Steam's menu is over it.
APPS_PROP = "GAMESCOPE_FOCUSABLE_APPS"
STEAM_APP = 769
# A game that opens another window, or a launcher that gives way to its game, has none
# for a moment: what is kept stays until none has come within this.
GAME_GONE_SEC = 5


def clips_wait():
    """Whether a clip is there that is not a recording yet (write_replay)."""
    try:
        return any(may_have_data(os.path.join(REPLAY_DIR, name, "video.mkv")) or being_written(os.path.join(REPLAY_DIR, name))
                   for name in captures_in(REPLAY_DIR))
    except OSError:
        return False


def being_written(work_dir):
    """Whether zerocopy.py still writes a clip or a recording there: it holds a lock on the
    folder until it has. It also does after the plugin that asked for it was killed, as
    Decky does 5 s after asking it to end."""
    try:
        fd = os.open(work_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)
    return False


async def recover_when_written(work_dirs):
    """recover_leftovers, once these clips and recordings are whole."""
    while any(map(being_written, work_dirs)):
        await asyncio.sleep(CLIP_LOOK_SEC)
    state.clips_awaited = None
    await recover_leftovers()


def replay_need(size, method=None):
    """Bytes the replay takes, at the bit rates set, for a video of this size: of an HDR
    game where those are kept in HDR, as a game may turn it on only later. method: what it
    is kept by, where that is not the one set, as the other took its place (open_planes)."""
    prefs = state.prefs
    method = method or (state.keeping or {}).get("method") or prefs["method"]
    codec = "hdr10" if method == "kms" and hdr_games() == "hdr" else video_codec()
    kbps = bitrate_for(prefs["quality"], size[1], prefs["custom_mbps"], codec) + prefs["audio_kbps"] * (1 + prefs["mic"])
    return prefs["replay_seconds"] * kbps * 125


def replay_places(need, room, available):
    """({store: how it suits a replay of need bytes}, the place "auto" takes), with room
    bytes free on the SSD and available of memory: "good", "caution" (a heavy game may
    be short of memory), "bad" (not all of it fits), or "possible" (the SSD is written to
    all the time, though memory would do)."""
    memory = "good" if need <= REPLAY_MEMORY_GOOD else "caution" if need <= REPLAY_MEMORY_LIMIT else "bad"
    ssd = "bad" if room < replay_room(need) else "possible" if memory == "good" else "good"
    place = "memory" if ssd == "bad" or (memory == "good" and available - need >= REPLAY_MEMORY_SPARE) else "ssd"
    return {"memory": memory, "ssd": ssd, "auto": memory if place == "memory" else "good"}, place


def replay_room(need):
    """Bytes the SSD has to have free for a replay of need bytes to start there. Full, of
    scenes that take half as much again as the bit rate set, it can be saved then, whatever
    its length (clip_room)."""
    return max(need * 2 + REPLAY_SSD_SPARE, need * 3 + REPLAY_SSD_SPARE // 2)


def clip_room(need, limit, share=1, place="memory"):
    """Bytes free on the internal drive that saving a clip takes: its captures and the MP4
    made of them there (write_replay). Kept on the SSD, it is let go of there once its
    captures are written, which leaves the MP4 that room. Of a replay of need bytes kept
    within limit, the clip is share; a scene can take half as much again as the bit rate
    set. What replay_room asks for is enough for it."""
    return round(min(need * share * 1.5, limit) * (1 if place == "ssd" else 2))


def ssd_room():
    try:
        return shutil.disk_usage(USER_HOME).free
    except OSError:
        return 0


def memory_available():
    """Bytes a program could still take, as the kernel estimates them."""
    with open("/proc/meminfo", encoding="ascii") as file:
        return next(int(line.split()[1]) * 1024 for line in file if line.startswith("MemAvailable:"))


def replay_limit(place, need):
    """zerocopy.Replay's limit: a scene can take half as much again as the bit rate set."""
    return REPLAY_MEMORY_LIMIT if place == "memory" else need * 2


def clip_timeout(keeping):
    """Seconds the clips asked for are waited for as the replay ends: as long as writing
    all it may hold can take, as what is not written by then is lost."""
    return STOP_TIMEOUT_SEC + keeping["bytes"] / CLIP_MIN_BYTES_PER_SEC


def replay_settings():
    return [state.prefs[name] for name in REPLAY_SETTINGS] + [state.prefs["original_colors"] == "off"]


def replay_state():
    """"off", "waiting" for a game, "on", "starting" (or about to begin anew), or
    "paused" for a recording. "on" as well while one is made of it (state.attached),
    unless what it keeps then is not to be saved."""
    if not state.replay_wanted:
        return "off"
    if (state.keeping is None or state.attached) and not state.game or game_is_behind() and state.status == "idle":
        return "waiting"
    if state.keeping is None and state.status != "idle":
        return "paused"
    if state.attached and (state.keeping.get("away") or not state.capture_log.keeps):
        return "paused"
    return "on" if state.keeping and state.video is not None else "starting"


def settings_open():
    """Whether what recordings are made with can be changed: not while one is made, nor
    while the replay holds a game's last moments, which a change would clear."""
    return state.status == "idle" and replay_state() not in ("on", "starting")


def replay_view():
    """What the panel shows of it."""
    size = recording_size(state.screen, state.prefs["max_height"])
    need, room = replay_need(size), ssd_room()
    to_save = clip_room(need, REPLAY_MEMORY_LIMIT)
    short = room < to_save
    if state.keeping and state.keeping["place"] == "ssd":
        room += need  # what it takes now
    suits, place = replay_places(need, room, memory_available())
    if state.keeping and state.prefs["replay_store"] == "auto":
        place = state.keeping["place"]
    store = place if state.prefs["replay_store"] == "auto" else state.prefs["replay_store"]
    return {
        "state": replay_state(),
        "behind": state.replay_wanted and game_is_behind(),
        "saving": bool(state.replay_saves),
        "seconds": list(REPLAY_SECONDS),
        "size": list(size),
        "bytes": need,
        "suits": suits,
        "auto_place": place,
        # How much of it memory holds, what the SSD has to have free, and what an hour writes there.
        "memory_seconds": min(state.prefs["replay_seconds"],
                              int(state.prefs["replay_seconds"] * REPLAY_MEMORY_LIMIT / need)),
        "ssd_room": replay_room(need),
        # What saving one from memory needs free, when that is not there; else 0.
        "clip_room": to_save if short else 0,
        # One could be too large for the save folder, and go to the internal drive (mux_recording).
        "fat32": clip_room(need, replay_limit(store, need), place="ssd") > FAT_FILE_LIMIT and on_fat(output_dir()),
        "ssd_hour": need * 3600 // state.prefs["replay_seconds"],
    }


def choose_keeping(screen, method=None):
    """state.keeping for a replay that starts now, by method where that is not the one set."""
    method = method or state.prefs["method"]
    need, store = replay_need(recording_size(screen, state.prefs["max_height"]), method), state.prefs["replay_store"]
    suits, place = replay_places(need, ssd_room(), memory_available())
    if store != "auto":
        place = store
    if place == "ssd" and suits["ssd"] == "bad":
        raise RuntimeError(f"No space left on device: the replay needs {replay_room(need) / 10 ** 9:.1f} GB free")
    return {"seconds": state.prefs["replay_seconds"], "bytes": replay_limit(place, need), "place": place,
            "method": method, "need": need, "since": time.monotonic(), "settings": replay_settings(),
            "external": external_display()}


def screen_was_dark(error):
    return any(words in error for words in DARK_SCREEN_ERRORS)


async def start_replay(dark=False, again=True):
    """Start the replay's capture; None, or why it did not start. Also None where it has
    to wait for a game or a recording. The save folder is not asked for before a clip
    is saved. dark: the screen may be still, which is not worth a line in the log.
    again: as open_capture has it."""
    async with state.lock:
        if not state.replay_wanted or not state.game or state.status != "idle" or game_is_behind():
            return None
        if view_wanted("kms") == "hold" and state.prefs["method"] == "pw" and await stream_taken():
            return None  # KMS is to keep it then, for which the game is behind (game_is_behind)
        state.reset_capture()
        state.forget_before = None  # nothing is kept yet
        try:
            state.screen = await display_size()
            if codecs_wanted():
                await find_video_codecs()  # what it takes room for depends on it
            state.keeping = choose_keeping(state.screen)
            source = await open_capture(state.prefs["method"], "", state.screen, replay=True, again=again)
        except Exception as error:
            if not (dark and screen_was_dark(str(error))):
                log.warning("replay did not start: %s", error)
            await undo_display()
            state.reset_capture()
            return str(error) or type(error).__name__
        log.info("replay: %s, the last %d s in %s", capture_words(), state.keeping["seconds"], state.keeping["place"])
        if state.prefs["mic"] and not source and not state.replay_mic_told:
            state.replay_mic_told = True
            fail("mic_missing")
        publish()
        return None


async def end_replay(error=""):
    """End the replay's capture, if there is one, under state.lock: what it keeps is
    gone, but for the clips asked for, which it writes first."""
    if state.keeping is None:
        return
    capture_log = state.capture_log
    save_achieved()  # as much as there is of it
    if state.replay_asked:
        await asyncio.wait(state.replay_asked, timeout=clip_timeout(state.keeping))
    if save_achieved():  # the clip it was to be in was not asked for (keep_achieved)
        await asyncio.wait(state.replay_asked, timeout=clip_timeout(state.keeping))
    try:
        await close_capture(capture_log)
    finally:
        if error:
            log.warning("replay ended by itself: %s\n%s", error, capture_log.tail())
        else:
            log.info("replay ended")
        state.reset_capture()
        publish()


async def end_if_kept(keeping, error):
    """end_replay for what keep_replay found of the replay it looked after (keeping, None
    while it started one), and error again; "" when that one has been ended meanwhile, as
    for a recording: what it looked like then is no failure. One that a recording is made
    of now ends after that."""
    async with state.lock:
        if keeping is not None and state.keeping is not keeping:
            return ""
        if state.attached:  # meanwhile
            state.keeping["anew"] = True
            return ""
        await end_replay(error)
        return error


async def ask_zerocopy(video, **command):
    """One line for zerocopy.listen; ConnectionError when it is gone."""
    video.stdin.write(json.dumps(command).encode() + b"\n")
    await video.stdin.drain()


async def hdr_has_come():
    """Whether the game is kept in SDR though it is in HDR by now, and that is to be kept:
    games start in SDR and turn it on in a moment."""
    return (state.capture_log.game_hdr and state.video_codec != "hdr10" and hdr_games() == "hdr"
            and await game_wants_hdr())


async def hdr_has_gone():
    """Whether a game that goes on in SDR is kept in HDR."""
    return state.video_codec == "hdr10" and not await game_wants_hdr()


async def forget_game(keeping, video):
    """Let go of what is kept of the game before (state.forget_before)."""
    before, state.forget_before = state.forget_before, None
    asked = save_achieved()
    if asked:
        await asked.wait()  # it takes what it is of first
    log.info("replay: another game goes on, without what was kept of the one before")
    await forget(keeping, video, before)


async def forget(keeping, video, before):
    keeping["since"] = max(keeping["since"], time.monotonic() - max(time.time() - before, 0))
    try:
        await ask_zerocopy(video, forget=before)
    except ConnectionError:
        pass  # it has just ended, found next time


async def spare_memory(keeping, video):
    """Keep it on the SSD from here where little memory is left ("auto")."""
    if (keeping["place"] == "memory" and state.prefs["replay_store"] == "auto"
            and memory_available() < REPLAY_MEMORY_SPARE):
        need = replay_need(state.size)
        if state.keeping is keeping and ssd_room() >= replay_room(need):
            log.info("replay: little memory is left, kept on the SSD from here")
            keeping.update(place="ssd", bytes=replay_limit("ssd", need))
            try:
                await ask_zerocopy(video, keep=REPLAY_FOLDERS["ssd"], bytes=keeping["bytes"])
            except ConnectionError:
                pass  # it has just ended, found next time


async def replay_beside_recording():
    """Look after the replay while a recording is made of its capture, in place of
    replay_over: nothing ends it or begins it anew before the recording has ended
    (monitor_capture), which is when replay_over finds what has changed meanwhile."""
    keeping, video = state.keeping, state.video
    if not state.replay_wanted or not state.game:
        keeping["away"] = True
    elif keeping.pop("away", False):
        state.forget_before = time.time()  # what there is since then is no game's
        publish()
    if state.forget_before is not None and state.game:
        if await hdr_has_gone():
            keeping["anew"] = True
        await forget_game(keeping, video)
    await spare_memory(keeping, video)
    now = time.monotonic()
    if (keeping["place"] == "ssd" and ssd_room() < REPLAY_ROOM_FOR_RECORDING
            and now - keeping.get("cleared", -REPLAY_CLEAR_SEC) >= REPLAY_CLEAR_SEC
            and same_device(state.work_dir, REPLAY_DIR)):
        # The recording is what was asked for: the room is its, as long as there is some.
        if "cleared" not in keeping:
            log.warning("replay: the drive is nearly full, what is kept goes for the recording")
        keeping["cleared"] = now
        await forget(keeping, video, time.time())


async def replay_over():
    """Look after the running replay: None while it goes on, else why it ended, or ""
    when it is only to begin anew, without what was kept."""
    keeping, video, settings = state.keeping, state.video, replay_settings()
    if slept_while_recording():
        # The video's clock stood still meanwhile, the sound's did not.
        await replay_rest(REPLAY_WAKE_SEC)
        return ""
    if video.returncode is not None:
        await state.capture_log.drained()
        return state.capture_log.last_line() or f"the capture ended ({video.returncode})"
    for sound in (state.audio_log, state.mic_log):
        if sound.ended:
            return sound.last_line() or "the sound ended"
    if keeping.get("anew") or keeping.get("away"):
        return ""  # from while a recording was made of it
    if state.forget_before is not None:
        if await hdr_has_gone():
            state.forget_before = None
            log.info("replay: another game goes on, kept in SDR from here")
            return ""
        await forget_game(keeping, video)
    if settings != keeping["settings"]:
        await asyncio.sleep(REPLAY_SETTLE_SEC)
        return "" if settings == replay_settings() else None
    if await hdr_has_come():
        log.info("replay: the game has turned HDR on, kept in HDR from here")
        return ""
    external = await asyncio.to_thread(external_display)
    if external != keeping["external"]:
        # It goes on on another display, in the first one's size: anew if that differs.
        await asyncio.sleep(REPLAY_SCREEN_SEC)
        state.screen = await display_size()
        keeping["external"] = external
        if state.keeping is keeping and recording_size(state.screen, state.prefs["max_height"]) != state.size:
            return ""
    await spare_memory(keeping, video)
    return None


async def replay_rest(seconds=1):
    """Wait, for less when something changes that the replay may have to follow."""
    state.replay_wake.clear()
    try:
        await asyncio.wait_for(state.replay_wake.wait(), seconds)
    except asyncio.TimeoutError:
        pass


async def replay_retry():
    """Wait before the replay is started once more, for less only when it is turned off or the
    game ends: what it failed for may take a moment to pass, as another picture comes in front."""
    until = time.monotonic() + REPLAY_RETRY_SEC
    while state.replay_wanted and state.game and (left := until - time.monotonic()) > 0:
        await replay_rest(left)


def set_game(running):
    if running != state.game:
        log.info("a game is running" if running else "no game is running")
        state.game = running
        state.replay_wake.set()
        publish()


def set_front_game(app):
    if app != state.front_game:
        if state.front_game is not None:
            state.were_in_front[state.front_game] = time.time()
        state.front_game = app
        tell_view()  # with PipeWire it is what to show, while none is known to be on the screen


def set_shown_game(app):
    if app != state.shown_game:
        state.shown_game = app
        state.replay_wake.set()  # it may be waited for
        tell_view(anew=True)


def view_wanted(method):
    """What the replay is to show of the screen: with KMS as zerocopy.View has it. With
    PipeWire (StreamView) the game's number, also while Steam is in front of it; None where
    none is known, as between two games."""
    if not state.prefs["replay_game_only"]:
        return "all"
    if method == "pw":
        return state.shown_game or state.front_game
    return "game" if state.shown_game else "hold"


def tell_view(anew=False):
    """Have the replay's capture show view_wanted, from the start of its process on. At once,
    not with the replay's watch: Steam's picture follows in a moment. anew: a game has come
    in front, maybe of another one."""
    video, method, view = (state.keeping or {}).get("view", (None, None, None))
    wanted = view_wanted(method)
    if video is None or video.returncode is not None or wanted in (None, view) and not (anew and wanted == "game"):
        return
    state.keeping["view"] = video, method, wanted
    video.stdin.write(json.dumps({"view": wanted}).encode() + b"\n")


def game_is_behind():
    """Whether the replay waits for its game to be in front: of the game alone, there is
    nothing to begin with yet."""
    method = "kms" if state.stream_taken else state.prefs["method"]
    return state.game and state.keeping is None and view_wanted(method) in ("hold", None)


def set_games(games):
    """The games there are now. As one goes and others go on, what is kept from before it
    was in front last is let go of: the scenes of the others since then are theirs."""
    left = state.games - games
    if left and games:
        seen = [time.time() if app == state.front_game else state.were_in_front.get(app) for app in left]
        before = max(filter(None, seen), default=None)  # None: it was never shown
        if before is not None:
            state.forget_before = max(before, state.forget_before or 0)
            state.replay_wake.set()
        if state.front_game in left:
            state.front_game = None
        for app in left:
            state.were_in_front.pop(app, None)
    state.games = games
    set_game(bool(games))


def no_games():
    state.front_game = None
    set_shown_game(None)
    state.were_in_front.clear()
    state.games = frozenset()
    set_game(False)


def games_in(line):
    """The games in xprop's line of APPS_PROP, FOCUSED_APP_PROP or SHOWN_APP_PROP."""
    match = ROOT_PROP_RE.search(line)
    games = frozenset(int(app) for app in match.group(1).split(",")) if match else frozenset()
    return games - {0, STEAM_APP, state.viewer_app}


async def read_games(lines):
    """set_games from xprop's lines, one at each change; that none is left counts only
    after GAME_GONE_SEC, and another one that comes until then takes its place."""
    gone = None
    try:
        async for line in lines:
            line = line.decode(errors="replace")
            games = games_in(line)
            if line.startswith(SHOWN_APP_PROP):  # before the other, whose name it begins with
                set_shown_game(next(iter(games), None))
                continue
            if line.startswith(FOCUSED_APP_PROP):
                for app in games:
                    set_front_game(app)
                continue
            if games:
                if gone is not None:
                    gone.cancel()
                    gone = None
                set_games(games)
            elif state.game and gone is None:  # Steam may tell of none more than once
                gone = asyncio.get_running_loop().call_later(GAME_GONE_SEC, no_games)
    finally:
        if gone is not None:
            gone.cancel()


async def follow_root_props(props, read, over):
    """read(xprop's lines), one for each of props and then one at each change, for as long as
    Steam is there in game mode, and over() after each time. Steam's end and start are told
    as to watch_buttons."""
    loop = asyncio.get_running_loop()
    # Killed as the plugin ends, however it does (watch_sleep).
    command = ["setpriv", "--pdeathsig", "KILL", "xprop", "-root", "-spy", *props]
    while True:
        state.buttons_wake.clear()
        steam = game_mode_steam()
        if steam is None:
            await state.buttons_wake.wait()
            continue
        process = reading = None
        ended = loop.create_future()
        loop.add_reader(steam, lambda ended=ended: ended.done() or ended.set_result(None))
        try:
            process = await asyncio.create_subprocess_exec(
                *as_user(command), env=clean_env(), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            reading = asyncio.create_task(read(process.stdout))
            await asyncio.wait((reading, ended), return_when=asyncio.FIRST_COMPLETED)
        except OSError as error:
            log.warning("cannot follow %s: %s", ", ".join(props), error)
        finally:
            loop.remove_reader(steam)
            os.close(steam)
            if reading is not None:
                reading.cancel()
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()
            over()
        await asyncio.sleep(BUTTON_RETRY_SEC)  # xprop ended by itself, or Steam is ending


async def watch_games():
    """state.game and state.games, while the replay is on (keep_replay ends this)."""
    await follow_root_props((SHOWN_APP_PROP, FOCUSED_APP_PROP, APPS_PROP), read_games, no_games)


async def keep_replay():
    """Keeps the replay going while it is wanted, from set_replay on: starts it with a
    game, again after a recording, a sleep or a change of what it is recorded with, and
    once more after it failed; then it is turned off and told of. It ends with the game."""
    failed, dark, asleep = None, False, time_asleep()
    games = asyncio.create_task(watch_games())
    try:
        while state.replay_wanted or state.keeping:
            if state.attached:
                try:
                    await replay_beside_recording()
                except Exception:
                    log.exception("the replay's watch failed")
                await replay_rest()
                continue
            if not state.replay_wanted or not state.game:
                async with state.lock:
                    if state.attached:  # meanwhile
                        continue
                    await end_replay()
                # Nothing is awaited between looking and clearing, or a change could be missed.
                while state.replay_wanted and not state.game:
                    state.replay_wake.clear()
                    await state.replay_wake.wait()
                dark, asleep = False, time_asleep()  # what a sleep without a game leaves is over
                continue
            keeping = state.keeping
            # The next failure turns it off, but for one of a dark screen that is waited for.
            last = failed is not None and time.monotonic() - failed < REPLAY_STEADY_SEC
            try:
                if keeping is None:
                    error = await start_replay(dark, again=dark or not last)
                else:
                    error = await replay_over()
                    if error is not None:
                        error = await end_if_kept(keeping, error)
            except Exception as unforeseen:
                error = await end_if_kept(keeping, repr(unforeseen))
                if error:
                    log.exception("the replay's watch failed")
            # The screen goes dark some time before a sleep, up to minutes while the kernel
            # still writes to a slow drive, and is back some time after it: what ends or
            # does not start meanwhile has not failed.
            waits = error and dark and keeping is None and screen_was_dark(error)
            if time_asleep() - asleep > SLEPT_SEC:
                failed, dark, asleep, waits = None, True, time_asleep(), error
            elif error and keeping is not None:
                dark = screen_was_dark(error)
            elif error is None and state.keeping:
                dark = False
            if waits:
                await replay_retry()
            elif error and failed is not None and time.monotonic() - failed < REPLAY_STEADY_SEC:
                state.replay_wanted = state.prefs["replay"] = False
                save_prefs()
                fail("replay_stopped", error)
            elif error:
                failed = time.monotonic()
                await replay_retry()
            elif error is None:
                await replay_rest()
    finally:
        games.cancel()
        await asyncio.gather(games, return_exceptions=True)
    if state.replay_wanted:  # turned on again meanwhile: set_replay found this still going
        state.replay_task = asyncio.create_task(keep_replay())


def set_replay(wanted):
    state.replay_wanted = wanted
    state.replay_wake.set()
    state.replay_mic_told = False
    if wanted and (state.replay_task is None or state.replay_task.done()):
        state.replay_task = asyncio.create_task(keep_replay())
    publish()


async def stop_replay():
    """Turned off and ended, the clips asked for saved: for the plugin's end."""
    set_replay(False)
    if state.replay_task is not None:
        await asyncio.gather(state.replay_task, return_exceptions=True)
    # Then: an achievement's is asked for only as the replay ends.
    await asyncio.gather(*state.replay_saves.values(), return_exceptions=True)


def save_replay():
    """Save what the replay keeps now as a recording, while it goes on, anew from here;
    whether it was asked for. While a clip is being saved one more can be, after it, and
    no third; nor a second one within REPLAY_APART_SEC, a button pressed twice."""
    now = time.monotonic()
    if replay_state() != "on" or state.video.returncode is not None or slept_while_recording():
        log.info("no replay to save")
        return False
    if len(state.replay_saves) >= REPLAY_SAVES or now - state.replay_pressed < REPLAY_APART_SEC:
        return False
    state.replay_pressed = now
    state.replay_requests += 1  # the frontend plays a sound on it
    achieved = state.achieved
    drop_achieved()  # it is in this one, once that is asked for (write_replay)
    begin_clip(achieved=achieved)
    return True


def clip_stamp(seconds):
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(seconds))


def clip_folder(seconds):
    return os.path.join(REPLAY_DIR, f".rec-{clip_stamp(seconds)}_replay")


def begin_clip(begins=None, achieved=None):
    """Have write_replay save a clip; an event set once zerocopy.Replay has been asked for
    it, or will not be. Clips of the same second get names of their own. achieved: the
    achievement that is in it (state.achieved)."""
    stamp = int(time.time())
    if 0 <= state.replay_stamp - stamp < 60:  # else the clock was set back
        stamp = state.replay_stamp + 1
    while (folder := clip_folder(stamp)) in state.replay_saves or os.path.lexists(folder):  # one not saved yet
        stamp += 1
    state.replay_stamp = stamp
    asked, written = asyncio.Event(), asyncio.get_running_loop().create_future()
    state.replay_asked.add(written)
    written.add_done_callback(state.replay_asked.discard)
    state.replay_saves[folder] = asyncio.create_task(
        write_replay(folder, clip_stamp(stamp), state.keeping, state.video, state.capture_log, asked, written, state.method,
                     state.prefs["mic_mode"], begins, achieved))
    publish()
    return asked


def note_achievement():
    """An achievement was reached, as Steam tells the frontend: a clip comes of it, from
    ACHIEVEMENT_BEFORE_SEC before it to ACHIEVEMENT_AFTER_SEC after it, while the replay
    goes on with what it keeps; whether one does. Another one until then is in the same
    clip, which ends that much later, though not so late that the first would be gone."""
    if (not state.prefs["replay_achievements"] or replay_state() != "on" or state.video.returncode is not None
            or slept_while_recording()):
        return False
    now = time.monotonic()
    first, timer = state.achieved or (now, None)
    if timer:
        timer.cancel()
    until = min(now + ACHIEVEMENT_AFTER_SEC, first + state.keeping["seconds"] - ACHIEVEMENT_AFTER_SEC)
    state.achieved = first, asyncio.get_running_loop().call_later(max(until - now, 0), save_achieved)
    log.info("replay: an achievement, saved with what comes until %.1f s from now", max(until - now, 0))
    return True


def drop_achieved():
    """The first achievement a clip was to come of, which is not to come by itself any more."""
    first, timer = state.achieved or (None, None)
    state.achieved = None
    if timer:
        timer.cancel()
    return first


def save_achieved():
    """Save the clip note_achievement waits with now: as its time is over, or what it is of
    is about to go. begin_clip's event, or None where there is none to save."""
    first = drop_achieved()
    if first is None or state.keeping is None or state.video is None:
        return None
    if state.video.returncode is not None or slept_while_recording():
        log.warning("replay: the capture ended, or the Deck slept, before the clip of an achievement was saved")
        return None
    return begin_clip(first - ACHIEVEMENT_BEFORE_SEC)


def keep_achieved(video, first, timer):
    """An achievement's clip comes by itself after all, when it was to or at once where that
    is over: the clip it was to be in could not be asked for of video, which goes on."""
    if state.video is not video or video.returncode is not None or not state.prefs["replay_achievements"]:
        return
    if state.achieved:  # another one meanwhile: both are in one clip, at the time of that
        timer = state.achieved[1]
        timer.cancel()
    state.achieved = first, asyncio.get_running_loop().call_at(timer.when(), save_achieved)


async def write_replay(folder, stamp, keeping, video, capture_log, asked, written, method, mic_mode, begins=None,
                       achieved=None):
    """One clip: its captures, which zerocopy.Replay writes in folder (written is set
    then), then the MP4 in the save folder. It is of all that is kept, which begins anew
    then, or of what came from begins on (monotonic), with nothing let go of. Where the save
    folder is missing, the clip is kept until it is back (notice_save_folder_back), as is
    one that could not be saved (recover_leftovers). Without room for it nothing is asked
    of zerocopy.Replay, which lets go of what it writes: the scene is still there once
    there is room."""
    made = captured = False
    try:
        now = time.monotonic()
        since = max(keeping["since"], begins or 0)
        needed = clip_room(keeping["need"], keeping["bytes"], min((now - since) / keeping["seconds"], 1),
                           keeping["place"] if begins is None else "memory")
        if ssd_room() < needed:
            raise RuntimeError(f"No space left on device: saving the replay needs {needed / 10 ** 6:.0f} MB free")
        # As the user, who the capture runs as. The clip's own not with -p: one already there
        # is another's, neither written to nor cleared away below.
        for command in (["mkdir", "-p", "--", os.path.dirname(folder)], ["mkdir", "--", folder]):
            code, output = await run_user(command)
            if code != 0:
                raise RuntimeError(f"could not make {command[-1]}: {output.strip()}")
        made = True
        if begins is None:
            await ask_zerocopy(video, save=folder)
            keeping["since"] = now
        else:
            await ask_zerocopy(video, save=folder, back=round(time.monotonic() - begins, 3))
        asked.set()
        while folder not in capture_log.saves and video.returncode is None:
            await asyncio.sleep(0.05)
        if folder not in capture_log.saves:
            await capture_log.drained()
        error = capture_log.saves.pop(folder, "the capture ended")
        if error:
            raise RuntimeError(error)
        captured = True
        written.set_result(None)
        async with state.replay_lock:
            into = await save_folder()
            output = await mux_recording(folder, method, mic_mode, stamp, into=into, suffix="_replay")
        state.last_file = output
        state.finished += 1
        state.replays_saved += 1
        log.info("replay saved %s", output)
        tell_elsewhere(output, into)
    except Exception as error:
        if captured and (str(error) == OUTPUT_MISSING or save_folder_gone()):
            state.output_present = False
            fail("replay_waits", output_dir())
        else:
            fail("replay_not_saved", str(error) or type(error).__name__)
        if achieved and not asked.is_set():
            keep_achieved(video, *achieved)
        if not captured:
            written.set_result(None)
            if made:
                await asyncio.to_thread(remove_capture, folder)
    finally:
        asked.set()
        del state.replay_saves[folder]
        refresh_latest()
        publish()


def tell_elsewhere(output, into, code="replay_elsewhere"):
    """Tell, as code, of a recording that mux_recording did not save in into, and return
    whether it is one. Right after it is counted as saved, so that one event tells the
    frontend both."""
    elsewhere = output != os.path.join(into, os.path.basename(output))
    if elsewhere:
        fail(code, os.path.dirname(output))
    return elsewhere


def save_folder_gone():
    """Whether the chosen save folder is on a card or USB drive that is not there."""
    return output_dir().startswith(MEDIA_ROOTS) and drive_gone(output_dir())


def shortcut_buttons(buttons):
    """buttons as a shortcut, in the order it is shown; [] when they make none."""
    if not isinstance(buttons, (list, tuple)) or not all(isinstance(name, str) for name in buttons):
        return []
    chosen = [name for name in BUTTONS if name in buttons]
    return chosen if len(chosen) == len(buttons) == SHORTCUT_SIZE else []


def deck_controller():
    """The hidraw device the handheld's own controls report on, or ""."""
    try:
        names = sorted(os.listdir(HIDRAW_CLASS))
    except OSError:
        return ""
    for name in names:
        device = os.path.join(HIDRAW_CLASS, name, "device")
        try:
            with open(os.path.join(device, "uevent"), errors="replace") as uevent:  # HID_NAME may be cut within a character
                ours = CONTROLS_ID_RE.search(uevent.read())
        except OSError:
            continue
        # Steam Deck's other two interfaces are the mouse and keyboard it is without Steam.
        if ours and (ours[1] != DECK_PRODUCT or ":1.2/" in os.path.realpath(device)):
            return f"/dev/{name}"
    return ""


def game_mode_steam():
    """A pidfd of Steam, readable once it ends, or None when it is not there in game
    mode. On the desktop nothing would show that the shortcut has begun a recording. And
    while any program has the controller's device open the kernel leaves its controls to
    that one, so that after Steam has quit there they would not be a mouse again. Each
    change of the mode starts Steam anew; this plugin stays loaded through it."""
    steam = None
    try:
        pid = int(read_user_file(os.path.join(USER_HOME, ".steam", "steam.pid")))
        steam = os.pidfd_open(pid)
        with open(f"/proc/{pid}/environ", "rb") as environ:
            if b"XDG_CURRENT_DESKTOP=gamescope" in environ.read().split(b"\0"):
                return steam
    except (OSError, ValueError):
        pass
    if steam is not None:
        os.close(steam)
    return None


def open_buttons():
    path = deck_controller()
    return os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC) if path else None


def read_buttons(fd):
    """The buttons held in the reports that came since, oldest first: the first one's,
    then at each change, as most say the same again."""
    last = None
    while True:
        try:
            report = os.read(fd, BUTTON_REPORT_SIZE)
        except BlockingIOError:
            return
        if not report:
            raise OSError(errno.ENODEV, "the controller is gone")
        if len(report) == BUTTON_REPORT_SIZE and report.startswith(BUTTON_REPORT) and report[8:16] != last:
            last = report[8:16]
            bits = int.from_bytes(last, "little")
            yield frozenset(name for name, bit in BUTTONS.items() if bits >> bit & 1)


def input_bits(text):
    """What a device has, as sysfs lists it: 64 bits a word, the highest first."""
    bits = 0
    for word in text.split():
        bits = bits << 64 | int(word, 16)
    return bits


class Pad:
    """The buttons of a controller that is not the handheld's own, from its event device.
    Steam, and the game, hear them all the same."""

    def __init__(self, name, driver, axes):
        self.keys = {**PAD_KEYS, **PAD_KEYS_OF.get(driver, {})}
        # By axis: the button it is below its middle, and above. Z and RZ are the right
        # stick where the triggers are the brake and the gas, as of Xbox's over Bluetooth.
        self.axes = {ABS_HAT0X: ("left", "right"), ABS_HAT0Y: ("up", "down")}
        if axes >> ABS_BRAKE & 1 and axes >> ABS_GAS & 1:
            self.axes.update({ABS_BRAKE: (None, "l2"), ABS_GAS: (None, "r2")})
        elif axes >> ABS_RX & 1:
            self.axes.update({ABS_Z: (None, "l2"), ABS_RZ: (None, "r2")})
        self.axes = {axis: names for axis, names in self.axes.items() if axes >> axis & 1}
        self.middles = {}
        self.fd = os.open(os.path.join(INPUT_FOLDER, name), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            # The sticks would fill what the kernel keeps between two looks.
            hear_only(self.fd, EV_SYN, (EV_KEY, EV_ABS))
            hear_only(self.fd, EV_KEY, self.keys)
            hear_only(self.fd, EV_ABS, self.axes)
            self.look()
        except OSError:
            self.close()
            raise

    def look(self):
        """What is held now."""
        down, values = pad_state(self.fd, self.axes)
        self.down = {code for code in self.keys if down >> code & 1}
        self.pushed = {}
        for axis, (value, lowest, highest) in values.items():
            self.middles[axis] = (lowest + highest) / 2
            self.push(axis, value)

    def push(self, axis, value):
        below, above = self.axes[axis]
        middle = self.middles[axis]
        self.pushed[axis] = below if value < middle else above if value > middle else None

    def held(self):
        return frozenset(filter(None, (*(self.keys[code] for code in self.down), *self.pushed.values())))

    def events(self):
        """What has come since the last read, b"" for nothing."""
        try:
            data = os.read(self.fd, INPUT_EVENT.size * 64)
        except BlockingIOError:
            return b""
        if not data:
            raise OSError(errno.ENODEV, "the controller is gone")
        return data

    def read(self):
        """The buttons held, oldest first: at the last look, then at each change since."""
        yield self.held()
        while data := self.events():
            for _, _, kind, code, value in INPUT_EVENT.iter_unpack(data):
                if kind == EV_KEY and code in self.keys:
                    (self.down.add if value else self.down.discard)(code)
                elif kind == EV_ABS and code in self.axes:
                    self.push(code, value)
                elif kind == EV_SYN and code == SYN_DROPPED:  # more than the kernel keeps
                    while self.events():
                        pass  # older than what is asked for now
                    self.look()
                    yield self.held()
                    break
                elif kind == EV_SYN and code == SYN_REPORT:
                    yield self.held()

    def close(self):
        os.close(self.fd)


def hear_only(fd, kind, codes):
    """Of this kind of event only these; of EV_SYN, only these kinds. In whole words."""
    bits = sum(1 << code for code in codes)
    mask = ctypes.create_string_buffer(bits.to_bytes((bits.bit_length() // 64 + 1) * 8, "little"))
    fcntl.ioctl(fd, EVIOCSMASK, struct.pack("IIQ", kind, len(mask) // 8 * 8, ctypes.addressof(mask)))


def pad_state(fd, axes):
    """The keys that are down, as bits, and each axis's (value, minimum, maximum)."""
    down = bytearray(INPUT_KEY_BYTES)
    fcntl.ioctl(fd, EVIOCGKEY, down)
    values = {}
    for axis in axes:
        info = bytearray(INPUT_ABS_INFO.size)
        fcntl.ioctl(fd, EVIOCGABS + axis, info)
        values[axis] = INPUT_ABS_INFO.unpack(info)[:3]
    return int.from_bytes(down, "little"), values


class SteamPad:
    """The buttons of a Steam Controller of 2026, from its reports."""

    def __init__(self, name):
        self.fd = os.open(os.path.join(HIDRAW_FOLDER, name), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        self.held = frozenset()

    def read(self):
        """As Pad.read: it need not report what stays as it is."""
        yield self.held
        while True:
            try:
                report = os.read(self.fd, BUTTON_REPORT_SIZE)
            except BlockingIOError:
                return
            if not report:
                raise OSError(errno.ENODEV, "the controller is gone")
            if report[0] in STEAM_PAD_REPORTS and len(report) >= 6:
                bits = int.from_bytes(report[2:6], "little")
            elif report[0] in STEAM_PAD_WIRELESS and report[1:2] == bytes((STEAM_PAD_GONE,)):
                bits = 0
            else:
                continue
            held = frozenset(name for name, bit in STEAM_PAD_BUTTONS.items() if bits >> bit & 1)
            if held != self.held:
                self.held = held
                yield held

    def close(self):
        os.close(self.fd)


def event_pad(name):
    """The controller an event device is of, and what it is called, or None."""
    device = os.path.join(INPUT_CLASS, name, "device")
    told = []
    for part in ("id/vendor", "capabilities/key", "capabilities/abs", "name"):
        with open(os.path.join(device, part), encoding="utf-8", errors="replace") as file:
            told.append(file.read().strip())
    vendor, keys, axes, called = told
    # Valve's are the handheld's own, and those Steam makes for games.
    if vendor == VALVE or not input_bits(keys) >> BTN_GAMEPAD & 1:
        return None
    driver = os.path.basename(os.path.realpath(os.path.join(device, "device", "driver")))
    return Pad(name, driver, input_bits(axes)), called


def steam_pad(name):
    """As event_pad, of a hidraw device. Its own name has its serial number."""
    device = os.path.join(HIDRAW_CLASS, name, "device")
    with open(os.path.join(device, "uevent"), errors="replace") as uevent:
        ours = STEAM_PAD_ID_RE.search(uevent.read())
    if not ours or ours[1] in STEAM_PAD_RECEIVERS and not STEAM_PAD_PLACE_RE.search(os.path.realpath(device)):
        return None
    return SteamPad(name), "Steam Controller"


class Pads:
    """The controllers that are not the handheld's own, as they come and go."""

    def __init__(self):
        self.open = {}  # name -> Pad or SteamPad
        self.known = set()  # the devices looked at, by name and inode: names are used again

    def look(self):
        """Take in what has come. No other device is opened, so no keyboard is."""
        there = {}
        for folder, start, find in ((INPUT_FOLDER, "event", event_pad), (HIDRAW_FOLDER, "hidraw", steam_pad)):
            with contextlib.suppress(OSError), os.scandir(folder) as listing:
                there.update({(entry.name, entry.inode()): find for entry in listing if entry.name.startswith(start)})
        self.known &= there.keys()
        for name, inode in there.keys() - self.known:
            try:
                found = there[name, inode](name)
            except (OSError, ValueError):
                continue  # not ready yet, or gone again
            self.known.add((name, inode))
            if found:
                self.close(name)
                self.open[name], called = found
                log.info("the shortcuts are heard from a controller too: %s", called)

    def close(self, name):
        pad = self.open.pop(name, None)
        if pad is not None:
            pad.close()

    def close_all(self):
        for name in list(self.open):
            self.close(name)
        self.known = set()


class ShortcutPresses:
    """Tells when the shortcut is pressed: its buttons, and no other, held together,
    once until all of them have been let go."""

    def __init__(self):
        self.held = frozenset()
        self.armed = False  # not for buttons held since before it looked

    def pressed(self, held, shortcut):
        before, self.held = self.held, held
        if not held & shortcut:
            self.armed = True
        if held != shortcut or not self.armed or not before < shortcut:
            return False
        self.armed = False
        return True


class ShortcutCapture:
    """What is pressed together on one controller, from all buttons up until all are up
    again. One button alone is passed over: the A that asked for this is among what is read.
    pressed is what of it the popup shows meanwhile."""

    def __init__(self):
        self.result = asyncio.get_running_loop().create_future()
        self.seen = {}  # by controller; none of it while what opened this is still held
        self.pressed = []
        self.shown = None  # whose they are: others say all the while that none is held
        self.began = time.monotonic()
        self.opener = None  # the controller whose press began with this, maybe what opened it

    def note(self, held, controller=None):
        seen = self.seen.get(controller)
        if held:
            if seen is None:
                return
            if not seen and time.monotonic() - self.began < SHORTCUT_OPENER_SEC:
                self.opener = controller, set(held)
            seen |= held
            self.show(controller, [] if (controller, seen) == self.opener else self.named(seen))
        elif seen is None or len(seen) < SHORTCUT_SIZE:
            self.seen[controller] = set()
            if seen:
                self.opener = None
            if controller == self.shown:
                self.show(controller, [])
        else:
            self.finish(self.named(seen))

    def named(self, seen):
        return [name for name in BUTTONS if name in seen]

    def show(self, controller, pressed):
        if self.pressed != pressed:
            self.pressed, self.shown = pressed, controller
            publish()

    def finish(self, buttons):
        if not self.result.done():
            self.result.set_result(buttons)


async def capture_shortcut():
    if state.shortcut_capture is not None:
        state.shortcut_capture.finish([])
    capture = state.shortcut_capture = ShortcutCapture()
    watch_buttons_if_wanted()
    try:
        return await asyncio.wait_for(capture.result, CAPTURE_SHORTCUT_SEC)
    except asyncio.TimeoutError:
        return []
    finally:
        if state.shortcut_capture is capture:
            state.shortcut_capture = None
            state.buttons_wake.set()


def shortcuts_on():
    """The buttons of each shortcut that is on: "record", "replay"."""
    return {name: frozenset(state.prefs[f"{pref}_buttons"])
            for name, pref in (("record", "shortcut"), ("replay", "replay_shortcut")) if state.prefs[pref]}


def buttons_wanted():
    return bool(shortcuts_on()) or state.shortcut_capture is not None


def watch_buttons_if_wanted():
    """After any change of buttons_wanted."""
    state.buttons_wake.set()
    if buttons_wanted() and (state.buttons_task is None or state.buttons_task.done()):
        state.buttons_task = asyncio.create_task(watch_buttons())


async def stop_watching_buttons():
    task, state.buttons_task = state.buttons_task, None
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def hold_shortcut(held):
    """Told at once: until the shortcut is let go the frontend keeps Steam from
    answering STEAM, which opens its menu when let go (holdSystemButtons)."""
    if state.shortcut_held != held:
        state.shortcut_held = held
        publish()


async def watch_buttons():
    """Read the buttons of every controller while they are wanted, and no longer. Steam's
    end is told by its pidfd, its start by the frontend, which loads with it and asks for
    the state."""
    loop = asyncio.get_running_loop()
    steam = fd = None
    told = False
    pads = Pads()
    look_at = 0  # for controllers that have come
    presses = {}  # by controller, None the handheld's own: ShortcutPresses of each shortcut

    def close_buttons():
        nonlocal fd
        if fd is not None:
            os.close(fd)
        fd = None
        presses.pop(None, None)

    def steam_ended():
        nonlocal steam, look_at
        if steam is not None:
            loop.remove_reader(steam)
            os.close(steam)
        steam = None
        look_at = 0
        close_buttons()
        pads.close_all()
        presses.clear()
        hold_shortcut(False)

    def hear(controller, reports):
        for held in reports:
            if state.shortcut_capture is not None:
                state.shortcut_capture.note(held, controller)
                presses.pop(controller, None)
                continue
            shortcuts = shortcuts_on()
            before = presses.get(controller, {})
            own = presses[controller] = {name: before.get(name) or ShortcutPresses() for name in shortcuts}
            pressed = [name for name in shortcuts if own[name].pressed(held, shortcuts[name])]
            if pressed:
                hold_shortcut(True)
                state.shortcut_task = asyncio.create_task(shortcut_pressed(pressed[0]))

    try:
        while buttons_wanted():
            if steam is None:
                state.buttons_wake.clear()
                steam = game_mode_steam()
                if steam is None:
                    await state.buttons_wake.wait()
                    continue
                loop.add_reader(steam, steam_ended)
            looking = time.monotonic() >= look_at
            if looking:
                look_at = time.monotonic() + BUTTON_RETRY_SEC
                pads.look()
            try:
                if fd is None and looking:
                    fd = open_buttons()
                if fd is not None:
                    hear(None, read_buttons(fd))
            except OSError as error:
                # Gone for a moment after sleep, as it connects anew.
                if not told:
                    log.warning("could not read the buttons: %s", error)
                told = True
                close_buttons()
            for name, pad in list(pads.open.items()):
                try:
                    hear(name, pad.read())
                except OSError:  # turned off, or unplugged
                    pads.close(name)
                    presses.pop(name, None)
            if state.shortcut_capture is None and all(
                    shortcut.armed for own in presses.values() for shortcut in own.values()):
                hold_shortcut(False)
            await asyncio.sleep(BUTTON_READ_SEC if fd is not None or pads.open else BUTTON_RETRY_SEC)
    finally:
        steam_ended()


async def shortcut_pressed(name="record"):
    """Start, or stop what is recording; nothing while either is under way. "replay":
    save it, while it is on."""
    if name == "replay":
        log.info("a replay asked for with the shortcut")
        save_replay()
    elif state.status == "recording":
        log.info("stopped with the shortcut")
        await finish_recording()
    elif state.status == "idle":
        log.info("started with the shortcut")
        # Told with "starting": the frontend plays the start sound on it.
        state.shortcut_starts += 1
        await start_recording()


# ---- The log view: what the log files say, for people ----

LOG_FILE_RE = re.compile(r"^\d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d\.log$")
LOG_RECORD_RE = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+\]\[([A-Z]+)\]: (.*)$")
# More than a file has had in months of use; of a longer one, the end.
LOG_FILE_LIMIT = 1024 * 1024
LOG_ENTRIES = 100
# A log without this line is from before 1.0.0-beta.1. There a recording may lack "without
# copies" or "from the planes" because nothing recorded that way yet.
LOADED_LINE = "loaded: "
LOG_RECORDING_RE = re.compile(r"^recording: (kms|pw) (\d+)x(\d+) (\d+) fps (\d+) kbps(?: hevc|( hdr10))?( [a-z0-9_]+)??( without copies)?( from the planes)?( in place of (?:kms|pw))?$")
LOG_REPLAY_RE = re.compile(r"replay: \w+ \d+x\d+ ")  # that it begins
LOG_FRAMES_RE = re.compile(r"^wrote (\d+) frames in ")
LOG_FAIL_RE = re.compile(r"^([a-z0-9_]+): (.*)$")
LOG_FILE_FAILED_RE = re.compile(r"^(?:(?:copying|moving|trimming) (?P<a>.+?) failed: .*|could not (?:copy|move|trim) (?P<b>.+))$")
LOG_PART_FAILED_RE = re.compile(r"^could not rename .*/\.([^/]+)\.part: ")
# fail()'s codes that say what became of a recording, not of its start.
RECORDING_CODES = ("slept", "file_limit", "capture_stopped", "save_failed", "drive_removed", "audio_stopped", "mic_stopped")
START_CODES = ("start_failed", "output_missing")
OTHER_CODES = ("remount_failed", "output_invalid")
ELSEWHERE_CODES = ("saved_elsewhere", "replay_elsewhere")  # told right after what was saved (tell_elsewhere)
REPLAY_CODES = ("replay_stopped", "replay_waits", "replay_not_saved")
# The start of an error told again, for people, by the line after it.
LOG_FOLLOWED = ("start failed", "save failed")
SHOT_FAILED_LINE = "an HDR screenshot was not saved: "
# What an error's own words mean: (a part of them, the frontend's log.reason.* text).
LOG_REASONS = (
    ("turned off (", "off"),
    ("FFmpeg is libavcodec", "ffmpeg"), ("no FFmpeg ", "ffmpeg"), ("is not laid out as expected", "ffmpeg"),
    ("FFmpeg has no h264_vaapi", "encoder"),
    ("first picture cannot be read", "format"),
    ("target not found", "no_screen"), ("nothing on the screen", "no_screen"), ("had no picture for a second", "no_screen"),
    (KMS_NO_FRAMES, "no_screen"), (PW_NO_FRAMES, "no_screen"), ("had no framebuffer", "no_screen"), ("has no framebuffer", "no_screen"),
    ("does not tell what its planes hold", "driver"), ("does not list its planes", "driver"), ("no KMS planes", "driver"),
    ("no GStreamer for Python", "gstreamer"),  # up to 1.2.0
    ("no libpipewire", "libpipewire"),
    ("not in DMA-BUFs", "buffers"), ("size is not its buffers'", "buffers"), ("EGL did not take the buffer", "buffers"),
    ("format changed", "screen"), ("dimensions changed", "screen"), ("no longer has", "screen"),
    ("No space left on device", "space"),
    (DISPLAY_LEFT_LINE, "display"),
    (STREAM_TAKEN_LINE, "taken"), (STREAM_TAKEN_ERROR, "taken"),
)


def log_reason(text):
    """Why, from an error's own words: {"code": of LOG_REASONS, "detail": ""}, or code ""
    and the words' most telling line as it is."""
    for words, code in LOG_REASONS:
        if words in text:
            return {"code": code, "detail": ""}
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # zerocopy.py's own line says why; what ffmpeg says after it only follows from that.
    told = next((line for line in lines if line.startswith("zerocopy: ")), lines[-1] if lines else "")
    return {"code": "", "detail": told[:200]}


def log_messages(text):
    """(time, level, message) of each record; a message's other lines come with it."""
    found = []
    for line in text.splitlines():
        match = LOG_RECORD_RE.match(line)
        if match:
            found.append([*match.groups()])
        elif found:
            found[-1][2] += "\n" + line
    return found


def log_seconds(start, end):
    began, ended = (time.mktime(time.strptime(at, "%Y-%m-%d %H:%M:%S")) for at in (start, end))
    return max(0, ended - began)


def log_entries(text):
    """One log file's recordings and problems, oldest first. Each has "time" and "kind":

    "recording": method, width, height, fps, hdr; seconds (None: not known); file, once
    saved; result ("saved", "failed", or "open" where the log does not say how it ended);
    problems [{code, detail}] on the way; fallback {way, reason} where it was not
    recorded the usual way: "pipewire", without copies in place of KMS, or "kms" of it, "gst", or
    "switched" to the composited screen as it ran; from before 1.3.0 also "ffmpeg", "ffmpeg_hdr"
    or "composited" throughout. reason None where the log has none.
    "start": it did not start, code and reason. "recovered" and "replay" (file: a saved one;
    problems with ELSEWHERE_CODES), "recover_failed", "transfer" (file), and "problem" (code
    and detail, code "" for one not known here; reason with REPLAY_CODES)."""
    entries = []
    messages = log_messages(text)
    current = None       # the recording the lines are about
    kept = None          # what was saved last
    unsupported = None   # why none is made without copies in this session
    recovering = False   # the next save_failed or drive_removed is of a recovery
    knows = any(message.startswith(LOADED_LINE) for _, _, message in messages)
    # Of the start under way: why not the usual way, the last failed attempt, what zerocopy.py switched for.
    why = attempt = switched = None
    early = []           # problems told just before the line that tells of the recording
    replaying = False    # the replay goes on, which a recording ends before anything of its own
    attached = False     # the recording is made of the replay, which goes on after it
    replays = None, None  # why and switched of the replay's capture, for each recording made of it

    def add(at, kind, **values):
        entries.append({"time": at, "kind": kind, **values})
        return entries[-1]

    for at, level, message in messages:
        first = message.split("\n", 1)[0]
        recorded = LOG_RECORDING_RE.match(first)
        if recorded:
            method, width, height, fps, _, hdr10, hdr, no_copies, planes, replaces = recorded.groups()
            current = add(at, "recording", method=method, width=int(width), height=int(height), fps=int(fps),
                          hdr=(hdr or "").strip(), hdr10=bool(hdr10), seconds=None, file="", result="open", problems=early, fallback=None)
            if attached:
                why, switched = why or replays[0], switched or replays[1]
            reason = why or unsupported
            usual = no_copies and (planes or method == "pw") and not replaces
            if not usual and (knows or reason):
                way = ("pipewire" if replaces and no_copies and method == "pw" else "gst" if method == "pw" else "kms" if replaces
                       else "composited" if no_copies else "ffmpeg_hdr" if hdr else "ffmpeg")
                current["fallback"] = {"way": way, "reason": reason}
            elif usual and switched:
                current["fallback"] = {"way": "switched", "reason": switched}
            why = attempt = switched = None
            early = []
        elif first.startswith("capture without copies unavailable"):
            reason = log_reason(message.partition(": ")[2])
            if " this time: " in first:
                why = reason
            else:
                unsupported = reason
        elif first.startswith("capture without copies is turned off"):
            why = log_reason(first)
        elif first.startswith(("KMS capture from the planes skipped", DISPLAY_LEFT_LINE)):
            why = log_reason(first)
        elif first == STREAM_TAKEN_LINE:
            why = why or log_reason(first)
        elif first.startswith("capture attempt "):
            attempt = log_reason(message.partition(":")[2])
            switched = None
        elif " failed to start, falling back to " in first:
            # The first one is why; what followed failed on the way down.
            why = why or attempt or log_reason("")
        elif first.startswith("recording the composited screen from here: "):
            reason = {"code": "format", "detail": ""}
            if replaying or attached:
                replays = replays[0], reason
            if current and current["result"] == "open" and current["seconds"] is None:
                current["fallback"] = current["fallback"] or {"way": "switched", "reason": reason}
            else:
                switched = reason
        elif LOG_FRAMES_RE.match(first) and current:
            current["seconds"] = int(LOG_FRAMES_RE.match(first).group(1)) / current["fps"]
            if current["result"] == "open" and not knows:
                current["result"] = "saved"  # these logs do not say so
        elif first.startswith("saved ") and current:
            replaying, attached = replaying or attached, False
            current.update(result="saved", file=os.path.basename(first[len("saved "):]))
            kept = current
            if current["seconds"] is None:
                current["seconds"] = log_seconds(current["time"], at)
        elif first.startswith("replay "):
            if first.startswith("replay saved "):
                kept = add(at, "replay", file=os.path.basename(first[len("replay saved "):]))
            elif first.startswith("replay ended"):
                why = attempt = switched = None  # told of its capture, not of the next recording's
                replaying = attached = False
        elif first.startswith("replay: "):
            if LOG_REPLAY_RE.match(first):
                replays = why, switched
            replaying = True
        elif first == ATTACHED_LINE:
            replaying, attached = False, True  # what comes next is the recording's
        elif first.startswith("recovered "):
            kept = add(at, "recovered", file=os.path.basename(first[len("recovered "):]))
        elif first.startswith("could not recover "):
            add(at, "recover_failed")
            recovering = True
        elif LOG_PART_FAILED_RE.match(first):
            add(at, "transfer", file=LOG_PART_FAILED_RE.match(first).group(1))
        elif level == "ERROR" and LOG_FILE_FAILED_RE.match(first):
            match = LOG_FILE_FAILED_RE.match(first)
            add(at, "transfer", file=os.path.basename(match.group("a") or match.group("b")))
        elif first.startswith(SHOT_FAILED_LINE):
            add(at, "problem", code="shot_failed", detail="", reason=log_reason(message[len(SHOT_FAILED_LINE):]))
        elif first.startswith("mounting ") and level == "ERROR":
            add(at, "problem", code="mount_failed", detail="")
        elif level in ("ERROR", "CRITICAL") and first not in LOG_FOLLOWED:
            code, detail = LOG_FAIL_RE.match(first).groups() if LOG_FAIL_RE.match(first) else ("", first)
            if code in ("save_failed", "drive_removed") and recovering:
                recovering = False
            elif code in START_CODES:
                reason = log_reason(detail if code == "start_failed" else "")
                # The way tried last often says less than the first one did.
                add(at, "start", code=code, reason=why if why and why["code"] and not reason["code"] else reason)
                current = why = attempt = switched = None
            elif code == "mic_missing" and replaying:
                add(at, "problem", code=code, detail="")
            elif code == "mic_missing" and not (current and current["result"] == "open" and current["seconds"] is None):
                early = [{"code": code, "reason": {"code": "", "detail": ""}}]
            elif code in (*RECORDING_CODES, "mic_missing") and current:
                reason = log_reason(detail) if code in ("capture_stopped", "save_failed") else {"code": "", "detail": ""}
                current["problems"].append({"code": code, "reason": reason})
                if code in ("save_failed", "drive_removed"):
                    current["result"] = "failed"
                    replaying, attached = replaying or attached, False
            elif code in REPLAY_CODES:
                reason = log_reason(detail if code != "replay_waits" else "")
                reason = reason if reason["code"] else why or unsupported or reason
                add(at, "problem", code=code, detail="", reason=reason)
                why = attempt = switched = None
            elif code in ELSEWHERE_CODES and kept:
                kept.setdefault("problems", []).append({"code": code, "reason": {"code": "", "detail": ""}})
            elif code in OTHER_CODES + ELSEWHERE_CODES:
                add(at, "problem", code=code, detail="")
            else:
                add(at, "problem", code="", detail=first[:200])
    return entries


def read_log():
    """The log files' entries (log_entries), newest first. Their folder is the user's."""
    try:
        names = sorted((name for name in os.listdir(LOG_DIR) if LOG_FILE_RE.match(name)), reverse=True)
    except OSError:
        return []
    entries = []
    for name in names:
        try:
            text = read_user_file(os.path.join(LOG_DIR, name), LOG_FILE_LIMIT, tail=True).decode("utf-8", "replace")
        except OSError as error:
            log.warning("could not read %s: %s", name, error)
            continue
        entries += reversed(log_entries(text))
        if len(entries) >= LOG_ENTRIES:
            break
    return entries[:LOG_ENTRIES]


def fallback_unseen():
    """Whether a recording was not made the usual way and the log view, which says why,
    has not been opened since."""
    return any(not told["seen"] for told in state.prefs["fallbacks"].values())


async def note_fallback(ended=False):
    """Show the way to the log view for a recording not made the usual way: a dot
    (fallback_unseen). Once for the same cause, or a system that never records the
    usual way would show it again at each recording; anew after one that ended
    made the usual way throughout. As the log view tells it, so that it is there to be
    read. Nothing here may stop a recording or its saving."""
    try:
        method, fallbacks = state.chosen_method, state.prefs["fallbacks"]
        usual = state.zerocopy and state.method == method
        if usual and not (state.capture_log and state.capture_log.composited):
            if ended and fallbacks.pop(method, None):
                save_prefs()
            return
        if state.fallback_noted:
            return
        state.fallback_noted = True
        entries = await asyncio.to_thread(read_log)
        fallback = next((entry["fallback"] for entry in entries if entry["kind"] == "recording"), None)
        if not fallback:
            return
        # Not by the way as well: the same cause has another for HDR games.
        cause = (fallback["reason"] or {}).get("code") or fallback["way"]
        # "off": chosen, with ZEROCOPY_OFF_MARK.
        if cause == "off" or fallbacks.get(method, {}).get("cause") == cause:
            return
        fallbacks[method] = {"cause": cause, "seen": False}
        save_prefs()
    except Exception as error:
        log.warning("could not note how it was recorded: %r", error)


# A new version of the plugin: looked for once a day, taken in only as the user asks.
# What is downloaded is checked here in full before Decky gets it, as Decky deletes the
# installed plugin before it compares the hash. The names below are what a release has to
# keep for the versions before it to find it.
UPDATE_REPO = "gomburger/decky-screen-recorder"
UPDATE_API = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"  # which is never a pre-release
# With pre-releases, the newest few by date, of which the highest version is taken.
UPDATE_LIST_API = f"https://api.github.com/repos/{UPDATE_REPO}/releases?per_page=10"
UPDATE_FILES = f"https://github.com/{UPDATE_REPO}/releases/download"
UPDATE_FOLDER = "decky-screen-recorder"  # the zip's one folder, and its name's beginning
UPDATE_PLUGIN = "Screen Recorder"
UPDATE_NEEDS = ("main.py", "plugin.json", "package.json", "dist/index.js")
# Root's alone: whoever could write there could swap the zip after it was checked.
UPDATE_DIR = os.path.join(ROOT_CACHE, "update")
UPDATE_FOUND = "found.json"  # state.update, so that a reload asks no more often
UPDATE_EVERY_SEC = 24 * 3600
UPDATE_LOOK_SEC = 3600  # how often the clock is looked at, and tried again after a failure
UPDATE_FIRST_SEC = 60  # after the plugin loads: the network may come after it
UPDATE_ANSWER_BYTES = 1024 * 1024
UPDATE_NOTES_CHARS = 64 * 1024
UPDATE_ZIP_BYTES = 20 * 1024 * 1024
UPDATE_UNPACKED_BYTES = 50 * 1024 * 1024
UPDATE_SPARE_BYTES = 10 * 1024 * 1024
UPDATE_ANSWER_SEC = 15
UPDATE_ZIP_SEC = 60
VERSION_RE = re.compile(r"([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})(-[0-9A-Za-z.-]+)?")
NOBODY = 65534
CURL_TOO_LARGE = 63


class UpdateError(Exception):
    """code: "unreachable", "limited" (GitHub's requests per hour), "invalid" (not what a
    release of this plugin is) or "space"."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}")
        self.code = code


def installed_version():
    return os.environ.get("DECKY_PLUGIN_VERSION", "")


def version_key(version):
    """For comparing; a pre-release is before its release, and beta.2 before beta.10. None
    where it is no version."""
    match = VERSION_RE.fullmatch(version)
    if not match:
        return None
    parts = (match[4] or "")[1:].split(".")
    return (*map(int, match.group(1, 2, 3)), match[4] is None, [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in parts])


def prerelease(version):
    return "-" in version


def newer(version):
    found, installed = version_key(version), version_key(installed_version())
    return found is not None and installed is not None and found > installed


def as_nobody(command):
    """Neither root, for what comes from the network, nor the user, whose other processes
    could reach into it. Killed as the plugin ends."""
    if os.geteuid() == 0:
        command = ["setpriv", f"--reuid={NOBODY}", f"--regid={NOBODY}", "--clear-groups", "--no-new-privs",
                   "setpriv", "--pdeathsig", "KILL"] + command
    return command


def fetch_cmd(url, limit, seconds):
    """curl's: the answer on stdout, its HTTP status last on stderr."""
    return ["/usr/bin/curl", "-q", "-sS", "-L", "--max-redirs", "3", "--proto", "=https", "--proto-redir", "=https",
            "--max-time", str(seconds), "--max-filesize", str(limit), "-w", "%{stderr}%{http_code}", "--", url]


async def fetch(url, limit, seconds):
    """What url answers; UpdateError when that is not all of it, or an error."""
    try:
        process = await asyncio.create_subprocess_exec(
            *as_nobody(fetch_cmd(url, limit, seconds)), env={"PATH": "/usr/bin", "HOME": "/", "LANG": "C.UTF-8"}, cwd="/",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as error:
        raise UpdateError("unreachable", error) from error
    try:
        said = asyncio.create_task(process.stderr.read())
        data = bytearray()
        while len(data) <= limit and (chunk := await process.stdout.read(65536)):
            data += chunk
        if len(data) > limit:
            raise UpdateError("invalid", "more than expected came")
        said = (await said).decode("utf-8", "replace").strip()
        if code := await process.wait():
            raise UpdateError("invalid" if code == CURL_TOO_LARGE else "unreachable", said)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    status = said[-3:]
    if status in ("403", "429"):
        raise UpdateError("limited", status)
    if status != "200":
        raise UpdateError("unreachable" if status.startswith("5") else "invalid", f"HTTP {status}")
    return bytes(data)


def highest_release(releases):
    """Of GitHub's list, drafts and what is tagged as no version left out."""
    versions = [(version_key(release["tag_name"][1:]), release) for release in releases
                if release["tag_name"][:1] == "v" and version_key(release["tag_name"][1:]) and not release["draft"]]
    if not versions:
        raise ValueError("no release")
    return max(versions, key=lambda each: each[0])[1]


def read_release(data, prereleases=False):
    """The latest release, from GitHub's answer (the list of them, with prereleases):
    {"version", "notes", "url", "size", "sha256"}, or None when it is not newer than what
    is installed."""
    try:
        release = json.loads(data)
        if prereleases:
            release = highest_release(release)
        tag = release["tag_name"]
        version = tag[1:]
        if (tag[:1] != "v" or version_key(version) is None or release["draft"]
                or not prereleases and (prerelease(version) or release["prerelease"])):
            raise ValueError(f"release {tag}")
        if not newer(version):
            return None
        name = f"{UPDATE_FOLDER}-{version}.zip"
        asset, = (asset for asset in release["assets"] if asset["name"] == name)
        digest = re.fullmatch(r"sha256:([0-9a-f]{64})", asset["digest"] or "")
        size, url = asset["size"], f"{UPDATE_FILES}/{tag}/{name}"
        if not digest or type(size) is not int or not 0 < size <= UPDATE_ZIP_BYTES or asset["browser_download_url"] != url:
            raise ValueError(f"{name}: {size} bytes, {asset['digest']}")
        notes = (release["body"] or "").replace("\r\n", "\n")[:UPDATE_NOTES_CHARS]
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise UpdateError("invalid", f"the release: {error!r}") from error
    return {"version": version, "notes": notes, "url": url, "size": size, "sha256": digest[1]}


async def latest_release():
    """read_release of what GitHub says now, noted as found."""
    prereleases = state.prefs["update_prereleases"]
    answer = await fetch(UPDATE_LIST_API if prereleases else UPDATE_API, UPDATE_ANSWER_BYTES, UPDATE_ANSWER_SEC)
    release = await asyncio.to_thread(read_release, answer, prereleases)
    state.update = {"checked": time.time(), "version": release["version"] if release else "",
                    "notes": release["notes"] if release else ""}
    await asyncio.to_thread(save_found, state.update)
    return release


def save_found(found):
    path = os.path.join(UPDATE_DIR, UPDATE_FOUND)
    try:
        make_private_dir(UPDATE_DIR)
        with open(path + ".new", "w", encoding="utf-8") as file:
            json.dump(found, file)
        os.replace(path + ".new", path)
    except OSError as error:
        log.warning("could not note the new version: %s", error)


def wanted(version):
    return state.prefs["update_prereleases"] or not prerelease(version)


def load_found():
    """state.update as noted before; the version only while it is newer, as it may be the one
    installed since, and wanted. An update's zip is not needed any more."""
    remove_update_files()
    try:
        with open(os.path.join(UPDATE_DIR, UPDATE_FOUND), encoding="utf-8") as file:
            found = json.load(file)
        checked, version, notes = found["checked"], found["version"], found["notes"]
        if type(checked) not in (int, float) or not isinstance(version, str) or not isinstance(notes, str):
            raise ValueError(checked)
    except FileNotFoundError:
        return
    except (OSError, ValueError, KeyError, TypeError) as error:
        log.warning("could not read the new version noted: %s", error)
        return
    state.update = {"checked": checked, "version": version, "notes": notes} if newer(version) and wanted(version) else {
        "checked": checked, "version": "", "notes": ""}


def remove_update_files():
    try:
        for name in os.listdir(UPDATE_DIR):
            if name.endswith(".zip"):
                os.unlink(os.path.join(UPDATE_DIR, name))
    except FileNotFoundError:
        pass
    except OSError as error:
        log.warning("could not remove an update's zip: %s", error)


def update_view():
    """What the panel shows of it; the notes are asked for by themselves."""
    return {"installed": installed_version(), "version": state.update["version"], "checked": state.update["checked"],
            "step": state.update_step, "check_error": state.update_check_error, "error": state.update_error, "busy": update_busy()}


def update_busy():
    """Whether something is under way that an update would cut short: Decky waits 5 s for
    the plugin to end."""
    return (state.status != "idle" or bool(state.replay_saves) or bool(state.screenshots.shots)
            or (state.transfer is not None and state.transfer["running"]))


def update_due():
    """Whether to look by itself: once a day, and an hour after it did not work. A time to
    come is a clock that was wrong."""
    checked = 0 <= time.time() - state.update["checked"] < UPDATE_EVERY_SEC
    tried = state.update_tried is not None and time.monotonic() - state.update_tried < UPDATE_LOOK_SEC
    return state.prefs["update_check"] and not checked and not tried


async def game_runs():
    if state.replay_wanted:
        return state.game  # watch_games sees to it
    code, output = await run_user(["xprop", "-root", APPS_PROP], timeout=5)
    return code == 0 and bool(games_in(output))


async def watch_updates():
    """Looks for a new version while the plugin runs, the panel opened or not; not during a
    game or a recording. The clock stands still in sleep."""
    await asyncio.sleep(UPDATE_FIRST_SEC)
    while True:
        try:
            if update_due() and not update_busy() and not await game_runs():
                await find_update()
        except Exception:
            log.exception("could not look for a new version")
        await asyncio.sleep(UPDATE_LOOK_SEC)


async def find_update(asked=False):
    """state.update anew. Why it could not be is told only where the user asked."""
    if state.update_lock.locked() and not asked:
        return
    async with state.update_lock:
        state.update_step, state.update_check_error = "checking", ""
        state.update_tried = time.monotonic()
        publish()
        try:
            await latest_release()
            state.update_error = ""  # an earlier try's, maybe of another version
            log.info("looked for a new version: %s", state.update["version"] or "none")
        except UpdateError as error:
            log.info("could not look for a new version: %s", error)
            state.update_check_error = error.code if asked else ""
        finally:
            state.update_step = ""
            publish()


async def look_anew():
    """Pre-releases are wanted now, or no longer: what was found by the other choice does not
    count as looked for, and a pre-release goes even where GitHub cannot be asked."""
    async with state.update_lock:
        keep = wanted(state.update["version"])
        state.update = {"checked": 0, "version": state.update["version"] if keep else "", "notes": state.update["notes"] if keep else ""}
        await asyncio.to_thread(save_found, state.update)
    await find_update(asked=True)


def check_zip(data, release):
    """How much it takes unpacked; UpdateError unless it is this release of this plugin,
    whole, and only what a plugin's zip holds."""
    import zipfile  # here: seldom needed
    if len(data) != release["size"] or hashlib.sha256(data).hexdigest() != release["sha256"]:
        raise UpdateError("invalid", "not the file GitHub has")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries, seen = archive.infolist(), set()
            unpacked = sum(entry.file_size for entry in entries)
            if unpacked > UPDATE_UNPACKED_BYTES:
                raise ValueError(f"{unpacked} bytes unpacked")
            for entry in entries:
                name = entry.filename.removesuffix("/")
                parts, kind = name.split("/"), stat.S_IFMT(entry.external_attr >> 16)
                if (parts[0] != UPDATE_FOLDER or {"", ".", ".."} & set(parts) or "\\" in name or name in seen
                        or kind not in (0, stat.S_IFREG, stat.S_IFDIR)):
                    raise ValueError(f"entry {entry.filename!r}")
                seen.add(name)
            missing = [name for name in UPDATE_NEEDS if f"{UPDATE_FOLDER}/{name}" not in seen]
            if missing or archive.testzip():  # which refuses encrypted ones
                raise ValueError(f"missing {missing}" if missing else "damaged")
            plugin, package = (json.loads(archive.read(f"{UPDATE_FOLDER}/{name}")) for name in ("plugin.json", "package.json"))
            if plugin["name"] != UPDATE_PLUGIN or package["version"] != release["version"]:
                raise ValueError(f"{plugin['name']} {package['version']}")
    except Exception as error:  # zipfile's own are many
        raise UpdateError("invalid", f"the zip: {error!r}") from error
    return unpacked


def keep_zip(data, release):
    """The checked zip's path, in a folder of root's."""
    unpacked = check_zip(data, release)
    remove_update_files()
    path = os.path.join(UPDATE_DIR, f"{UPDATE_FOLDER}-{release['version']}.zip")
    try:
        disk = os.statvfs(os.path.dirname(PLUGIN_DIR))
        if disk.f_bavail * disk.f_frsize < unpacked + UPDATE_SPARE_BYTES:
            raise UpdateError("space", "for the new version")
        make_private_dir(UPDATE_DIR)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600), "wb") as file:
            file.write(data)
    except OSError as error:
        remove_update_files()
        raise UpdateError("space" if error.errno in (errno.ENOSPC, errno.EDQUOT) else "unknown", error) from error
    return path


async def prepare_update(version):
    """Download version, the one whose notes were shown, for Decky to install: {"error": "",
    "path", "name", "version", "sha256"}. GitHub is asked anew, so nothing noted before
    counts; "changed": it has another one now, or none, and state.update is that."""
    async with state.update_lock:
        if update_busy():
            return {"error": "busy"}
        state.update_step, state.update_error, state.update_file = "getting", "", ""
        publish()
        try:
            release = await latest_release()
            if release is None or release["version"] != version:
                return {"error": "changed"}
            data = await fetch(release["url"], release["size"], UPDATE_ZIP_SEC)
            path = await asyncio.to_thread(keep_zip, data, release)
            if update_busy():  # begun meanwhile
                await asyncio.to_thread(remove_update_files)
                return {"error": "busy"}
            state.update_file = path
            log.info("version %s is ready for Decky to install", version)
            return {"error": "", "path": path, "name": UPDATE_PLUGIN, "version": version, "sha256": release["sha256"]}
        except UpdateError as error:
            log.warning("could not get version %s: %s", version, error)
            state.update_error = error.code
            return {"error": error.code}
        finally:
            state.update_step = ""
            publish()


async def hand_over_update():
    """Decky did not take the zip: its path in the user's download folder, for installing it
    from Decky's own menu, or "" where there is none or it cannot be put there."""
    state.update_error = "decky"
    publish()
    if not state.update_file:
        return ""
    _, folder = await asyncio.to_thread(run_user_sync, ["xdg-user-dir", "DOWNLOAD"], errors=False)
    folder = folder.strip()
    # The home folder: none is set.
    if not os.path.isabs(folder) or os.path.normpath(folder) == os.path.normpath(USER_HOME):
        folder = os.path.join(USER_HOME, "Downloads")
    path = os.path.join(folder, os.path.basename(state.update_file))

    def copy():
        with open(state.update_file, "rb") as file:
            return write_user_file(path, file.read())
    try:
        return path if await asyncio.to_thread(copy) else ""
    except OSError as error:
        log.warning("could not hand the zip over: %s", error)
        return ""


# Decky's end of the socket in this process (3.3.1 and 4.0.0): as Decky stops the plugin
# it closes its side, and UnixSocket._listen_for_method_call then reads "" over and over
# without giving the event loop a turn. What stops the plugin waits forever, _unload and
# _uninstall do not finish, and Decky kills the process 5 s on
# (SteamDeckHomebrew/decky-loader#975). Waiting there instead lets them; a Decky that
# stops reading at the end is not changed by it.
DECKY_SOCKET_MODULE = "decky_loader.localplatform.localsocket"


def mend_decky_socket():
    """True if mended now; False where there is no such loop, or it is mended already."""
    socket_class = getattr(sys.modules.get(DECKY_SOCKET_MODULE), "UnixSocket", None)
    read = getattr(socket_class, "_read_single_line", None)
    if read is None or getattr(read, "mended", False):
        return False

    @functools.wraps(read)
    async def read_single_line(self, reader):
        line = await read(self, reader)
        if not line and reader.at_eof():
            await asyncio.get_running_loop().create_future()  # until the process ends
        return line

    read_single_line.mended = True
    socket_class._read_single_line = read_single_line
    return True


def give_back_memory(libc="libc.so.6"):
    """Hands back to the system what compiling this file took, about 10 of 16 MiB, kept
    otherwise for as long as the plugin runs. None to give back when Decky read the
    bytecode the zip holds (build.py), but its Python may be another version."""
    gc.collect()
    try:
        ctypes.CDLL(libc).malloc_trim(0)
    except (OSError, AttributeError):  # not glibc
        return False
    return True


# Steam has gamescope write its screenshots, which turns those of an HDR game into SDR by
# itself. With another choice than the first one more of each is asked of gamescope then,
# the game's picture in HDR as it is, and saved beside Steam's: "plugin" converts it as an
# HDR game is recorded (game_hdr_shader), "avif" leaves its colors (SHOT_YUV_SCRIPT). Steam's
# own are never touched.
#
# gamescope does not tell of a screenshot, but names the thread that compresses it
# SCREENSHOT_WORKER, which the kernel tells of (its process connector) within 0-2 frames of
# the picture. Asked for any earlier, as Steam says it begins one, ours would take its place:
# Steam's was then gone 2 times in 3. Steam's file in /tmp comes once it is compressed, some
# 0.4 s later (2 s at 4K): what is asked for with that is the scene of then, for where the
# thread was not heard of. Any program can take a screenshot of gamescope's, so only one
# that Steam's file comes of is kept. (All measured on 2026-12-30, gamescope 3.17.2.)
#
# gamescope holds two of these pictures at most until they are written. With Steam's and
# ours in the works a further one of Steam's is dropped without a word: all there is is that
# Steam said it began and no thread came. Ours is then asked for once there is room.
HDR_SCREENSHOTS = ("gamescope", "plugin", "avif")
SCREENSHOT_DIR = os.path.join(USER_HOME, ".cache", "decky-screen-recorder", "screenshots")
SCREENSHOT_WORKER = b"gamescope-scrsh"
STEAM_TMP = "/tmp"
STEAM_SHOT_RE = re.compile(r"steam\w{6}\.(?:png|avif)", re.A)
SHOT_NAME_RE = re.compile(r"\w[\w.-]{0,150}", re.A)
# How long each step may take: gamescope's thread for a picture asked for, which has it asked
# for again; the file, on a busy CPU at 4K; Steam's after ours, and its word of that.
SHOT_THREAD_SEC, SHOT_TRIES = 1.0, 3
SHOT_FILE_SEC = 20
STEAM_SHOT_SEC = 10
# Steam says that it begins one 1-11 ms before the thread, but is heard 3-4 ms after that at
# the least: how long before or after its word the thread may come.
SHOT_HEARD_BEFORE_SEC, SHOT_HEARD_AFTER_SEC = 0.3, 0.1
SHOT_CONVERT_SEC = 60
# $1, gamescope's AVIF, as $2. gamescope keeps red, green and blue as they are (matrix 0), of
# which Windows' Photos shows the green alone, in red. As YUV it shows them right (told by the
# user, 2026-12-30): in full resolution and without loss, so within 3 of 1023 of what it was,
# at half the size. $3: the brightness it tells of (clli), or "". avifenc comes with libavif,
# which gamescope writes its own with.
SHOT_YUV_SCRIPT = (
    'ffmpeg -nostdin -v error -i "$1" -frames:v 1 -vf '
    'scale=out_color_matrix=bt2020nc:out_range=pc:flags=accurate_rnd+full_chroma_int,format=yuv444p10le '
    '-strict -1 -f yuv4mpegpipe - | avifenc --stdin --input-format y4m --cicp 9/16/9 ${3:+--clli "$3"} -s 8 -q 100 -j 4 "$2"\n'
)
# $1 into the folder $2 as $3, which is not there: whole or not at all.
SHOT_SAVE_SCRIPT = (
    't=$(mktemp -p "$2" ".$3.XXXXXX") || exit 1\n'
    'cat -- "$1" > "$t" && chmod 644 -- "$t" && mv -n -T -- "$t" "$2/$3"\n'
    '[ ! -e "$t" ] || { rm -f -- "$t"; exit 1; }\n'
)
# linux/inotify.h
IN_CLOSE_WRITE, IN_MOVED_TO, IN_CREATE, IN_Q_OVERFLOW, IN_IGNORED = 0x8, 0x80, 0x100, 0x4000, 0x8000
IN_ONLYDIR, IN_DONT_FOLLOW = 0x1000000, 0x2000000
# linux/connector.h and cn_proc.h
NETLINK_CONNECTOR, CN_IDX_PROC, PROC_EVENT_COMM = 11, 1, 0x200
PROC_LISTEN, PROC_IGNORE = 1, 2


def gamescope_processes():
    """The processes that write gamescope's screenshots: those with its window manager's thread."""
    found = set()
    for pid in filter(str.isdecimal, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/comm", "rb") as comm:
                if not comm.read().startswith(b"gamescope"):
                    continue
            for thread in os.listdir(f"/proc/{pid}/task"):
                with open(f"/proc/{pid}/task/{thread}/comm", "rb") as comm:
                    if comm.read().strip() == b"gamescope-xwm":
                        found.add(int(pid))
        except OSError:
            continue  # it has ended
    return found


def named_threads(packet):
    """(process, name) of each thread that took a name, from the process connector's
    message: nlmsghdr, cn_msg, proc_event."""
    at = 0
    while at + 16 <= len(packet):
        size, kind = struct.unpack_from("=IH", packet, at)
        if size < 16:
            return
        if kind == 3 and size >= 76 and at + size <= len(packet):  # NLMSG_DONE
            source, _, _, _, _, _, what, _, _, _, process, name = struct.unpack_from("=IIIIHHIIQii16s", packet, at + 16)
            if source == CN_IDX_PROC and what == PROC_EVENT_COMM:
                yield process, name.split(b"\0", 1)[0]
        at += (size + 3) & ~3


def file_events(data):
    """(watch, mask, name) of each event read from an inotify descriptor."""
    at = 0
    while at < len(data):
        watch, mask, _, size = struct.unpack_from("=iIII", data, at)
        yield watch, mask, os.fsdecode(data[at + 16:at + 16 + size].split(b"\0", 1)[0])
        at += 16 + size


async def within(event, seconds):
    """Whether event is set, by then at the latest."""
    try:
        await asyncio.wait_for(event.wait(), seconds)
    except asyncio.TimeoutError:
        return False
    return True


class Shot:
    """A screenshot of an HDR game, Steam's and ours. lost: gamescope dropped Steam's, so
    ours is of a little later, and nothing more comes from Steam."""

    def __init__(self, app, lost):
        self.at, self.app, self.lost = time.time(), app, lost
        self.choice = state.prefs["hdr_screenshots"]
        self.paper_white = PAPER_WHITES[state.prefs["hdr_screenshots_keep"]]
        self.file = os.path.join(SCREENSHOT_DIR, f"{time.time_ns()}.avif")  # ours, from gamescope
        self.converted = self.file + (".png" if self.choice == "plugin" else ".yuv.avif")
        self.copied = ""  # Steam's own AVIF, should it ever make one here, instead
        self.expected = lost  # Steam says that it takes one
        self.steams = ""  # the name of Steam's in STEAM_TMP
        self.name = ""  # and of the copy it keeps, without the extension
        self.folder = ""  # where that is, and ours goes
        self.arrived = asyncio.Event()  # ours is written
        self.followed = asyncio.Event()  # Steam's has begun to be,
        self.whole = asyncio.Event()  # and is written
        self.named = asyncio.Event()
        if lost:
            for told in (self.followed, self.whole, self.named):
                told.set()


class Screenshots:
    """One more picture of each screenshot Steam takes of an HDR game (HDR_SCREENSHOTS).
    Nothing runs with the default; else xprop does, and only while an HDR game is in front
    are gamescope's threads and Steam's files listened for."""

    def __init__(self):
        self.task = None  # watch
        self.setting = asyncio.Lock()  # follow_setting, one at a time
        self.wanted = False  # an HDR game is in front
        self.app = 0  # the game in front last
        self.folder = ""  # where Steam's copies go, as it said last
        self.threads = self.files = None  # the process connector's socket, and inotify's descriptor
        self.watches = {}  # its watches: SCREENSHOT_DIR's and STEAM_TMP's
        self.gamescopes = set()
        self.heard = collections.deque(maxlen=8)  # when threads came that Steam has not told of, each with its Shot
        self.own = None  # set by the thread for ours, from when that is asked for
        self.shots = []  # those not done with, oldest first
        self.tasks = set()  # take, for each
        self.turn = asyncio.Lock()  # one of ours at a time in gamescope
        self.saving = asyncio.Lock()
        self.steams_avif = False  # what Steam's last one was
        # What the frontend is to tell, once for each: "late", ours is saved in place of one of
        # Steam's that was dropped, or "failed".
        self.told = {"count": 0, "what": "", "file": ""}

    async def follow_setting(self):
        async with self.setting:
            wanted = state.prefs["hdr_screenshots"] != HDR_SCREENSHOTS[0]
            if self.task is not None and (not wanted or self.task.done()):
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
                self.task = None
            if wanted and self.task is None:
                self.task = asyncio.create_task(self.watch())

    async def stop(self):
        """As the plugin ends: what is not saved yet goes."""
        tasks = [task for task in (self.task, *self.tasks) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.close()

    async def watch(self):
        if not self.shots and os.path.lexists(SCREENSHOT_DIR):
            await asyncio.to_thread(remove_old_path, SCREENSHOT_DIR)  # of a plugin that was killed
        await follow_root_props((HDR_APP_PROP, FOCUSED_APP_PROP), self.read_props, lambda: self.listen(False))

    async def read_props(self, lines):
        hdr, games = False, frozenset()
        async for line in lines:
            line = line.decode(errors="replace")
            if line.startswith(HDR_APP_PROP):
                match = ROOT_PROP_RE.search(line)
                hdr = bool(match) and match.group(1) == "1"
            else:
                games = games_in(line)
                self.app = next(iter(games), self.app)
            self.listen(hdr and bool(games))

    def listen(self, wanted):
        self.wanted = wanted
        if wanted and self.files is None:
            self.open()
        elif not wanted and not self.shots:
            self.close()

    def open(self):
        """STEAM_TMP and SCREENSHOT_DIR, and gamescope's threads; without those what is
        asked for comes with Steam's file."""
        if not make_user_dir(SCREENSHOT_DIR):
            log.warning("no HDR screenshots: %s is not a plain folder of the user", SCREENSHOT_DIR)
            return
        libc = ctypes.CDLL(None, use_errno=True)
        files = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        watches = {folder: libc.inotify_add_watch(files, os.fsencode(folder), IN_ONLYDIR | IN_DONT_FOLLOW | mask)
                   for folder, mask in ((SCREENSHOT_DIR, IN_CLOSE_WRITE | IN_MOVED_TO),
                                        (STEAM_TMP, IN_CREATE | IN_CLOSE_WRITE | IN_MOVED_TO))}
        if min(watches.values()) < 0:
            log.warning("no HDR screenshots: %s", os.strerror(ctypes.get_errno()))
            if files >= 0:
                os.close(files)
            return
        self.files, self.watches = files, watches
        asyncio.get_running_loop().add_reader(files, self.read_files)
        self.open_threads()

    def open_threads(self):
        self.gamescopes = gamescope_processes()
        threads = None
        try:
            threads = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM | socket.SOCK_NONBLOCK, NETLINK_CONNECTOR)
            threads.bind((0, CN_IDX_PROC))
            self.ask_threads(threads, PROC_LISTEN)
        except OSError as error:
            log.warning("gamescope's screenshots are not heard of at once: %s", error)
            if threads is not None:
                threads.close()
            return
        self.threads = threads
        asyncio.get_running_loop().add_reader(threads, self.read_threads)

    @staticmethod
    def ask_threads(threads, what):
        """Listen for the names threads take, and for nothing else of theirs, or no more."""
        threads.sendto(struct.pack("=IHHIIIIIIHHII", 44, 3, 0, 0, threads.getsockname()[0],
                                   CN_IDX_PROC, 1, 0, 0, 8, 0, what, PROC_EVENT_COMM), (0, 0))

    def close_threads(self):
        threads, self.threads = self.threads, None
        if threads is not None:
            asyncio.get_running_loop().remove_reader(threads)
            with contextlib.suppress(OSError):
                self.ask_threads(threads, PROC_IGNORE)
            threads.close()

    def close(self):
        self.close_threads()
        files, self.files = self.files, None
        if files is not None:
            asyncio.get_running_loop().remove_reader(files)
            os.close(files)

    def read_threads(self):
        try:
            packet, (sender, _) = self.threads.recvfrom(65536)
        except BlockingIOError:
            return
        except OSError as error:  # some were missed (ENOBUFS)
            log.warning("listening anew for gamescope's screenshots: %s", error)
            self.close_threads()
            self.open_threads()
            return
        if sender == 0:  # the kernel
            for process, name in named_threads(packet):
                if name == SCREENSHOT_WORKER and process in self.gamescopes:
                    self.thread_came()

    def read_files(self):
        try:
            data = os.read(self.files, 65536)
        except BlockingIOError:
            return
        for watch, mask, name in file_events(data):
            if mask & (IN_Q_OVERFLOW | IN_IGNORED):
                log.warning("listening anew for screenshots' files")
                self.close()
                self.listen(self.wanted)
                return
            if watch == self.watches[SCREENSHOT_DIR]:
                for shot in self.shots:
                    if shot.file == os.path.join(SCREENSHOT_DIR, name):
                        shot.arrived.set()
            elif STEAM_SHOT_RE.fullmatch(name):
                self.steams_file(name, bool(mask & (IN_CLOSE_WRITE | IN_MOVED_TO)))

    def thread_came(self):
        if self.own is not None and not self.own.is_set():
            self.own.set()
            return
        self.heard.append((time.monotonic(), self.begin() if self.wanted else None))

    def was_heard(self, since):
        """Whether a thread came since then for the screenshot Steam tells of now: the latest."""
        while self.heard:
            at, shot = self.heard.pop()
            if at >= since:
                if shot is not None:
                    shot.expected = True
                return True
        return False

    def steams_file(self, name, whole):
        """Steam's file is there, and with whole it is written. They come in the order they
        were taken in, but one that Steam does not know of may be waited with in vain before
        them: zerocopy.Screenshot's, or another program's."""
        shot = next((shot for shot in self.shots if shot.steams == name), None)
        if shot is None:
            self.steams_avif = name.endswith(".avif")
            waiting = [shot for shot in self.shots if not shot.steams and not shot.lost]
            shot = next((shot for shot in waiting if shot.expected), next(iter(waiting), None))
            if shot is None:
                if not self.wanted:
                    return
                shot = self.begin()
            shot.steams = name
            shot.followed.set()
        if whole and not shot.whole.is_set():
            if self.steams_avif:
                copy = shot.file + ".steam"  # at once: Steam removes it when it is done
                code, output = run_user_sync(["cp", "--no-dereference", "--", os.path.join(STEAM_TMP, name), copy])
                if code == 0:
                    shot.copied = copy
                else:
                    log.warning("could not copy Steam's AVIF: %s", output.strip())
            shot.whole.set()

    async def started(self, folder):
        """Steam says it begins one, which a thread belongs to. One that none comes of while
        others are in the works is lost; ours is not asked for by this else."""
        self.keep_folder(folder)
        folder = self.folder
        if not self.wanted or self.threads is None:
            return
        since, at_work = time.monotonic() - SHOT_HEARD_BEFORE_SEC, self.at_work()
        if self.was_heard(since):
            return
        await asyncio.sleep(SHOT_HEARD_AFTER_SEC)
        if not self.was_heard(since) and self.wanted and at_work:
            log.info("gamescope dropped a screenshot of Steam's, with others in the works")
            self.begin(lost=True).folder = folder  # Steam says no more of it

    def written(self, folder, name):
        self.keep_folder(folder)
        shot = next((shot for shot in self.shots if shot.steams and not shot.named.is_set()), None)
        if shot is not None:
            name = os.path.splitext(os.path.basename(name))[0] if isinstance(name, str) else ""
            shot.name = name if SHOT_NAME_RE.fullmatch(name) else ""
            shot.folder = self.folder  # the next one may go to another
            shot.named.set()

    def keep_folder(self, folder):
        if isinstance(folder, str) and os.path.isabs(folder):
            self.folder = folder

    def at_work(self):
        """Whether gamescope is writing one, as far as is known."""
        return self.turn.locked() or any(not shot.whole.is_set() for shot in self.shots)

    def begin(self, lost=False):
        shot = Shot(self.app, lost)
        self.shots.append(shot)
        task = asyncio.create_task(self.take(shot))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return shot

    async def take(self, shot):
        """One of ours from gamescope to its place beside Steam's. Steam's file and its name
        are waited for also when ours has failed: they are not the next one's."""
        file = error = ""
        try:
            error = await self.receive(shot)
            if not await within(shot.followed, STEAM_SHOT_SEC):
                log.info("a screenshot of gamescope's that was not Steam's is left out")
                return
            await within(shot.named, STEAM_SHOT_SEC)
            if not error:
                async with self.saving:
                    file, error = await self.save(shot)
        except Exception as problem:
            log.exception("an HDR screenshot failed")
            error = str(problem) or type(problem).__name__
        finally:
            self.shots.remove(shot)
            if not self.wanted and not self.shots:
                self.close()
            await asyncio.to_thread(remove_user_paths, [shot.file, shot.converted, shot.copied])
        if error:
            log.warning("%s%s", SHOT_FAILED_LINE, error)
            self.tell("failed")
        elif file:
            log.info("HDR screenshot saved %s", file)
            if shot.lost:
                self.tell("late", os.path.basename(file))

    def tell(self, what, file=""):
        self.told = {"count": self.told["count"] + 1, "what": what, "file": file}
        publish()

    async def receive(self, shot):
        """Have gamescope write its picture into shot.file: "", or why it did not."""
        if self.steams_avif and not shot.lost:
            await within(shot.whole, SHOT_FILE_SEC)
            if shot.copied or not shot.steams:
                return ""
        async with self.turn:
            if shot.lost:
                for other in list(self.shots):
                    await within(other.whole, SHOT_FILE_SEC)
            try:
                for _ in range(SHOT_TRIES):
                    self.own = asyncio.Event()
                    # It says at once that it has asked.
                    code, output = await run_user(["gamescopectl", "screenshot", shot.file, "1"])
                    if code:
                        return f"gamescopectl: {output.strip()[-200:] or code}"
                    # Without a thread there was no room for it yet, as just after the last one's file.
                    if self.threads is None or await within(self.own, SHOT_THREAD_SEC) or shot.arrived.is_set():
                        return "" if await within(shot.arrived, SHOT_FILE_SEC) else "gamescope wrote no picture"
                return "gamescope took no picture"
            finally:
                self.own = None

    async def save(self, shot):
        """(its path, "") once it is beside Steam's, ("", why) if it could not be, or
        ("", "") if it is none in HDR after all."""
        source = shot.copied or shot.file
        code, output = await run_user(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                       "stream=width,height,color_transfer,color_space:stream_side_data=max_content,max_average",
                                       "-of", "default=noprint_wrappers=1", source])
        about = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
        if code or not {"width", "height"} <= about.keys():
            return "", f"gamescope's picture cannot be read: {output.strip()[-200:]}"
        if about.get("color_transfer") != "smpte2084":
            log.info("a screenshot is left as Steam has it, the game was not in HDR")
            return "", "it was not in HDR" if shot.lost else ""
        folder = shot.folder or self.folder
        if not folder:
            return "", "Steam's folder for screenshots is not known"
        problem = await check_output_dir(folder)
        if problem:
            return "", f"{folder}: {problem}"
        extension = ".avif"
        if shot.choice == "plugin":
            problem = await convert_screenshot(source, f"{about['width']}x{about['height']}", shot.converted, shot.paper_white)
            if problem:
                return "", problem
            source, extension = shot.converted, ".png"
        elif about.get("color_space") == "gbr":
            brightest = f"{about['max_content']},{about['max_average']}" if {"max_content", "max_average"} <= about.keys() else ""
            problem = await convert(["sh", "-c", SHOT_YUV_SCRIPT, "sh", source, shot.converted, brightest])
            if not problem:
                source = shot.converted
            else:  # still whole, for the apps that can show it
                log.warning("an HDR screenshot is saved as gamescope made it, in RGB: %s", problem)
        name = shot.name or f"{shot.app}_{time.strftime('%Y%m%d%H%M%S', time.localtime(shot.at))}"
        name = transfer_name(folder, f"{name}_hdr{extension}")
        code, output = await run_user(["sh", "-c", SHOT_SAVE_SCRIPT, "sh", source, folder, name], timeout=SAVE_TIMEOUT_SEC)
        return (os.path.join(folder, name), "") if code == 0 else ("", output.strip()[-200:] or f"exit {code}")


async def convert_screenshot(source, size, target, paper_white):
    """gamescope's HDR10 picture as an SDR PNG, by zerocopy.py: "", or why not."""
    shader = shader_memfd(game_hdr_shader(paper_white))
    try:
        return await convert([*ZEROCOPY_RUN, "--picture", source, size, target, "--shader-fd", str(shader),
                              "--render-node", display_devices()[1]], (shader,))
    finally:
        os.close(shader)


async def convert(command, fds=()):
    """Run the conversion of a screenshot as the user: "", or why it failed. All that it
    started ends with this, also as the plugin does."""
    starting = asyncio.ensure_future(asyncio.create_subprocess_exec(
        *as_user(command), env=clean_env(), stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT, pass_fds=fds, start_new_session=True))
    try:
        process = await asyncio.shield(starting)
    except asyncio.CancelledError:
        # It may run already, and have started others: asyncio would end only the first of them.
        process = await starting
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        await process.wait()
        raise
    try:
        output, _ = await asyncio.wait_for(process.communicate(), SHOT_CONVERT_SEC)
    except asyncio.TimeoutError:
        output = b"the conversion took too long"
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
    return "" if process.returncode == 0 else output.decode("utf-8", "replace").strip()[-200:] or f"exit {process.returncode}"


class Plugin:
    async def _main(self):
        global state
        mend_decky_socket()  # first: anything may be under way as Decky stops the plugin
        state = State()
        # First in its log file: how read_log knows what the lines after it mean.
        log.info("%s%s", LOADED_LINE, os.environ.get("DECKY_PLUGIN_VERSION", ""))
        load_prefs()
        refresh_latest()
        state.display_left = not await restore_after_crash()
        for old in (OLD_THUMB_DIR, os.path.join(SETTINGS_DIR, SHADER_NAME), os.path.join(SETTINGS_DIR, DECK_SHADER_NAME)):
            if os.path.lexists(old):
                await asyncio.to_thread(remove_old_path, old)
        if os.path.isdir(OLD_SHADER_CACHE):
            await asyncio.to_thread(shutil.rmtree, OLD_SHADER_CACHE, True)
        asyncio.create_task(recover_leftovers())
        asyncio.create_task(find_audio_encoders())
        asyncio.create_task(find_video_codecs())
        await asyncio.to_thread(load_found)
        state.update_task = asyncio.create_task(watch_updates())
        watch_buttons_if_wanted()
        if state.prefs["replay"]:
            set_replay(True)
        await state.screenshots.follow_setting()
        give_back_memory()  # last: after what loading leaves behind

    async def _unload(self):
        recording_server.stop()
        if state is not None:
            if state.update_task is not None:
                state.update_task.cancel()
            await state.screenshots.stop()
            # First, so that no press starts a recording after the last is finished.
            await stop_watching_buttons()
            # Its command is killed at once; clearing up after it takes long on a slow drive.
            transfer = asyncio.create_task(cancel_transfer())
            # The replay is not to start anew after the recording, which goes first: Decky
            # waits 5 s, and a clip still being saved can be saved later, while the
            # screen is to be put back.
            set_replay(False)
            await finish_recording()
            await stop_replay()
            await transfer

    async def _uninstall(self):
        """What can be made again goes with the plugin; recordings and settings stay.
        Decky calls this after _unload, for an update too, unless that is a ZIP chosen in
        its settings (remove_caches)."""
        await asyncio.to_thread(remove_caches)

    async def get_state(self):
        # Asked first as the frontend loads, which is as Steam starts.
        state.buttons_wake.set()
        await asyncio.gather(refresh_original_note(), refresh_screen())
        notice_save_folder_back()
        notice_display_left()
        return snapshot()

    async def list_recordings(self):
        """The save folder's recordings and the address the player loads them from.

        Thumbnails are made only now, as the list asks for them; stale ones go,
        but not while the save folder is missing (its drive out): its recordings
        are only away, and would need theirs made again.
        """
        present = await ensure_save_folder(asked=False)
        if state.saved and state.status == "idle":
            await asyncio.to_thread(remove_saved)
        items = list_recordings()
        refresh_latest(items)
        if present:
            await asyncio.to_thread(prune_thumbnails, [item["name"] for item in items])
        leftovers = leftover_captures()
        # Left while a recording ran (waiting then): saved now that it is idle.
        if state.status == "idle" and any(item["status"] == "recovering" for item in leftovers):
            asyncio.create_task(recover_leftovers())
        return {"base_url": await recording_server.start(), "items": items, "recovering": leftovers}

    async def viewer_usable(self):
        """Whether an HDR recording can be shown in HDR now."""
        return await viewer_usable()

    async def start_viewer(self, name, at, app, words=None):
        """What Steam's shortcut app is to run to show a recording in HDR, or None."""
        return await start_viewer(name, at, app, words)

    async def viewer_ended(self):
        return await asyncio.to_thread(viewer_result)

    async def delete_leftover(self, name):
        """Delete a capture that could not be recovered; the list as it is then."""
        deleted = await asyncio.to_thread(delete_leftover, name)
        return {"deleted": deleted, "items": list_recordings(), "recovering": leftover_captures()}

    async def delete_recording(self, name):
        deleted = isinstance(name, str) and await asyncio.to_thread(delete_recording, name)
        items = list_recordings()
        refresh_latest(items)
        return {"deleted": bool(deleted), "items": items}

    async def transfer_recordings(self, names, folder, mode):
        """Copy or move recordings to folder (mode "copy" or "move"), in the
        background; the state's transfer follows it. error is why it did not start."""
        error = await start_transfer(names, folder, mode)
        # The job's id, which the player waits on to close after a move.
        job_id = state.transfer["id"] if not error and state.transfer else None
        return {"error": error, "id": job_id, "state": snapshot()}

    async def trim_points(self, name):
        """Where a recording can be cut: "keys", the seconds a part can start at, and
        "duration"; None when that cannot be told."""
        path = find_recording(name) if isinstance(name, str) else None
        try:
            return await asyncio.to_thread(trim_points, path) if path else None
        except (OSError, ValueError) as error:
            log.warning("cannot trim %s: %s", path, error)
            return None

    async def trim_recording(self, name, start, end):
        """Save a recording's part from start to end, in seconds, as one of its own beside
        it, as transfer_recordings does; the transfer's name is what it is called."""
        error = await start_trim(name, start, end)
        job_id = state.transfer["id"] if not error and state.transfer else None
        return {"error": error, "id": job_id, "state": snapshot()}

    async def list_drives(self, start=""):
        """The internal drive and the mounted microSD cards and USB drives, for
        the folder pickers; start is the folder the picker would open on."""
        return drive_choices(start, unmounted_drives(await block_devices()))

    async def mount_drive(self, device):
        """Mount a card or USB drive list_drives showed as not mounted; the
        folder it is mounted on, or "" when that failed."""
        return {"path": await mount_drive(device)}

    async def removable_drives(self):
        """The cards and USB drives Safely Remove can take out."""
        return removable_drives()

    async def remove_drive(self, disk):
        """Make a drive removable_drives showed safe to pull out; error is why not."""
        return {"error": await remove_drive(disk)}

    async def cancel_transfer(self):
        await cancel_transfer()
        return snapshot()

    async def remount_save_folder(self):
        """The panel's Mount Again under a pulled-out or missing drive's error:
        mounts the save folder's drive (mount_save_folder) and saves what a
        capture left there, or says the drive is still not found."""
        if state.status != "idle":
            return snapshot()
        if await ensure_save_folder():
            state.error = ""
            state.error_detail = ""
            notice_save_folder_back()
        else:
            fail("remount_failed", output_dir())
        return snapshot()

    async def clear_error(self):
        state.error = ""
        state.error_detail = ""
        return snapshot()

    async def set_method(self, method):
        if method in METHODS and settings_open():
            state.prefs["method"] = method
            save_prefs()
        return snapshot()

    async def set_video_codec(self, codec):
        if codec in video_codecs() and settings_open():
            state.prefs["video_codec"] = codec
            save_prefs()
        return snapshot()

    async def set_hdr_games(self, games):
        if games in hdr_games_choices() and settings_open():
            state.prefs["hdr_games"] = games
            save_prefs()
        return snapshot()

    async def set_quality(self, quality):
        if quality in QUALITIES and settings_open():
            state.prefs["quality"] = quality
            save_prefs()
        return snapshot()

    async def set_custom_mbps(self, mbps):
        low, high = CUSTOM_MBPS_RANGE
        if isinstance(mbps, (int, float)) and settings_open():
            state.prefs["custom_mbps"] = int(min(max(round(mbps), low), high))
            save_prefs()
        return snapshot()

    async def set_fps(self, fps):
        if fps in FRAMERATES and settings_open():
            state.prefs["fps"] = fps
            save_prefs()
        return snapshot()

    async def set_max_height(self, height):
        if height in MAX_HEIGHTS and not isinstance(height, bool) and settings_open():
            state.prefs["max_height"] = height
            save_prefs()
        return snapshot()

    async def set_mic(self, enabled):
        async with state.mic_lock:  # one after the other, as they were asked
            # The replay's not while it starts or ends.
            replays = state.status == "idle" and not settings_open()
            async with state.lock if replays else contextlib.nullcontext():
                idle = state.status == "idle" and state.keeping is None
                if idle or await switch_mic(enabled is True):
                    state.prefs["mic"] = enabled is True
                    save_prefs()
        return snapshot()

    async def set_audio_codec(self, codec):
        if codec in audio_codecs() and settings_open():
            state.prefs["audio_codec"] = codec
            save_prefs()
        return snapshot()

    async def set_audio_kbps(self, kbps):
        if kbps in AUDIO_KBPS and not isinstance(kbps, bool) and settings_open():
            state.prefs["audio_kbps"] = kbps
            save_prefs()
        return snapshot()

    async def set_mic_mono(self, enabled):
        if settings_open():
            state.prefs["mic_mono"] = enabled is True
            save_prefs()
        return snapshot()

    async def set_sound(self, sound, enabled):
        if sound in SOUNDS:
            state.prefs["sounds"] = {**state.prefs["sounds"], sound: enabled is True}
            save_prefs()
        return snapshot()

    async def set_saved_toast(self, enabled):
        state.prefs["saved_toast"] = enabled is True
        save_prefs()
        return snapshot()

    async def set_hdr_screenshots_keep(self, enabled):
        state.prefs["hdr_screenshots_keep"] = bool(enabled)
        save_prefs()
        return snapshot()

    async def set_hdr_screenshots(self, choice):
        if choice in HDR_SCREENSHOTS:
            state.prefs["hdr_screenshots"] = choice
            save_prefs()
            await state.screenshots.follow_setting()
        return snapshot()

    async def screenshot_started(self, folder):
        """Steam has begun a screenshot; folder: where it saves copies of them."""
        await state.screenshots.started(folder)

    async def screenshot_written(self, folder, name):
        """Steam is done with one, and calls its copy name."""
        state.screenshots.written(folder, name)

    async def screenshot_folder_problem(self, folder):
        """Why no screenshots can be saved in Steam's folder for them: "missing",
        "unwritable", or ""."""
        problem = await check_output_dir(folder) if isinstance(folder, str) and os.path.isabs(folder) else ""
        return {"problem": {"not a folder": "missing", "not writable": "unwritable"}.get(problem, "")}

    async def set_update_check(self, enabled):
        state.prefs["update_check"] = enabled is True
        save_prefs()
        return snapshot()

    async def set_update_prereleases(self, enabled):
        if state.prefs["update_prereleases"] != (enabled is True):
            state.prefs["update_prereleases"] = enabled is True
            save_prefs()
            await look_anew()
        return snapshot()

    async def check_update(self, asked):
        """Look for a new version: now if asked, else, as the panel comes up, when it is
        time to and nothing is recorded."""
        if asked is True or (update_due() and not update_busy()):
            await find_update(asked is True)
        return snapshot()

    async def get_update_notes(self):
        """The new version's notes, as they are on GitHub, and where that is."""
        version = state.update["version"]
        return {"version": version, "notes": state.update["notes"],
                "page": f"https://github.com/{UPDATE_REPO}/releases/tag/v{version}" if version else ""}

    async def prepare_update(self, version):
        return await prepare_update(version)

    async def hand_over_update(self):
        return {"path": await hand_over_update()}

    async def set_shortcut(self, enabled):
        state.prefs["shortcut"] = enabled is True
        save_prefs()
        watch_buttons_if_wanted()
        return snapshot()

    async def set_shortcut_buttons(self, buttons):
        buttons = shortcut_buttons(buttons)
        if buttons and buttons != state.prefs["replay_shortcut_buttons"]:
            state.prefs["shortcut_buttons"] = buttons
            save_prefs()
        return snapshot()

    async def set_replay(self, enabled):
        """The instant replay on or off; on, it stays so until it is turned off or fails."""
        if enabled is True:
            state.error = state.error_detail = ""
        state.prefs["replay"] = enabled is True
        save_prefs()
        set_replay(enabled is True)
        return snapshot()

    async def save_replay(self):
        """Save the last seconds; asked is False when nothing is kept, or enough is being saved."""
        return {"asked": save_replay(), "state": snapshot()}

    async def set_replay_seconds(self, seconds):
        if seconds in REPLAY_SECONDS:
            state.prefs["replay_seconds"] = seconds
            save_prefs()
        return snapshot()

    async def set_replay_game_only(self, enabled):
        """Also while the replay runs: it goes on, with what is kept."""
        state.prefs["replay_game_only"] = enabled is True
        save_prefs()
        state.replay_wake.set()
        tell_view()
        return snapshot()

    async def set_replay_achievements(self, enabled):
        """Also while the replay runs."""
        state.prefs["replay_achievements"] = enabled is True
        save_prefs()
        if not enabled:
            drop_achieved()
        return snapshot()

    async def achievement_reached(self):
        """For the frontend, which hears of it from Steam."""
        return note_achievement()

    async def set_replay_store(self, store):
        if store in REPLAY_STORES:
            state.prefs["replay_store"] = store
            save_prefs()
        return snapshot()

    async def set_replay_shortcut(self, enabled):
        state.prefs["replay_shortcut"] = enabled is True
        save_prefs()
        watch_buttons_if_wanted()
        return snapshot()

    async def set_replay_shortcut_buttons(self, buttons):
        """Not the recording shortcut's: the state then has those from before."""
        buttons = shortcut_buttons(buttons)
        if buttons and buttons != state.prefs["shortcut_buttons"]:
            state.prefs["replay_shortcut_buttons"] = buttons
            save_prefs()
        return snapshot()

    async def capture_shortcut(self):
        """The buttons pressed together next, once all are let go: [] when none were
        in time, or the choosing was left (cancel_shortcut_capture)."""
        return {"buttons": await capture_shortcut()}

    async def cancel_shortcut_capture(self):
        if state.shortcut_capture is not None:
            state.shortcut_capture.finish([])
        return snapshot()

    async def set_close_on_start(self, enabled):
        state.prefs["close_on_start"] = enabled is True
        save_prefs()
        return snapshot()

    async def set_tools(self, enabled):
        if isinstance(enabled, bool):
            state.prefs["tools"] = enabled
            save_prefs()
        return snapshot()

    async def get_log(self):
        """What the log files say of recordings and problems, for the log view, which
        is what note_fallback pointed to."""
        if fallback_unseen():
            for told in state.prefs["fallbacks"].values():
                told["seen"] = True
            save_prefs()
        return {"entries": await asyncio.to_thread(read_log), "recording": state.status in ("recording", "saving")}

    async def set_mic_mode(self, mode):
        if mode in MIC_MODES and settings_open():
            state.prefs["mic_mode"] = mode
            save_prefs()
        return snapshot()

    async def set_color_labelset(self, labelset):
        state.color_labelset = labelset if isinstance(labelset, int) else None
        return snapshot()

    async def set_output_dir(self, path):
        """Save recordings to path, or to the default folder when path is empty."""
        if state.status != "idle":
            return snapshot()
        path = path if isinstance(path, str) else ""
        if path:
            path = os.path.realpath(path)
            problem = await check_output_dir(path)
            if problem:
                fail("output_invalid", f"{path}: {problem}")
                return snapshot()
        state.prefs["output_dir"] = path if path != OUTPUT_DIR else ""
        save_prefs()
        refresh_latest()
        return snapshot()

    async def set_hdr_peak(self, nits):
        low, high = hdr_peak_range()
        if isinstance(nits, (int, float)) and not isinstance(nits, bool) and settings_open():
            peak = int(min(max(round(nits / 10) * 10, low), high))
            # The top itself follows the display from then on.
            state.prefs["hdr_peak"] = None if peak == high else peak
            state.prefs["hdr_peak_top"] = None if peak == high else high
            save_prefs()
        return snapshot()

    async def set_hdr_paper_white(self, nits):
        if nits in PAPER_WHITES and settings_open():
            state.prefs["hdr_paper_white"] = nits
            save_prefs()
        return snapshot()

    async def set_original_colors(self, when):
        if when in ORIGINAL_COLORS and settings_open():
            state.prefs["original_colors"] = when
            save_prefs()
        return snapshot()

    async def start(self):
        await start_recording()
        return snapshot()

    async def stop(self):
        await finish_recording()
        return snapshot()
