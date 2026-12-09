"""GPU-backed, offscreen geometry previews with neutral diagnostic lighting."""

from contextlib import ExitStack
from io import BytesIO
import math
import sys


VERTEX_SHADER = """
#version 330
in vec3 position;
in vec2 texcoord;
uniform vec3 center;
uniform float scale;
uniform vec3 right;
uniform vec3 up;
uniform vec3 toward_camera;
out vec3 surface;
out vec2 uv;
void main() {
    vec3 p = (position - center) * scale;
    surface = vec3(dot(p, right), dot(p, up), -dot(p, toward_camera));
    uv = texcoord;
    gl_Position = vec4(surface, 1.0);
}
"""

FRAGMENT_SHADER = """
#version 330
in vec3 surface;
in vec2 uv;
uniform sampler2D base_color;
uniform bool textured;
out vec4 color;
void main() {
    vec3 normal = normalize(cross(dFdx(surface), dFdy(surface)));
    float diffuse = abs(dot(normal, normalize(vec3(-0.35, 0.65, 0.68))));
    vec3 albedo = textured ? texture(base_color, uv).rgb : vec3(0.34, 0.63, 0.84);
    color = vec4(albedo * (0.33 + 0.67 * diffuse), 1.0);
}
"""


class Renderer:
    def __init__(self):
        try:
            import moderngl
            from PIL import Image
        except ImportError as error:
            raise ValueError('Install the optional viewer requirements to render a mesh.') from error

        self.gl = moderngl
        self.image = Image
        try:
            options = {'backend': 'egl'} if sys.platform.startswith('linux') else {}
            self.context = moderngl.create_standalone_context(require=330, **options)
            self.program = self.context.program(vertex_shader=VERTEX_SHADER, fragment_shader=FRAGMENT_SHADER)
        except (moderngl.Error, OSError) as error:
            raise ValueError(f'Could not start the standalone OpenGL 3.3 renderer: {error}') from error
        self.device = self.context.info['GL_RENDERER']
        self.assets = ExitStack()
        self.mesh = self.texture = self.vao = self.sampled = None

    def release_assets(self):
        self.assets.close()
        self.mesh = self.texture = self.vao = self.sampled = None

    def _upload(self, mesh, texture):
        if mesh is self.mesh and texture is self.texture:
            return
        self.release_assets()
        with ExitStack() as resources:
            vertex_buffer = self.context.buffer(mesh.positions)
            resources.callback(vertex_buffer.release)
            index_buffer = self.context.buffer(mesh.indices)
            resources.callback(index_buffer.release)
            attributes = [(vertex_buffer, '3f', 'position')]
            sampled = None
            if texture is not None:
                uv_buffer = self.context.buffer(mesh.uv)
                resources.callback(uv_buffer.release)
                attributes.append((uv_buffer, '2f', 'texcoord'))
                sampled = self.context.texture(texture.size, components=4, data=texture.tobytes())
                resources.callback(sampled.release)
            vao = self.context.vertex_array(
                self.program, attributes, index_buffer=index_buffer, index_element_size=mesh.indices.itemsize,
            )
            resources.callback(vao.release)
            self.assets = resources.pop_all()
        self.vao, self.sampled, self.mesh, self.texture = vao, sampled, mesh, texture

    def render(self, mesh, *, texture=None, size=512, yaw=20.0, pitch=12.0):
        if (type(size) is not int or not 128 <= size <= 1024 or
                type(yaw) not in {int, float} or type(pitch) not in {int, float} or
                not -360 <= yaw <= 360 or not -89 <= pitch <= 89):
            raise ValueError('Use an image size of 128–1024, yaw of −360 to 360 and pitch of −89 to 89 degrees.')
        if texture is not None and mesh.uv is None:
            raise ValueError('A base-color preview requires supported TEXCOORD0 data.')

        yaw, pitch = map(math.radians, (yaw, pitch))
        sy, cy, sp, cp = math.sin(yaw), math.cos(yaw), math.sin(pitch), math.cos(pitch)
        center = tuple((float(low) + float(high)) * 0.5 for low, high in zip(mesh.minimum, mesh.maximum))
        diagonal = math.dist(tuple(map(float, mesh.minimum)), tuple(map(float, mesh.maximum)))
        if not 1e-30 <= diagonal <= 1e30:
            raise ValueError('The indexed mesh bounds are degenerate or outside the preview scale.')
        constants = {
            'center': center, 'scale': 1.8 / diagonal,
            'right': (cy, 0.0, -sy), 'up': (-sy * sp, cp, -cy * sp), 'toward_camera': (sy * cp, sp, cy * cp),
            'textured': texture is not None, 'base_color': 0,
        }

        try:
            self._upload(mesh, texture)
            if self.sampled is not None:
                self.sampled.use()
            framebuffer = self.context.simple_framebuffer((size, size), components=3)
            try:
                framebuffer.use()
                framebuffer.clear(0.11, 0.13, 0.16)
                self.context.enable(self.gl.DEPTH_TEST)
                for name, value in constants.items():
                    self.program[name].value = value
                self.vao.render(self.gl.TRIANGLES)
                pixels = framebuffer.read(components=3, alignment=1)
            finally:
                framebuffer.release()
        except self.gl.Error as error:
            raise ValueError(f'Could not draw this mesh with OpenGL: {error}') from error
        image = self.image.frombytes('RGB', (size, size), pixels, 'raw', 'RGB', 0, -1)
        output = BytesIO()
        image.save(output, format='PNG', compress_level=1)
        return output.getvalue()
