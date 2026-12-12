#!/usr/bin/env python3
"""KMS capture without copies, the user's side: the screen's framebuffer, handed
over by the plugin (root) as a read-only DMA-BUF, is drawn by OpenGL ES through
the plugin's HDR shader straight into VAAPI surfaces, which libavcodec's
h264_vaapi encodes. H.264 (Annex B) goes to stdout, at a constant frame rate.

The current KMS HDR path copies every frame through the CPU (vaapi download,
Vulkan upload for libplacebo); this one never maps a frame. There is no
compiler on SteamOS, so it is Python and ctypes:
libEGL, libGLESv2, libgbm, libva and FFmpeg's libavcodec/libavutil. FFmpeg's
structures are reached by offset, from FFmpeg 8.1 headers (libavcodec 62,
libavutil 60; FFmpeg keeps public layouts within a major version), and checked
against fields its options set (check()). Another major: exit EXIT_UNSUPPORTED,
and the plugin records the old way.

Protocol on --socket-fd (SOCK_SEQPACKET): send FRAME_REQUEST, get FRAME_REPLY with
one fd per buffer plane (SCM_RIGHTS), or ok 0 and none.

stderr speaks like the plugin's ffmpeg captures (ProcessLog): "[info] ... start:
<real time>" for the first frame, "frame=N" as frames are encoded, "[error] ..."
on failure. SIGINT or SIGTERM ends it, after the frames so far are written.

usage: zerocopy.py --check
       zerocopy.py --socket-fd N [--shader-fd N] --in-mode {0,1,2} --kbps K [--fps F] [--render-node PATH]
"""
import argparse
import ctypes as C
import os
import signal
import socket
import struct
import sys
import time

RENDER_NODE = "/dev/dri/renderD128"
FRAME_REQUEST = b"n"
# ok, fb id, width, height, DRM fourcc, modifier, buffer planes, offsets[4],
# pitches[4], display planes with a framebuffer.
FRAME_REPLY = struct.Struct("<IIIIIQI4I4II")
MAX_PLANES = 4
AVCODEC_MAJOR, AVUTIL_MAJOR = 62, 60
EXIT_UNSUPPORTED = 3
# Without a framebuffer for this long, capture has failed (kmsgrab ends at once).
NO_FRAME_LIMIT_SEC = 1.0
PROGRESS_EVERY_SEC = 0.5
SURFACES = 8
# Screen keeps textures for this many framebuffers, the least recently drawn
# going first: gamescope cycles through 3 (Deck OLED, 2026-12-12), and one that
# makes new ones of the same size would otherwise pin the old ones in memory until
# the capture ends.
TEXTURES = 8

# What libplacebo does before the plugin's shader runs (HDR_INPUT_FILTER and
# HDR_PQ_INPUT_FILTER, then a BT.709 output): BT.2020 to BT.709 primaries in linear
# light, from gamma 2.2 (IN_GAMMA22, Deck OLED) or PQ (IN_PQ). IN_NONE: the shader
# reads the buffer as it is, and its own gamut matrix maps the primaries (Deck
# OLED's panel primaries, or a narrow display's SDR from BT.2020). Colors outside BT.709 are clipped, as libplacebo
# does there (gamut_mode=clip on both paths).
IN_NONE, IN_GAMMA22, IN_PQ = 0, 1, 2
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


