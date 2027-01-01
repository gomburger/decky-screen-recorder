#!/usr/bin/env python3
"""Capture without copies. KMS, the user's side: the screen's framebuffers, handed
over by the plugin (root) as DMA-BUFs and only read here, are drawn by OpenGL ES
through the plugin's HDR shaders straight into VAAPI surfaces, which libavcodec's
h264_vaapi (or hevc_vaapi, --video-codec) encodes, at a constant frame rate, into a
Matroska file (--output) that libavformat writes as the plugin's ffmpeg captures write
theirs.
KMS planes (--planes CARD): the game and each overlay as gamescope hands them
to the display, blended here the way the display does it, so gamescope need not
composite them into one first (composite_force, which costs the game frames). Which
buffer a plane shows, where, and the screen's refreshes are read here, without root;
the plugin hands over the buffers. What is not SDR goes through the plugin's shader
for it (--hook) before the overlays: an HDR game's HDR10 picture, and gamescope's own
picture of such a game or, on an HDR display, of anything. --video-codec hdr10 records
HDR10 instead (HEVC in 10 bits, BT.2020, PQ): an HDR game's picture as it is, and SDR
put in it with its white at SDR_WHITE_NITS.
PipeWire (--pipewire WxH): the same from gamescope's stream, its frames taken as
DMA-BUFs through libpipewire (Stream), without the plugin or root.

No frame is copied through the CPU. There is no compiler on SteamOS, so it is Python and ctypes:
libEGL, libGLESv2, libgbm, libva, libpipewire and FFmpeg's libavcodec/libavutil/libavformat.
FFmpeg's structures are reached by offset, from FFmpeg 8.1 and 9.0 headers (MAJORS;
FFmpeg keeps public layouts within a major version), and checked against fields its
options and functions set (check()). Another major: exit EXIT_UNSUPPORTED, and the
plugin records through GStreamer.

Protocol on --socket-fd (SOCK_SEQPACKET), with --planes: send PLANES_REQUEST, get
PLANES_COUNT and that many PLANE_REPLYs, with one fd per buffer plane (SCM_RIGHTS).
COMPOSITED and APART tell the plugin what gamescope does, and GAME_IS_HDR that an HDR
game's picture has come where there was none before, without an answer.
SCREEN_CHANGED and the new mode (SCREEN_MODE), once the screen is another one (a
monitor plugged in or out, or HDR turned on or off for it), gets the shaders for it: JSON [[kind, in_mode], ...], each with an fd, as --hook's.

stderr speaks like the plugin's ffmpeg captures (ProcessLog): "[info] ... start:
<real time>" for the first frame, "frame=N" as frames are encoded, "[error] ..."
on failure, and before that "progress=end", as nothing more is recorded: ending the file
can take a slow card long (say_over). SIGINT or SIGTERM ends it, after the frames so far are written.

--sound and --mic record the game's sound and the microphone too, each into a Matroska
file of its own (sound.py, in threads), from before the video's first frame to after its
last. Their lines on stderr are the same with "sound: " or "mic: " after the level. One
that fails ends alone, and the video goes on. Asked for on stdin, a line of JSON, {"mic":
[DEVICE, PATH]} turns the microphone on and {"mic": null} off, also where --mic did not
begin it; while it is off its device is closed, and its file gets silence. --check says
with NO_SOUND, and exits 0, where the sound is for the plugin's ffmpeg to record.

--replay SECONDS BYTES DIR: an instant replay. Nothing is written but on request: the last
SECONDS, as many of them as BYTES hold, are kept in files without names in DIR, encoded
(Replay). --output's, --sound's and --mic's PATHs are then names in the folder of each
save. Asked for on stdin too: {"save": FOLDER} writes what is kept into FOLDER, there
already, with the tracks' start times (STARTS_FILE), and is answered on stderr with
"saved" or "not saved" and JSON, FOLDER locked (flock) until then, and what is kept begins
anew. With "back": SECONDS as well it is only the last SECONDS, from the keyframe before
them up to now, and all that is kept stays. {"keep": DIR, "bytes": BYTES} keeps what comes
from then on in DIR; {"forget": TIME} lets go of what is kept from before TIME (real, in
seconds), as of another game, while the recording goes on.
{"record": FOLDER} has a recording made of it as well, in FOLDER, there already, from the
next keyframe on (Recorded): the files of a capture without --replay, with STARTS_FILE. It
is answered with "recording" and JSON at its first frame; {"record": null} ends it, and
"recorded" and JSON tell that its files are whole, or what ended it before.

--view all|game: with --planes, what the replay shows of the screen (View): all of it, or the
game without what gamescope and Steam put over it. Asked for on stdin as well: {"view":
"all"}, "game", also as another game comes in front, or "hold" for the game's last picture
while none is. With --pipewire it is "all" or the game's number (StreamView), whatever is in
front. A recording made of the replay has all of the screen, and so has the replay then.

--picture AVIF WxH PNG: one HDR10 picture converted to SDR through --shader-fd, for the
HDR screenshots; nothing is recorded.

--size WxH: the video's size, the picture scaled into it; else it is the screen's.

usage: zerocopy.py --check
       zerocopy.py --picture AVIF WxH PNG --shader-fd N [--render-node PATH]
       zerocopy.py --output PATH --socket-fd N --planes CARD --kbps K [--fps F] [--size WxH]
                   [--render-node PATH] [--hook KIND FD IN_MODE]... [--hdr]
       zerocopy.py --output PATH --pipewire WxH --kbps K [--fps F] [--render-node PATH]
       each with [--video-codec {h264,hevc,hdr10}] [--hdr-peak NITS] [--sound DEVICE PATH] [--mic DEVICE PATH [--mic-mono]] [--audio-codec {aac,opus}] [--audio-kbps K]
                 [--replay SECONDS BYTES DIR [--view {all,game,APP}]]
"""
import argparse
import array
import collections
import ctypes as C
import fcntl
import functools
import json
import os
import resource
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

RENDER_NODE = "/dev/dri/renderD128"
PLANES_REQUEST = b"p"
# Said to the plugin without an answer: gamescope composites the screen into one
# picture from here on, or shows its planes apart again.
COMPOSITED, APART = b"c", b"a"
GAME_IS_HDR = b"h"
SCREEN_CHANGED = b"d"
# width, height, as the display itself counts them; whether it takes HDR10 (Display.output_hdr)
SCREEN_MODE = struct.Struct("=2IB")
PLANES_COUNT = struct.Struct("<I")
# Display plane, CRTC, fb id, width, height, DRM fourcc, modifier, buffer planes, offsets[4], pitches[4].
PLANE_REPLY = struct.Struct("<IIIIIIQI4I4I")
# The majors known here of (libavcodec, libavutil, libavformat), the newest first: FFmpeg
# 9.0 and 8.1. The fields used here sit at the same offsets in both (their headers,
# 2026-12-21: 9.0 drops only AVCodecContext.properties, after them).
MAJORS = ((63, 61, 63), (62, 60, 62))
EXIT_UNSUPPORTED = 3
# --check's words before why sound.py does not work here (main.NO_SOUND_RE).
NO_SOUND = "zerocopy: no sound here: "
# The plugin kills this STOP_TIMEOUT_SEC (10) after asking it to end.
SOUND_STOP_SEC = 3
# Without a picture for this long, capture has failed.
NO_FRAME_LIMIT_SEC = 1.0
# Longer while the screen changes to another one. A monitor unplugged and plugged in,
# four changes: a plane was lit all along, refreshes could not be waited for during
# 0.23-0.39 s (2026-12-14).
SCREEN_CHANGE_LIMIT_SEC = 5.0
# How often the screen's output is looked at for HDR turned on or off, which keeps
# the mode. gamescope tells it on its own X property 37-52 ms before (2026-12-17).
OUTPUT_CHECK_SEC = 0.05
# After gamescope tells of the game in front, Steam's picture is on its plane for about a
# frame more, and then both blend into each other, composited, for 0.22 s (2026-12-30).
VIEW_SETTLE_SEC = 0.1
VIEW_FADE_SEC = 0.4
VIEW_LIMIT_SEC = 0.5  # for all of the screen to be in the video, before a recording of it
PROGRESS_EVERY_SEC = 0.5
SURFACES = 8
# Stream keeps textures for this many of the stream's buffers, the least recently drawn
# going first: gamescope cycles through a few, and one that makes new ones would
# otherwise pin the old ones in memory until the capture ends.
TEXTURES = 8

# gamescope sends a frame only when the app in front draws one, so a paused app
# sends none, whatever Steam's menus over it do. Without one this long after the
# start, the first picture is gamescope's own screenshot: the same picture, byte
# for byte, in about 0.25 s (SDR on Deck OLED, 2026-12-13).
FIRST_FRAME_SEC = 0.3
SCREENSHOT_LIMIT_SEC = 3.0
# The first connection after the screen changed size gets a frame told in the old
# size, its buffer in the new one (gamescope 3.16.30.2, 2026-12-14). Such frames are
# left out, and more than this many in a row end the capture.
MISFIT_LIMIT = 10
# KMS planes. The plugin is asked for each buffer again this often, and at once for
# one not known, or not on screen for BUFFER_STALE_SEC: its fb id may be another
# buffer's by now. A new one has the others asked for again too, as each next shows:
# a launcher's end gave ids of its last black pictures to the game's buffers at once,
# and black came between the game's pictures for 13 s (2026-12-24). A texture pins its
# buffer in memory, so one not on screen for BUFFER_KEPT_SEC goes: a game may make new
# ones as it runs (one a minute, 4.5 MB each, 2026-12-14). Never more than
# PLANE_TEXTURES: each overlay cycles through its own.
PLANES_REFRESH_SEC = 0.5
BUFFER_STALE_SEC = 0.25
BUFFER_KEPT_SEC = 10
PLANE_TEXTURES = 24
MAX_LAYERS = 8
# How far from its place in the video a new frame may be, in frames (Pacer).
EARLY, LATE = 0.6, 0.6
# A game that keeps the GPU busy holds up whatever is drawn beside it, by one of its own
# pictures (36 ms at 27 fps). Drawn for every frame, the video fell behind for as long as
# it went on, minutes of it, and the sound was off (2026-12-24). So a picture is drawn
# once and encoded for all the frames due.

# What a picture goes through before the plugin's shader: BT.2020 to BT.709 primaries in
# linear light, from gamma 2.2 (IN_GAMMA22, Deck OLED) or PQ (IN_PQ). IN_NONE: the shader
# reads the buffer as it is, and its own gamut matrix maps the primaries (Deck
# OLED's panel primaries, or a narrow display's SDR from BT.2020). Colors outside BT.709
# are clipped. IN_SCRGB: an HDR game's half floats, BT.709 already, linear, 1.0 for 80
# nits; for a shader that takes PQ.
IN_NONE, IN_GAMMA22, IN_PQ, IN_SCRGB = 0, 1, 2, 3
# BT.709 RGB from BT.2020 RGB, D65 (main.xyz_from_rgb; tests check it).
TO_709 = ((1.6604910021084347, -0.5876411387885496, -0.07284986331988484),
          (-0.12455047452159052, 1.1328998971259598, -0.008349422604369487),
          (-0.01815076335490522, -0.10057889800800739, 1.1187296613629125))
# And back, for HDR10.
TO_2020 = ((0.6274038959, 0.3292830384, 0.0433130657),
           (0.0690972894, 0.9195403951, 0.0113623156),
           (0.0163914389, 0.0880133079, 0.8955952532))
# The white of SDR in an HDR10 video: BT.2408's reference white.
SDR_WHITE_NITS = 203


def fourcc(name):
    return int.from_bytes(name.encode("ascii"), "little")


DRM_FORMAT_R8, DRM_FORMAT_GR88 = fourcc("R8  "), fourcc("GR88")
DRM_FORMAT_R16, DRM_FORMAT_GR1616 = fourcc("R16 "), fourcc("GR32")  # P010's planes


def say(text):
    # In one write, unlike print's: the sound's threads speak too.
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def log(level, text):
    say(f"[{level}] {text}")


def say_over():
    """Nothing more is recorded, told before the file is closed: a FAT card's holds that up
    until all of it is written (12 s, 2027-01-01), and it looked like a recording meanwhile."""
    try:
        say("progress=end")
    except OSError:
        pass  # the plugin was killed


# ---- OpenGL ES on a GBM device, with DMA-BUF images ----

vp, u32 = C.c_void_p, C.c_uint32
EGL_NONE = 0x3038
# Per buffer plane: fd, offset, pitch, modifier low and high (EGL_EXT_image_dma_buf_import(_modifiers)).
EGL_PLANE_ATTRS = ((0x3272, 0x3273, 0x3274, 0x3443, 0x3444), (0x3275, 0x3276, 0x3277, 0x3445, 0x3446),
                   (0x3278, 0x3279, 0x327A, 0x3447, 0x3448), (0x3440, 0x3441, 0x3442, 0x3449, 0x344A))
GL_TEXTURE_2D, GL_FRAMEBUFFER = 0x0DE1, 0x8D40


class Gles:
    """A surfaceless GLES 3 context on the render node."""

    def __init__(self, node=RENDER_NODE):
        self.egl = C.CDLL("libEGL.so.1")
        self.gl = C.CDLL("libGLESv2.so.2")
        self.gbm = C.CDLL("libgbm.so.1")
        egl, gl = self.egl, self.gl
        self.gbm.gbm_create_device.restype = vp
        self.gbm.gbm_create_device.argtypes = [C.c_int]
        egl.eglGetPlatformDisplay.restype = vp
        egl.eglGetPlatformDisplay.argtypes = [u32, vp, vp]
        egl.eglInitialize.argtypes = [vp, vp, vp]
        egl.eglBindAPI.argtypes = [u32]
        egl.eglCreateContext.restype = vp
        egl.eglCreateContext.argtypes = [vp, vp, vp, vp]
        egl.eglMakeCurrent.argtypes = [vp, vp, vp, vp]
        egl.eglGetProcAddress.restype = vp
        egl.eglGetProcAddress.argtypes = [C.c_char_p]
        egl.eglQueryString.restype = C.c_char_p
        egl.eglQueryString.argtypes = [vp, C.c_int]
        gl.glGetUniformLocation.argtypes = [u32, C.c_char_p]
        gl.glGetShaderInfoLog.argtypes = [u32, C.c_int, vp, C.c_char_p]
        gl.glGetProgramInfoLog.argtypes = [u32, C.c_int, vp, C.c_char_p]
        self.fd = os.open(node, os.O_RDWR | os.O_CLOEXEC)
        self.device = self.gbm.gbm_create_device(self.fd)
        if not self.device:
            raise RuntimeError("no GBM device")
        self.display = egl.eglGetPlatformDisplay(0x31D7, self.device, None)  # EGL_PLATFORM_GBM_KHR
        if not self.display or not egl.eglInitialize(self.display, None, None):
            raise RuntimeError(f"EGL did not start ({egl.eglGetError():#x})")
        extensions = (egl.eglQueryString(self.display, 0x3055) or b"").decode()
        for needed in ("EGL_EXT_image_dma_buf_import_modifiers", "EGL_KHR_surfaceless_context",
                       "EGL_KHR_no_config_context"):
            if needed not in extensions:
                raise RuntimeError(f"EGL has no {needed}")
        egl.eglBindAPI(0x30A0)  # EGL_OPENGL_ES_API
        attrs = (C.c_int * 3)(0x3098, 3, EGL_NONE)  # EGL_CONTEXT_MAJOR_VERSION 3
        self.context = egl.eglCreateContext(self.display, None, None, attrs)
        if not self.context or not egl.eglMakeCurrent(self.display, None, None, self.context):
            raise RuntimeError(f"no GLES 3 context ({egl.eglGetError():#x})")
        self.create_image = C.CFUNCTYPE(vp, vp, vp, u32, vp, C.POINTER(C.c_int32))(
            egl.eglGetProcAddress(b"eglCreateImageKHR"))
        self.destroy_image = C.CFUNCTYPE(C.c_uint, vp, vp)(egl.eglGetProcAddress(b"eglDestroyImageKHR"))
        self.target_texture = C.CFUNCTYPE(None, u32, vp)(egl.eglGetProcAddress(b"glEGLImageTargetTexture2DOES"))

    def image(self, fds, format_, width, height, offsets, pitches, modifier):
        """An EGLImage of a DMA-BUF: one fd, offset and pitch per buffer plane."""
        attrs = [0x3057, width, 0x3056, height, 0x3271, format_]  # width, height, EGL_LINUX_DRM_FOURCC_EXT
        for plane, (fd, offset, pitch) in enumerate(zip(fds, offsets, pitches)):
            a_fd, a_offset, a_pitch, a_low, a_high = EGL_PLANE_ATTRS[plane]
            attrs += [a_fd, fd, a_offset, offset, a_pitch, pitch,
                      a_low, modifier & 0xFFFFFFFF, a_high, modifier >> 32]
        attrs.append(EGL_NONE)
        values = (C.c_int32 * len(attrs))(*[a - (1 << 32) if a >= 1 << 31 else a for a in attrs])
        image = self.create_image(self.display, None, 0x3270, None, values)  # EGL_LINUX_DMA_BUF_EXT
        if not image:
            raise RuntimeError(f"EGL did not take the buffer ({self.egl.eglGetError():#x}, "
                               f"{format_.to_bytes(4, 'little').decode('ascii', 'replace')} {modifier:#x})")
        return image

    def texture(self, image):
        gl = self.gl
        texture = C.c_uint()
        gl.glGenTextures(1, C.byref(texture))
        gl.glBindTexture(GL_TEXTURE_2D, texture)
        self.target_texture(GL_TEXTURE_2D, image)
        for name in (0x2801, 0x2800):  # MIN and MAG filters: nearest
            gl.glTexParameteri(GL_TEXTURE_2D, name, 0x2600)
        for name in (0x2802, 0x2803):  # wrap: clamp to edge
            gl.glTexParameteri(GL_TEXTURE_2D, name, 0x812F)
        return texture.value

    def pixels(self, width, height, pixels):
        """A texture of 8-bit RGBA."""
        gl, texture = self.gl, C.c_uint()
        gl.glGenTextures(1, C.byref(texture))
        gl.glBindTexture(GL_TEXTURE_2D, texture)
        gl.glTexImage2D(GL_TEXTURE_2D, 0, 0x8058, width, height, 0, 0x1908, 0x1401, pixels)  # RGBA8
        for name in (0x2802, 0x2803):  # wrap: clamp to edge
            gl.glTexParameteri(GL_TEXTURE_2D, name, 0x812F)
        return texture.value

    def delete_texture(self, texture):
        self.gl.glDeleteTextures(1, C.byref(C.c_uint(texture)))

    def framebuffer(self, texture):
        gl = self.gl
        framebuffer = C.c_uint()
        gl.glGenFramebuffers(1, C.byref(framebuffer))
        gl.glBindFramebuffer(GL_FRAMEBUFFER, framebuffer)
        gl.glFramebufferTexture2D(GL_FRAMEBUFFER, 0x8CE0, GL_TEXTURE_2D, texture, 0)  # COLOR_ATTACHMENT0
        status = gl.glCheckFramebufferStatus(GL_FRAMEBUFFER)
        if status != 0x8CD5:  # FRAMEBUFFER_COMPLETE
            raise RuntimeError(f"cannot draw into the surface ({status:#x})")
        return framebuffer.value

    def program(self, vertex, fragment):
        gl = self.gl

        def compiled(kind, source):
            shader = gl.glCreateShader(kind)
            text = (C.c_char_p * 1)(source.encode())
            gl.glShaderSource(shader, 1, text, None)
            gl.glCompileShader(shader)
            ok = C.c_int()
            gl.glGetShaderiv(shader, 0x8B81, C.byref(ok))  # COMPILE_STATUS
            if not ok.value:
                info = C.create_string_buffer(4096)
                gl.glGetShaderInfoLog(shader, 4096, None, info)
                raise RuntimeError("shader: " + info.value.decode("utf-8", "replace").strip())
            return shader

        program = gl.glCreateProgram()
        gl.glAttachShader(program, compiled(0x8B31, vertex))
        gl.glAttachShader(program, compiled(0x8B30, fragment))
        gl.glLinkProgram(program)
        ok = C.c_int()
        gl.glGetProgramiv(program, 0x8B82, C.byref(ok))  # LINK_STATUS
        if not ok.value:
            info = C.create_string_buffer(4096)
            gl.glGetProgramInfoLog(program, 4096, None, info)
            raise RuntimeError("shader link: " + info.value.decode("utf-8", "replace").strip())
        return program


