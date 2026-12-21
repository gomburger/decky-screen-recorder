#!/usr/bin/env python3
"""Capture without copies. KMS, the user's side: the screen's framebuffer, handed
over by the plugin (root) as a DMA-BUF and only read here, is drawn by OpenGL ES
through the plugin's HDR shader straight into VAAPI surfaces, which libavcodec's
h264_vaapi encodes. H.264 (Annex B) goes to stdout, at a constant frame rate.
KMS planes (--planes CARD): the game and each overlay as gamescope hands them
to the display, blended here the way the display does it, so gamescope need not
composite them into one first (composite_force, which costs the game frames). Which
buffer a plane shows, where, and the screen's refreshes are read here, without root;
the plugin hands over the buffers. What is not SDR goes through the plugin's shader
for it (--hook) before the overlays: an HDR game's HDR10 picture, and gamescope's own
picture of such a game or, on an HDR display, of anything.
PipeWire (--pipewire WxH): the same from gamescope's stream, its frames taken as
DMA-BUFs through GStreamer (PyGObject), without the plugin or root.

The plugin's ffmpeg path for KMS HDR, kept for when this cannot start, copies every
frame through the CPU (vaapi download, Vulkan upload for libplacebo); this one never
maps a frame. There is no compiler on SteamOS, so it is Python and ctypes:
libEGL, libGLESv2, libgbm, libva and FFmpeg's libavcodec/libavutil. FFmpeg's
structures are reached by offset, from FFmpeg 8.1 and 9.0 headers (MAJORS; FFmpeg
keeps public layouts within a major version), and checked against fields its options
set (check()). Another major: exit EXIT_UNSUPPORTED, and the plugin records the old way.

Protocol on --socket-fd (SOCK_SEQPACKET): send FRAME_REQUEST, get FRAME_REPLY with
one fd per buffer plane (SCM_RIGHTS), or ok 0 and none. With --planes send
PLANES_REQUEST, get PLANES_COUNT and that many PLANE_REPLYs, with all their fds.
COMPOSITED and APART tell the plugin what gamescope does, without an answer.
SCREEN_CHANGED and the new mode (SCREEN_MODE), once the screen is another one (a
monitor plugged in or out, or HDR turned on or off for it), gets the shaders for it: JSON [[kind, in_mode], ...], each with an fd, as --hook's.

stderr speaks like the plugin's ffmpeg captures (ProcessLog): "[info] ... start:
<real time>" for the first frame, "frame=N" as frames are encoded, "[error] ..."
on failure. SIGINT or SIGTERM ends it, after the frames so far are written.

--size WxH: the video's size, the picture scaled into it; else it is the screen's.

usage: zerocopy.py --check
       zerocopy.py --socket-fd N [--shader-fd N] --in-mode {0,1,2} --kbps K [--fps F] [--size WxH]
                   [--render-node PATH]
       zerocopy.py --socket-fd N --planes CARD --kbps K [--fps F] [--size WxH] [--render-node PATH]
                   [--hook KIND FD IN_MODE]... [--hdr]
       zerocopy.py --pipewire WxH --kbps K [--fps F] [--render-node PATH]
"""
import argparse
import collections
import ctypes as C
import fcntl
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

