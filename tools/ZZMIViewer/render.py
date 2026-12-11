"""Offscreen character and diagnostic previews using an OpenGL 3.3 context."""

from contextlib import ExitStack
import ctypes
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
            if (next_image is None or isinstance(image, BPTCTexture) or isinstance(next_image, BPTCTexture)
                    or image.size != next_image.size):
                texture.release()
                del self.streamed_textures[slot]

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
                for mesh, material, cutoff in parts:
                    if not angle(cutoff, 0, 1):
                        raise ValueError('Alpha cutoff must be between zero and one.')
                    self._upload(mesh, material)
                    for slot, tex in self.samplers.items():
                        tex.use(slot)
                    for slot, name in enumerate(('textured', 'has_normal_map', 'has_light_map', 'has_material_map')):
                        self.program[name].value = slot in self.samplers
                    self.program['alpha_cutoff'].value = cutoff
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
