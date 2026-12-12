#version 330
in vec3 p, n;
in vec4 t;
in vec2 uv;
uniform vec3 toward_camera, light_dir;
uniform sampler2D base_color, normal_map, light_map, material_map;
uniform bool textured, has_normal_map, has_light_map, has_material_map, character;
uniform float alpha_cutoff;
uniform bool lens;
out vec4 color;

vec3 unit_or(vec3 v, vec3 fallback) {
    float len2 = dot(v, v);
    return len2 > 1e-12 ? v * inversesqrt(len2) : fallback;
}
vec3 encoded(vec3 v) {
    v = max(v, vec3(0.0));
    return mix(12.92 * v, 1.055 * pow(v, vec3(1.0 / 2.4)) - 0.055,
               greaterThan(v, vec3(0.0031308)));
}
void main() {
    vec4 base = textured ? texture(base_color, uv) : vec4(0.095, 0.355, 0.674, 1.0);
    vec3 dx = dFdx(p), dy = dFdy(p);
    vec2 ux = dFdx(uv), uy = dFdy(uv);
    vec3 N = unit_or(n, unit_or(cross(dx, dy), toward_camera));
    vec4 detail = has_normal_map ? texture(normal_map, uv) : vec4(0.5, 0.5, 0.5, 1.0);
    vec3 light_data = has_light_map ? texture(light_map, uv).rgb : vec3(0.5, 0.0, 0.0);
    vec3 material = has_material_map ? texture(material_map, uv).rgb : vec3(1.0, 0.0, 0.0);
    if (base.a < alpha_cutoff) discard;
    if (character && has_normal_map) {
        vec3 T = t.xyz - N * dot(t.xyz, N);
        float hand = sign(t.w);
        // Recover the tangent basis from UV derivatives for exports without tangents.
        if (dot(T,T) < 1e-10 || hand == 0.0) {
            float det = ux.x * uy.y - ux.y * uy.x;
            T = (dx * uy.y - dy * ux.y) * sign(det);
            T -= N * dot(T, N);
            hand = sign(dot(cross(N, T), (dy * ux.x - dx * uy.x) * sign(det)));
        }
        if (dot(T,T) > 1e-12 && hand != 0.0) {
            T = normalize(T);
            vec2 xy = detail.rg * 2.0 - 1.0;
            N = unit_or(T * xy.x + hand * cross(N, T) * xy.y
                       + N * sqrt(max(0.0, 1.0 - dot(xy,xy))), N);
        }
    }
    float lambert = dot(N, light_dir);
    vec3 lit;
    if (character) {
        // Approximate the material's toon bands under a single directional key.
        float region = floor(clamp(light_data.r, 0.0, 0.999) * 5.0) / 4.0;
        float threshold = mix(-0.21, 0.05, region) + (0.5 - detail.b) * 0.6;
        float band = smoothstep(threshold - 0.045, threshold + 0.045, lambert);
        // BC6H can encode values outside [0,1]. Bound the normalized controls
        // after texture filtering so outliers cannot extrapolate the highlight.
        float metal = clamp(light_data.g, 0.0, 1.0);
        float gloss = clamp(light_data.b, 0.0, 1.0);
        float shine = max(metal, clamp(material.b, 0.0, 1.0));
        vec3 H = unit_or(light_dir + toward_camera, toward_camera);
        float highlight = pow(max(dot(N, H), 0.0), mix(8.0, 100.0, gloss));
        vec3 highlight_color = mix(vec3(1.0), base.rgb, metal);
        lit = base.rgb * mix(vec3(0.56, 0.53, 0.66), vec3(1.0), band);
        lit += highlight_color * shine * smoothstep(0.36, 0.68, highlight) * band * 0.55;
    } else {
        lit = base.rgb * (0.33 + 0.67 * abs(lambert));
    }
    color = vec4(encoded(lit), lens ? base.a : 1.0);
}