RENDER_NODE = "/dev/dri/renderD128"
FRAME_REQUEST = b"n"
# ok, fb id, width, height, DRM fourcc, modifier, buffer planes, offsets[4],
# pitches[4], display planes with a framebuffer.
FRAME_REPLY = struct.Struct("<IIIIIQI4I4II")
MAX_PLANES = 4
PLANES_REQUEST = b"p"
# Said to the plugin without an answer: gamescope composites the screen into one
# picture from here on, or shows its planes apart again.
COMPOSITED, APART = b"c", b"a"
SCREEN_CHANGED = b"d"
# width, height, as the display itself counts them; whether it takes HDR10 (Display.output_hdr)
SCREEN_MODE = struct.Struct("=2IB")
PLANES_COUNT = struct.Struct("<I")
# Display plane, CRTC, fb id, width, height, DRM fourcc, modifier, buffer planes, offsets[4], pitches[4].
PLANE_REPLY = struct.Struct("<IIIIIIQI4I4I")
# libavcodec and libavutil majors known here, the newest first: FFmpeg 9.0 and 8.1.
# The fields used here sit at the same offsets in both (their headers, 2026-12-21:
# 9.0 drops only AVCodecContext.properties, after them).
MAJORS = ((63, 61), (62, 60))
EXIT_UNSUPPORTED = 3
# Without a framebuffer for this long, capture has failed (kmsgrab ends at once).
NO_FRAME_LIMIT_SEC = 1.0
# Longer while the screen changes to another one. A monitor unplugged and plugged in,
# four changes: a plane was lit all along, refreshes could not be waited for during
# 0.23-0.39 s (2026-12-14).
SCREEN_CHANGE_LIMIT_SEC = 5.0
# How often the screen's output is looked at for HDR turned on or off, which keeps
# the mode. gamescope tells it on its own X property 37-52 ms before (2026-12-17).
OUTPUT_CHECK_SEC = 0.05
PROGRESS_EVERY_SEC = 0.5
SURFACES = 8
# Screen keeps textures for this many framebuffers, the least recently drawn
# going first: gamescope cycles through 3 (Deck OLED, 2026-12-12), and one that
# makes new ones of the same size would otherwise pin the old ones in memory until
# the capture ends.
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
# KMS planes. The plugin is asked for the buffers again this often, and at once for
# one not known, or not on screen for BUFFER_STALE_SEC: its fb id may be another
# buffer's by now. A texture pins its buffer in memory, so one not on screen for
# BUFFER_KEPT_SEC goes: a game may make new ones as it runs (one a minute, 4.5 MB each,
# 2026-12-14). Never more than PLANE_TEXTURES: each overlay cycles through its own.
PLANES_REFRESH_SEC = 0.5
BUFFER_STALE_SEC = 0.25
BUFFER_KEPT_SEC = 10
PLANE_TEXTURES = 24
MAX_LAYERS = 8
# How far from its place in the video a new frame may be, in frames (Pacer).
EARLY, LATE = 0.6, 0.6

# What libplacebo does before the plugin's shader runs (HDR_INPUT_FILTER and
# HDR_PQ_INPUT_FILTER, then a BT.709 output): BT.2020 to BT.709 primaries in linear
# light, from gamma 2.2 (IN_GAMMA22, Deck OLED) or PQ (IN_PQ). IN_NONE: the shader
# reads the buffer as it is, and its own gamut matrix maps the primaries (Deck
# OLED's panel primaries, or a narrow display's SDR from BT.2020). Colors outside BT.709 are clipped, as libplacebo
# does there (gamut_mode=clip on both paths). IN_SCRGB: an HDR game's half floats,
# BT.709 already, linear, 1.0 for 80 nits; for a shader that takes PQ.
IN_NONE, IN_GAMMA22, IN_PQ, IN_SCRGB = 0, 1, 2, 3
# BT.709 RGB from BT.2020 RGB, D65 (main.xyz_from_rgb; tests check it).
TO_709 = ((1.6604910021084347, -0.5876411387885496, -0.07284986331988484),
          (-0.12455047452159052, 1.1328998971259598, -0.008349422604369487),
          (-0.01815076335490522, -0.10057889800800739, 1.1187296613629125))


def fourcc(name):
    return int.from_bytes(name.encode("ascii"), "little")


DRM_FORMAT_R8, DRM_FORMAT_GR88 = fourcc("R8  "), fourcc("GR88")


def log(level, text):
    print(f"[{level}] {text}", file=sys.stderr, flush=True)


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
    """GLSL to_hook(): a color of the buffer as the plugin's shader expects it, what
    libplacebo does before it on the ffmpeg path."""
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