# ---- The conversion: the plugin's shader, then BT.709 limited-range NV12 ----

VERTEX = """#version 300 es
void main() {
    vec2 p = vec2(float((gl_VertexID << 1) & 2), float(gl_VertexID & 2));
    gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}
"""
# The plugin's shaders are libplacebo hooks: hook() reads HOOKED_texOff(0).
PASS_THROUGH = "vec4 hook() { return HOOKED_texOff(0); }\n"


def mat3_glsl(rows):
    return "mat3(" + ", ".join(f"{rows[r][c]:.10f}" for c in range(3) for r in range(3)) + ")"


def conversion(in_mode):
    """GLSL to_hook(): a color of the buffer as the plugin's shader expects it (IN_*)."""
    return f"""const int IN_MODE = {int(in_mode)};
const mat3 TO_709 = {mat3_glsl(TO_709)};
vec3 pq_eotf(vec3 e) {{
    vec3 p = pow(max(e, 0.0), vec3(1.0 / 78.84375));
    return pow(max(p - 0.8359375, 0.0) / (18.8515625 - 18.6875 * p), vec3(1.0 / 0.1593017578125));
}}
vec3 pq_oetf(vec3 y) {{
    vec3 p = pow(max(y, 0.0), vec3(0.1593017578125));
    return pow((0.8359375 + 18.8515625 * p) / (1.0 + 18.6875 * p), vec3(78.84375));
}}
vec4 to_hook(vec4 c) {{
    if (IN_MODE == {IN_GAMMA22})
        c.rgb = pow(clamp(TO_709 * pow(c.rgb, vec3(2.2)), 0.0, 1.0), vec3(1.0 / 2.2));
    else if (IN_MODE == {IN_PQ})
        c.rgb = pq_oetf(clamp(TO_709 * pq_eotf(c.rgb), 0.0, 1.0));
    else if (IN_MODE == {IN_SCRGB})
        c.rgb = pq_oetf(clamp(c.rgb * 80.0 / 10000.0, 0.0, 1.0));
    return c;
}}
"""


# A texture scaled: linear, and past half size the mean of four such reads, which
# would leave source pixels out between them. step: one pixel of the video in uv.
SCALED = """vec4 scaled(sampler2D t, vec2 uv, vec2 step) {
    if (all(lessThanEqual(step * vec2(textureSize(t, 0)), vec2(2.01)))) return textureLod(t, uv, 0.0);
    vec4 d = vec4(step, -step) * 0.25;
    return 0.25 * (textureLod(t, uv + d.xy, 0.0) + textureLod(t, uv + d.xw, 0.0)
                   + textureLod(t, uv + d.zy, 0.0) + textureLod(t, uv + d.zw, 0.0));
}
"""


def color_shader(hook, in_mode, fitted=False):
    """What the fragment shaders around a libplacebo hook's text begin with: color_at(),
    the converted picture, and frag, to put it in. fitted: the picture scaled into the
    place given (x, y, width, height), black around it; otherwise it is taken pixel for
    pixel."""
    fetch = ("""vec2 uv = (vec2(at) + 0.5 - place.xy) / place.zw;
    if (any(lessThan(uv, vec2(0.0))) || any(greaterThan(uv, vec2(1.0)))) return vec4(0.0, 0.0, 0.0, 1.0);
    vec4 c = scaled(src, uv, 1.0 / place.zw);""" if fitted else "vec4 c = texelFetch(src, at, 0);")
    return f"""#version 300 es
precision highp float;
uniform sampler2D src;
uniform vec4 place;
ivec2 hook_at;
{SCALED}{conversion(in_mode)}vec4 src_color(ivec2 at) {{
    {fetch}
    return to_hook(c);
}}
#define HOOKED_texOff(x) src_color(hook_at)
{hook}
const vec3 KY = vec3(0.2126, 0.7152, 0.0722);
vec3 color_at(ivec2 at) {{ hook_at = at; return clamp(hook().rgb, 0.0, 1.0); }}
out vec4 frag;
"""


def fragment_shaders(hook, in_mode, fitted=False):
    """(Y, UV) fragment shaders of a video's frame (color_shader)."""
    common = color_shader(hook, in_mode, fitted)
    luma = common + """
void main() {
    vec3 c = color_at(ivec2(gl_FragCoord.xy));
    frag = vec4((16.0 + 219.0 * dot(KY, c)) / 255.0, 0.0, 0.0, 1.0);
}
"""
    # Chroma sited left (H.264's default): the two left pixels of each 2x2.
    chroma = common + """
void main() {
    ivec2 at = ivec2(gl_FragCoord.xy) * 2;
    vec3 c = 0.5 * (color_at(at) + color_at(at + ivec2(0, 1)));
    float y = dot(KY, c);
    frag = vec4((128.0 + 224.0 * (c.b - y) / 1.8556) / 255.0, (128.0 + 224.0 * (c.r - y) / 1.5748) / 255.0, 0.0, 1.0);
}
"""
    return luma, chroma


def fit(size, into):
    """Where a picture of size goes in a frame of another: (x, y, width, height), its
    shape kept, centered (as videoscale does on the GStreamer path)."""
    scale = min(into[0] / size[0], into[1] / size[1])
    width, height = size[0] * scale, size[1] * scale
    return (into[0] - width) / 2, (into[1] - height) / 2, width, height


class Converter:
    def __init__(self, gles, hook, in_mode):
        self.gles, self.hook, self.in_mode = gles, hook or PASS_THROUGH, in_mode
        self.exact, self.fitted = self.build(False), None

    def build(self, fitted):
        """[(program, its sampler, its place)] for Y and UV."""
        gles = self.gles
        programs = [gles.program(VERTEX, text) for text in fragment_shaders(self.hook, self.in_mode, fitted)]
        return [(p, gles.gl.glGetUniformLocation(p, b"src"), gles.gl.glGetUniformLocation(p, b"place"))
                for p in programs]

    def draw(self, source, target, size=None):
        """source: a texture; target: [(framebuffer, width, height)] for Y and UV.
        size: the texture's, scaled to fit when the target's is another."""
        gl = self.gles.gl
        place = None
        if size is not None and tuple(size) != target[0][1:]:
            place = [C.c_float(value) for value in fit(size, target[0][1:])]
            self.fitted = self.fitted or self.build(True)
        gl.glActiveTexture(0x84C0)  # TEXTURE0
        gl.glBindTexture(GL_TEXTURE_2D, source)
        for name in (0x2801, 0x2800):  # MIN and MAG filters: linear to scale, else nearest
            gl.glTexParameteri(GL_TEXTURE_2D, name, 0x2601 if place else 0x2600)
        for (program, sampler, place_at), (framebuffer, width, height) in zip(
                self.fitted if place else self.exact, target):
            gl.glUseProgram(program)
            gl.glUniform1i(sampler, 0)
            if place:
                gl.glUniform4f(place_at, *place)
            gl.glBindFramebuffer(GL_FRAMEBUFFER, framebuffer)
            gl.glViewport(0, 0, width, height)
            gl.glDrawArrays(4, 0, 3)  # TRIANGLES
        gl.glFinish()


# ---- libavcodec: h264_vaapi or hevc_vaapi on a pool of NV12 surfaces ----

# --video-codec: the encoder, and options of its own. The plugin asks for HEVC only where
# what the encoder makes can be read (main.find_video_codecs). hdr10: HEVC in 10 bits.
VIDEO_ENCODERS = {"h264": ("h264_vaapi", ()), "hevc": ("hevc_vaapi", (("profile", "main"),)),
                  "hdr10": ("hevc_vaapi", (("profile", "main10"), ("color_primaries", "bt2020"),
                                           ("color_trc", "smpte2084"), ("colorspace", "bt2020nc")))}

# Offsets in FFmpeg 8.1's and 9.0's structures (64-bit), checked by check().
CTX_BIT_RATE, CTX_TIME_BASE, CTX_FRAMERATE, CTX_WIDTH, CTX_HEIGHT = 56, 84, 100, 112, 116
CTX_SAMPLE_ASPECT, CTX_PIX_FMT, CTX_MAX_B_FRAMES, CTX_GOP, CTX_HW_FRAMES, CTX_EXTRA_HW_FRAMES = \
    128, 136, 200, 332, 552, 572
FRAME_DATA3, FRAME_PICT_TYPE, FRAME_PTS = 24, 120, 136
PICTURE_TYPE_NONE, PICTURE_TYPE_I = 0, 1  # AV_PICTURE_TYPE_*: of a frame to encode, I asks for a keyframe
PACKET_DATA, PACKET_SIZE = 24, 32
BUFFER_DATA = 8  # AVBufferRef.data
DEVICE_HWCTX = 16  # AVHWDeviceContext.hwctx -> AVVAAPIDeviceContext, display first
FRAMES_POOL_SIZE, FRAMES_FORMAT, FRAMES_SW_FORMAT, FRAMES_WIDTH, FRAMES_HEIGHT = 56, 60, 64, 68, 72
# Fields an option sets, with a value to set and read back where the offset says.
OFFSET_PROBES = ((b"b", 12345678, CTX_BIT_RATE, C.c_int64), (b"g", 77, CTX_GOP, C.c_int),
                 (b"bf", 3, CTX_MAX_B_FRAMES, C.c_int), (b"extra_hw_frames", 5, CTX_EXTRA_HW_FRAMES, C.c_int))
AV_HWDEVICE_TYPE_VAAPI = 3
AVERROR_EAGAIN = -11
AVERROR_EOF = -541478725
# libavformat's, the same in 8.1 and 9.0: AVFormatContext, AVStream, AVPacket, AVCodecParameters.
FORMAT_OFORMAT, FORMAT_PB = 16, 32
STREAM_INDEX, STREAM_CODECPAR, STREAM_TIME_BASE, STREAM_AVG_FRAME_RATE = 8, 16, 32, 88
PACKET_PTS, PACKET_DTS, PACKET_STREAM_INDEX, PACKET_FLAGS, PACKET_DURATION = 8, 16, 36, 40, 64
PACKET_FLAG_KEY = 1
PAR_CODEC_ID, PAR_EXTRADATA, PAR_EXTRADATA_SIZE = 4, 16, 24
PAR_SIDE_DATA, PAR_SIDE_DATA_COUNT = 32, 40
PACKET_DATA_MASTERING = 20  # AV_PKT_DATA_MASTERING_DISPLAY_METADATA
AVIO_FLAG_WRITE = 2
EXTRADATA_PADDING = 64  # AV_INPUT_BUFFER_PADDING_SIZE
MUX_OPTIONS = ((b"flush_packets", b"1"), (b"cluster_time_limit", b"1000"))  # main.FLUSH_ARGS
# Packets waiting for a slow drive: past this, the drive does not keep up with the
# recording and it ends (about 40 s of 12 Mbps).
MUX_QUEUE_BYTES = 64 << 20
# And of packets there already, which wait for the drive instead (Muxer.put's wait).
MUX_AHEAD_BYTES = 8 << 20
M_TRIM_THRESHOLD = -1  # malloc.h


def at(base, offset, ctype):
    return ctype.from_address(base + offset)


class Rational(C.Structure):
    """AVRational."""
    _fields_ = [("num", C.c_int), ("den", C.c_int)]


class Mastering(C.Structure):
    """AVMasteringDisplayMetadata: what an HDR10 video tells of the display it was made on,
    for a player to fit its brightness to its own."""
    _fields_ = [("primaries", Rational * 2 * 3), ("white", Rational * 2), ("min", Rational), ("max", Rational),
                ("has_primaries", C.c_int), ("has_luminance", C.c_int)]

    def __init__(self, peak):
        """BT.2020's primaries, which its colors are in, and up to peak nits. How bright the
        picture itself gets is not known, and not told."""
        super().__init__()
        for place, (x, y) in zip((*self.primaries, self.white),
                                 ((35400, 14600), (8500, 39850), (6550, 2300), (15635, 16450))):
            place[0], place[1] = Rational(x, 50000), Rational(y, 50000)
        self.min, self.max = Rational(50, 10000), Rational(round(peak * 10000), 10000)
        self.has_primaries = self.has_luminance = 1


class AV:
    """libavutil, libavcodec and libavformat, with the functions used here typed."""

    def __init__(self):
        self.util, self.codec, self.format = open_ffmpeg()
        u, c, f = self.util, self.codec, self.format
        for lib, name, res, args in [
            (u, "avutil_version", C.c_uint, []), (c, "avcodec_version", C.c_uint, []),
            (f, "avformat_version", C.c_uint, []),
            (u, "av_hwdevice_ctx_create", C.c_int, [C.POINTER(vp), C.c_int, C.c_char_p, vp, C.c_int]),
            (u, "av_hwframe_ctx_alloc", vp, [vp]), (u, "av_hwframe_ctx_init", C.c_int, [vp]),
            (u, "av_buffer_ref", vp, [vp]),
            (u, "av_get_pix_fmt", C.c_int, [C.c_char_p]),
            (u, "av_mastering_display_metadata_create_side_data", vp, [vp]),
            (c, "av_packet_side_data_new", vp, [vp, vp, C.c_int, C.c_size_t, C.c_int]),
            (u, "av_frame_alloc", vp, []), (u, "av_frame_free", None, [C.POINTER(vp)]),
            (u, "av_hwframe_get_buffer", C.c_int, [vp, vp, C.c_int]),
            (u, "av_opt_set", C.c_int, [vp, C.c_char_p, C.c_char_p, C.c_int]),
            (u, "av_opt_set_int", C.c_int, [vp, C.c_char_p, C.c_int64, C.c_int]),
            (u, "av_strerror", C.c_int, [C.c_int, C.c_char_p, C.c_size_t]),
            (u, "av_log_set_level", None, [C.c_int]),
            (c, "avcodec_find_encoder_by_name", vp, [C.c_char_p]),
            (c, "avcodec_alloc_context3", vp, [vp]), (c, "avcodec_free_context", None, [C.POINTER(vp)]),
            (c, "avcodec_open2", C.c_int, [vp, vp, vp]), (c, "avcodec_get_name", C.c_char_p, [C.c_int]),
            (c, "avcodec_send_frame", C.c_int, [vp, vp]), (c, "avcodec_receive_packet", C.c_int, [vp, vp]),
            (c, "av_packet_alloc", vp, []), (c, "av_packet_unref", None, [vp]),
            (c, "av_packet_clone", vp, [vp]), (c, "av_packet_free", None, [C.POINTER(vp)]),
            (c, "av_packet_rescale_ts", None, [vp, Rational, Rational]),
            (c, "av_new_packet", C.c_int, [vp, C.c_int]),
            (c, "avcodec_parameters_from_context", C.c_int, [vp, vp]),
            (c, "avcodec_parameters_alloc", vp, []), (c, "avcodec_parameters_copy", C.c_int, [vp, vp]),
            (u, "av_mallocz", vp, [C.c_size_t]),
            (u, "av_dict_set", C.c_int, [C.POINTER(vp), C.c_char_p, C.c_char_p, C.c_int]),
            (u, "av_dict_count", C.c_int, [vp]), (u, "av_dict_free", None, [C.POINTER(vp)]),
            (f, "avformat_alloc_output_context2", C.c_int, [C.POINTER(vp), vp, C.c_char_p, C.c_char_p]),
            (f, "av_guess_format", vp, [C.c_char_p, C.c_char_p, C.c_char_p]),
            (f, "avformat_new_stream", vp, [vp, vp]), (f, "avformat_free_context", None, [vp]),
            (f, "avio_open", C.c_int, [vp, C.c_char_p, C.c_int]), (f, "avio_closep", C.c_int, [vp]),
            (f, "avformat_write_header", C.c_int, [vp, C.POINTER(vp)]),
            (f, "av_interleaved_write_frame", C.c_int, [vp, vp]), (f, "av_write_trailer", C.c_int, [vp]),
        ]:
            function = getattr(lib, name)
            function.restype, function.argtypes = res, args
        u.av_log_set_level(16)  # AV_LOG_ERROR

    def majors(self):
        return (self.codec.avcodec_version() >> 16, self.util.avutil_version() >> 16,
                self.format.avformat_version() >> 16)

    def check(self, result, what):
        if result < 0:
            text = C.create_string_buffer(256)
            self.util.av_strerror(result, text, 256)
            raise RuntimeError(f"{what}: {text.value.decode('utf-8', 'replace')}")
        return result


def open_ffmpeg():
    """libavutil, libavcodec and libavformat of the first of MAJORS installed, else OSError."""
    errors = []
    for codec, util, format_ in MAJORS:
        try:
            return C.CDLL(f"libavutil.so.{util}"), C.CDLL(f"libavcodec.so.{codec}"), C.CDLL(f"libavformat.so.{format_}")
        except OSError as error:
            errors.append(str(error))
    raise OSError("; ".join(errors))


