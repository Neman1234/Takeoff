#version 440
// A small globe of daytime sky. Compile after editing, with qsb from the PySide6_Addons package:
//   qsb --glsl "100 es,120,150" --hlsl 50 --msl 12 -o orb.frag.qsb orb.frag
layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;
layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float phase;   // advances with time, faster when busy
    float level;   // how loud the voice is, 0-1
    float swirl;   // how far the clouds are wound round the centre
    float pixel;   // size of one pixel, for a smooth edge
    vec4 deep;     // sky at the top
    vec4 pale;     // sky lower down
    vec4 glow;     // light on the horizon
};

float hash(vec2 p) {
    p = fract(p * vec2(123.34, 456.21));
    p += dot(p, p + 45.32);
    return fract(p.x * p.y);
}

float noise(vec2 p) {
    vec2 i = floor(p), f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x),
               mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y);
}

float fbm(vec2 p) {
    float v = 0.0, a = 0.5;
    for (int i = 0; i < 4; i++) {
        v += a * noise(p);
        p = mat2(1.6, 1.2, -1.2, 1.6) * p + 3.1;
        a *= 0.5;
    }
    return v;
}

void main() {
    vec2 p = (qt_TexCoord0 - 0.5) * 2.0;
    float r = length(p);
    vec2 dir = r > 0.0001 ? p / r : vec2(0.0);

    // The outline breathes a little, and ripples with the voice.
    float slow = noise(dir * 1.3 + vec2(phase * 0.5, 7.0)) - 0.5;
    float fast = noise(dir * 2.6 + vec2(phase * 2.2, phase * 1.3)) - 0.5;
    float R = 0.72 + slow * 0.03 + fast * level * 0.17 + level * 0.03;

    float inside = clamp(1.0 - (r * r) / (R * R), 0.0, 1.0);
    float z = sqrt(inside);
    vec2 q = p / R;
    vec2 s = q / (0.75 + 0.55 * z);  // bulge, so the clouds sit on a ball

    float turn = swirl * (1.0 - smoothstep(0.0, 1.0, length(q))) * 2.6;
    float c = cos(turn), n = sin(turn);
    s = mat2(c, -n, n, c) * s;

    vec2 drift = vec2(phase * 0.22, phase * 0.05);
    vec2 warp = vec2(fbm(s * 1.3 + drift), fbm(s * 1.3 - drift + 5.2));
    float cloud = fbm(s * 1.5 + warp * 1.5 + drift);

    vec3 col = mix(deep.rgb, pale.rgb, smoothstep(-0.95, 0.75, q.y + (warp.x - 0.5) * 0.7));
    col = mix(col, glow.rgb, smoothstep(0.1, 0.95, q.y + (warp.y - 0.5) * 0.6) * 0.9);
    col = mix(col, vec3(1.0), smoothstep(0.40, 0.64, cloud) * 0.88);

    col = mix(col, deep.rgb, pow(1.0 - z, 3.0) * mix(0.42, 0.10, smoothstep(-0.4, 0.8, q.y)));                          // rounder at the edge
    float shine = smoothstep(0.55, 0.0, length(q - vec2(-0.34, -0.44)));
    col = mix(col, vec3(1.0), shine * 0.38);

    float body = 1.0 - smoothstep(R - pixel, R + pixel, r);
    float halo = exp(-max(r - R, 0.0) * 9.0) * (1.0 - smoothstep(0.8, 1.0, r)) * (0.26 + level * 0.3);
    float a = max(body, halo * (1.0 - body));
    vec3 rgb = mix(deep.rgb, col, body);
    fragColor = vec4(rgb * a, a) * qt_Opacity;
}
