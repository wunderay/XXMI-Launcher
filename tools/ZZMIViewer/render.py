"""Offscreen character and diagnostic previews using an OpenGL 3.3 context."""

from contextlib import ExitStack
import ctypes
from dataclasses import dataclass
from io import BytesIO
import math
from pathlib import Path
import sys
from texture import BC6HTexture, BPTCTexture


BPTC_FORMATS = {
    95: 0x8E8F,  # GL_COMPRESSED_RGB_BPTC_UNSIGNED_FLOAT
    96: 0x8E8E,  # GL_COMPRESSED_RGB_BPTC_SIGNED_FLOAT
    98: 0x8E8C,  # GL_COMPRESSED_RGBA_BPTC_UNORM
    99: 0x8E8D,  # GL_COMPRESSED_SRGB_ALPHA_BPTC_UNORM
}


@dataclass(frozen=True)
class LayeredDiffuse:
    images: tuple
    stocking_mode: int = 0

    @property
    def size(self):
        return self.images[0].size


def native_bptc_upload(context):
    if sys.platform != 'win32' or 'GL_ARB_texture_compression_bptc' not in context.extensions:
        return None
    library = ctypes.WinDLL('opengl32')
    library.wglGetProcAddress.restype = ctypes.c_void_p
    address = library.wglGetProcAddress(b'glCompressedTexImage2D')
    if not address or address in (1, 2, 3, ctypes.c_void_p(-1).value):
        return None
    put = ctypes.WINFUNCTYPE(None, ctypes.c_uint, ctypes.c_int, ctypes.c_uint,
                             ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)(address)

    def upload(texture, image):
        texture.use(0)
        target = 0x0DE1  # GL_TEXTURE_2D
        # Keep the immutable DDS buffer alive across the calls without copying each mip.
        base = ctypes.cast(ctypes.c_char_p(image.data), ctypes.c_void_p).value
        for level, (width, height, offset, length) in enumerate(image.levels):
            put(target, level, BPTC_FORMATS[image.dxgi_format], width, height, 0, length, base + offset)
        library.glTexParameteri(target, 0x813D, len(image.levels) - 1)  # GL_TEXTURE_MAX_LEVEL
        error = library.glGetError()
        if error:
            raise ValueError(f'OpenGL rejected the BPTC mip chain (0x{error:04x}).')
    return upload


def camera_basis(yaw, pitch, axis):
    y, p = map(math.radians, (yaw, pitch))
    sy, cy, sp, cp = math.sin(y), math.cos(y), math.sin(p), math.cos(p)
    if axis == 'z':
        return (cy, sy, 0), (-sy * sp, cy * sp, cp), (sy * cp, -cy * cp, sp)
    return (cy, 0, -sy), (-sy * sp, cp, -cy * sp), (sy * cp, sp, cy * cp)


def outline_alpha(alpha, radius):
    """Dilate the silhouette using two one-dimensional maxima."""
    import numpy as np
    from PIL import Image

    source = np.asarray(alpha)
    horizontal = source.copy()
    for offset in range(1, radius + 1):
        np.maximum(horizontal[:, offset:], source[:, :-offset], out=horizontal[:, offset:])
        np.maximum(horizontal[:, :-offset], source[:, offset:], out=horizontal[:, :-offset])
    result = horizontal.copy()
    for offset in range(1, radius + 1):
        np.maximum(result[offset:], horizontal[:-offset], out=result[offset:])
        np.maximum(result[:-offset], horizontal[offset:], out=result[:-offset])
    return Image.fromarray(result)