def check():
    """"" when this FFmpeg is one whose layout is known here, else why not."""
    try:
        av = AV()
    except OSError as error:
        known = ", ".join(str(codec) for codec, _, _ in MAJORS)
        return f"no FFmpeg libraries of libavcodec {known} ({error})"
    if av.majors() not in MAJORS:
        return "FFmpeg is libavcodec %d, libavutil %d, libavformat %d" % av.majors()
    codec = av.codec.avcodec_find_encoder_by_name(b"h264_vaapi")
    if not codec:
        return "FFmpeg has no h264_vaapi"
    context = vp(av.codec.avcodec_alloc_context3(codec))
    try:
        for name, value, offset, ctype in OFFSET_PROBES:
            av.util.av_opt_set_int(context, name, value, 0)
            if at(context.value, offset, ctype).value != value:
                return f"FFmpeg's AVCodecContext is not laid out as expected ({name.decode()})"
    finally:
        av.codec.avcodec_free_context(C.byref(context))
    return check_muxer(av)


def check_muxer(av):
    """"" when libavformat's fields used here (Muxer) are where they are expected, else why not."""
    f, c = av.format, av.codec
    context = vp()
    if f.avformat_alloc_output_context2(C.byref(context), None, b"matroska", None) < 0:
        return "FFmpeg has no Matroska muxer"
    try:
        if at(context.value, FORMAT_OFORMAT, vp).value != f.av_guess_format(b"matroska", None, None):
            return "FFmpeg's AVFormatContext is not laid out as expected (oformat)"
        if at(context.value, FORMAT_PB, vp).value is not None:
            return "FFmpeg's AVFormatContext is not laid out as expected (pb)"
        stream = f.avformat_new_stream(context, None)
        if not stream or at(stream, STREAM_INDEX, C.c_int).value != 0 or not at(stream, STREAM_CODECPAR, vp).value:
            return "FFmpeg's AVStream is not laid out as expected"
    finally:
        f.avformat_free_context(context)
    packet = vp(c.av_packet_alloc())
    try:
        times = (PACKET_PTS, PACKET_DTS, PACKET_DURATION)
        for offset, value in zip(times, (2, 3, 4)):
            at(packet.value, offset, C.c_int64).value = value
        c.av_packet_rescale_ts(packet, Rational(1, 10), Rational(1, 1000))
        if [at(packet.value, offset, C.c_int64).value for offset in times] != [200, 300, 400]:
            return "FFmpeg's AVPacket is not laid out as expected"
    finally:
        c.av_packet_free(C.byref(packet))
    return ""


class VAPrime(C.Structure):
    """VADRMPRIMESurfaceDescriptor."""

    class Object(C.Structure):
        _fields_ = [("fd", C.c_int), ("size", u32), ("modifier", C.c_uint64)]

    class Layer(C.Structure):
        _fields_ = [("drm_format", u32), ("num_planes", u32), ("object_index", u32 * 4),
                    ("offset", u32 * 4), ("pitch", u32 * 4)]

    _fields_ = [("fourcc", u32), ("width", u32), ("height", u32), ("num_objects", u32), ("objects", Object * 4),
                ("num_layers", u32), ("layers", Layer * 4)]


# What a decoder is set up with, by avcodec_get_name's codec: the NAL unit types, and how a unit's first
# byte tells its type.
PARAMETER_SETS = {
    "h264": ((7, 8), lambda byte: byte & 0x1F),               # SPS, PPS
    "hevc": ((32, 33, 34), lambda byte: byte >> 1 & 0x3F),    # VPS, SPS, PPS
}


def parameter_sets(data, codec="h264"):
    """The parameter sets of an Annex B packet, with their start codes; b"" without all of them."""
    kinds, kind = PARAMETER_SETS[codec]
    units = [unit.rstrip(b"\x00") for unit in data.split(b"\x00\x00\x01")]  # the zero of a 4-byte start code
    kept = [unit for unit in units if unit and kind(unit[0]) in kinds]
    if {kind(unit[0]) for unit in kept} != set(kinds):
        return b""
    return b"".join(b"\x00\x00\x00\x01" + unit for unit in kept)


class Muxer:
    """A Matroska file of an encoder's packets, written by libavformat as the plugin's
    ffmpeg captures write theirs (MUX_OPTIONS), in a thread of its own: a slow drive
    holds up the file, not what is recorded. The file is begun with the first packet.
    rate: the encoder's times count 1/rate seconds. what: the recording's name in errors.
    parameters: AVCodecParameters to copy, in place of an encoder's (codec_context)."""

    def __init__(self, av, codec_context, path, rate, what, parameters=None):
        self.start = None  # Encoder.started
        self.key_wanted = False
        self.av, self.rate, self.what, self.url = av, rate, what, b"file:" + os.fsencode(path)
        f = av.format
        context = vp()
        av.check(f.avformat_alloc_output_context2(C.byref(context), None, b"matroska", None), "Matroska")
        self.context = context
        try:
            self.stream = f.avformat_new_stream(context, None)
            if not self.stream:
                raise RuntimeError("Matroska: no stream")
            self.parameters = at(self.stream, STREAM_CODECPAR, vp).value
            c = av.codec
            av.check(c.avcodec_parameters_copy(self.parameters, parameters) if parameters
                     else c.avcodec_parameters_from_context(self.parameters, codec_context), f"the {what}'s parameters")
        except BaseException:
            f.avformat_free_context(context)
            raise
        time_base = at(self.stream, STREAM_TIME_BASE, Rational)
        time_base.num, time_base.den = 1, rate
        self.headed = False
        self.queue, self.queued, self.ending = collections.deque(), 0, False
        self.error, self.told = None, False
        self.ready = threading.Condition()
        self.thread = threading.Thread(target=self.write_all, daemon=True, name="matroska")
        self.thread.start()

    def private_data(self, packet):
        """The codec's private data, from the first packet; b"" to keep the encoder's own."""
        return b""

    def put(self, packet, wait=False):
        """A reference to the encoder's packet, for the file. Raises what writing met.
        wait: for a drive that is behind, as nothing is being recorded meanwhile."""
        if self.error is not None:
            self.told = True
            raise RuntimeError(self.error)
        copy = vp(self.av.codec.av_packet_clone(packet))
        if not copy.value:
            raise RuntimeError("no memory for a packet")
        size = at(copy.value, PACKET_SIZE, C.c_int).value
        with self.ready:
            while wait and self.queued > MUX_AHEAD_BYTES and self.error is None:
                self.ready.wait()
            if self.queued and self.queued + size > MUX_QUEUE_BYTES:
                self.av.codec.av_packet_free(C.byref(copy))
                raise RuntimeError(f"the drive does not take the {self.what} as fast as it is recorded")
            self.queue.append((copy, size))
            self.queued += size
            self.ready.notify()

    def write_all(self):
        # SIGINT and SIGTERM are for the main thread, which ends the recording.
        signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM))
        while True:
            with self.ready:
                while not self.queue and not self.ending:
                    self.ready.wait()
                if not self.queue:
                    return
                packet, size = self.queue.popleft()
            try:
                if self.error is None:
                    self.write(packet)
            except RuntimeError as error:
                self.error = str(error)
            finally:
                self.av.codec.av_packet_free(C.byref(packet))
                with self.ready:
                    self.queued -= size
                    self.ready.notify()  # put(wait=True)

    def write(self, packet):
        if not self.headed:
            self.begin(packet)
        at(packet.value, PACKET_STREAM_INDEX, C.c_int).value = 0
        self.av.codec.av_packet_rescale_ts(packet, Rational(1, self.rate), at(self.stream, STREAM_TIME_BASE, Rational))
        self.av.check(self.av.format.av_interleaved_write_frame(self.context, packet), f"writing the {self.what}")

    def begin(self, packet):
        """Open the file and write its header."""
        u, f = self.av.util, self.av.format
        private = self.private_data(packet)
        if private:
            extradata = u.av_mallocz(len(private) + EXTRADATA_PADDING)
            if not extradata:
                raise RuntimeError(f"no memory for the {self.what}'s parameters")
            C.memmove(extradata, private, len(private))
            at(self.parameters, PAR_EXTRADATA, vp).value = extradata  # freed with the stream
            at(self.parameters, PAR_EXTRADATA_SIZE, C.c_int).value = len(private)
        self.av.check(f.avio_open(self.context.value + FORMAT_PB, self.url, AVIO_FLAG_WRITE), f"opening the {self.what}")
        options = vp()
        try:
            for name, value in MUX_OPTIONS:
                u.av_dict_set(C.byref(options), name, value, 0)
            self.av.check(f.avformat_write_header(self.context, C.byref(options)), f"writing the {self.what}")
            if u.av_dict_count(options):
                raise RuntimeError("Matroska did not take its options")
        finally:
            u.av_dict_free(C.byref(options))
        self.headed = True

    def close(self):
        """Write what is queued and end the file. Raises what writing met, unless put did."""
        if self.context is None:
            return
        with self.ready:
            self.ending = True
            self.ready.notify()
        self.thread.join()
        f = self.av.format
        try:
            if self.headed and self.error is None:
                try:
                    self.av.check(f.av_write_trailer(self.context), f"writing the {self.what}")
                except RuntimeError as error:
                    self.error = str(error)
        finally:
            f.avio_closep(self.context.value + FORMAT_PB)
            f.avformat_free_context(self.context)
            self.context = None
        if self.error is not None and not self.told:
            self.told = True
            raise RuntimeError(self.error)


class VideoMuxer(Muxer):
    """Muxer for h264_vaapi and hevc_vaapi. The codec's private data is the first packet's
    parameter sets: the encoder's own (a global header) are made before it encodes and do
    not match its stream."""

    def __init__(self, av, codec_context, path, fps, parameters=None):
        super().__init__(av, codec_context, path, fps, "video", parameters)
        rate = at(self.stream, STREAM_AVG_FRAME_RATE, Rational)
        rate.num, rate.den = fps, 1  # as ffmpeg's -framerate: a file's frame rate is told from it

    def private_data(self, packet):
        codec = self.av.codec.avcodec_get_name(at(self.parameters, PAR_CODEC_ID, C.c_int).value).decode()
        if codec not in PARAMETER_SETS:
            raise RuntimeError("FFmpeg's AVCodecParameters is not laid out as expected")
        sets = parameter_sets(C.string_at(at(packet.value, PACKET_DATA, vp).value,
                                          at(packet.value, PACKET_SIZE, C.c_int).value), codec)
        if not sets:
            raise RuntimeError("the first packet has no parameter sets")
        return sets

    def write(self, packet):
        duration = at(packet.value, PACKET_DURATION, C.c_int64)
        if not duration.value:
            duration.value = 1  # a frame
        super().write(packet)


