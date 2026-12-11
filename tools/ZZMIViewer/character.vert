#version 330
in vec3 position;
in vec3 normal;
in vec4 tangent;
in vec2 texcoord;
uniform vec3 center, right, up, toward_camera;
uniform float scale;
uniform bool use_draw_matrix;
uniform bool reverse_z;
uniform vec2 aspect_scale;
uniform mat4 object_to_clip;
out vec3 p, n;
out vec4 t;
out vec2 uv;
void main() {
    p = (position - center) * scale;
    n = normal;
    t = tangent;
    uv = texcoord;
    gl_Position = vec4(vec2(dot(p, right), dot(p, up)) * aspect_scale, -dot(p, toward_camera), 1.0);
    if (use_draw_matrix) {
        vec4 clip = object_to_clip * vec4(position, 1.0);
        float depth = 2.0 * clip.z - clip.w;
        gl_Position = vec4(clip.xy, reverse_z ? -depth : depth, clip.w);
    }
}