def fragment_shaders(hook, in_mode):
    """(Y, UV) fragment shaders around a libplacebo hook's text."""
    common = f"""#version 300 es
precision highp float;
uniform sampler2D src;
ivec2 hook_at;
const int IN_MODE = {int(in_mode)};
const mat3 TO_709 = {mat3_glsl(TO_709)};
vec3 pq_eotf(vec3 e) {{
    vec3 p = pow(max(e, 0.0), vec3(1.0 / 78.84375));
    return pow(max(p - 0.8359375, 0.0) / (18.8515625 - 18.6875 * p), vec3(1.0 / 0.1593017578125));
}}
vec3 pq_oetf(vec3 y) {{
    vec3 p = pow(max(y, 0.0), vec3(0.1593017578125));
    return pow((0.8359375 + 18.8515625 * p) / (1.0 + 18.6875 * p), vec3(78.84375));
}}
vec4 src_color(ivec2 at) {{
    vec4 c = texelFetch(src, at, 0);
    if (IN_MODE == {IN_GAMMA22})
        c.rgb = pow(clamp(TO_709 * pow(c.rgb, vec3(2.2)), 0.0, 1.0), vec3(1.0 / 2.2));
    else if (IN_MODE == {IN_PQ})
        c.rgb = pq_oetf(clamp(TO_709 * pq_eotf(c.rgb), 0.0, 1.0));
    return c;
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


class Converter:
    def __init__(self, gles, hook, in_mode):
        self.gles = gles
        luma, chroma = fragment_shaders(hook or PASS_THROUGH, in_mode)
        self.programs = [gles.program(VERTEX, luma), gles.program(VERTEX, chroma)]
        self.samplers = [gles.gl.glGetUniformLocation(p, b"src") for p in self.programs]

    def draw(self, source, target):
        """source: a texture; target: [(framebuffer, width, height)] for Y and UV."""
        gl = self.gles.gl
        gl.glActiveTexture(0x84C0)  # TEXTURE0
        gl.glBindTexture(GL_TEXTURE_2D, source)
        for program, sampler, (framebuffer, width, height) in zip(self.programs, self.samplers, target):
            gl.glUseProgram(program)
            gl.glUniform1i(sampler, 0)
            gl.glBindFramebuffer(GL_FRAMEBUFFER, framebuffer)
            gl.glViewport(0, 0, width, height)
            gl.glDrawArrays(4, 0, 3)  # TRIANGLES
        gl.glFinish()


# ---- libavcodec: h264_vaapi on a pool of NV12 surfaces ----

# Offsets in FFmpeg 8.1's structures (64-bit), checked by check().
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
        self.util = C.CDLL(f"libavutil.so.{AVUTIL_MAJOR}")
        self.codec = C.CDLL(f"libavcodec.so.{AVCODEC_MAJOR}")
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


def check():
    """"" when this FFmpeg is one whose layout is known here, else why not."""
    try:
        av = AV()
    except OSError as error:
        return f"no FFmpeg {AVCODEC_MAJOR} libraries ({error})"
    if av.majors() != (AVCODEC_MAJOR, AVUTIL_MAJOR):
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
        u, c = self.av.util, self.av.codec
        frame = vp(u.av_frame_alloc())
        try:
            self.av.check(u.av_hwframe_get_buffer(self.frames, frame, 0), "VAAPI surface")
            draw(self.target(at(frame.value, FRAME_DATA3, vp).value))
            at(frame.value, FRAME_PTS, C.c_int64).value = self.frames_sent
            self.av.check(c.avcodec_send_frame(self.context, frame), "encoding")
            self.frames_sent += 1
        finally:
            u.av_frame_free(C.byref(frame))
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


def run(args):
    stop = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.append(True))
    hook = ""
    if args.shader_fd is not None:
        with os.fdopen(args.shader_fd, "rb") as shader:
            try:
                # The plugin's is a memfd it wrote, left at its end; a pipe cannot seek.
                shader.seek(0)
            except OSError:
                pass
            hook = shader.read().decode("utf-8")
    sock = socket.socket(fileno=args.socket_fd)
    gles = Gles(args.render_node)
    screen = Screen(gles, sock)
    source = screen.grab()
    if source is None:
        raise RuntimeError("the screen has no framebuffer")
    width, height = screen.format[:2]
    converter = Converter(gles, hook, args.in_mode)
    encoder = Encoder(gles, width, height, args.fps, args.kbps, sys.stdout.fileno(), args.render_node)
    log("info", f"zerocopy: {width}x{height} "
        f"{screen.format[2].to_bytes(4, 'little').decode('ascii', 'replace')} modifier {screen.format[3]:#x}")
    started = time.monotonic()
    log("info", f"Input #0, zerocopy: start: {time.time():.6f}")
    last_seen = started
    reported = 0.0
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
        encoder.encode(lambda target: converter.draw(source, target))
        frame += 1
        if now - reported >= PROGRESS_EVERY_SEC:
            print(f"frame={frame}\nprogress=continue", file=sys.stderr, flush=True)
            reported = now
    encoder.finish()
    print(f"frame={frame}\nprogress=end", file=sys.stderr, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--socket-fd", type=int)
    parser.add_argument("--shader-fd", type=int)
    parser.add_argument("--in-mode", type=int, choices=(IN_NONE, IN_GAMMA22, IN_PQ), default=IN_NONE)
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
    if args.socket_fd is None:
        parser.error("--socket-fd is needed")
    try:
        run(args)
    except (RuntimeError, OSError) as error:
        log("error", f"zerocopy: {error}")
        sys.exit(1)


if __name__ == "__main__":
    main()