class Encoder:
    """h264_vaapi or hevc_vaapi (codec, of VIDEO_ENCODERS) on surfaces that GLES draws into,
    writing a Matroska file at output (VideoMuxer), or into a replay (output from Replay.into).
    peak: the brightest an HDR10 video is said to get, in nits (Mastering). options: the
    encoder's, over the ones set here."""

    def __init__(self, gles, width, height, fps, kbps, output, node=RENDER_NODE, codec="h264", peak=1000,
                 options=()):
        self.gles, self.width, self.height = gles, width, height
        self.mastering = Mastering(peak) if codec == "hdr10" else None
        self.av = av = AV()
        u, c = av.util, av.codec
        self.va = C.CDLL("libva.so.2")
        self.va.vaExportSurfaceHandle.argtypes = [vp, u32, u32, u32, vp]
        device = vp()
        av.check(u.av_hwdevice_ctx_create(C.byref(device), AV_HWDEVICE_TYPE_VAAPI, node.encode(), None, 0),
                 "VAAPI device")
        self.device = device
        self.va_display = at(at(at(device.value, BUFFER_DATA, vp).value, DEVICE_HWCTX, vp).value, 0, vp).value
        frames = vp(u.av_hwframe_ctx_alloc(device))
        self.frames = frames
        fc = at(frames.value, BUFFER_DATA, vp).value
        vaapi = u.av_get_pix_fmt(b"vaapi")
        at(fc, FRAMES_POOL_SIZE, C.c_int).value = SURFACES
        at(fc, FRAMES_FORMAT, C.c_int).value = vaapi
        at(fc, FRAMES_SW_FORMAT, C.c_int).value = u.av_get_pix_fmt(b"p010le" if self.mastering else b"nv12")
        at(fc, FRAMES_WIDTH, C.c_int).value = width
        at(fc, FRAMES_HEIGHT, C.c_int).value = height
        av.check(u.av_hwframe_ctx_init(frames), "VAAPI surfaces")
        name, own_options = VIDEO_ENCODERS[codec]
        encoder = c.avcodec_find_encoder_by_name(name.encode())
        if not encoder:
            raise RuntimeError(f"FFmpeg has no {name}")
        ctx = vp(c.avcodec_alloc_context3(encoder))
        self.context = ctx
        at(ctx.value, CTX_WIDTH, C.c_int).value = width
        at(ctx.value, CTX_HEIGHT, C.c_int).value = height
        at(ctx.value, CTX_TIME_BASE, C.c_int).value = 1
        at(ctx.value, CTX_TIME_BASE + 4, C.c_int).value = fps
        at(ctx.value, CTX_FRAMERATE, C.c_int).value = fps
        at(ctx.value, CTX_FRAMERATE + 4, C.c_int).value = 1
        at(ctx.value, CTX_SAMPLE_ASPECT, C.c_int).value = 1
        at(ctx.value, CTX_SAMPLE_ASPECT + 4, C.c_int).value = 1
        at(ctx.value, CTX_PIX_FMT, C.c_int).value = vaapi
        at(ctx.value, CTX_HW_FRAMES, vp).value = u.av_buffer_ref(frames)
        # As main.encode_args: VBR, peaks to 1.5x, a 2 s buffer and keyframe interval.
        for option, value in (("b", kbps * 1000), ("maxrate", kbps * 1500), ("bufsize", kbps * 2000),
                              ("g", fps * 2), ("bf", 0)):
            av.check(u.av_opt_set_int(ctx, option.encode(), value, 0), option)
        for option, value in (("rc_mode", "VBR"), ("color_primaries", "bt709"), ("color_trc", "bt709"),
                              ("colorspace", "bt709"), ("color_range", "tv"), *own_options, *options):
            av.check(u.av_opt_set(ctx, option.encode(), value.encode(), 1), option)
        av.check(c.avcodec_open2(ctx, encoder, None), name)
        self.muxer = output(av, ctx, fps, 0, "video") if callable(output) else VideoMuxer(av, ctx, output, fps)
        if self.mastering:
            self.tell_mastering(self.muxer.parameters)
        self.packet = c.av_packet_alloc()
        self.targets = {}
        self.sent, self.frames_sent = vp(), 0  # the last frame encoded, and how many were

    def tell_mastering(self, parameters):
        """For the file's header, which the MP4 has it from."""
        base = getattr(parameters, "value", parameters)
        if not 0 <= at(base, PAR_SIDE_DATA_COUNT, C.c_int).value <= 16:
            raise RuntimeError("FFmpeg's AVCodecParameters is not laid out as expected")
        entry = self.av.codec.av_packet_side_data_new(base + PAR_SIDE_DATA, base + PAR_SIDE_DATA_COUNT,
                                                      PACKET_DATA_MASTERING, C.sizeof(Mastering), 0)
        if not entry:
            raise RuntimeError("no memory for the video's HDR metadata")
        C.memmove(at(entry, 0, vp).value, C.byref(self.mastering), C.sizeof(Mastering))

    def started(self):
        """Says when 0 s of the video is, which the sound is lined up with."""
        self.muxer.start = time.time()
        log("info", f"Input #0, zerocopy: start: {self.muxer.start:.6f}")

    def target(self, surface):
        """The Y and UV planes of a pool surface as framebuffers, imported once."""
        if surface not in self.targets:
            prime = VAPrime()
            # DRM_PRIME_2, write only, separate layers
            if self.va.vaExportSurfaceHandle(self.va_display, surface, 0x40000000, 0x2 | 0x4, C.byref(prime)):
                raise RuntimeError("VAAPI did not export a surface")
            try:
                planes = []
                for index, (format_, width, height) in enumerate(
                        ((DRM_FORMAT_R16 if self.mastering else DRM_FORMAT_R8, self.width, self.height),
                         (DRM_FORMAT_GR1616 if self.mastering else DRM_FORMAT_GR88,
                          (self.width + 1) // 2, (self.height + 1) // 2))):
                    layer = prime.layers[index]
                    obj = prime.objects[layer.object_index[0]]
                    image = self.gles.image([obj.fd], format_, width, height, [layer.offset[0]], [layer.pitch[0]],
                                            obj.modifier)
                    planes.append((self.gles.framebuffer(self.gles.texture(image)), width, height))
            finally:
                for index in range(prime.num_objects):
                    os.close(prime.objects[index].fd)
            self.targets[surface] = planes
        return self.targets[surface]

    def encode(self, draw, times=1):
        """draw(target) fills a surface, which is then encoded as so many frames."""
        self.send(self.prepare(draw), times)

    def prepare(self, draw):
        """A surface filled by draw(target), for send() or discard()."""
        u = self.av.util
        frame = vp(u.av_frame_alloc())
        try:
            self.av.check(u.av_hwframe_get_buffer(self.frames, frame, 0), "VAAPI surface")
            if self.mastering:  # in the stream too, at its keyframes
                C.memmove(u.av_mastering_display_metadata_create_side_data(frame), C.byref(self.mastering),
                          C.sizeof(Mastering))
            draw(self.target(at(frame.value, FRAME_DATA3, vp).value))
        except BaseException:
            self.discard(frame)
            raise
        return frame

    def discard(self, frame):
        self.av.util.av_frame_free(C.byref(frame))

    def send(self, frame, times=1):
        """Encode a prepared surface, kept for again() until the next one."""
        self.discard(self.sent)
        self.sent = frame
        self.again(times)

    def again(self, times):
        """The last surface once more for each of so many frames: nothing is drawn."""
        frame = self.sent
        for _ in range(times):
            at(frame.value, FRAME_PTS, C.c_int64).value = self.frames_sent
            key, self.muxer.key_wanted = self.muxer.key_wanted, False  # by a replay, to begin anew with
            at(frame.value, FRAME_PICT_TYPE, C.c_int).value = PICTURE_TYPE_I if key else PICTURE_TYPE_NONE
            self.av.check(self.av.codec.avcodec_send_frame(self.context, frame), "encoding")
            self.frames_sent += 1
            self.drain()

    def drain(self):
        c = self.av.codec
        while True:
            result = c.avcodec_receive_packet(self.context, self.packet)
            if result < 0:
                if result not in (AVERROR_EAGAIN, AVERROR_EOF):
                    self.av.check(result, "encoding")
                return
            try:
                self.muxer.put(self.packet)
            finally:
                c.av_packet_unref(self.packet)

    def finish(self):
        """The last frames, and the file ended."""
        self.discard(self.sent)
        if self.frames_sent:  # VAAPI's encoders crash when flushed without a frame (FFmpeg 8.1 and 9.0)
            self.av.codec.avcodec_send_frame(self.context, None)
            self.drain()
        self.muxer.close()

    def close(self):
        """After an error elsewhere: what is encoded so far ends as a whole file, as it
        did when an ffmpeg wrote it and ended at the end of its input."""
        self.discard(self.sent)
        try:
            self.muxer.close()
        except RuntimeError as error:
            log("error", f"zerocopy: {error}")


# ---- The instant replay ----

STARTS_FILE = "starts.json"  # main.STARTS_FILE
# The last sound to save comes this much after it is asked for, at most: sound.py keeps
# it back 0.5 s (KEPT_BACK), more on a busy computer.
SOUND_WAIT_SEC = 1.5
# And the keyframe it ends at, which is the next frame: one comes even of a still screen,
# though not while the display changes.
CUT_WAIT_SEC = 1
# What a group's index says of a packet: its track's number, where it is in the file, its
# size, pts, dts, duration, flags. An array: 5 minutes are 46,000 packets.
INDEX_FIELDS = 7


class Group:
    """The packets of all tracks that came from one keyframe of the video to the next. Their
    bytes are in a file without a name, which is gone once nothing here holds it, however
    this process ends."""

    def __init__(self, folder, first):
        self.fd = None
        self.first, self.size, self.index = first, 0, array.array("q")
        self.fd = os.open(folder, os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600)

    def write(self, data):
        """Where in the file data went."""
        offset, left = self.size, memoryview(data)
        while left:
            left = left[os.pwrite(self.fd, left, offset + len(data) - len(left)):]
        self.size += len(data)
        return offset

    def __del__(self):
        if self.fd is not None:
            os.close(self.fd)


class Track:
    """One recording of a replay, which its encoder takes for its Muxer. padding: samples the
    encoder puts before the first, which players leave out."""

    def __init__(self, replay, number, name, file, av, codec_context, rate, padding, what):
        self.replay, self.number, self.name, self.file = replay, number, name, file
        self.av, self.rate, self.padding, self.what = av, rate, padding, what
        # Of its own: it is saved from after its encoder is gone, too.
        self.parameters = vp(av.codec.avcodec_parameters_alloc())
        av.check(av.codec.avcodec_parameters_from_context(self.parameters, codec_context), f"the {what}'s parameters")
        self.start = None  # the real time of its 0 s
        self.given = self.kept = 0  # the ends of the last packet put, and of the last one in a group
        self.key_wanted = False  # the video's next frame is to be a keyframe (Encoder.again)
        self.ended = False

    def put(self, packet):
        self.replay.put(self, packet)

    def close(self):
        self.replay.end(self)

    def real(self, ticks):
        return self.start + ticks / self.rate

    def ticks(self, real):
        return (real - self.start) * self.rate

    def muxer(self, folder):
        path = os.path.join(folder, self.file)
        if self.name == "video":
            return VideoMuxer(self.av, None, path, self.rate, self.parameters)
        return Muxer(self.av, None, path, self.rate, self.what, self.parameters)


class Lock:
    """On folder until let go of, as this process ends at the latest (main.being_written):
    this goes on after a plugin that was killed, and the next one is not to take what is
    there for all of it. None where there can be none; writing there says why."""

    def __init__(self, folder):
        self.fd = None
        try:
            self.fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            fcntl.flock(self.fd, fcntl.LOCK_SH)
        except OSError:
            pass

    def let_go(self):
        if self.fd is not None:
            os.close(self.fd)
        self.fd = None


class Save:
    """What was asked for in folder: groups, from the first on, up to end in the video's
    ticks. That is the keyframe after asked, once there is one, or asked itself where the
    replay goes on with what it has (Replay.save). The folder is locked until it is
    written."""

    def __init__(self, folder, groups, asked):
        self.folder, self.groups, self.asked, self.end = folder, groups, asked, None
        self.lock = Lock(folder)

    def hold(self, groups):
        self.groups += [group for group in groups if group not in self.groups and group.first >= self.groups[0].first]


class Recorded:
    """A recording made of what a replay is given, in folder, as a capture without one writes
    it: from the first keyframe after asked, in the video's ticks, up to end. The replay's
    thread hands it the packets (take); its files are written by threads of their own
    (Muxer), and one more looks after it. What it meets ends it alone. The folder is locked
    until its files are whole."""

    def __init__(self, replay, folder, asked):
        self.folder_lock = Lock(folder)
        self.replay, self.folder, self.asked, self.end = replay, folder, asked, None
        self.begun = None  # the real time of its first frame
        self.frames, self.error, self.over = 0, "", False
        # By a track's name: its Muxer with where in the track's ticks its 0 s is; the last
        # packet of a sound before the first frame; and the end of the last one there was.
        self.files, self.held, self.reached = {}, {}, {}
        self.starts, self.written = {}, {}  # for STARTS_FILE, and as it is there
        self.lock = threading.Lock()  # over is not set in the middle of take()
        self.thread = threading.Thread(target=self.look_after, daemon=True, name="recording")
        self.thread.start()

    def take(self, track, packet):
        with self.lock:
            if self.over:
                return
            try:
                (self.take_video if track.name == "video" else self.take_sound)(track, packet)
            except (RuntimeError, OSError) as error:
                self.error, self.over = str(error), True
        if self.news():
            with self.replay.lock:
                self.replay.changed.notify_all()

    def take_video(self, track, packet):
        pts, key = at(packet.value, PACKET_PTS, C.c_int64).value, at(packet.value, PACKET_FLAGS, C.c_int).value
        if self.begun is None and key & PACKET_FLAG_KEY and pts >= self.asked:
            self.begun = track.real(pts)
            self.open(track, pts)
            # Sound comes later than its picture, unless the picture was held up.
            for sound, before in self.replay.lately(self.begun):
                self.take_sound(sound, before)
        if self.begun is not None and (self.end is None or pts < self.end):
            self.write(track, packet)
            self.frames += 1
        self.reached[track.name] = pts + 1

    def take_sound(self, track, packet):
        name, pts = track.name, at(packet.value, PACKET_PTS, C.c_int64).value
        self.reached[name] = pts + self.replay.duration(track, packet)
        if self.begun is None or self.end is not None and track.real(pts) >= self.until():
            return
        if name not in self.files:
            if name in self.replay.off:
                return  # its file begins where it is turned on
            # As in Replay.write_save: the last packet that leaves nothing out at the start.
            if pts + track.padding <= track.ticks(self.begun) + 0.5:
                self.hold(name, vp(track.av.codec.av_packet_clone(packet)))
                return
            first = self.held.get(name)
            self.open(track, track.padding + (at(first.value, PACKET_PTS, C.c_int64).value if first else pts))
            if first:
                self.write(track, first)
                self.hold(name, None)
        self.write(track, packet)

    def hold(self, name, packet):
        before = self.held.pop(name, None)
        if before:
            self.replay.tracks[name].av.codec.av_packet_free(C.byref(before))
        if packet:
            self.held[name] = packet

    def open(self, track, zero):
        self.files[track.name] = track.muxer(self.folder), zero
        self.starts = {**self.starts, track.name: track.real(zero)}

    def write(self, track, packet):
        c, (muxer, zero) = track.av.codec, self.files[track.name]
        moved = vp(c.av_packet_clone(packet))
        if not moved.value:
            raise RuntimeError("no memory for a packet")
        try:
            for where in (PACKET_PTS, PACKET_DTS):
                at(moved.value, where, C.c_int64).value -= zero
            muxer.put(moved)
        finally:
            c.av_packet_free(C.byref(moved))

    def until(self):
        return self.replay.tracks["video"].real(self.end)

    def news(self):
        return self.over or self.end is not None or self.starts != self.written or self.replay.over()

    def seen(self):
        """Whether its video has come up to its end."""
        return self.over or self.replay.over() or self.reached.get("video", 0) >= self.end

    def whole(self):
        """Whether all there is up to its end has come."""
        if self.over or self.begun is None and self.replay.over():
            return True
        if self.reached.get("video", 0) < self.end:
            return False
        return self.begun is None or all(
            track.ended or track.start is None or track.name == "video"
            or track.name in self.replay.off and track.name not in self.files
            or track.real(self.reached.get(track.name, 0)) >= self.until() for track in self.replay.tracks.values())

    def look_after(self):
        # SIGINT and SIGTERM are for the main thread, which ends the recording.
        signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM))
        replay = self.replay
        while not self.over and self.end is None:
            with replay.lock:
                replay.changed.wait_for(self.news)
                if self.end is None and replay.over():
                    self.end = replay.given()
            self.write_starts()
        with replay.lock:
            # What is encoded comes, however long a drive holds up the replay's thread.
            replay.changed.wait_for(self.seen)
            replay.changed.wait_for(self.whole, SOUND_WAIT_SEC)
        with self.lock:
            self.over = True
        self.write_starts()
        if self.error or replay.over():  # by itself, told before its files are closed (say_over)
            self.tell("info", "ending", {"folder": self.folder})
        for name in list(self.held):
            self.hold(name, None)
        for muxer, _ in self.files.values():
            try:
                muxer.close()
            except RuntimeError as error:
                self.error = self.error or str(error)
        self.folder_lock.let_go()
        with replay.lock:
            replay.recordings.remove(self)
        video = replay.tracks.get("video")
        told = {"folder": self.folder, "frames": self.frames, "seconds": round(self.frames / video.rate, 3) if video else 0}
        if not self.frames:
            self.error = self.error or "nothing was recorded"
        if self.error:
            told["error"] = self.error
        self.tell("warning" if self.error else "info", "recorded", told)
        give_back_memory()

    def write_starts(self):
        starts = self.starts
        if starts == self.written:
            return
        try:
            with open(os.path.join(self.folder, STARTS_FILE), "w", encoding="utf-8") as file:
                json.dump(starts, file)
        except OSError as error:
            with self.lock:
                self.error, self.over = self.error or str(error), True
            return
        if not self.written:
            self.tell("info", "recording", {"folder": self.folder, "start": self.begun})
        self.written = starts

    @staticmethod
    def tell(level, what, told):
        try:
            log(level, f"zerocopy: {what} {json.dumps(told)}")
        except OSError:
            pass  # the plugin was killed


def libc(function, *args):
    try:
        getattr(C.CDLL("libc.so.6"), function)(*args)
    except (OSError, AttributeError):  # not glibc: it is only for less memory
        pass


def keep_little_memory():
    """A save passes its packets from thread to thread, and glibc keeps what they were in:
    some 20 to 40 MiB after a few saves. malloc_trim (give_back_memory) leaves the free end
    of each thread's memory, which goes back as it is freed with this set."""
    libc("mallopt", M_TRIM_THRESHOLD, 1 << 20)


def allow_more_files():
    """A replay has a file open for each 2 s it keeps: 600 for 20 minutes, beside a clip's
    while that is saved. The limit is 1024 for programs that select() on them; none here do."""
    most = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (most, most))
    except (OSError, ValueError):
        pass  # what there is may do


def give_back_memory():
    """What is free goes back to the system, in about 2 ms."""
    libc("malloc_trim", 0)


class Replay:
    """The last seconds of a recording, encoded, up to limit bytes: whole groups, from a
    keyframe on, so up to 2 s more than asked for. A save takes what is there, and it
    begins anew with the frame after it, unless only the last of it was asked for. A thread
    writes the groups, as Muxer's does, and another one the saves, one after another, while
    the recording goes on."""

    def __init__(self, seconds, limit, folder):
        keep_little_memory()
        allow_more_files()
        self.seconds, self.tracks = seconds, {}
        self.off = {}  # the real time a sound's track has been turned off since, by name
        self.groups, self.size = collections.deque(), 0
        self.queue, self.queued, self.saves, self.ending = collections.deque(), 0, collections.deque(), False
        self.uncut = []  # the saves the next keyframe ends
        self.open = []   # those whose sound can still be coming: they hold the groups it is in
        self.recordings = []  # Recorded, until their files are ended
        self.forgotten = None  # nothing from before this, in the video's ticks, is for a save
        self.error = None
        self.keep_in(folder, limit)
        self.lock = threading.Lock()  # never held while a drive is written to
        self.arrived, self.changed = threading.Condition(self.lock), threading.Condition(self.lock)
        self.threads = [threading.Thread(target=target, daemon=True, name=name) for target, name in (
            (self.keep_all, "replay"), (self.save_all, "replay saves"))]
        for thread in self.threads:
            thread.start()

    def keep_in(self, folder, limit):
        """The groups from the next keyframe on in folder; limit is for all there are."""
        os.makedirs(folder, exist_ok=True)
        self.folder, self.limit = folder, limit

    def into(self, name, file):
        """What makes the track of an encoder (Encoder's output, sound.SoundEncoder's)."""
        def track(av, codec_context, rate, padding, what):
            with self.lock:
                self.tracks[name] = made = Track(self, len(self.tracks), name, file, av, codec_context, rate, padding,
                                                 what)
            return made
        return track

    def put(self, track, packet):
        """A reference to the packet, to keep. Raises what keeping met, once no recording
        is made of it any more."""
        if self.error is not None and not self.recordings:
            raise RuntimeError(self.error)
        copy = vp(track.av.codec.av_packet_clone(packet))
        if not copy.value:
            raise RuntimeError("no memory for a packet")
        size = at(copy.value, PACKET_SIZE, C.c_int).value
        with self.lock:
            if self.queued and self.queued + size > MUX_QUEUE_BYTES:
                track.av.codec.av_packet_free(C.byref(copy))
                raise RuntimeError("the drive does not take the replay as fast as it is recorded")
            track.given = at(copy.value, PACKET_PTS, C.c_int64).value + self.duration(track, copy)
            self.queue.append((track, copy, size))
            self.queued += size
            self.arrived.notify()

    def end(self, track):
        with self.lock:
            self.queue.append((track, None, 0))
            self.arrived.notify()

    @staticmethod
    def duration(track, packet):
        return at(packet.value, PACKET_DURATION, C.c_int64).value or (1 if track.name == "video" else 0)

    def keep_all(self):
        # SIGINT and SIGTERM are for the main thread, which ends the recording.
        signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM))
        while True:
            with self.lock:
                while not self.queue and not self.ending:
                    self.arrived.wait()
                if not self.queue:
                    self.changed.notify_all()
                    return
                track, packet, size = self.queue.popleft()
                if packet is None:
                    track.ended = True
                    self.changed.notify_all()
                    continue
            try:
                for recording in tuple(self.recordings):
                    recording.take(track, packet)
                if self.error is None:
                    self.keep(track, packet, size)
            except OSError as error:
                self.fail(f"keeping the replay: {error.strerror}")
            finally:
                track.av.codec.av_packet_free(C.byref(packet))
                with self.lock:
                    self.queued -= size

    def fail(self, error):
        """Nothing is kept from here on, and what was goes: its room may be the recording's."""
        with self.lock:
            for save in self.open:
                save.hold(self.groups)
            dropped, self.groups, self.size = self.groups, collections.deque(), 0
            self.error = error
            self.changed.notify_all()
        dropped.clear()
        if self.recordings:
            log("warning", f"zerocopy: {error}, the recording goes on")

    def keep(self, track, packet, size):
        pts, dts = (at(packet.value, offset, C.c_int64).value for offset in (PACKET_PTS, PACKET_DTS))
        duration, flags = self.duration(track, packet), at(packet.value, PACKET_FLAGS, C.c_int).value
        begins = track.name == "video" and flags & PACKET_FLAG_KEY
        if begins:
            group = Group(self.folder, pts)
        elif self.groups:
            group = self.groups[-1]
        else:
            return  # from before the video: sound comes after the picture it goes with
        offset = group.write(C.string_at(at(packet.value, PACKET_DATA, vp).value, size))
        dropped = []  # their files are closed after the lock
        with self.lock:
            if begins:
                if (self.uncut and pts >= self.uncut[0].asked) or (self.forgotten is not None and pts >= self.forgotten):
                    for save in self.open:
                        save.hold(self.groups)
                    for save in self.uncut:
                        save.end = pts if save.end is None else save.end
                    self.uncut.clear()
                    self.forgotten = None
                    dropped.extend(self.groups)
                    self.groups.clear()
                    self.size = 0
                self.groups.append(group)
            group.index.extend((track.number, offset, size, pts, dts, duration, flags))
            self.size += size
            track.kept = pts + duration
            while track.name == "video" and len(self.groups) > 1 and (
                    self.size > self.limit or track.kept - self.groups[1].first >= self.seconds * track.rate):
                dropped.append(self.groups.popleft())
                self.size -= dropped[-1].size
            self.changed.notify_all()

    def save(self, folder, back=None):
        """Ask for what is kept now in folder, and begin anew; with back for that many of
        the last seconds, and go on with all there is."""
        with self.lock:
            video = self.tracks.get("video")
            save = Save(folder, list(self.groups) if self.forgotten is None else [], video.given if video else 0)
            self.saves.append(save)
            if save.groups:
                self.open.append(save)
                if back is None:
                    self.uncut.append(save)
                    video.key_wanted = True
                else:
                    save.end = video.given
                    while len(save.groups) > 1 and save.end - save.groups[1].first >= back * video.rate:
                        save.groups.pop(0)
            self.changed.notify_all()

    def record(self, folder):
        """Begin a recording in folder with the next frame; None ends it with the last one."""
        with self.lock:
            video, going = self.tracks.get("video"), [each for each in self.recordings if each.end is None]
            if folder is None:
                for recording in going:
                    recording.end = self.given()
            elif going:
                raise ValueError("a recording is being made")
            else:
                self.recordings.append(Recorded(self, folder, self.given()))
                if video:
                    video.key_wanted = True
            self.changed.notify_all()

    def given(self):
        """The end of the video so far, in its ticks."""
        return self.tracks["video"].given if "video" in self.tracks else 0

    def over(self):
        """Whether no more of the video is coming."""
        return "video" in self.tracks and self.tracks["video"].ended or self.ending and not self.queue

    def lately(self, since):
        """Each sound's packets from that real time on which are kept already, and the one or
        two before them: (track, packet), the packet for the while."""
        tracks = {track.number: track for track in tuple(self.tracks.values())
                  if track.name != "video" and track.start is not None}
        for group in list(self.groups)[-2:]:
            for entry in range(0, len(group.index), INDEX_FIELDS):
                number, offset, size, pts, dts, duration, flags = group.index[entry:entry + INDEX_FIELDS]
                track = tracks.get(number)
                if track is None or pts + track.padding + 2 * duration <= track.ticks(since):
                    continue
                packet = self.packet(track, group, offset, size, pts, dts, duration, flags)
                try:
                    yield track, packet
                finally:
                    track.av.codec.av_packet_free(C.byref(packet))

    def forget(self, before):
        """Let go of the groups with anything from before that real time in them. The one
        being filled goes with the next keyframe, asked for now, which begins anew."""
        dropped = []  # their files are closed after the lock
        with self.lock:
            video = self.tracks.get("video")
            if not self.groups or video.start is None:
                return
            for save in self.open:
                save.hold(self.groups)
            while len(self.groups) > 1 and video.real(self.groups[0].first) < before:
                dropped.append(self.groups.popleft())
                self.size -= dropped[-1].size
            if video.real(self.groups[0].first) < before:
                self.forgotten = video.given
                video.key_wanted = True

    def save_all(self):
        signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM))
        while True:
            with self.lock:
                while not self.saves and not self.ending:
                    self.changed.wait()
                if not self.saves:
                    return
                save = self.saves.popleft()
            try:
                seconds = self.write_save(save)
                told = "info", "zerocopy: saved " + json.dumps({"folder": save.folder, "seconds": round(seconds, 3)})
            except (RuntimeError, OSError) as error:
                told = "warning", "zerocopy: not saved " + json.dumps({"folder": save.folder, "error": str(error)})
            save.lock.let_go()
            try:
                log(*told)
            except OSError:
                pass  # the plugin was killed; those after this one are written all the same
            del save  # its groups hold their files
            give_back_memory()

    def write_save(self, save):
        """The tracks' files; the video's seconds."""
        folder = save.folder
        if not save.groups:
            raise RuntimeError("nothing is kept yet")
        with self.lock:
            video = self.tracks["video"]
            self.changed.wait_for(lambda: save.end is not None or self.error is not None or video.ended, CUT_WAIT_SEC)
            if save.end is None:
                save.end = video.given
            # What is encoded comes, however long a drive holds up the replay's thread.
            self.changed.wait_for(lambda: self.error is not None or self.over() or video.kept >= save.end)
            begin, until = video.real(save.groups[0].first), video.real(save.end)
            tracks = [track for track in self.tracks.values()
                      if track.start is not None and self.off.get(track.name, until) > begin]
            self.changed.wait_for(lambda: self.error is not None or all(
                track.ended or track.real(track.kept) >= until for track in tracks), SOUND_WAIT_SEC)
            save.hold(self.groups)
            self.open.remove(save)
            kept = [(group, group.index[:]) for group in save.groups]
        starts, parts = {}, []
        for track in tracks:
            first = None
            # The last packet that leaves nothing out at begin: a player skips its padding
            # samples, as those before a recording's first. Half a tick is for the rounding.
            for _, _, _, pts, *_ in self.packets(kept, track):
                if first is not None and pts + track.padding > track.ticks(begin) + 0.5:
                    break
                first = pts
            last = track.ticks(until) - 0.5
            if first is not None and first < last:
                zero = first + track.padding
                starts[track.name] = track.real(zero)
                parts.append((track, first, last, zero))
        with open(os.path.join(folder, STARTS_FILE), "w", encoding="utf-8") as file:
            json.dump(starts, file)
        for part in parts:
            self.write_track(folder, kept, *part)
        return until - begin

    @staticmethod
    def packets(kept, track):
        for group, index in kept:
            for entry in range(0, len(index), INDEX_FIELDS):
                if index[entry] == track.number:
                    yield group, *index[entry + 1:entry + INDEX_FIELDS]

    def write_track(self, folder, kept, track, first, last, zero):
        """Its packets from first to before last, in a file whose 0 s is at zero."""
        muxer = track.muxer(folder)
        try:
            for group, offset, size, pts, dts, duration, flags in self.packets(kept, track):
                if first <= pts < last:
                    packet = self.packet(track, group, offset, size, pts - zero, dts - zero, duration, flags)
                    try:
                        muxer.put(packet, wait=True)
                    finally:
                        track.av.codec.av_packet_free(C.byref(packet))
        finally:
            muxer.close()

    @staticmethod
    def packet(track, group, offset, size, pts, dts, duration, flags):
        """One that is kept, again, to be freed."""
        c, packet = track.av.codec, vp(track.av.codec.av_packet_alloc())
        try:
            track.av.check(c.av_new_packet(packet, size), "a packet")
            data = os.pread(group.fd, size, offset)
            if len(data) != size:
                raise RuntimeError("the replay is not whole")
            C.memmove(at(packet.value, PACKET_DATA, vp).value, data, size)
        except BaseException:
            c.av_packet_free(C.byref(packet))
            raise
        for where, value in ((PACKET_PTS, pts), (PACKET_DTS, dts), (PACKET_DURATION, duration)):
            at(packet.value, where, C.c_int64).value = value
        at(packet.value, PACKET_FLAGS, C.c_int).value = flags
        return packet

    def turned(self, name, on):
        """A sound's track, silence while it is off: a save has none that is only that."""
        with self.lock:
            if on:
                self.off.pop(name, None)
            else:
                self.off.setdefault(name, time.time())

    def asked(self, command):
        """Do what a line on stdin asks (listen)."""
        if "save" in command:
            self.save(os.fspath(command["save"]), command.get("back"))
        elif "record" in command:
            self.record(None if command["record"] is None else os.fspath(command["record"]))
        elif "forget" in command:
            self.forget(float(command["forget"]))
        else:
            self.keep_in(os.fspath(command["keep"]), int(command["bytes"]))

    def close(self):
        """After its encoders: what was asked for is written first."""
        with self.lock:
            self.ending = True
            self.arrived.notify_all()
            self.changed.notify_all()
            threads = self.threads + [recording.thread for recording in self.recordings]
        for thread in threads:
            thread.join()