class Renderer:
    def __init__(self):
        try:
            import moderngl
            from PIL import Image
        except ImportError as error:
            raise ValueError('Install the optional viewer requirements to render a mesh.') from error
        self.gl, self.image = moderngl, Image
        try:
            options = {'backend': 'egl'} if sys.platform.startswith('linux') else {}
            self.context = moderngl.create_standalone_context(require=330, **options)
            folder = Path(__file__).parent
            self.program = self.context.program(vertex_shader=(folder / 'character.vert').read_text(),
                                                fragment_shader=(folder / 'character.frag').read_text())
        except (moderngl.Error, OSError) as error:
            raise ValueError(f'Could not start the standalone OpenGL 3.3 renderer: {error}') from error
        self.device = self.context.info['GL_RENDERER']
        # MeshViewer uses this existing attribute to negotiate native decoding.
        self.bc7_upload = native_bptc_upload(self.context)
        self.assets = ExitStack()
        self.textures = ExitStack()
        self.retained_material_set = None
        self.retained_samplers = {}
        self.streamed_textures = {}
        self.mesh = self.material = self.vao = None
        self.layer_program = None
        self.samplers = {}
        self.upload_counts = dict(mesh_bytes=0, texture_bytes=0, textures=0,
                                  native_bc7_textures=0, native_bc6h_textures=0, reused_texture_storage=0)

    def release_assets(self):
        self.assets.close()
        self.textures.close()
        self._drop_unused_textures({})
        self.retained_material_set = None
        self.retained_samplers.clear()
        self.mesh = self.material = self.vao = None
        self.samplers = {}

    def _upload(self, mesh, material):
        if material and mesh.uv is None:
            raise ValueError('Material textures require supported TEXCOORD0 data.')
        if mesh is self.mesh and material is self.material:
            return
        if mesh is not self.mesh:
            self._upload_mesh(mesh)
        if material is not self.material:
            self._upload_material(material)

    def _upload_mesh(self, mesh):
        # The last draw was submitted. Let the driver retire its buffers before
        # allocating the incoming mesh, including when the new upload fails.
        self.assets.close()
        self.mesh = self.vao = None
        with ExitStack() as resources:
            def buffer(data):
                resource = self.context.buffer(data)
                self.upload_counts['mesh_bytes'] += data.nbytes
                resources.callback(resource.release)
                return resource
            index = buffer(mesh.indices)
            attrs = [(buffer(mesh.positions), '3f', 'position')]
            for values, layout, name in [(mesh.normals, '3f', 'normal'), (mesh.tangents, '4f', 'tangent'),
                                         (mesh.uv, '2f', 'texcoord')]:
                if values is not None:
                    attrs.append((buffer(values), layout, name))
            vao = self.context.vertex_array(self.program, attrs, index_buffer=index, index_element_size=mesh.indices.itemsize)
            resources.callback(vao.release)
            self.assets = resources.pop_all()
        self.vao, self.mesh = vao, mesh

    def _drop_unused_textures(self, wanted):
        for slot, (image, texture) in list(self.streamed_textures.items()):
            next_image = wanted.get(slot)
            if next_image is image:
                continue
            # One slot always has the same color space. Refill matching RGBA8
            # storage when changing images without allocating another mip chain.
            if (next_image is None or isinstance(image, (BPTCTexture, LayeredDiffuse))
                    or isinstance(next_image, (BPTCTexture, LayeredDiffuse))
                    or image.size != next_image.size):
                texture.release()
                del self.streamed_textures[slot]

    def _compose_layers(self, resources, diffuse):
        """Mirror Texture2D.Load(x,y) with an alpha>0 overwrite, not alpha blending.

        A smaller overlay starts at texel (0,0). Clipping its viewport matches
        the zero returned by out-of-bounds D3D11 loads.
        """
        ctx = self.context
        if self.layer_program is None:
            self.layer_program = ctx.program(vertex_shader="""#version 330
                void main() {
                    vec2 p = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0);
                    gl_Position = vec4(p, 0, 1);
                }""", fragment_shader="""#version 330
                uniform sampler2D layer;
                uniform int stocking_mode;
                out vec4 color;
                // Yanagi's fabric finish, evaluated only during the authored layer composite.
                // Coordinates use the mod's 8192 x 4096 UV layout. No extra texture reads.
                float sheen(float d, float w)
                {
                    return 1.0 - smoothstep(0.0, w, abs(d));
                }

                vec3 silkTop(vec3 c, vec2 p)
                {
                    float side = abs(p.x - 1024.0);
                    if (side < 93.0 || side > 561.0 || p.y < 248.0 || p.y > 604.0) return c;
                    // Per-panel bias drape. The embroidery and metallic clasp keep their source values.
                    float u = (side-98.0)/457.0;
                    float v = (p.y-254.0)/345.0;
                    float guard = smoothstep(0.44,0.65,c.b)*(1.0-smoothstep(0.105,0.168,abs(c.r-c.b)));
                    guard *= smoothstep(0.0,0.045,min(min(u,1.0-u),min(v,1.0-v)));
                    float d = v - 0.48 + 0.27*u - 0.115*u*(1.0-u);
                    float ridge = sheen(d,0.165)*0.087 + sheen(d,0.042)*0.036;
                    float shadow = 0.085*sheen(d-0.24,0.28) + 0.042*sheen(u-0.02,0.16);
                    float rim = sheen(d-0.445,0.042)*0.057;
                    return c + guard * ((ridge+rim)*vec3(0.82,0.94,1.0)-shadow*vec3(1.0,0.94,0.74));
                }

                vec3 silkSleeve(vec3 c, vec2 p)
                {
                    // Sleeve overlays only. Exclude the two cuff bands.
                    if (p.y < 2104.0 || p.y > 2483.0 || !((p.x > 42.0 && p.x < 610.0) || (p.x > 1486.0 && p.x < 1920.0))) return c;
                    float u = (p.x < 1024.0 ? p.x-44.0 : 2004.0-p.x)/557.0;
                    float v = (p.y-2104.0)/379.0;
                    if (!(c.g > 0.50 && abs(c.r-c.b)<0.105) && !(c.g < 0.13 && c.r > c.b && c.b > c.g)) return c;
                    float light = smoothstep(0.25,0.48,c.g);
                    float d = v - 0.375 - 0.092*u + 0.053*u*u;
                    float roll = sheen(d,0.23) + 0.85*sheen(d,0.052) - 0.77*sheen(d-0.19,0.18);
                    float threadLine = sheen(d+0.069,0.012);
                    float fleck = 1.0 - 4.0*abs(fract(p.x*0.09375 + p.y*0.25)-0.5);
                    float gain = (0.019+0.021*light)*roll + (0.008+0.018*light)*threadLine + (0.0012+0.004*light)*fleck;
                    float fade = p.x < 1024.0 ? min(p.x-42.0,610.0-p.x) : min(p.x-1486.0,1920.0-p.x);
                    return c + vec3(0.91,0.97,1.0)*gain*smoothstep(0.0,23.0,fade);
                }

                vec3 satinPanel(vec3 c, vec2 uv, bool drape, bool dark)
                {
                    float x = uv.x, y = uv.y;
                    bool front = x >= 1658.0 && x <= 2035.0 && y >= 368.0 && y <= 884.0;
                    bool back = x >= 2106.0 && x <= 2652.0 && y >= 442.0 && y <= 970.0;
                    bool veil = drape && x > 5382.0 && x < 5866.0 && y > 1102.0 && y < 2011.0;
                    bool cloth = drape ? (veil || (x > 2814.0 && x < 3586.0 && y > 2052.0 && y < 3290.0)) : (front || back);
                    bool clasp = !drape && front && ((x >= 1762.0 && x <= 1904.0 && y <= 429.0) ||
                                                    (x >= 1982.0 && y >= 664.0));
                    if (clasp && !dark) return c;
                    bool trim = !drape && dark && x < 2048.0 && (y < 1052.0 ||
                                (y > 1500.0 && y < 2000.0 && (x < 50.0 || x > 1928.0)) ||
                                (x > 576.0 && x < 668.0 && y > 2583.0 && y < 2926.0));
                    if (!cloth && !trim) return c;
                    float l = dot(c, vec3(0.2126, 0.7152, 0.0722));
                    float tint = max(c.r,max(c.g,c.b)) - min(c.r,min(c.g,c.b));
                    // Neutral blacks and the original cool blue-grey palette are distinct.
                    float weight = dark ? (1.0-smoothstep(0.045,0.112,l))*(1.0-smoothstep(0.002,0.018,tint)) :
                        smoothstep(0.004,0.015,c.b-c.r)*(1.0-smoothstep(0.10,0.17,l));
                    if (weight <= 0.0) return c;
                    float low = 0.012 + 0.016*smoothstep(0.0,0.0085,l);
                    float detail = 0.025*smoothstep(0.008,0.035,l)+0.034*smoothstep(0.025,0.097,l);
                    float base = dark ? max(l,low+detail) : l;
                    if (!cloth || clasp) {
                        // Keep the existing trim calibration outside the textile islands.
                        float tx = front ? (x-1661.0)/370.0 : (x-2112.0)/534.0;
                        float ty = front ? (y-373.0)/506.0 : (y-448.0)/516.0;
                        float t = abs(tx - 0.39 - 0.33*ty + 0.31*(ty-0.54)*(ty-0.54));
                        float oldBase = 0.012+0.017*smoothstep(0.0,0.0085,l);
                        float oldDetail = 0.024*smoothstep(0.008,0.035,l)+0.034*smoothstep(0.025,0.097,l);
                        float oldGloss = (0.006*(1.0-smoothstep(0.02,0.30,t))+0.015*(1.0-smoothstep(0.004,0.075,t)))*(0.54+0.46*smoothstep(0.0,0.018,l));
                        return c + weight*(max(l,oldBase+oldDetail+oldGloss)-l)*vec3(1.006,1.0,0.997);
                    }
                    float u = drape ? (x-3078.0)/244.0 : (front ? (x-1661.0)/370.0 : (x-2112.0)/534.0);
                    float v = drape ? (y-2060.0)/1148.0 : (front ? (y-373.0)/506.0 : (y-448.0)/516.0);
                    if (drape && x >= 3328.0) u = (3562.0-x)/228.0;
                    if (veil) { u = (x-5388.0)/472.0; v = (y-1108.0)/897.0; }
                    // Long satin reflections on the drape. A softer cross-fold on the skirt.
                    float bend = (v-0.51)*(v-0.51);
                    float d = u - 0.34 - 0.35*v + 0.46*bend;
                    float broad = sheen(d,0.35);
                    float crest = sheen(d+0.035,0.071);
                    float second = sheen(d-0.249,0.039);
                    float valley = sheen(d-0.132,0.105);
                    float fold = sheen(v-0.54 + 0.65*(u-0.47)*(u-0.47),0.048);
                    float response = smoothstep(0.0006,0.024,l);
                    float gloss = (0.010*broad+0.020*crest+0.007*second-0.008*valley) * (0.48+0.52*response);
                    if (!drape) gloss = gloss*0.74 + 0.008*fold;
                    // Tonal dobby weave and a small woven diamond border above the veil's white hem.
                    float bias = 1.0 - 4.0*abs(fract(x*0.125+y*0.21875)-0.5);
                    float pattern = 0.0;
                    if (veil) {
                        float a = abs(fract(6.0*u)-0.5)*2.0;
                        float b = abs(v-0.773)*17.0;
                        float diamond = a + b;
                        pattern = 0.013*sheen(diamond-0.99,0.17)+0.008*sheen(diamond-0.47,0.13);
                        pattern += 0.014*sheen(b-1.15,0.066) + 0.007*sheen(b-1.32,0.038);
                        gloss *= 0.8;
                    }
                    float gain = (dark ? 1.0 : 1.45)*(gloss+pattern+0.0015*bias);
                    return c + weight*((base-l)*vec3(1.006,1.0,0.997) + gain*vec3(0.94,0.99,1.075));
                }

                // Neutral black cloth. The suit reference has 8-bit diffuse midtones of
                // 46-51, edge highlights of 68-83, and nearly equal RGB channels.
                // The original texture is sampled in linear light. Only low-chroma
                // fabric on the black overlay is remapped. Preserve seams and accents.
                vec3 suitBlack(vec3 c, vec2 uv, bool drape)
                {
                    float x = uv.x, y = uv.y;
                    bool front = x >= 1658.0 && x <= 2035.0 && y >= 368.0 && y <= 884.0;
                    bool back = x >= 2106.0 && x <= 2652.0 && y >= 442.0 && y <= 970.0;
                    bool trim = x < 2048.0 && (y < 1052.0 || (y > 1500.0 && y < 2000.0 && (x < 50.0 || x > 1928.0)) ||
                                (x > 576.0 && x < 668.0 && y > 2583.0 && y < 2926.0));
                    bool veil = drape && x > 5382.0 && x < 5866.0 && y > 1102.0 && y < 2011.0;
                    bool cloth = drape ? (veil || (x > 2814.0 && x < 3586.0 && y > 2052.0 && y < 3290.0)) : (front || back || trim);
                    if (!cloth) return c;
                    float l = dot(c, vec3(0.2126, 0.7152, 0.0722));
                    float tint = max(c.r,max(c.g,c.b)) - min(c.r,min(c.g,c.b));
                    float weight = (1.0-smoothstep(0.045,0.112,l)) * (1.0-smoothstep(0.002,0.018,tint));
                    // Follow the weave direction along the two skirt islands and the trailing fabric.
                    float u = drape ? (x-3076.0)/252.0 : (front ? (x-1661.0)/370.0 : (x-2112.0)/534.0);
                    float v = drape ? (y-2060.0)/1148.0 : (front ? (y-373.0)/506.0 : (y-448.0)/516.0);
                    if (drape && x >= 3328.0) u = (3562.0-x)/228.0;
                    if (veil) { u = (x-5388.0)/472.0; v = (y-1108.0)/897.0; }
                    float fold = abs(u - 0.39 - 0.33*v + 0.31*(v-0.54)*(v-0.54));
                    float shoulder = 1.0 - smoothstep(0.02,0.30,fold);
                    float edge = 1.0 - smoothstep(0.004,0.075,fold);
                    float base = 0.012 + 0.017*smoothstep(0.0,0.0085,l);
                    float detail = 0.024*smoothstep(0.008,0.035,l) + 0.034*smoothstep(0.025,0.097,l);
                    float gloss = (0.006*shoulder + 0.015*edge)*(0.54+0.46*smoothstep(0.0,0.018,l));
                    float value = max(l,base+detail+gloss);
                    return c + weight * (value-l) * vec3(1.006,1.0,0.997);
                }

                // The black palette clips several baked cloth shadows to zero.
                // Remap the neutral folds in linear light with a subtle cool silk reflection.
                vec3 graphite(vec3 c, vec2 uv, bool drape)
                {
                    float x = uv.x, y = uv.y;
                    bool front = x >= 1658.0 && x <= 2035.0 && y >= 368.0 && y <= 884.0;
                    bool back = x >= 2106.0 && x <= 2652.0 && y >= 442.0 && y <= 970.0;
                    bool trim = x < 2048.0 && (y < 1052.0 || (y > 1500.0 && y < 2000.0 && (x < 50.0 || x > 1928.0)) ||
                                (x > 576.0 && x < 668.0 && y > 2583.0 && y < 2926.0));
                    bool veil = drape && x > 5382.0 && x < 5866.0 && y > 1102.0 && y < 2011.0;
                    bool cloth = drape ? (veil || (x > 2814.0 && x < 3586.0 && y > 2052.0 && y < 3290.0)) : (front || back || trim);
                    if (!cloth) return c;
                    float l = dot(c, vec3(0.2126, 0.7152, 0.0722));
                    float tint = max(c.r,max(c.g,c.b)) - min(c.r,min(c.g,c.b));
                    float weight = (1.0-smoothstep(0.045,0.112,l)) * (1.0-smoothstep(0.002,0.018,tint));
                    // Shape the broad satin band along the two skirt islands and the trailing fabric.
                    float u = drape ? (x-3076.0)/252.0 : (front ? (x-1661.0)/370.0 : (x-2112.0)/534.0);
                    float v = drape ? (y-2060.0)/1148.0 : (front ? (y-373.0)/506.0 : (y-448.0)/516.0);
                    if (drape && x >= 3328.0) u = (3562.0-x)/228.0;
                    if (veil) { u = (x-5388.0)/472.0; v = (y-1108.0)/897.0; }
                    float crossFold = abs(u - 0.39 - 0.33*v + 0.31*(v-0.54)*(v-0.54));
                    float band = 1.0-smoothstep(0.025,0.26,crossFold);
                    float roll = smoothstep(0.001,0.018,l);
                    float shine = smoothstep(0.010,0.043,l);
                    float gain = (0.0072 + 0.0050*roll + 0.0060*shine + band*(0.0025+0.0070*roll));
                    return c + weight * gain * vec3(0.87,0.95,1.25);
                }
                void main() {
                    ivec2 p = ivec2(gl_FragCoord.xy);
                    bool stocking = p.x < 2048 && p.y >= 3001 && p.y < 4058;
                    int mode = stocking_mode & 3;
                    if ((mode == 1 && stocking) || (mode == 2 && !stocking)) discard;
                    vec4 value = texelFetch(layer, p, 0);
                    if (value.a <= 0.0) discard;
                    if ((stocking_mode & 16) != 0 && value.a >= 1.0)
                        value.rgb = satinPanel(silkTop(value.rgb, vec2(p)), vec2(p), false, false);
                    if ((stocking_mode & 32) != 0 && value.a >= 1.0)
                        value.rgb = satinPanel(value.rgb, vec2(p), true, false);
                    if ((stocking_mode & 64) != 0 && value.a >= 1.0)
                        value.rgb = silkSleeve(value.rgb, vec2(p));
                    if ((stocking_mode & 128) != 0 && (mode == 3 ? value.a >= 1.0 : !stocking))
                        value.rgb = satinPanel(value.rgb, vec2(p), mode == 3, true);
                    else if ((stocking_mode & 128) == 0 && (stocking_mode & 4) != 0 && (mode == 3 || !stocking))
                        value.rgb = (stocking_mode & 8) != 0 ? suitBlack(value.rgb, vec2(p), mode == 3) : graphite(value.rgb, vec2(p), mode == 3);
                    color = value;
                }""")
        target = ctx.texture(diffuse.size, 4)
        resources.callback(target.release)
        previous, viewport = ctx.fbo, ctx.viewport
        try:
            with ExitStack() as stack:
                fb = ctx.framebuffer(color_attachments=[target])
                stack.callback(fb.release)
                vao = ctx.vertex_array(self.layer_program, [])
                stack.callback(vao.release)
                fb.use()
                fb.clear(1, 1, 1, 1)
                ctx.disable(self.gl.DEPTH_TEST)
                for index, image in enumerate(diffuse.images):
                    with ExitStack() as temporary:
                        mode = diffuse.stocking_mode
                        flags = mode & 48 if index == 0 else 0
                        if index and index == mode >> 6:
                            flags |= 64
                        if index == len(diffuse.images) - 1:
                            flags |= mode & 15
                            if mode & 48 and mode & 4:
                                flags |= 128
                        self.layer_program['stocking_mode'].value = flags
                        ctx.viewport = (0, 0, *map(min, diffuse.size, image.size))
                        if isinstance(image, BPTCTexture):
                            layer = ctx.texture((1, 1), 4)
                            temporary.callback(layer.release)
                            self.bc7_upload(layer, image)
                            self.upload_counts['native_bc7_textures'] += 1
                            self.upload_counts['texture_bytes'] += sum(level[3] for level in image.levels)
                        else:
                            layer = ctx.texture(image.size, 4, image.tobytes(), internal_format=0x8C43)
                            temporary.callback(layer.release)
                            self.upload_counts['texture_bytes'] += image.width * image.height * 4
                        self.upload_counts['textures'] += 1
                        layer.use(0)
                        vao.render(self.gl.TRIANGLES, vertices=3)
                target.filter = self.gl.LINEAR, self.gl.LINEAR
        finally:
            previous.use()
            ctx.viewport = viewport
            ctx.enable(self.gl.DEPTH_TEST)
        return target

    def _upload_material(self, material):
        if self.retained_material_set is not None and id(material) in self.retained_samplers:
            self.material = material
            self.samplers = self.retained_samplers[id(material)]
            return
        roles = ('base_color', 'normal_map', 'light_map', 'material_map')
        streaming = self.retained_material_set is None
        if streaming:
            self._drop_unused_textures({slot: material.get(name) for slot, name in enumerate(roles)})
            self.material, self.samplers = None, {}
        with ExitStack() as resources:
            samplers = {}
            created = {}
            for slot, name in enumerate(roles):
                image = material.get(name)
                if image is None:
                    continue
                if streaming and slot in self.streamed_textures:
                    prior, tex = self.streamed_textures[slot]
                    if prior is not image:
                        try:
                            tex.write(image.tobytes())
                            tex.build_mipmaps()
                        except Exception:
                            tex.release()
                            del self.streamed_textures[slot]
                            raise
                        self.streamed_textures[slot] = image, tex
                        self.upload_counts['texture_bytes'] += image.width * image.height * 4
                        self.upload_counts['textures'] += 1
                        self.upload_counts['reused_texture_storage'] += 1
                    samplers[slot] = tex
                    continue
                # Decode diffuse sRGB in hardware before filtering. Packed masks stay linear.
                if isinstance(image, LayeredDiffuse):
                    tex = self._compose_layers(resources, image)
                    samplers[slot] = tex
                    if streaming:
                        created[slot] = image, tex
                    continue
                if isinstance(image, BPTCTexture):
                    # Allocate a name through ModernGL, then specify every authored level.
                    tex = self.context.texture((1, 1), 4)
                    resources.callback(tex.release)
                    self.bc7_upload(tex, image)
                    counter = 'native_bc6h_textures' if isinstance(image, BC6HTexture) else 'native_bc7_textures'
                    self.upload_counts[counter] += 1
                    self.upload_counts['texture_bytes'] += sum(level[3] for level in image.levels)
                    min_filter = self.gl.LINEAR_MIPMAP_LINEAR if len(image.levels) > 1 else self.gl.LINEAR
                else:
                    internal = 0x8C43 if name == 'base_color' else 0x8058
                    tex = self.context.texture(image.size, 4, image.tobytes(), internal_format=internal)
                    resources.callback(tex.release)
                    tex.build_mipmaps()
                    self.upload_counts['texture_bytes'] += image.width * image.height * 4
                    min_filter = self.gl.LINEAR_MIPMAP_LINEAR
                tex.filter = min_filter, self.gl.LINEAR
                self.upload_counts['textures'] += 1
                samplers[slot] = tex
                if streaming:
                    created[slot] = image, tex
            if streaming:
                self.streamed_textures.update(created)
                resources.pop_all()  # Ownership transferred to streamed_textures.
            else:
                self.textures.enter_context(resources.pop_all())
                self.retained_samplers[id(material)] = samplers
        self.samplers, self.material = samplers, material

    def render(self, mesh, *, material=None, texture=None, alpha_cutoff=0, **camera):
        if material is None:
            material = {'base_color': texture} if texture is not None else {}
        return self.render_parts([(mesh, material, alpha_cutoff)], mesh.minimum, mesh.maximum, mesh.up_axis, **camera)

    def render_parts(self, parts, minimum, maximum, axis, *, size=512, yaw=20.0, pitch=12.0,
                     up_axis=None, shading='character', light_yaw=-30, light_pitch=38, outline=1,
                     object_to_clip=None, reverse_z=False, width=None, height=None, material_set=None,
                     as_image=False):
        def angle(value, low, high):
            return type(value) in (float, int) and low <= value <= high
        if (type(size) is not int or not 128 <= size <= 1024 or not angle(yaw, -360, 360)
                or not angle(pitch, -89, 89) or not angle(light_yaw, -360, 360) or not angle(light_pitch, -90, 90)
                or up_axis not in (None, 'y', 'z') or shading not in ('character', 'neutral')
                or type(outline) is not int or not 0 <= outline <= 3):
            raise ValueError('Invalid image size, camera, lighting, outline or shading setting.')
        axis = up_axis or axis
        width = size if width is None else width
        height = size if height is None else height
        if (not all(type(v) is int and 128 <= v <= 2048 for v in (width, height))
                or type(reverse_z) is not bool or (reverse_z and object_to_clip is None)):
            raise ValueError('Use dimensions of 128–2048 pixels and a draw matrix for reversed depth.')
        if object_to_clip is not None:
            if (not isinstance(object_to_clip, (list, tuple)) or len(object_to_clip) != 16
                    or not all(angle(value, -1e30, 1e30) for value in object_to_clip)):
                raise ValueError('Specify 16 finite row-major Direct3D object-to-clip matrix values.')
            # OpenGL uniforms consume columns. Input multiplies a column position on its right.
            self.program['object_to_clip'].value = tuple(object_to_clip[i * 4 + j] for j in range(4) for i in range(4))
        center = tuple((float(lo) + float(hi)) / 2 for lo, hi in zip(minimum, maximum))
        diagonal = math.dist(minimum, maximum)
        if not 1e-30 <= diagonal <= 1e30:
            raise ValueError('The indexed mesh bounds are degenerate or outside the preview scale.')
        right, up, toward = camera_basis(yaw, pitch, axis)
        constants = dict(center=center, scale=1.86 / diagonal, right=right, up=up, toward_camera=toward,
                         light_dir=camera_basis(light_yaw, light_pitch, axis)[2], character=shading == 'character',
                         base_color=0, normal_map=1, light_map=2, material_map=3,
                         use_draw_matrix=object_to_clip is not None, reverse_z=reverse_z,
                         aspect_scale=(min(width, height) / width, min(width, height) / height))
        frame_size = (width * 2, height * 2)
        if self.retained_material_set is not material_set:
            self.textures.close()
            self._drop_unused_textures({})
            self.retained_samplers.clear()
            self.retained_material_set = material_set
            self.material, self.samplers = None, {}
        try:
            with ExitStack() as frame:
                target = self.context.simple_framebuffer(frame_size, components=4)
                frame.callback(target.release)
                target.use()
                target.clear(0, 0, 0, 0)
                self.context.enable_only(self.gl.DEPTH_TEST)
                for name, value in constants.items():
                    self.program[name].value = value
                def ordered():
                    # Keep streaming opaque draws. Delay the glass until
                    # after the eyes and face have populated the depth buffer.
                    lenses = []
                    for item in parts:
                        if getattr((item[1] or {}).get('base_color'), 'info', {}).get('zzmi_lens'):
                            lenses.append((*item, True))
                        else:
                            yield (*item, False)
                    yield from lenses

                for mesh, material, cutoff, lens in ordered():
                    if not angle(cutoff, 0, 1):
                        raise ValueError('Alpha cutoff must be between zero and one.')
                    self._upload(mesh, material)
                    for slot, tex in self.samplers.items():
                        tex.use(slot)
                    for slot, name in enumerate(('textured', 'has_normal_map', 'has_light_map', 'has_material_map')):
                        self.program[name].value = slot in self.samplers
                    self.program['alpha_cutoff'].value = cutoff
                    self.program['lens'].value = lens
                    if lens:
                        self.context.enable(self.gl.BLEND)
                        self.context.blend_func = (self.gl.SRC_ALPHA, self.gl.ONE_MINUS_SRC_ALPHA,
                                                   self.gl.ONE, self.gl.ONE_MINUS_SRC_ALPHA)
                    self.vao.render(self.gl.TRIANGLES)
                pixels = target.read(components=4, alignment=1)
        except self.gl.Error as error:
            raise ValueError(f'Could not draw this mesh with OpenGL: {error}') from error
        foreground = self.image.frombytes('RGBA', frame_size, pixels, 'raw', 'RGBA', 0, -1)
        canvas = self.image.new('RGB', foreground.size, (28, 33, 41))
        alpha = foreground.getchannel('A')
        if shading == 'character' and outline:
            canvas.paste((33, 25, 39), (0, 0, *frame_size), outline_alpha(alpha, 2 * outline))
        canvas.paste(foreground, mask=alpha)
        image = canvas.resize((width, height), self.image.Resampling.LANCZOS)
        if as_image:
            return image
        output = BytesIO()
        image.save(output, 'PNG', compress_level=1)
        return output.getvalue()