def fragment_shaders(hook, in_mode, fitted=False):
    """(Y, UV) fragment shaders around a libplacebo hook's text. fitted: the picture
    scaled into the place given (x, y, width, height), black around it; otherwise
    it is taken pixel for pixel."""
    fetch = ("""vec2 uv = (vec2(at) + 0.5 - place.xy) / place.zw;
    if (any(lessThan(uv, vec2(0.0))) || any(greaterThan(uv, vec2(1.0)))) return vec4(0.0, 0.0, 0.0, 1.0);
    vec4 c = scaled(src, uv, 1.0 / place.zw);""" if fitted else "vec4 c = texelFetch(src, at, 0);")
    common = f"""#version 300 es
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


# ---- libavcodec: h264_vaapi on a pool of NV12 surfaces ----

# Offsets in FFmpeg 8.1's and 9.0's structures (64-bit), checked by check().
CTX_BIT_RATE, CTX_TIME_BASE, CTX_FRAMERATE, CTX_WIDTH, CTX_HEIGHT = 56, 84, 100, 112, 116
CTX_SAMPLE_ASPECT, CTX_PIX_FMT, CTX_MAX_B_FRAMES, CTX_GOP, CTX_HW_FRAMES, CTX_EXTRA_HW_FRAMES = \
    128, 136, 200, 332, 552, 572
FRAME_DATA3, FRAME_PTS = 24, 136
PACKET_DATA, PACKET_SIZE = 24, 32
BUFFER_DATA = 8  # AVBufferRef.data
DEVICE_HWCTX = 16  # AVHWDeviceContext.hwctx -> AVVAAPIDeviceContext, display first
FRAMES_POOL_SIZE, FRAMES_FORMAT, FRAMES_SW_FORMAT, FRAMES_WIDTH, FRAMES_HEIGHT = 56, 60, 64, 68, 72
# Fields an option sets, with a value to set and read back where the offset says.
OFFSET_PROBES = ((b"b", 12345678, CTX_BIT_RATE, C.c_int64), (b"g", 77, CTX_GOP, C.c_int),
                 (b"bf", 3, CTX_MAX_B_FRAMES, C.c_int), (b"extra_hw_frames", 5, CTX_EXTRA_HW_FRAMES, C.c_int))
AV_HWDEVICE_TYPE_VAAPI = 3
AVERROR_EAGAIN = -11


def at(base, offset, ctype):
    return ctype.from_address(base + offset)


class AV:
    """libavutil and libavcodec, with the functions used here typed."""

    def __init__(self):
        self.util, self.codec = open_ffmpeg()
        u, c = self.util, self.codec
        for lib, name, res, args in [
            (u, "avutil_version", C.c_uint, []), (c, "avcodec_version", C.c_uint, []),
            (u, "av_hwdevice_ctx_create", C.c_int, [C.POINTER(vp), C.c_int, C.c_char_p, vp, C.c_int]),
            (u, "av_hwframe_ctx_alloc", vp, [vp]), (u, "av_hwframe_ctx_init", C.c_int, [vp]),
            (u, "av_buffer_ref", vp, [vp]), (u, "av_buffer_unref", None, [C.POINTER(vp)]),
            (u, "av_get_pix_fmt", C.c_int, [C.c_char_p]),
            (u, "av_frame_alloc", vp, []), (u, "av_frame_free", None, [C.POINTER(vp)]),
            (u, "av_hwframe_get_buffer", C.c_int, [vp, vp, C.c_int]),
            (u, "av_opt_set", C.c_int, [vp, C.c_char_p, C.c_char_p, C.c_int]),
            (u, "av_opt_set_int", C.c_int, [vp, C.c_char_p, C.c_int64, C.c_int]),
            (u, "av_strerror", C.c_int, [C.c_int, C.c_char_p, C.c_size_t]),
            (u, "av_log_set_level", None, [C.c_int]),
            (c, "avcodec_find_encoder_by_name", vp, [C.c_char_p]),
            (c, "avcodec_alloc_context3", vp, [vp]), (c, "avcodec_free_context", None, [C.POINTER(vp)]),
            (c, "avcodec_open2", C.c_int, [vp, vp, vp]),
            (c, "avcodec_send_frame", C.c_int, [vp, vp]), (c, "avcodec_receive_packet", C.c_int, [vp, vp]),
            (c, "av_packet_alloc", vp, []), (c, "av_packet_unref", None, [vp]),
        ]:
            function = getattr(lib, name)
            function.restype, function.argtypes = res, args
        u.av_log_set_level(16)  # AV_LOG_ERROR

    def majors(self):
        return self.codec.avcodec_version() >> 16, self.util.avutil_version() >> 16

    def check(self, result, what):
        if result < 0:
            text = C.create_string_buffer(256)
            self.util.av_strerror(result, text, 256)
            raise RuntimeError(f"{what}: {text.value.decode('utf-8', 'replace')}")
        return result


def open_ffmpeg():
    """libavutil and libavcodec of the first of MAJORS installed, else OSError."""
    errors = []
    for codec, util in MAJORS:
        try:
            return C.CDLL(f"libavutil.so.{util}"), C.CDLL(f"libavcodec.so.{codec}")
        except OSError as error:
            errors.append(str(error))
    raise OSError("; ".join(errors))


def check():
    """"" when this FFmpeg is one whose layout is known here, else why not."""
    try:
        av = AV()
    except OSError as error:
        known = ", ".join(str(codec) for codec, _ in MAJORS)
        return f"no FFmpeg libraries of libavcodec {known} ({error})"
    if av.majors() not in MAJORS:
        return "FFmpeg is libavcodec %d, libavutil %d" % av.majors()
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


class Encoder:
    """h264_vaapi on surfaces that GLES draws into, writing H.264 to out (a file)."""

    def __init__(self, gles, width, height, fps, kbps, out, node=RENDER_NODE):
        self.gles, self.width, self.height, self.out = gles, width, height, out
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
        vaapi, nv12 = u.av_get_pix_fmt(b"vaapi"), u.av_get_pix_fmt(b"nv12")
        at(fc, FRAMES_POOL_SIZE, C.c_int).value = SURFACES
        at(fc, FRAMES_FORMAT, C.c_int).value = vaapi
        at(fc, FRAMES_SW_FORMAT, C.c_int).value = nv12
        at(fc, FRAMES_WIDTH, C.c_int).value = width
        at(fc, FRAMES_HEIGHT, C.c_int).value = height
        av.check(u.av_hwframe_ctx_init(frames), "VAAPI surfaces")
        codec = c.avcodec_find_encoder_by_name(b"h264_vaapi")
        if not codec:
            raise RuntimeError("FFmpeg has no h264_vaapi")
        ctx = vp(c.avcodec_alloc_context3(codec))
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
        for name, value in ((b"b", kbps * 1000), (b"maxrate", kbps * 1500), (b"bufsize", kbps * 2000),
                            (b"g", fps * 2), (b"bf", 0)):
            av.check(u.av_opt_set_int(ctx, name, value, 0), name.decode())
        for name, value in ((b"rc_mode", b"VBR"), (b"color_primaries", b"bt709"), (b"color_trc", b"bt709"),
                            (b"colorspace", b"bt709"), (b"color_range", b"tv")):
            av.check(u.av_opt_set(ctx, name, value, 1), name.decode())
        av.check(c.avcodec_open2(ctx, codec, None), "h264_vaapi")
        self.packet = c.av_packet_alloc()
        self.targets = {}
        self.frames_sent = 0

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
                        ((DRM_FORMAT_R8, self.width, self.height),
                         (DRM_FORMAT_GR88, (self.width + 1) // 2, (self.height + 1) // 2))):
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

    def encode(self, draw):
        """One frame: draw(target) fills a surface, which is then encoded."""
        self.send(self.prepare(draw))

    def prepare(self, draw):
        """A surface filled by draw(target), for send() or discard()."""
        u = self.av.util
        frame = vp(u.av_frame_alloc())
        try:
            self.av.check(u.av_hwframe_get_buffer(self.frames, frame, 0), "VAAPI surface")
            draw(self.target(at(frame.value, FRAME_DATA3, vp).value))
        except BaseException:
            self.discard(frame)
            raise
        return frame

    def discard(self, frame):
        self.av.util.av_frame_free(C.byref(frame))

    def send(self, frame):
        try:
            at(frame.value, FRAME_PTS, C.c_int64).value = self.frames_sent
            self.av.check(self.av.codec.avcodec_send_frame(self.context, frame), "encoding")
            self.frames_sent += 1
        finally:
            self.discard(frame)
        self.drain()

    def drain(self):
        c = self.av.codec
        while True:
            result = c.avcodec_receive_packet(self.context, self.packet)
            if result == AVERROR_EAGAIN or result < 0:
                if result not in (AVERROR_EAGAIN, -541478725):  # AVERROR_EOF
                    self.av.check(result, "encoding")
                return
            data = C.string_at(at(self.packet, PACKET_DATA, vp).value, at(self.packet, PACKET_SIZE, C.c_int).value)
            c.av_packet_unref(self.packet)
            view = memoryview(data)
            while view:
                view = view[os.write(self.out, view):]

    def finish(self):
        if not self.frames_sent:
            return  # h264_vaapi crashes when flushed without a frame (FFmpeg 8.1 and 9.0)
        self.av.codec.avcodec_send_frame(self.context, None)
        self.drain()


# ---- The framebuffers, from the plugin ----

class Screen:
    """Framebuffers asked for on a socket, each made a texture once (by fb id and
    the DMA-BUF's inode, as gamescope cycles through a few), up to TEXTURES."""

    def __init__(self, gles, sock):
        self.gles, self.sock = gles, sock
        self.textures = {}
        self.format = None

    def grab(self):
        """The framebuffer's texture, or None if there is none now."""
        self.sock.send(FRAME_REQUEST)
        message, fds, _, _ = socket.recv_fds(self.sock, FRAME_REPLY.size, MAX_PLANES)
        try:
            if not message:
                raise RuntimeError("the plugin closed the screen socket")
            reply = FRAME_REPLY.unpack(message)
            ok, fb_id, width, height, format_, modifier, planes = reply[:7]
            if not ok or len(fds) != planes or not planes:
                return None
            shape = (width, height, format_, modifier)
            if self.format is None:
                self.format = shape
            elif shape != self.format:
                # As kmsgrab: "framebuffer format changed" ends the capture.
                raise RuntimeError("the screen's framebuffer format changed")
            key = (fb_id, os.fstat(fds[0]).st_ino)
            texture = self.textures.pop(key, None)
            if texture is None:
                image = self.gles.image(fds, format_, width, height, reply[7:7 + planes], reply[11:11 + planes],
                                        modifier)
                texture = self.gles.texture(image)
                self.gles.destroy_image(self.gles.display, image)
                while len(self.textures) >= TEXTURES:
                    # The dict keeps the order they were last drawn in.
                    self.gles.delete_texture(self.textures.pop(next(iter(self.textures))))
            self.textures[key] = texture
            return texture
        finally:
            for fd in fds:
                os.close(fd)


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
        game = next((p for p in self.planes if p in self.primaries and all(self.shown(p))), None)
        if game is None:
            return False
        self.crtc = self.shown(game)[1]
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


BLENDS = {"Pre-multiplied": 0.0, "Coverage": 1.0, "None": 2.0}  # how.y


class Compositor:
    def __init__(self, gles, hooks=None):
        """hooks: {Place.kind of the bottom layer: (the plugin's shader, its in_mode)}.
        A kind without one is drawn as it is; scRGB gets the shader for HDR10."""
        self.gles, self.programs = gles, {}
        gl = gles.gl
        gl.glUniform4f.argtypes = [C.c_int] + [C.c_float] * 4
        gl.glUniform2f.argtypes = [C.c_int] + [C.c_float] * 2
        self.use(hooks or {})

    def use(self, hooks):
        """These hooks from here on, in place of any before."""
        for program, _ in (made for programs in self.programs.values() for made in programs):
            self.gles.gl.glDeleteProgram(program)
        self.last = {}
        hooks = dict(hooks)
        if GAME_HDR in hooks:
            hooks[GAME_SCRGB] = hooks[GAME_HDR][0], IN_SCRGB
        # All made now: a game turning HDR must not wait for them.
        self.programs = {kind: [self.program(text) for text in layer_shaders(*hook)]
                         for kind, hook in {SDR: (), **hooks}.items()}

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
    plugin, each made a texture once (as Screen does) and then found by the fb id a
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
        self.known = {}     # fb id -> [texture or None, shape, when it was last on screen]
        self.places = {}    # plane -> Place
        self.showed = {}    # plane -> fb id, at the last look
        self.asked = float("-inf")
        self.output_checked = float("-inf")
        self.forced = ""    # why composition was asked for, once it was
        self.composited = False  # as last said to the plugin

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
            if known is None or now - known[2] > BUFFER_STALE_SEC:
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
            for i in range(count):
                reply = PLANE_REPLY.unpack_from(message, PLANES_COUNT.size + i * PLANE_REPLY.size)
                plane, crtc, fb_id = reply[:3]
                buffer, own, rest = reply[3:], rest[:reply[7]], rest[reply[7]:]
                place = self.display.place(plane) if crtc == self.display.crtc else None
                if place is None:
                    continue
                lit[plane], self.places[plane] = fb_id, place
                if not place.skip:
                    self.known[fb_id] = [self.texture(fb_id, buffer, own), buffer[:4], now]
                if place.primary:
                    # By the buffer it was read with, which may be newer than the
                    # plugin's: one shown as HDR begins or ends is never taken for
                    # the other kind.
                    self.kinds[place.fb] = kind = self.kind(place, buffer[2])
                    self.kinds.setdefault(fb_id, kind)
            self.asked = now
            composited = any(place.composited for place in self.places.values())
            if composited != self.composited:
                self.composited = composited
                self.sock.send(COMPOSITED if composited else APART)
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


def record_planes(display, planes, compositor, encoder, fps, stop):
    """The screen's planes as H.264 from encoder until stop has something in it. Each
    new picture of the game is read at the refresh that shows it, before the game
    gets the buffer back, and waits as a drawn surface for its frame (Pacer). What
    moves over a still game is read again for every frame."""
    def read():
        picture = planes.picture(time.monotonic())
        return picture and (encoder.prepare(lambda target: compositor.draw(picture[0], target)), picture[1])

    first = read()
    if first is None:
        # The plugin starts again on the composited screen either way; the log says why.
        if planes.forced:
            raise RuntimeError(f"the screen's first picture cannot be read: {planes.forced}")
        raise RuntimeError("nothing on the screen")
    held, shown = first
    try:
        display.wait()
        pacer, progress, rate = Pacer(fps, time.monotonic()), Progress(), Rate(fps)
        log("info", f"Input #0, zerocopy: start: {time.time():.6f}")
        last, seen_at = shown, pacer.start
        while not stop:
            now = time.monotonic()
            game = planes.game()
            if game and game != last:
                last = game
                rate.note(now)
            if game and game != shown and not (rate.above() and (now - pacer.start) * fps < pacer.frames - EARLY):
                newer = read()
                if newer is not None:
                    if held is not None:
                        encoder.discard(held)
                    held, shown = newer
                    pacer.new, seen_at = True, now
            for left in range(pacer.due(now), 0, -1):
                if held is None:
                    again = read()
                    if again is None:
                        pacer.frames -= left  # made up for once there is a picture
                        if (now - seen_at > NO_FRAME_LIMIT_SEC
                                and now - planes.changed > SCREEN_CHANGE_LIMIT_SEC):
                            raise RuntimeError("the screen has had no picture for a second")
                        break
                    held, shown = again
                    seen_at = now
                frame, held = held, None
                encoder.send(frame)
                progress.frame(encoder.frames_sent, now)
            try:
                display.wait()
            except OSError:  # a signal, or the display between two modes
                planes.asked = float("-inf")  # the screen may be another one
                time.sleep(0.005)
    finally:
        if held is not None:
            encoder.discard(held)
    encoder.finish()
    print(f"frame={encoder.frames_sent}\nprogress=end", file=sys.stderr, flush=True)


# ---- gamescope's PipeWire stream ----

def buffer_fits(size, width, height, offset, pitch):
    """Whether a linear 32-bit buffer of size bytes is width x height: each row
    padded to the next 256 bytes at most, as GPUs align them, and all rows there."""
    row = width * 4
    return row <= pitch < row + 256 and offset + pitch * (height - 1) + row <= size


class Stream:
    """The stream's frames as textures, through GStreamer. Each frame is held
    until the next is taken: gamescope may draw into its buffer again after."""

    def __init__(self, gles):
        self.gles, self.textures, self.held = gles, {}, None
        self.misfits = 0  # frames in a row that did not fit their buffers
        try:
            import gi
            for name in ("Gst", "GstApp", "GstAllocators", "GstVideo"):
                gi.require_version(name, "1.0")
            # GstApp gives the sink its methods.
            from gi.repository import GLib, Gst, GstAllocators, GstApp, GstVideo  # noqa: F401
        except (ImportError, ValueError) as error:
            raise RuntimeError(f"no GStreamer for Python: {error}") from error
        self.gst, self.allocators, self.video = Gst, GstAllocators, GstVideo
        Gst.init(None)
        try:
            self.pipe = Gst.parse_launch(
                "pipewiresrc target-object=gamescope ! video/x-raw(memory:DMABuf),format=DMA_DRM,drm-format=XR24 "
                "! appsink name=sink sync=false max-buffers=2 drop=true")
        except GLib.Error as error:
            raise RuntimeError(f"GStreamer: {error.message}") from error
        self.sink, self.bus = self.pipe.get_by_name("sink"), self.pipe.get_bus()
        self.pipe.set_state(Gst.State.PLAYING)

    def pull(self, timeout):
        """The newest frame as (texture, (width, height)), or None if none comes in
        timeout seconds."""
        until = time.monotonic() + timeout
        while True:
            sample = self.sample(until - time.monotonic())
            if sample is None:
                return None
            picture = self.picture(sample)
            if picture is not None:
                self.misfits = 0
                return picture
            self.misfits += 1
            if self.misfits > MISFIT_LIMIT:
                raise RuntimeError("the PipeWire stream's size is not its buffers'")

    def sample(self, timeout):
        sample = self.sink.try_pull_sample(int(max(timeout, 0) * 1e9))
        if sample is None:
            message = self.bus.pop_filtered(self.gst.MessageType.ERROR | self.gst.MessageType.EOS)
            if message is not None:
                raise RuntimeError("the PipeWire stream ended" if message.type == self.gst.MessageType.EOS
                                   else f"PipeWire: {message.parse_error()[0].message}")
        return sample

    def picture(self, sample):
        """The frame as pull returns it, or None when its buffer has another size."""
        buffer = sample.get_buffer()
        meta = self.video.buffer_get_video_meta(buffer)
        memory = buffer.peek_memory(0)
        if meta is None or not self.allocators.is_dmabuf_memory(memory):
            raise RuntimeError("the PipeWire stream is not in DMA-BUFs")
        fd = self.allocators.dmabuf_memory_get_fd(memory)
        if not buffer_fits(os.lseek(fd, 0, os.SEEK_END), meta.width, meta.height, meta.offset[0], meta.stride[0]):
            return None
        key = (os.fstat(fd).st_ino, meta.width, meta.height)
        texture = self.textures.pop(key, None)
        if texture is None:
            # XR24, linear (modifier 0): all that gamescope offers.
            image = self.gles.image([fd], fourcc("XR24"), meta.width, meta.height, [meta.offset[0]],
                                    [meta.stride[0]], 0)
            texture = self.gles.texture(image)
            self.gles.destroy_image(self.gles.display, image)
            while len(self.textures) >= TEXTURES:
                self.gles.delete_texture(self.textures.pop(next(iter(self.textures))))
        self.textures[key] = texture
        self.held = sample
        return texture, (meta.width, meta.height)

    def close(self):
        self.held = None
        self.pipe.set_state(self.gst.State.NULL)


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
        gl, texture = self.gles.gl, C.c_uint()
        gl.glGenTextures(1, C.byref(texture))
        gl.glBindTexture(GL_TEXTURE_2D, texture)
        gl.glTexImage2D(GL_TEXTURE_2D, 0, 0x8058, width, height, 0, 0x1908, 0x1401, pixels)  # RGBA8
        for name in (0x2802, 0x2803):  # wrap: clamp to edge
            gl.glTexParameteri(GL_TEXTURE_2D, name, 0x812F)
        return texture.value, (width, height)

    def close(self):
        if self.asked:
            self.asked.kill()
            self.asked.wait()
        shutil.rmtree(self.folder, ignore_errors=True)


def first_picture(stream, screenshot, stop):
    """The stream's first frame, or a screenshot when it sends none, whichever is
    there first; None when stopped before. Without either, it goes on waiting."""
    picture = stream.pull(FIRST_FRAME_SEC)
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
            print(f"frame={count}\nprogress=continue", file=sys.stderr, flush=True)
            self.reported = now


def record_stream(gles, stream, args, out, stop, screenshot=None):
    """gamescope's stream (Stream) as H.264 to out until stop has something in it."""
    converter = Converter(gles, "", IN_NONE)
    encoder = Encoder(gles, *args.pipewire, args.fps, args.kbps, out, args.render_node)
    picture = first_picture(stream, screenshot or (lambda: Screenshot(gles)), stop)
    if picture is not None:
        log("info", f"zerocopy: PipeWire {picture[1][0]}x{picture[1][1]}, recorded at "
            f"{args.pipewire[0]}x{args.pipewire[1]}")
        pacer, progress = Pacer(args.fps, time.monotonic()), Progress()
        # 0 s of the video, which the sound is lined up with.
        log("info", f"Input #0, zerocopy: start: {time.time():.6f}")
        while not stop:
            # Not longer, for stop: a signal does not end GStreamer's wait.
            newer = stream.pull(min(pacer.wait(time.monotonic()), 0.1))
            if newer is not None:
                picture, pacer.new = newer, True
            now = time.monotonic()
            for _ in range(pacer.due(now)):
                encoder.encode(lambda target: converter.draw(picture[0], target, picture[1]))
                progress.frame(encoder.frames_sent, now)
    encoder.finish()
    print(f"frame={encoder.frames_sent}\nprogress=end", file=sys.stderr, flush=True)


def stop_signals():
    """A list that SIGINT and SIGTERM put something in."""
    stop = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.append(True))
    return stop