# ---- The screen's KMS planes ----

class DrmPlaneRes(C.Structure):
    _fields_ = [("count", u32), ("planes", C.POINTER(u32))]


class DrmPlane(C.Structure):
    _fields_ = [("count_formats", u32), ("formats", vp), ("plane_id", u32), ("crtc_id", u32), ("fb_id", u32)]


class DrmFB2(C.Structure):
    _fields_ = [("fb_id", u32), ("width", u32), ("height", u32), ("format", u32), ("modifier", C.c_uint64)]


class DrmObjectProps(C.Structure):
    _fields_ = [("count", u32), ("props", C.POINTER(u32)), ("values", C.POINTER(C.c_uint64))]


class DrmEnum(C.Structure):
    _fields_ = [("value", C.c_uint64), ("name", C.c_char * 32)]


class DrmProperty(C.Structure):
    _fields_ = [("prop_id", u32), ("flags", u32), ("name", C.c_char * 32), ("count_values", C.c_int), ("values", vp),
                ("count_enums", C.c_int), ("enums", C.POINTER(DrmEnum))]


class DrmRes(C.Structure):
    _fields_ = [("count_fbs", C.c_int), ("fbs", vp), ("count_crtcs", C.c_int), ("crtcs", C.POINTER(u32)),
                ("count_connectors", C.c_int), ("connectors", C.POINTER(u32))]


class DrmBlob(C.Structure):
    _fields_ = [("id", u32), ("length", u32), ("data", vp)]


class DrmCrtc(C.Structure):
    _fields_ = [(name, u32) for name in ("crtc_id", "buffer_id", "x", "y", "width", "height")]


ROTATE_90, ROTATE_180, ROTATE_270 = 2, 4, 8  # DRM_MODE_ROTATE_*, counter-clockwise
OBJECT_PLANE, OBJECT_CONNECTOR = 0xEEEEEEEE, 0xC0C0C0C0  # DRM_MODE_OBJECT_*
EOTF_PQ = 2  # HDMI_EOTF_SMPTE_ST2084, in the HDR_OUTPUT_METADATA a connector sends


def turned_place(place, mode, rotation):
    """Where a plane's (x, y, width, height) on the display is in the picture, which
    the display shows turned (Deck's portrait panel: ROTATE_270)."""
    x, y, width, height = place
    if rotation & ROTATE_270:
        return y, mode[0] - x - width, height, width
    if rotation & ROTATE_90:
        return mode[1] - y - height, x, height, width
    if rotation & ROTATE_180:
        return mode[0] - x - width, mode[1] - y - height, width, height
    return x, y, width, height


# A plane as it is shown: source rectangle in its buffer, place in the picture,
# opacity and "pixel blend mode", depth, and whether it is the game's (primary), one
# to leave out, HDR, or the one picture gamescope composited; read at once with the fb
# id they go with. kind: what its buffer holds, for Compositor (Planes.picture).
Place = collections.namedtuple("Place", "src dst alpha blend zpos primary skip hdr composited fb kind",
                               defaults=(0, 0))
# Place.kind: SDR; a game's HDR10 picture; gamescope's composited one with an HDR game,
# and with an SDR game (HDR10 too on an HDR display, else SDR); a game's scRGB picture.
SDR, GAME_HDR, SCREEN_HDR, SCREEN_SDR, GAME_SCRGB = 0, 1, 2, 3, 4
# What tells those apart (Display.place). Not every driver or kernel has them, and
# without them an HDR picture would be taken for SDR.
COLOR_PROPS = ("AMD_PLANE_DEGAMMA_TF", "AMD_PLANE_SHAPER_LUT")
HOOK_KINDS = {"game-hdr": GAME_HDR, "screen-hdr": SCREEN_HDR, "screen-sdr": SCREEN_SDR}  # --hook


class Display:
    """What is on the screen, as any user may read it from the KMS device."""

    def __init__(self, card):
        self.drm = drm = C.CDLL("libdrm.so.2", use_errno=True)
        for name, res, args in [
            ("drmSetClientCap", C.c_int, [C.c_int, C.c_uint64, C.c_uint64]),
            ("drmModeGetPlaneResources", C.POINTER(DrmPlaneRes), [C.c_int]), ("drmModeFreePlaneResources", None, [vp]),
            ("drmModeGetPlane", C.POINTER(DrmPlane), [C.c_int, u32]), ("drmModeFreePlane", None, [vp]),
            ("drmModeGetFB2", C.POINTER(DrmFB2), [C.c_int, u32]), ("drmModeFreeFB2", None, [vp]),
            ("drmModeObjectGetProperties", C.POINTER(DrmObjectProps), [C.c_int, u32, u32]),
            ("drmModeFreeObjectProperties", None, [vp]),
            ("drmModeGetProperty", C.POINTER(DrmProperty), [C.c_int, u32]), ("drmModeFreeProperty", None, [vp]),
            ("drmModeGetResources", C.POINTER(DrmRes), [C.c_int]), ("drmModeFreeResources", None, [vp]),
            ("drmModeGetCrtc", C.POINTER(DrmCrtc), [C.c_int, u32]), ("drmModeFreeCrtc", None, [vp]),
            ("drmModeGetPropertyBlob", C.POINTER(DrmBlob), [C.c_int, u32]), ("drmModeFreePropertyBlob", None, [vp]),
        ]:
            function = getattr(drm, name)
            function.restype, function.argtypes = res, args
        self.names = {}  # property id -> (name, {value: name of it})
        self.connector, self.output_hdr = None, False
        self.metadata = 0, False  # the last HDR_OUTPUT_METADATA blob id, and whether it says PQ
        self.fd = os.open(card, os.O_RDWR | os.O_CLOEXEC)
        try:
            for cap in (2, 3):  # universal planes; atomic, which lists every property
                if drm.drmSetClientCap(self.fd, cap, 1):
                    raise RuntimeError("the display driver does not list its planes")
            res = drm.drmModeGetPlaneResources(self.fd)
            if not res:
                raise RuntimeError("no KMS planes")
            self.planes = [res.contents.planes[i] for i in range(res.contents.count)]
            drm.drmModeFreePlaneResources(res)
            self.primaries = {p for p in self.planes if self.properties(p).get("type") == "Primary"}
            if not self.find():
                raise RuntimeError("nothing on the screen")
            game = self.game(self.lit())
            if game is None:
                raise RuntimeError("nothing on the screen")
            # A failed look is not a driver without them: the plugin remembers that one.
            props = self.properties(game, strict=True)
            if not all(name in props for name in COLOR_PROPS):
                raise RuntimeError("the display driver does not tell what its planes hold")
        except BaseException:
            os.close(self.fd)
            raise

    def find(self):
        """Which screen is lit, its size and which way it is turned; False for none."""
        game, crtc = next(((p, on[1]) for p in self.planes if p in self.primaries and all(on := self.shown(p))), (None, 0))
        if game is None:
            return False
        self.crtc = crtc
        self.rotation = self.properties(game).get("rotation", 1)
        self.mode = self.read_mode()
        self.size = turned_place((0, 0, *self.mode), self.mode, self.rotation)[2:]
        res = self.drm.drmModeGetResources(self.fd)
        crtcs = [res.contents.crtcs[i] for i in range(res.contents.count_crtcs)]
        connectors = [res.contents.connectors[i] for i in range(res.contents.count_connectors)]
        self.drm.drmModeFreeResources(res)
        self.pipe = crtcs.index(self.crtc)
        self.connector = next((connector for connector in connectors
                               if self.properties(connector, kind=OBJECT_CONNECTOR).get("CRTC_ID") == self.crtc), None)
        self.output_hdr = self.read_output_hdr()
        return all(self.mode)

    def close(self):
        os.close(self.fd)

    def read_mode(self):
        """(width, height) the display runs at, before turning."""
        crtc = self.drm.drmModeGetCrtc(self.fd, self.crtc)
        if not crtc:
            return 0, 0
        size = crtc.contents.width, crtc.contents.height
        self.drm.drmModeFreeCrtc(crtc)
        return size

    def same_size(self):
        """Not while it has no mode either, as just after a sleep: find() waits for one."""
        mode = self.read_mode()
        return all(mode) and mode == self.mode

    def read_output_hdr(self):
        """Whether the screen's output takes HDR10: its connector sends PQ metadata.
        False where it sends none, as Deck's panel, which gamescope still calls HDR.
        As it was while the connector cannot be read, or no longer shows this screen:
        one unplugged has its metadata cleared, and the new mode says that change."""
        if self.connector is None:
            return False
        props = self.properties(self.connector, kind=OBJECT_CONNECTOR)
        if props.get("CRTC_ID") != self.crtc:
            return self.metadata[1]
        blob_id = props.get("HDR_OUTPUT_METADATA", 0)
        if blob_id != self.metadata[0]:
            pq = False
            if blob_id:
                blob = self.drm.drmModeGetPropertyBlob(self.fd, blob_id)
                if not blob:
                    return self.metadata[1]  # read again at the next look
                # struct hdr_output_metadata: u32 metadata type, then the infoframe's EOTF.
                data = C.string_at(blob.contents.data, blob.contents.length)
                self.drm.drmModeFreePropertyBlob(blob)
                pq = len(data) > 4 and data[4] == EOTF_PQ
            self.metadata = blob_id, pq
        return self.metadata[1]

    def output_changed(self):
        """Whether HDR was turned on or off for the screen since the last look."""
        hdr = self.read_output_hdr()
        changed, self.output_hdr = hdr != self.output_hdr, hdr
        return changed

    def shown(self, plane):
        """(fb id, CRTC) of a plane, zeros when it is off."""
        info = self.drm.drmModeGetPlane(self.fd, plane)
        if not info:
            return 0, 0
        result = info.contents.fb_id, info.contents.crtc_id
        self.drm.drmModeFreePlane(info)
        return result

    def lit(self):
        """{plane: fb id} of the screen's planes that are on."""
        found = {plane: self.shown(plane) for plane in self.planes}
        return {plane: fb for plane, (fb, crtc) in found.items() if fb and crtc == self.crtc}

    def game(self, lit):
        """The plane gamescope puts the game on, or everything once it composites."""
        return next((plane for plane in lit if plane in self.primaries), None)

    def shape(self, fb_id):
        """(width, height, fourcc, modifier) of a framebuffer, or None."""
        info = self.drm.drmModeGetFB2(self.fd, fb_id)
        if not info:
            return None
        fb = info.contents
        result = fb.width, fb.height, fb.format, fb.modifier
        self.drm.drmModeFreeFB2(info)
        return result

    def properties(self, plane, strict=False, kind=OBJECT_PLANE):
        """{name: value} of a plane's (or another kind of object's) properties; {} or
        fewer where the driver does not answer, or with strict a RuntimeError."""
        props = self.drm.drmModeObjectGetProperties(self.fd, plane, kind)
        if not props:
            if strict:
                raise RuntimeError(f"the planes' properties could not be read: {os.strerror(C.get_errno())}")
            return {}
        result = {}
        for i in range(props.contents.count):
            key, value = props.contents.props[i], props.contents.values[i]
            if key not in self.names:
                info = self.drm.drmModeGetProperty(self.fd, key)
                if not info:
                    if strict:
                        self.drm.drmModeFreeObjectProperties(props)
                        raise RuntimeError(f"the planes' properties could not be read: {os.strerror(C.get_errno())}")
                    continue
                prop = info.contents
                # DRM_MODE_PROP_ENUM: told by the value's name.
                self.names[key] = prop.name.decode(), {
                    prop.enums[j].value: prop.enums[j].name.decode()
                    for j in range(prop.count_enums)} if prop.flags & 8 else {}
                self.drm.drmModeFreeProperty(info)
            name, names = self.names[key]
            result[name] = names.get(value, value)
        self.drm.drmModeFreeObjectProperties(props)
        return result

    def place(self, plane):
        """A plane's Place now, or None when it is off."""
        props = self.properties(plane)
        if not props.get("FB_ID"):
            return None
        primary = plane in self.primaries
        dst = [C.c_int32(props[name] & 0xFFFFFFFF).value for name in ("CRTC_X", "CRTC_Y", "CRTC_W", "CRTC_H")]
        return Place(
            src=tuple(props[name] / 65536 for name in ("SRC_X", "SRC_Y", "SRC_W", "SRC_H")),  # 16.16
            dst=turned_place(dst, self.mode, props.get("rotation", 1)),
            alpha=props.get("alpha", 0xFFFF) / 0xFFFF, blend=props.get("pixel blend mode", "Pre-multiplied"),
            zpos=props.get("zpos", 0), primary=primary,
            # Deck OLED's mura correction, the only overlay gamescope gives a color
            # matrix: for that panel, not part of the picture.
            skip=not primary and bool(props.get("AMD_PLANE_CTM")),
            hdr=primary and "PQ" in str(props.get("AMD_PLANE_DEGAMMA_TF", "")),
            # gamescope's own picture has the display's colors already; a game's plane
            # gets them from a LUT. One lit plane says nothing: a game alone is one too.
            composited=primary and props.get("AMD_PLANE_SHAPER_LUT") == 0, fb=props["FB_ID"])

    def wait(self):
        """Until the screen's next refresh."""
        # DRM_IOCTL_WAIT_VBLANK: relative, one from now, of this CRTC.
        fcntl.ioctl(self.fd, 0xC018643A, bytearray(struct.pack("IIqq", 1 | self.pipe << 1, 1, 0, 0)))


def layer_shaders(hook="", in_mode=IN_NONE):
    """(Y, UV) fragment shaders that blend up to MAX_LAYERS textures, bottom first, as
    the display blends its planes, and end like fragment_shaders'. hook: the plugin's
    shader that makes the bottom one SDR first."""
    convert = f"""vec4 hook_color;
{conversion(in_mode)}#define HOOKED_texOff(x) to_hook(hook_color)
{hook}
""" if hook else ""
    common = f"""#version 300 es
precision highp float;
uniform sampler2D tex[{MAX_LAYERS}];
uniform vec4 src[{MAX_LAYERS}];
uniform vec4 dst[{MAX_LAYERS}];
uniform vec2 how[{MAX_LAYERS}];
uniform int count;
{SCALED}vec3 over(vec3 under, sampler2D t, vec4 from, vec4 to, vec2 how, vec2 at) {{
    vec2 q = (at - to.xy) / to.zw;
    if (any(lessThan(q, vec2(0.0))) || any(greaterThanEqual(q, vec2(1.0)))) return under;
    vec4 c = scaled(t, from.xy + q * from.zw, from.zw / to.zw);
    float a = how.y == 2.0 ? 1.0 : c.a;
    return c.rgb * (how.y == 1.0 ? a : 1.0) * how.x + under * (1.0 - a * how.x);
}}
{convert}vec3 color_at(vec2 at) {{
    vec3 c = vec3(0.0);
""" + "".join(f"    if (count > {i}) c = over(c, tex[{i}], src[{i}], dst[{i}], how[{i}], at);\n"
              + ("    hook_color = vec4(c, 1.0); c = clamp(hook().rgb, 0.0, 1.0);\n" if hook and i == 0 else "")
              for i in range(MAX_LAYERS)) + """    return clamp(c, 0.0, 1.0);
}
const vec3 KY = vec3(0.2126, 0.7152, 0.0722);
out vec4 frag;
"""
    return (common + "void main() { frag = vec4((16.0 + 219.0 * dot(KY, color_at(gl_FragCoord.xy))) / 255.0, "
                     "0.0, 0.0, 1.0); }\n",
            common + """void main() {
    vec2 at = floor(gl_FragCoord.xy) * 2.0 + 0.5;
    vec3 c = 0.5 * (color_at(at) + color_at(at + vec2(0.0, 1.0)));
    float y = dot(KY, c);
    frag = vec4((128.0 + 224.0 * (c.b - y) / 1.8556) / 255.0, (128.0 + 224.0 * (c.r - y) / 1.5748) / 255.0, 0.0, 1.0);
}
""")


def hdr10_shaders(hook="", in_mode=IN_GAMMA22):
    """layer_shaders for an HDR10 video: P010, BT.2020. The bottom layer by in_mode: IN_PQ,
    HDR10 already; IN_SCRGB; IN_GAMMA22, SDR; IN_NONE, HDR10 once the hook has had it.
    What is SDR has its white at SDR_WHITE_NITS. The layers over it are SDR, blended as
    gamma 2.2 as the panel does: in PQ a dark see-through menu would hide the game. That
    curve is a power, so which light its 1.0 stands for does not matter."""
    first = {IN_PQ: "c", IN_SCRGB: "pq_oetf(TO_2020 * c * 80.0 / 10000.0)", IN_NONE: "hook().rgb",
             IN_GAMMA22: "pq_oetf(sdr_light(c))"}[in_mode]
    common = f"""#version 300 es
precision highp float;
uniform sampler2D tex[{MAX_LAYERS}];
uniform vec4 src[{MAX_LAYERS}];
uniform vec4 dst[{MAX_LAYERS}];
uniform vec2 how[{MAX_LAYERS}];
uniform int count;
const mat3 TO_2020 = {mat3_glsl(TO_2020)};
{SCALED}{conversion(IN_NONE)}vec3 sdr_light(vec3 c) {{ return TO_2020 * pow(clamp(c, 0.0, 1.0), vec3(2.2)) * {SDR_WHITE_NITS / 10000}; }}
// Premultiplied, with its alpha; nothing where the layer is not.
vec4 layer(sampler2D t, vec4 from, vec4 to, vec2 how, vec2 at) {{
    vec2 q = (at - to.xy) / to.zw;
    if (any(lessThan(q, vec2(0.0))) || any(greaterThanEqual(q, vec2(1.0)))) return vec4(0.0);
    vec4 c = scaled(t, from.xy + q * from.zw, from.zw / to.zw);
    float a = how.y == 2.0 ? 1.0 : c.a;
    return vec4(c.rgb * (how.y == 1.0 ? a : 1.0), a) * how.x;
}}
vec3 over(vec3 under, vec4 l) {{
    if (l.a <= 0.0) return under;
    vec3 mine = pow(max(sdr_light(l.rgb / l.a), 0.0), vec3(1.0 / 2.2));
    vec3 below = pow(max(pq_eotf(under), 0.0), vec3(1.0 / 2.2));
    return pq_oetf(pow(mine * l.a + below * (1.0 - l.a), vec3(2.2)));
}}
vec4 hook_color;
#define HOOKED_texOff(x) hook_color
{hook or PASS_THROUGH}
vec3 color_at(vec2 at) {{
    vec3 c = count > 0 ? layer(tex[0], src[0], dst[0], how[0], at).rgb : vec3(0.0);
    hook_color = vec4(c, 1.0);
    c = {first};
""" + "".join(f"    if (count > {i}) c = over(c, layer(tex[{i}], src[{i}], dst[{i}], how[{i}], at));\n"
              for i in range(1, MAX_LAYERS)) + """    return clamp(c, 0.0, 1.0);
}
const vec3 KY = vec3(0.2627, 0.6780, 0.0593);
// P010: ten bits, at the top of sixteen.
float code(float v) { return floor(clamp(v, 0.0, 1023.0) + 0.5) * 64.0 / 65535.0; }
out vec4 frag;
"""
    return (common + "void main() { frag = vec4(code(64.0 + 876.0 * dot(KY, color_at(gl_FragCoord.xy))), 0.0, 0.0, 1.0); }\n",
            common + """void main() {
    vec2 at = floor(gl_FragCoord.xy) * 2.0 + 0.5;
    vec3 c = 0.5 * (color_at(at) + color_at(at + vec2(0.0, 1.0)));
    float y = dot(KY, c);
    frag = vec4(code(512.0 + 896.0 * (c.b - y) / 1.8814), code(512.0 + 896.0 * (c.r - y) / 1.4746), 0.0, 1.0);
}
""")


BLENDS = {"Pre-multiplied": 0.0, "Coverage": 1.0, "None": 2.0}  # how.y


class Compositor:
    def __init__(self, gles, hooks=None, hdr10=False):
        """hooks: {Place.kind of the bottom layer: (the plugin's shader, its in_mode)}.
        A kind without one is drawn as it is; scRGB gets the shader for HDR10. hdr10: the
        video is, and only gamescope's own pictures have hooks (hdr10_shaders)."""
        self.gles, self.programs, self.hdr10 = gles, {}, hdr10
        gl = gles.gl
        gl.glUniform4f.argtypes = [C.c_int] + [C.c_float] * 4
        gl.glUniform2f.argtypes = [C.c_int] + [C.c_float] * 2
        self.use(hooks or {})

    def use(self, hooks):
        """These hooks from here on, in place of any before."""
        for program, _ in (made for programs in self.programs.values() for made in programs):
            self.gles.gl.glDeleteProgram(program)
        self.last = {}
        hooks = {SDR: (), **hooks}
        if self.hdr10:
            hooks[GAME_HDR], hooks[GAME_SCRGB] = ("", IN_PQ), ("", IN_SCRGB)
        elif GAME_HDR in hooks:
            hooks[GAME_SCRGB] = hooks[GAME_HDR][0], IN_SCRGB
        shaders = hdr10_shaders if self.hdr10 else layer_shaders
        # All made now: a game turning HDR must not wait for them.
        self.programs = {kind: [self.program(text) for text in shaders(*hook)] for kind, hook in hooks.items()}

    def program(self, text):
        program = self.gles.program(VERTEX, text)
        return program, {name: self.gles.gl.glGetUniformLocation(program, name.encode())
                         for name in ["count"] + [f"{array}[{i}]" for array in ("tex", "src", "dst", "how")
                                                  for i in range(MAX_LAYERS)]}

    def draw(self, layers, target):
        """layers: [(texture, its size, Place)], bottom first; target as Converter.draw's."""
        gl = self.gles.gl
        kind = layers[0][2].kind if layers else SDR
        if kind not in self.programs:
            kind = SDR
        shown = [(size, place.src, place.dst, place.alpha, place.blend) for _, size, place in layers]
        for i, (texture, _, place) in enumerate(layers):
            gl.glActiveTexture(0x84C0 + i)  # TEXTURE0 + i
            gl.glBindTexture(GL_TEXTURE_2D, texture)
            for name in (0x2801, 0x2800):  # MIN and MAG filters: linear to scale, else nearest
                gl.glTexParameteri(GL_TEXTURE_2D, name,
                                   0x2600 if tuple(place.src[2:]) == tuple(place.dst[2:]) else 0x2601)
        for (program, where), (framebuffer, width, height) in zip(self.programs[kind], target):
            gl.glUseProgram(program)
            if shown != self.last.get(kind):
                gl.glUniform1i(where["count"], len(layers))
                for i, (size, src, dst, alpha, blend) in enumerate(shown):
                    gl.glUniform1i(where[f"tex[{i}]"], i)
                    gl.glUniform4f(where[f"src[{i}]"], src[0] / size[0], src[1] / size[1],
                                   src[2] / size[0], src[3] / size[1])
                    gl.glUniform4f(where[f"dst[{i}]"], *dst)
                    gl.glUniform2f(where[f"how[{i}]"], alpha, BLENDS.get(blend, 0.0))
            gl.glBindFramebuffer(GL_FRAMEBUFFER, framebuffer)
            gl.glViewport(0, 0, width, height)
            gl.glDrawArrays(4, 0, 3)  # TRIANGLES
        self.last[kind] = shown
        gl.glActiveTexture(0x84C0)  # as the rest of this file expects
        gl.glFinish()