def run_pipewire(args):
    stop = stop_signals()
    gles = Gles(args.render_node)
    stream = Stream(gles)
    try:
        record_stream(gles, stream, args, sys.stdout.fileno(), stop)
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


def run_planes(args):
    stop = stop_signals()
    hooks = {HOOK_KINDS[kind]: (read_hook(int(fd)), int(in_mode)) for kind, fd, in_mode in args.hook}
    display = Display(args.planes)
    try:
        gles = Gles(args.render_node)
        compositor = Compositor(gles, hooks)
        planes = Planes(gles, socket.socket(fileno=args.socket_fd), display, hdr=args.hdr, use=compositor.use,
                        frame=args.size)
        encoder = Encoder(gles, *planes.frame, args.fps, args.kbps, sys.stdout.fileno(), args.render_node)
        record_planes(display, planes, compositor, encoder, args.fps, stop)
    finally:
        display.close()


def run(args):
    stop = stop_signals()
    hook = read_hook(args.shader_fd)
    sock = socket.socket(fileno=args.socket_fd)
    gles = Gles(args.render_node)
    screen = Screen(gles, sock)
    source = screen.grab()
    if source is None:
        raise RuntimeError("the screen has no framebuffer")
    width, height = screen.format[:2]
    converter = Converter(gles, hook, args.in_mode)
    encoder = Encoder(gles, *(args.size or (width, height)), args.fps, args.kbps, sys.stdout.fileno(),
                      args.render_node)
    log("info", f"zerocopy: {width}x{height} "
        f"{screen.format[2].to_bytes(4, 'little').decode('ascii', 'replace')} modifier {screen.format[3]:#x}")
    started = time.monotonic()
    log("info", f"Input #0, zerocopy: start: {time.time():.6f}")
    last_seen = started
    progress = Progress()
    frame = 0
    while not stop:
        due = started + frame / args.fps
        wait = due - time.monotonic()
        if wait > 0:
            time.sleep(wait)
            if stop:
                break
        grabbed = screen.grab()
        now = time.monotonic()
        if grabbed is not None:
            source, last_seen = grabbed, now
        elif now - last_seen > NO_FRAME_LIMIT_SEC:
            raise RuntimeError("the screen has had no framebuffer for a second")
        # Behind time, frames come one after another until it is caught up: the
        # rate stays constant, as fps=<fps> keeps it on the ffmpeg path.
        encoder.encode(lambda target: converter.draw(source, target, (width, height)))
        frame += 1
        progress.frame(frame, now)
    encoder.finish()
    print(f"frame={frame}\nprogress=end", file=sys.stderr, flush=True)