def force_composition(reason):
    """Have gamescope composite the screen into one SDR picture from here on: the
    plugin puts that back when the recording ends, as for its other KMS captures."""
    log("warning", f"zerocopy: {reason}: recording gamescope's composited picture from here")
    try:
        subprocess.Popen(["gamescopectl", "composite_force", "1"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as error:
        raise RuntimeError(f"gamescope could not be asked to composite: {error}") from error


# What can be blended as it is: RGB of 8 or 10 bits.
PLANE_FORMATS = {fourcc(kind + bits) for kind in ("XR", "AR", "XB", "AB") for bits in ("24", "30")}

# Half floats: an HDR game in scRGB. Its plane's properties do not say HDR, only this.
# (Mesa's EGL takes no XR4H or AR4H; Vulkan has no such format for a game either.)
SCRGB_FORMATS = {fourcc("XB4H"), fourcc("AB4H")}


class Planes:
    """The screen's planes as layers for Compositor. Their buffers come from the
    plugin, each made a texture once and then found by the fb id a
    plane shows. hdr: the game is HDR as the recording begins, for a picture of
    gamescope's own before any of the game's. use: given the shaders for another
    screen (Compositor.use). frame: the video's size, else the first screen's; the
    planes of any other screen go fitted into it."""

    def __init__(self, gles, sock, display, force=force_composition, hdr=False, use=lambda hooks: None, frame=None):
        self.gles, self.sock, self.display, self.force, self.hdr = gles, sock, display, force, hdr
        self.use, self.frame = use, tuple(frame or display.size)
        self.changed = float("-inf")  # when the screen last became another one
        self.between = False          # none is lit since
        self.kinds = {}     # fb id of the game's plane -> Place.kind
        self.textures = {}  # (fb id, inode) -> texture, the least recently asked first
        self.known = {}     # fb id -> [texture or None, shape, when it was last on screen, and asked for]
        self.places = {}    # plane -> Place
        self.showed = {}    # plane -> fb id, at the last look
        self.asked = float("-inf")
        self.output_checked = float("-inf")
        self.forced = ""    # why composition was asked for, once it was
        self.composited = False  # as last said to the plugin
        self.hdr_told = hdr      # GAME_IS_HDR has been, or was known

    def composite(self, reason):
        if not self.forced:
            self.forced = reason
            self.force(reason)

    def kind(self, place, format_):
        """What the game's plane holds. gamescope's own picture does not say it itself:
        it is as the last picture of the game's own was."""
        if place.hdr:
            self.hdr = True
            return GAME_HDR
        if place.composited:
            return SCREEN_HDR if self.hdr else SCREEN_SDR
        self.hdr = format_ in SCRGB_FORMATS
        return GAME_SCRGB if self.hdr else SDR

    def outdated(self, lit, now):
        if now - self.asked > PLANES_REFRESH_SEC or lit.keys() != self.places.keys():
            return True
        for plane, fb_id in lit.items():
            if self.places[plane].skip:
                continue
            known = self.known.get(fb_id)
            if known is None or now - known[2] > BUFFER_STALE_SEC or now - known[3] > PLANES_REFRESH_SEC:
                return True
            if self.showed.get(plane) != fb_id and self.display.shape(fb_id) != known[1]:
                return True
        return False

    def ask(self, now):
        """The planes that are on and their buffers, from the plugin: {plane: fb id}."""
        # Until a screen is found again, even one back in the same mode: find() keeps
        # the last mode when it finds none.
        if self.between or not self.display.same_size():
            if not self.between:
                self.changed = now
            self.places, self.known = {}, {}
            self.between = not self.display.find()
            if self.between:
                return {}
            self.new_screen()
        self.sock.send(PLANES_REQUEST)
        message, fds, _, _ = socket.recv_fds(self.sock, 65536, 64)
        try:
            if not message:
                raise RuntimeError("the plugin closed the screen socket")
            count, = PLANES_COUNT.unpack_from(message)
            lit, self.places, rest = {}, {}, list(fds)
            before, new = dict(self.known), False
            for i in range(count):
                reply = PLANE_REPLY.unpack_from(message, PLANES_COUNT.size + i * PLANE_REPLY.size)
                plane, crtc, fb_id = reply[:3]
                buffer, own, rest = reply[3:], rest[:reply[7]], rest[reply[7]:]
                place = self.display.place(plane) if crtc == self.display.crtc else None
                if place is None:
                    continue
                lit[plane], self.places[plane] = fb_id, place
                if not place.skip:
                    texture = self.texture(fb_id, buffer, own)
                    new = new or fb_id not in before or before[fb_id][0] != texture
                    self.known[fb_id] = [texture, buffer[:4], now, now]
                if place.primary:
                    # By the buffer it was read with, which may be newer than the
                    # plugin's: one shown as HDR begins or ends is never taken for
                    # the other kind.
                    self.kinds[place.fb] = kind = self.kind(place, buffer[2])
                    self.kinds.setdefault(fb_id, kind)
            if new:
                for fb_id, known in self.known.items():
                    if fb_id not in lit.values():
                        known[3] = float("-inf")
            self.asked = now
            composited = any(place.composited for place in self.places.values())
            if composited != self.composited:
                self.composited = composited
                self.sock.send(COMPOSITED if composited else APART)
            if self.hdr and not self.hdr_told:
                self.hdr_told = True
                self.sock.send(GAME_IS_HDR)
            return lit
        finally:
            for fd in fds:
                os.close(fd)

    def new_screen(self, why="with another screen, {}x{}"):
        """The plugin's shaders for the screen there is now."""
        log("info", "zerocopy: recording goes on " + why.format(*self.display.size))
        self.sock.send(SCREEN_CHANGED + SCREEN_MODE.pack(*self.display.mode, self.display.output_hdr))
        message, fds, _, _ = socket.recv_fds(self.sock, 65536, 16)
        if not message:
            raise RuntimeError("the plugin closed the screen socket")
        hooks = {HOOK_KINDS[kind]: (read_hook(fd), in_mode) for (kind, in_mode), fd in zip(json.loads(message), fds)}
        if hooks:
            self.use(hooks)

    def fitted(self, place):
        """A plane's place in the video."""
        if tuple(self.display.size) == self.frame:
            return place
        left, top, width, _ = fit(self.display.size, self.frame)
        scale = width / self.display.size[0]
        x, y, width, height = (value * scale for value in place.dst)
        return place._replace(dst=(left + x, top + y, width, height))

    def texture(self, fb_id, buffer, fds):
        """A buffer's texture, or None for one that cannot be blended here: gamescope
        then composites, and its own buffer is asked for as it comes."""
        width, height, format_, modifier, planes = buffer[:5]
        if format_ not in PLANE_FORMATS | SCRGB_FORMATS or not planes or len(fds) != planes:
            self.composite(f"a buffer of another kind ({format_.to_bytes(4, 'little').decode('ascii', 'replace')})")
            return None
        key = fb_id, os.fstat(fds[0]).st_ino
        texture = self.textures.pop(key, None)
        if texture is None:
            image = self.gles.image(fds, format_, width, height, buffer[5:5 + planes], buffer[9:9 + planes], modifier)
            texture = self.gles.texture(image)
            self.gles.destroy_image(self.gles.display, image)
            while len(self.textures) >= PLANE_TEXTURES:
                old = self.textures.pop(next(iter(self.textures)))
                self.gles.delete_texture(old)
                self.known = {fb: known for fb, known in self.known.items() if known[0] != old}
        self.textures[key] = texture
        return texture

    def game(self):
        """The fb id on the game's plane now, 0 for none."""
        for plane, place in self.places.items():
            if place.primary:
                fb_id, crtc = self.display.shown(plane)
                if fb_id and crtc == self.display.crtc:
                    return fb_id
        lit = self.display.lit()  # it may have moved to another plane
        return lit.get(self.display.game(lit), 0)

    def picture(self, now):
        """(layers for Compositor, the game's fb id) on the screen now, or None."""
        if now - self.output_checked > OUTPUT_CHECK_SEC and not self.between:
            self.output_checked = now
            if self.display.output_changed():  # the same mode: gamescope composites with other shaders
                self.new_screen("as HDR is turned " + ("on" if self.display.output_hdr else "off"))
        lit = self.display.lit()
        fresh = self.outdated(lit, now)
        if fresh:
            lit = self.ask(now)
        game = self.display.game(lit)
        if game is None or self.known[lit[game]][0] is None:
            return None
        layers = []
        width, height = self.display.size
        for plane, place in list(self.places.items()):
            if place.skip:
                continue
            if not fresh and (place.dst[2] < width or place.dst[3] < height):
                # A cursor or a notification moves by its place, not by a new picture.
                place = self.places[plane] = self.display.place(plane) or place
            known = self.known[lit[plane]]
            known[2] = now
            if place.primary:
                place = place._replace(kind=self.kinds.get(lit[plane], SDR))
            if known[0] is not None:
                layers.append((known[0], known[1][:2], self.fitted(place)))
        self.showed = lit
        for fb_id in [fb for fb, known in self.known.items() if now - known[2] > BUFFER_KEPT_SEC]:
            del self.known[fb_id]
            self.kinds.pop(fb_id, None)
        # Also another screen's, and one whose fb id is another buffer's by now.
        kept = {known[0] for known in self.known.values()}
        for key in [key for key, texture in self.textures.items() if texture not in kept]:
            self.gles.delete_texture(self.textures.pop(key))
        layers.sort(key=lambda layer: layer[2].zpos)
        return layers[:MAX_LAYERS], lit[game]


VIEWS = ("all", "game", "hold")
HELD = object()  # in place of a picture: the last one goes on


class View:
    """What the video shows of the screen: a replay can be of the game alone. listen's thread
    sets it, and record_planes asks."""

    def __init__(self, what="all"):
        self.asked = what, float("-inf")  # one of VIEWS, and since when a game is back in front
        self.recorded = False   # a recording is made of it too: all of the screen
        self.whole = threading.Event()  # that is in the video by now

    def show(self, what):
        if what not in VIEWS:
            raise ValueError(f"no such view: {what}")
        # From all of the screen the game goes on as it is: only one that was not there comes back.
        back = what == "game" and self.asked[0] != "all"
        self.asked = what, time.monotonic() if back else float("-inf")

    def record(self, on):
        """Before a recording begins, so that its first frame has all of the screen; and after
        its end."""
        self.whole.clear()
        self.recorded = on
        if on and self.asked[0] != "all":
            self.whole.wait(VIEW_LIMIT_SEC)

    def now(self):
        """Changes with what is to be shown."""
        return self.recorded, self.asked

    def of(self, picture, now):
        """What is shown of Planes.picture's: as much of it, or HELD. The game is what is on the
        primary plane; what else there is cannot be told apart, so a window of its own goes too.
        Where gamescope composites (a mouse cursor), there is nothing to leave out."""
        what, back = self.asked
        if picture is None or self.recorded or what == "all":
            return picture
        if what == "hold" or now - back < VIEW_SETTLE_SEC:
            return HELD
        layers, game = picture
        own = [layer for layer in layers if layer[2].primary]
        if any(layer[2].composited for layer in own):
            return HELD if now - back < VIEW_FADE_SEC else picture
        return own, game


class Rate:
    """Whether the game's pictures come well faster than the recording's frames. One
    too early for the next frame is then left unread: another comes in time."""

    def __init__(self, fps):
        self.limit, self.times = 1.2 * fps, collections.deque(maxlen=16)

    def note(self, now):
        self.times.append(now)

    def above(self):
        return (len(self.times) == self.times.maxlen
                and (len(self.times) - 1) / (self.times[-1] - self.times[0]) > self.limit)


def record_planes(display, planes, compositor, encoder, fps, stop, view=None):
    """The screen's planes as video from encoder until stop has something in it. Each
    new picture of the game is read at the refresh that shows it, before the game
    gets the buffer back, and waits as a drawn surface for its frame (Pacer). What
    moves over a still game is read again for every frame, or for all that are due."""
    view = view or View()

    def draw(layers):
        return encoder.prepare(lambda target: compositor.draw(layers, target))

    def read():
        now = time.monotonic()
        picture = view.of(planes.picture(now), now)
        return picture if picture is None or picture is HELD else (draw(picture[0]), picture[1])

    drawn_as = view.now()
    first = read()
    if first is HELD:
        first = draw([]), None  # black: there is no last one
    of_all = False  # the last picture is of all of the screen, no game's to go on with
    if first is None:
        # The plugin goes over to PipeWire either way; the log says why.
        if planes.forced:
            raise RuntimeError(f"the screen's first picture cannot be read: {planes.forced}")
        raise RuntimeError("nothing on the screen")
    held, shown = first
    try:
        display.wait()
        pacer, progress, rate = Pacer(fps, time.monotonic()), Progress(), Rate(fps)
        encoder.started()
        last, seen_at = shown, pacer.start
        while not stop:
            now = time.monotonic()
            if view.now() != drawn_as and encoder.frames_sent:
                # What waits for its frame was drawn as it is no longer to be shown.
                drawn_as, shown = view.now(), None
                if held is not None:
                    encoder.discard(held)
                    held = None
            game = planes.game()
            if game and game != last:
                last = game
                rate.note(now)
            if game and game != shown and not (rate.above() and (now - pacer.start) * fps < pacer.frames - EARLY):
                newer = read()
                if newer is HELD:
                    shown = game  # until its next picture
                elif newer is not None:
                    if held is not None:
                        encoder.discard(held)
                    held, shown = newer
                    pacer.new, seen_at = True, now
            # Reading that took longer than a frame: what it read is for the time it took too.
            now = max(now, time.monotonic() - 1 / fps)
            due = pacer.due(now)
            if due and held is None:
                again = read()
                if again is HELD and of_all:
                    held = draw([])
                    seen_at = now
                elif again is HELD:
                    encoder.again(due)
                    progress.frame(encoder.frames_sent, now)
                    seen_at, due = now, 0
                elif again is not None:
                    held, shown = again
                    seen_at = now
                else:
                    pacer.frames -= due  # made up for once there is a picture
                    due = 0
                    if (now - seen_at > NO_FRAME_LIMIT_SEC
                            and now - planes.changed > SCREEN_CHANGE_LIMIT_SEC):
                        raise RuntimeError("the screen has had no picture for a second")
            if due:
                frame, held = held, None
                encoder.send(frame, due)
                progress.frame(encoder.frames_sent, now)
                of_all = drawn_as[0] or drawn_as[1][0] == "all"
                if drawn_as[0]:
                    view.whole.set()
            try:
                display.wait()
            except OSError:  # a signal, or the display between two modes
                planes.asked = float("-inf")  # the screen may be another one
                time.sleep(0.005)
    finally:
        if held is not None:
            encoder.discard(held)
    encoder.finish()
    say(f"frame={encoder.frames_sent}\nprogress=end")


# ---- gamescope's PipeWire stream ----

def buffer_fits(size, width, height, offset, pitch):
    """Whether a linear 32-bit buffer of size bytes is width x height: each row
    padded to the next 256 bytes at most, as GPUs align them, and all rows there."""
    row = width * 4
    return row <= pitch < row + 256 and offset + pitch * (height - 1) + row <= size


# libpipewire's own structures and constants (its ABI is stable within libpipewire-0.3),
# as far as they are used here.
class PwChunk(C.Structure):
    _fields_ = [("offset", C.c_uint32), ("size", C.c_uint32), ("stride", C.c_int32), ("flags", C.c_int32)]


class PwData(C.Structure):
    _fields_ = [("type", C.c_uint32), ("flags", C.c_uint32), ("fd", C.c_int64), ("mapoffset", C.c_uint32),
                ("maxsize", C.c_uint32), ("data", C.c_void_p), ("chunk", C.POINTER(PwChunk))]


class SpaBuffer(C.Structure):
    _fields_ = [("n_metas", C.c_uint32), ("n_datas", C.c_uint32), ("metas", C.c_void_p), ("datas", C.POINTER(PwData))]


class PwBuffer(C.Structure):  # its beginning
    _fields_ = [("buffer", C.POINTER(SpaBuffer))]


class PwStreamEvents(C.Structure):
    _fields_ = [("version", C.c_uint32), ("destroy", C.c_void_p),
                ("state_changed", C.CFUNCTYPE(None, C.c_void_p, C.c_int, C.c_int, C.c_char_p)),
                ("control_info", C.c_void_p), ("io_changed", C.c_void_p),
                ("param_changed", C.CFUNCTYPE(None, C.c_void_p, C.c_uint32, C.c_void_p)),
                ("add_buffer", C.c_void_p),
                ("remove_buffer", C.CFUNCTYPE(None, C.c_void_p, C.c_void_p)),
                ("process", C.CFUNCTYPE(None, C.c_void_p)),
                ("drained", C.c_void_p), ("command", C.c_void_p), ("trigger_done", C.c_void_p)]


PW_STATE_ERROR, PW_STATE_UNCONNECTED = -1, 0
PW_AUTOCONNECT = 1
PW_ANY = 0xffffffff
SPA_DMABUF = 3
SPA_CHUNK_CORRUPTED = 1
# SPA's types, and the parameters' keys.
SPA_ID, SPA_INT, SPA_LONG, SPA_OBJECT, SPA_CHOICE = 3, 4, 5, 15, 19
SPA_CHOICE_FLAGS = 4
SPA_MANDATORY = 1 << 3
FORMAT_OBJECT, BUFFERS_OBJECT = 0x40003, 0x40004
ENUM_FORMAT, FORMAT, BUFFERS = 3, 4, 5
MEDIA_TYPE, MEDIA_SUBTYPE, VIDEO_FORMAT, VIDEO_MODIFIER, VIDEO_SIZE = 1, 2, 0x20001, 0x20002, 0x20003
BUFFERS_DATA_TYPE = 6
# gamescope's own (SPA_FORMAT_VIDEO_gamescope_focus_appid): whose windows the stream shows,
# without what is over them; 0: all of the screen. As Steam's own recording asks for.
VIDEO_FOCUS_APP = 0x70001
VIDEO, RAW, BGRX = 2, 1, 8


def libpipewire():
    try:
        pw = C.CDLL("libpipewire-0.3.so.0")
        pointer, number, text = C.c_void_p, C.c_uint32, C.c_char_p
        for name, result, arguments in (
                ("pw_init", None, [pointer, pointer]), ("pw_thread_loop_new", pointer, [text, pointer]),
                ("pw_thread_loop_get_loop", pointer, [pointer]), ("pw_thread_loop_start", C.c_int, [pointer]),
                ("pw_thread_loop_stop", None, [pointer]), ("pw_thread_loop_destroy", None, [pointer]),
                ("pw_thread_loop_lock", None, [pointer]), ("pw_thread_loop_unlock", None, [pointer]),
                ("pw_properties_new_string", pointer, [text]),
                ("pw_stream_new_simple", pointer, [pointer, text, pointer, pointer, pointer]),
                ("pw_stream_connect", C.c_int, [pointer, C.c_int, number, C.c_int, pointer, number]),
                ("pw_stream_update_params", C.c_int, [pointer, pointer, number]),
                ("pw_stream_dequeue_buffer", pointer, [pointer]), ("pw_stream_queue_buffer", C.c_int, [pointer, pointer]),
                ("pw_stream_destroy", None, [pointer])):
            function = getattr(pw, name)
            function.restype, function.argtypes = result, arguments
    except (OSError, AttributeError) as error:
        raise RuntimeError(f"no libpipewire: {error}") from error
    pw.pw_init(None, None)
    return pw


def pod(kind, body):
    """A value as SPA has it: its size and type, and itself in whole 8 bytes."""
    return struct.pack("=II", len(body), kind) + body + bytes(-len(body) % 8)


def pod_object(kind, param, *properties):
    """properties: (key, flags, pod)."""
    return pod(SPA_OBJECT, struct.pack("=II", kind, param) + b"".join(
        struct.pack("=II", key, flags) + value for key, flags, value in properties))


def pod_properties(address):
    """{key: value's body} of the object there; of a choice, its first value, which is the one it stands for."""
    size, _ = struct.unpack("=II", C.string_at(address, 8))
    body, at, found = C.string_at(address + 8, size), 8, {}
    while at + 16 <= size:
        key, _, length, kind = struct.unpack_from("=IIII", body, at)
        value = body[at + 16:at + 16 + length]
        if kind == SPA_CHOICE:  # its kind, flags, and the size and type of each of its values
            value = value[16:16 + struct.unpack_from("=I", value, 8)[0]]
        found[key] = value
        at += 16 + length + -length % 8
    return found


def stream_format(app):
    """What gamescope's stream is asked for: XR24, linear, which is all it offers in DMA-BUFs."""
    def ids(value):
        return pod(SPA_ID, struct.pack("=I", value))
    return pod_object(FORMAT_OBJECT, ENUM_FORMAT, (MEDIA_TYPE, 0, ids(VIDEO)), (MEDIA_SUBTYPE, 0, ids(RAW)),
                      (VIDEO_FORMAT, 0, ids(BGRX)), (VIDEO_MODIFIER, SPA_MANDATORY, pod(SPA_LONG, struct.pack("=q", 0))),
                      (VIDEO_FOCUS_APP, 0, pod(SPA_LONG, struct.pack("=q", app))))


def stream_buffers():
    """In DMA-BUFs only."""
    kinds = 1 << SPA_DMABUF
    return pod_object(BUFFERS_OBJECT, BUFFERS, (BUFFERS_DATA_TYPE, 0, pod(
        SPA_CHOICE, struct.pack("=IIIIii", SPA_CHOICE_FLAGS, 0, 4, SPA_INT, kinds, kinds))))


class Stream:
    """The stream's frames as textures, through libpipewire. Each frame is held until the
    next is taken: gamescope may draw into its buffer again after.

    app: the game to show alone, 0 for all of the screen (focus). The stream is one for all
    who take it: a later one gets what the first asked for, and all get what the last to
    change it did. So it is not changed where another, as Steam's own recording, was there
    first or is seen to have changed it (shared).

    libpipewire calls in from its own thread, its loop locked. It is locked here as well
    for what belongs to the stream, and ready is never waited for with it."""

    def __init__(self, gles, app=0):
        self.gles, self.textures = gles, {}
        self.misfits = 0  # frames in a row that did not fit their buffers
        self.size, self.app, self.asked, self.shared = None, None, app, False
        self.passing = set()  # the apps before, until the one asked for is there
        self.newest = self.held = None  # buffers of the stream's
        self.error, self.ready = "", threading.Condition()
        self.pw = pw = libpipewire()
        self.events = PwStreamEvents(version=2)
        for name in ("state_changed", "param_changed", "remove_buffer", "process"):
            setattr(self.events, name, dict(PwStreamEvents._fields_)[name](getattr(self, name)))
        self.loop = pw.pw_thread_loop_new(b"screen-recorder", None)
        # Not to another source, a camera say, where gamescope's is not there or goes.
        self.stream = self.loop and pw.pw_stream_new_simple(
            pw.pw_thread_loop_get_loop(self.loop), b"screen-recorder", pw.pw_properties_new_string(
                b"media.type=Video media.category=Capture media.role=Screen target.object=gamescope "
                b"node.dont-reconnect=true node.dont-fallback=true"), C.byref(self.events), None)
        if not self.stream or pw.pw_stream_connect(
                self.stream, 0, PW_ANY, PW_AUTOCONNECT, *self.params(stream_format(app))) < 0 or pw.pw_thread_loop_start(self.loop) < 0:
            raise RuntimeError("PipeWire cannot be connected to")

    def params(self, *pods):
        """As libpipewire takes them, which copies them."""
        self.pods = [C.create_string_buffer(each, len(each)) for each in pods]
        return (C.c_void_p * len(pods))(*map(C.addressof, self.pods)), len(pods)

    def state_changed(self, _, before, state, error):
        if state == PW_STATE_ERROR or state == PW_STATE_UNCONNECTED and before != PW_STATE_UNCONNECTED:
            with self.ready:
                self.error = self.error or (f"PipeWire: {error.decode(errors='replace')}" if error else "the PipeWire stream ended")
                self.ready.notify()

    def param_changed(self, _, param, value):
        if param != FORMAT or not value:
            return
        told = pod_properties(value)
        if told.get(VIDEO_FORMAT) != struct.pack("=I", BGRX) or VIDEO_MODIFIER not in told:
            # It is another's, which was there first: no frame of it could be read, or none comes.
            with self.ready:
                self.error = self.error or "the PipeWire stream is in another's format"
                self.ready.notify()
            return
        self.size = struct.unpack("=II", told[VIDEO_SIZE])
        self.app = struct.unpack("=q", told[VIDEO_FOCUS_APP])[0] if VIDEO_FOCUS_APP in told else 0
        if self.app == self.asked:
            self.passing.clear()
        elif self.app not in self.passing and not self.shared:
            self.shared = True
            log("warning", f"zerocopy: the stream is another's too, and shows app {self.app} for it")
        self.pw.pw_stream_update_params(self.stream, *self.params(stream_buffers()))

    def remove_buffer(self, _, buffer):
        with self.ready:
            if self.newest == buffer:
                self.newest = None
            if self.held == buffer:
                self.held = None

    def process(self, _):
        """Keep the newest frame, of what is asked for by now."""
        while buffer := self.pw.pw_stream_dequeue_buffer(self.stream):
            unwanted = buffer
            chunk = C.cast(buffer, C.POINTER(PwBuffer)).contents.buffer.contents.datas[0].chunk.contents
            if not chunk.flags & SPA_CHUNK_CORRUPTED and (self.shared or self.app == self.asked):
                with self.ready:
                    unwanted, self.newest = self.newest, buffer
                    self.ready.notify()
            if unwanted:
                self.pw.pw_stream_queue_buffer(self.stream, unwanted)

    def focus(self, app):
        """Show app alone from the next frame on: none is pulled any more of what was shown before.
        gamescope sends one within about 20 ms, also of a still game (2026-12-31)."""
        if self.shared or app == self.asked:
            return
        self.pw.pw_thread_loop_lock(self.loop)
        try:
            # What was asked for just before may still be told of.
            self.passing |= {self.app, self.asked}
            self.asked = app
            if self.newest:
                self.pw.pw_stream_queue_buffer(self.stream, self.newest)
                self.newest = None
            self.pw.pw_stream_update_params(self.stream, *self.params(stream_format(app)))
        finally:
            self.pw.pw_thread_loop_unlock(self.loop)

    def pull(self, timeout):
        """The newest frame as (texture, (width, height)), or None if none comes in
        timeout seconds."""
        until = time.monotonic() + timeout
        while True:
            with self.ready:
                while not self.newest:
                    if self.error:
                        raise RuntimeError(self.error)
                    left = until - time.monotonic()
                    if left <= 0 or not self.ready.wait(left):
                        return None
            self.pw.pw_thread_loop_lock(self.loop)
            try:
                if not self.newest:  # its buffer was just taken back
                    continue
                if self.held:
                    self.pw.pw_stream_queue_buffer(self.stream, self.held)
                self.held, self.newest = self.newest, None
                picture = self.picture(C.cast(self.held, C.POINTER(PwBuffer)).contents.buffer.contents.datas[0])
            finally:
                self.pw.pw_thread_loop_unlock(self.loop)
            if picture is not None:
                self.misfits = 0
                return picture
            self.misfits += 1
            if self.misfits > MISFIT_LIMIT:
                raise RuntimeError("the PipeWire stream's size is not its buffers'")

    def picture(self, data):
        """The frame as pull returns it, or None when its buffer has another size."""
        if data.type != SPA_DMABUF:
            raise RuntimeError("the PipeWire stream is not in DMA-BUFs")
        fd, (width, height), chunk = data.fd, self.size, data.chunk.contents
        if not buffer_fits(os.lseek(fd, 0, os.SEEK_END), width, height, chunk.offset, chunk.stride):
            return None
        key = (os.fstat(fd).st_ino, width, height)
        texture = self.textures.pop(key, None)
        if texture is None:
            image = self.gles.image([fd], fourcc("XR24"), width, height, [chunk.offset], [chunk.stride], 0)
            texture = self.gles.texture(image)
            self.gles.destroy_image(self.gles.display, image)
            while len(self.textures) >= TEXTURES:
                self.gles.delete_texture(self.textures.pop(next(iter(self.textures))))
        self.textures[key] = texture
        return texture, (width, height)

    def close(self):
        self.pw.pw_thread_loop_lock(self.loop)
        self.pw.pw_stream_destroy(self.stream)
        self.pw.pw_thread_loop_unlock(self.loop)
        self.pw.pw_thread_loop_stop(self.loop)
        self.pw.pw_thread_loop_destroy(self.loop)


class StreamView(View):
    """View of gamescope's stream, which shows a game alone by its number: also while that is
    not in front, and without what gamescope composites over it."""

    def show(self, what):
        if what != "all" and (type(what) is not int or what <= 0):
            raise ValueError(f"no such view: {what}")
        self.asked = what, float("-inf")

    def app(self):
        """For Stream."""
        return 0 if self.recorded or self.asked[0] == "all" else self.asked[0]


class Screenshot:
    """gamescope's picture of the app in front, for a first frame when the stream
    sends none. gamescope writes the file itself a moment after it is asked; the
    folder goes with close(), so a late one is left nowhere."""

    def __init__(self, gles):
        self.gles = gles
        self.folder = tempfile.mkdtemp(prefix="screen-recorder-", dir=os.environ.get("XDG_RUNTIME_DIR"))
        self.path = os.path.join(self.folder, "first.png")
        try:
            self.asked = subprocess.Popen(["gamescopectl", "screenshot", self.path], stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            self.asked = None

    def picture(self):
        """(texture, (width, height)) once the file is whole, or None."""
        try:
            with open(self.path, "rb") as file:
                data = file.read()
        except OSError:
            return None
        if data[:8] != b"\x89PNG\r\n\x1a\n" or data[-8:-4] != b"IEND":
            return None
        width, height = struct.unpack(">II", data[16:24])
        pixels = subprocess.run(["ffmpeg", "-v", "error", "-f", "png_pipe", "-i", "-", "-f", "rawvideo",
                                 "-pix_fmt", "rgba", "-"], input=data, capture_output=True, timeout=10).stdout
        if len(pixels) != width * height * 4:
            raise RuntimeError("the screenshot could not be read")
        return self.gles.pixels(width, height, pixels), (width, height)

    def close(self):
        if self.asked:
            self.asked.kill()
            self.asked.wait()
        shutil.rmtree(self.folder, ignore_errors=True)


class Blank:
    """In a Screenshot's place where that would have more than the game alone: black."""

    def __init__(self, gles, size):
        self.gles, self.size = gles, size

    def picture(self):
        return self.gles.pixels(*self.size, bytes(4 * self.size[0] * self.size[1])), self.size

    def close(self):
        pass


def asked_anew(stream):
    """The picture of an app that the stream is to show alone and sends nothing of, as of a
    still game it has shown before, to a process that has ended: one comes with the change
    from all of the screen, which has to be sent first (within 40 ms both, 2026-12-31)."""
    app = stream.asked
    stream.focus(0)
    stream.pull(FIRST_FRAME_SEC)
    stream.focus(app)
    return stream.pull(FIRST_FRAME_SEC)


def first_picture(stream, screenshot, stop):
    """The stream's first frame, or a screenshot (or Blank) when it sends none, whichever
    is there first; None when stopped before. Without either, it goes on waiting."""
    picture = stream.pull(FIRST_FRAME_SEC)
    if picture is None and stream.asked and not stop:
        picture = asked_anew(stream)
    shot = None
    try:
        if picture is None and not stop:
            shot = screenshot()
        limit = time.monotonic() + SCREENSHOT_LIMIT_SEC
        while picture is None and not stop:
            picture = stream.pull(0.02 if shot else 0.1)
            if picture is None and shot:
                try:
                    picture = shot.picture()
                    if picture is None and time.monotonic() > limit:
                        raise OSError("none was made")
                except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                    log("warning", f"zerocopy: no screenshot for the first picture: {error}")
                    shot.close()
                    shot = None
        return picture
    finally:
        if shot:
            shot.close()


class Pacer:
    """Which frame of a constant-rate video the newest picture goes into. A new one
    takes the next place: one more than EARLY before it waits (a newer one may
    replace it), and a place with nothing new LATE after its time repeats the last."""

    def __init__(self, fps, start):
        self.fps, self.start, self.frames, self.new = fps, start, 0, True

    def wait(self, now):
        """Seconds until due() has something, unless a new picture comes first."""
        place = self.frames - EARLY if self.new else self.frames + LATE
        return max(0.0, self.start + place / self.fps - now)

    def due(self, now):
        """How many frames to encode of the newest picture now."""
        at, before = (now - self.start) * self.fps, self.frames
        if self.new and at >= self.frames - EARLY:
            self.frames += 1
            self.new = False
        while at >= self.frames + LATE:
            self.frames += 1
        return self.frames - before


class Progress:
    def __init__(self):
        self.reported = 0.0

    def frame(self, count, now):
        if now - self.reported >= PROGRESS_EVERY_SEC:
            say(f"frame={count}\nprogress=continue")
            self.reported = now


def record_stream(gles, stream, args, stop, screenshot=None, view=None):
    """gamescope's stream (Stream) into args.output until stop has something in it."""
    converter = Converter(gles, "", IN_NONE)
    encoder = Encoder(gles, *args.pipewire, args.fps, args.kbps, args.output, args.render_node,
                      args.video_codec)
    try:
        record_pictures(gles, stream, args, stop, screenshot, converter, encoder, view or StreamView())
    except (RuntimeError, OSError):
        say_over()
        raise
    finally:
        encoder.close()
    say(f"frame={encoder.frames_sent}\nprogress=end")


def record_pictures(gles, stream, args, stop, screenshot, converter, encoder, view):
    def in_its_place():
        return Blank(gles, args.pipewire) if view.app() else Screenshot(gles)

    picture = first_picture(stream, screenshot or in_its_place, stop)
    if picture is not None:
        log("info", f"zerocopy: PipeWire {picture[1][0]}x{picture[1][1]}, recorded at "
            f"{args.pipewire[0]}x{args.pipewire[1]}")
        pacer, progress = Pacer(args.fps, time.monotonic()), Progress()
        encoder.started()
        while not stop:
            # The video goes on with its last picture until the first of another view, without
            # one of the view before that waits for its frame; the first of all is needed.
            if view.app() != stream.asked:
                stream.focus(view.app())
                pacer.new = pacer.new and (stream.shared or not encoder.frames_sent)
            # Not longer, for stop: a signal does not end the wait.
            newer = stream.pull(min(pacer.wait(time.monotonic()), 0.1))
            if newer is not None:
                picture, pacer.new = newer, True
            now, new = time.monotonic(), pacer.new
            due = pacer.due(now)
            if due and new:
                encoder.encode(lambda target: converter.draw(picture[0], target, picture[1]), due)
                if view.recorded and (stream.shared or not stream.asked):
                    view.whole.set()
            elif due:
                encoder.again(due)
            if due:
                progress.frame(encoder.frames_sent, now)
    encoder.finish()


def stop_signals():
    """A list that SIGINT and SIGTERM put something in."""
    stop = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.append(True))
    return stop


def run_pipewire(args, view=None):
    stop = stop_signals()
    gles = Gles(args.render_node)
    stream = Stream(gles, view.app() if view else 0)
    try:
        record_stream(gles, stream, args, stop, view=view)
    finally:
        stream.close()


def read_hook(fd):
    """The plugin's shader from an inherited descriptor, "" for none."""
    if fd is None:
        return ""
    with os.fdopen(fd, "rb") as shader:
        try:
            # The plugin's is a memfd it wrote, left at its end; a pipe cannot seek.
            shader.seek(0)
        except OSError:
            pass
        return shader.read().decode("utf-8")


def convert_picture(source, size, target, hook, node=RENDER_NODE):
    """An HDR10 picture (gamescope's AVIF screenshot) as an SDR PNG, through the shader an
    HDR game is recorded with: the same colors as in the recordings."""
    def ffmpeg(*command, data=None):
        done = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *command], input=data, capture_output=True)
        if done.returncode:
            raise RuntimeError("ffmpeg: " + (done.stderr.decode("utf-8", "replace").strip()[-200:] or str(done.returncode)))
        return done.stdout

    width, height = size
    picture = ffmpeg("-i", source, "-frames:v", "1", "-vf", "format=gbrp10le,format=x2bgr10le", "-f", "rawvideo", "-")
    if len(picture) != width * height * 4:
        raise RuntimeError(f"the picture is not {width}x{height}")
    gles = Gles(node)
    gl = gles.gl

    def texture(kind, layout, data):
        name = C.c_uint()
        gl.glGenTextures(1, C.byref(name))
        gl.glBindTexture(GL_TEXTURE_2D, name)
        gl.glTexImage2D(GL_TEXTURE_2D, 0, kind, width, height, 0, 0x1908, layout, data)  # RGBA
        for side in (0x2801, 0x2800):  # MIN and MAG filters: nearest
            gl.glTexParameteri(GL_TEXTURE_2D, side, 0x2600)
        return name.value

    program = gles.program(VERTEX, color_shader(hook or PASS_THROUGH, IN_PQ) + """
void main() { frag = vec4(color_at(ivec2(gl_FragCoord.xy)), 1.0); }
""")
    drawn = gles.framebuffer(texture(0x8058, 0x1401, None))  # RGBA8, UNSIGNED_BYTE
    texture(0x8059, 0x8368, picture)  # RGB10_A2, UNSIGNED_INT_2_10_10_10_REV; left bound
    gl.glUseProgram(program)
    gl.glUniform1i(gl.glGetUniformLocation(program, b"src"), 0)
    gl.glBindFramebuffer(GL_FRAMEBUFFER, drawn)
    gl.glViewport(0, 0, width, height)
    gl.glDrawArrays(4, 0, 3)  # TRIANGLES
    pixels = C.create_string_buffer(width * height * 4)
    gl.glReadPixels(0, 0, width, height, 0x1908, 0x1401, pixels)
    error = gl.glGetError()
    if error:
        raise RuntimeError(f"the picture could not be drawn ({error:#x})")
    ffmpeg("-y", "-f", "rawvideo", "-pixel_format", "rgb0", "-video_size", f"{width}x{height}", "-i", "-", "-frames:v", "1",
           "-pix_fmt", "rgb24", "-pred", "mixed", "-f", "image2", "-c:v", "png", "-update", "1", target, data=pixels.raw)


def run_planes(args, view=None):
    stop = stop_signals()
    hooks = {HOOK_KINDS[kind]: (read_hook(int(fd)), int(in_mode)) for kind, fd, in_mode in args.hook}
    display = Display(args.planes)
    try:
        gles = Gles(args.render_node)
        compositor = Compositor(gles, hooks, args.video_codec == "hdr10")
        planes = Planes(gles, socket.socket(fileno=args.socket_fd), display, hdr=args.hdr, use=compositor.use,
                        frame=args.size)
        encoder = Encoder(gles, *planes.frame, args.fps, args.kbps, args.output, args.render_node,
                          args.video_codec, args.hdr_peak)
        try:
            record_planes(display, planes, compositor, encoder, args.fps, stop, view)
        except (RuntimeError, OSError):
            say_over()
            raise
        finally:
            encoder.close()
    finally:
        display.close()


def frame_size(text):
    width, height = map(int, text.split("x"))
    if width < 16 or height < 16:
        raise ValueError(text)
    return width, height


def no_sound():
    """"" when sound.py can record here, else why not (zerocopy.check has passed)."""
    try:
        import sound
        return sound.check(AV())
    except Exception as error:  # the video is recorded whatever is wrong with it
        return f"{type(error).__name__}: {error}"


class Sounds:
    """The sounds that args ask for, recorded until stop(), into replay if there is one."""

    TRACKS = {"sound": "audio", "mic": "mic"}  # as STARTS_FILE names them

    def __init__(self, args, replay=None):
        self.args, self.replay, self.recorders = args, replay, {}
        self.lock, self.stopped, self.libraries = threading.Lock(), False, None
        for name, wanted in (("sound", args.sound), ("mic", args.mic)):
            if wanted:
                self.record(name, *wanted)

    def record(self, name, device, path):
        args, mic = self.args, name == "mic"
        try:
            if self.libraries is None:
                import sound
                self.libraries = sound, AV(), sound.open_pulse()
            sound, av, pulse = self.libraries
            output = self.replay.into(self.TRACKS[name], path) if self.replay else path
            self.recorders[name] = sound.Recorder(av, pulse, device, output, args.audio_codec, args.audio_kbps,
                                                  mic and args.mic_mono, "microphone" if mic else "sound",
                                                  functools.partial(self.told, name), after=self.recorders.get("sound"))
        except Exception as error:  # goes on without, as when one fails later
            log("error", f"{name}: {type(error).__name__}: {error}")

    def microphone(self, wanted):
        """[DEVICE, PATH] turns it on, None off. Its file goes on in the PATH it began in."""
        with self.lock:
            recorder = self.recorders.get("mic")
            if self.stopped:
                return
            if self.replay:
                self.replay.turned(self.TRACKS["mic"], bool(wanted))
            if wanted and recorder is None:
                self.record("mic", *wanted)
            elif wanted:
                recorder.resume(wanted[0])
            elif recorder is not None:
                recorder.pause()

    def told(self, name, recorder):
        if recorder.error:
            log("error", f"{name}: {recorder.error}")
        else:
            if self.replay:
                self.replay.tracks[self.TRACKS[name]].start = recorder.start
            log("info", f"{name}: start: {recorder.start:.6f}")

    def stop(self):
        """End them all, in SOUND_STOP_SEC. A file not ended by then is readable all the same."""
        with self.lock:
            self.stopped = True
        deadline = time.monotonic() + SOUND_STOP_SEC
        for recorder in self.recorders.values():
            recorder.stop(0)
        for name, recorder in self.recorders.items():
            if not recorder.stop(max(0, deadline - time.monotonic())):
                log("warning", f"{name}: did not end in {SOUND_STOP_SEC} s")


def listen(sounds, replay, view=None):
    """Do what is asked for on stdin, in a thread."""
    def record(command):
        # As it is with a recording already, should this one be refused.
        before, on = view.recorded, command["record"] is not None
        if on:
            view.record(True)
        try:
            replay.asked(command)
        except BaseException:
            on = before
            raise
        finally:
            if not on:
                view.record(False)

    def read():
        signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM))
        # Not sys.stdin: a thread waiting in it crashes Python as it exits.
        with open(0, "rb", buffering=0, closefd=False) as asked:
            for line in asked:
                try:
                    command = json.loads(line)
                    if "mic" in command:
                        sounds.microphone(command["mic"])
                    elif "view" in command:
                        view.show(command["view"])
                    elif "record" in command and view:
                        record(command)
                    else:
                        replay.asked(command)
                except (ValueError, TypeError, KeyError, AttributeError, OSError) as error:
                    log("warning", f"zerocopy: not done: {type(error).__name__}: {error}")
    threading.Thread(target=read, daemon=True, name="commands").start()


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--picture", nargs=3, metavar=("AVIF", "WxH", "PNG"),
                        help="convert one HDR10 picture of that size through --shader-fd, and no more")
    parser.add_argument("--output", metavar="PATH", help="the Matroska file")
    parser.add_argument("--socket-fd", type=int)
    parser.add_argument("--planes", metavar="CARD")
    parser.add_argument("--pipewire", type=frame_size, metavar="WxH")
    parser.add_argument("--size", type=frame_size, metavar="WxH", help="of the video; the screen's without it")
    parser.add_argument("--shader-fd", type=int, help="with --picture: its shader")
    parser.add_argument("--hook", nargs=3, action="append", default=[], metavar=("KIND", "FD", "IN_MODE"),
                        help="with --planes: the shader for a kind of picture (HOOK_KINDS), and its input")
    parser.add_argument("--hdr", action="store_true", help="with --planes: the game is HDR now")
    parser.add_argument("--kbps", type=int, default=12000)
    parser.add_argument("--fps", type=int, default=60)
    parser.add_argument("--video-codec", choices=tuple(VIDEO_ENCODERS), default="h264",
                        help="hdr10: with --planes only")
    parser.add_argument("--hdr-peak", type=float, default=1000, metavar="NITS",
                        help="with hdr10: the game's peak brightness, told in the video")
    parser.add_argument("--render-node", default=RENDER_NODE)
    parser.add_argument("--sound", nargs=2, metavar=("DEVICE", "PATH"), help="a PulseAudio source, and its file")
    parser.add_argument("--mic", nargs=2, metavar=("DEVICE", "PATH"))
    parser.add_argument("--mic-mono", action="store_true")
    parser.add_argument("--audio-codec", choices=("aac", "opus"), default="aac")
    parser.add_argument("--audio-kbps", type=int, default=160)
    parser.add_argument("--replay", nargs=3, metavar=("SECONDS", "BYTES", "DIR"),
                        help="keep the last SECONDS in DIR, and write them when asked to on stdin")
    parser.add_argument("--view", default="all", metavar="{all,game,APP}",
                        help="with --replay: what is kept of the screen; game with --planes, its number with --pipewire")
    args = parser.parse_args()
    if args.picture:
        source, size, target = args.picture
        try:
            convert_picture(source, frame_size(size), target, read_hook(args.shader_fd), args.render_node)
        except (RuntimeError, OSError, ValueError) as error:
            log("error", f"zerocopy: {error}")
            sys.exit(1)
        return
    reason = check()
    if reason:
        log("error", f"zerocopy: {reason}")
        sys.exit(EXIT_UNSUPPORTED)
    if args.check:
        reason = no_sound()
        if reason:
            log("warning", f"{NO_SOUND}{reason}")
        return
    if (args.planes is None or args.socket_fd is None) and args.pipewire is None:
        parser.error("--planes with --socket-fd, or --pipewire, is needed")
    if args.output is None:
        parser.error("--output is needed")
    if args.video_codec == "hdr10" and not args.planes:
        parser.error("hdr10 is recorded from --planes only")
    replay = None
    if args.replay:
        seconds, limit, folder = args.replay
        try:
            replay = Replay(float(seconds), int(limit), folder)
        except OSError as error:
            log("error", f"zerocopy: keeping the replay: {error.strerror}")
            sys.exit(1)
        args.output = replay.into("video", args.output)
    else:
        Lock(os.path.dirname(args.output) or ".")  # until this ends
    sounds = Sounds(args, replay)
    view = None
    if replay:
        view = StreamView() if args.pipewire else View()
        try:
            view.show(int(args.view) if args.view.isdigit() else args.view)
        except ValueError as error:
            parser.error(str(error))
    listen(sounds, replay, view)
    try:
        run_pipewire(args, view) if args.pipewire else run_planes(args, view)
    except (RuntimeError, OSError) as error:
        log("error", f"zerocopy: {error}")
        sys.exit(1)
    finally:
        # After the video's file is ended: that one matters more, should it take long.
        sounds.stop()
        if replay:
            replay.close()


if __name__ == "__main__":
    main()