def frame_size(text):
    width, height = map(int, text.split("x"))
    if width < 16 or height < 16:
        raise ValueError(text)
    return width, height


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--socket-fd", type=int)
    parser.add_argument("--planes", metavar="CARD")
    parser.add_argument("--pipewire", type=frame_size, metavar="WxH")
    parser.add_argument("--size", type=frame_size, metavar="WxH", help="of the video; the screen's without it")
    parser.add_argument("--shader-fd", type=int)
    parser.add_argument("--in-mode", type=int, choices=(IN_NONE, IN_GAMMA22, IN_PQ), default=IN_NONE)
    parser.add_argument("--hook", nargs=3, action="append", default=[], metavar=("KIND", "FD", "IN_MODE"),
                        help="with --planes: the shader for a kind of picture (HOOK_KINDS), and its input")
    parser.add_argument("--hdr", action="store_true", help="with --planes: the game is HDR now")
    parser.add_argument("--kbps", type=int, default=12000)
    parser.add_argument("--fps", type=int, default=60)
    parser.add_argument("--render-node", default=RENDER_NODE)
    args = parser.parse_args()
    reason = check()
    if reason:
        log("error", f"zerocopy: {reason}")
        sys.exit(EXIT_UNSUPPORTED)
    if args.check:
        return
    if args.socket_fd is None and args.pipewire is None:
        parser.error("--socket-fd or --pipewire is needed")
    try:
        (run_pipewire if args.pipewire else run_planes if args.planes else run)(args)
    except (RuntimeError, OSError) as error:
        log("error", f"zerocopy: {error}")
        sys.exit(1)


if __name__ == "__main__":
    main()
