// L2 Liquid Glass floating panel shader (G2 continuous-curvature squircle clip,
// blurred backdrop edge refraction, dark-mode vibrancy boost, and sharp-core/halo
// directional Fresnel rim lighting).
// Adapted from CNDY1390/liquid-glass-surfaces (src/glass/renderer.js, Apache-2.0)
// and Kyant0/Shapes (Apache-2.0) for Qt 6 RHI / ShaderEffect.
#version 440

layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float uRadius;
    float uRimStrength;
    float uDark;
    float uHighlighted;
    float uElevated;
    float uLensH;
    float uLensA;
    float uVibrancy;
    vec2 uSize;
    vec2 uLight;
    vec4 uTint;
    vec4 uAccent;
};

layout(binding = 1) uniform sampler2D source;

float sdG2Box(vec2 p, vec2 b, float r, out vec2 outGrad) {
    vec2 s = vec2(p.x < 0.0 ? -1.0 : 1.0, p.y < 0.0 ? -1.0 : 1.0);
    float minHalf = max(min(b.x, b.y), 1.0);
    float cr = clamp(r, 1.0, minHalf);
    float pillRatio = clamp(cr / minHalf, 0.0, 1.0);
    float squircleBlend = 1.0 - smoothstep(0.68, 0.96, pillRatio);
    float k = mix(2.0, 2.72, squircleBlend);
    float re = min(cr * mix(1.0, 1.302, squircleBlend), minHalf);

    vec2 q = abs(p) - (b - vec2(re));
    if (q.x > 0.0 && q.y > 0.0) {
        vec2 c = max(q, vec2(1e-4));
        float cxk = pow(c.x, k);
        float cyk = pow(c.y, k);
        float lp = pow(cxk + cyk, 1.0 / k);
        vec2 ratio = c / max(lp, 1e-4);
        vec2 gRaw = vec2(pow(ratio.x, k - 1.0), pow(ratio.y, k - 1.0));
        float gLen = max(length(gRaw), 1e-4);
        outGrad = (gRaw / gLen) * s;
        return (lp - re) / gLen;
    }
    outGrad = (q.x > q.y ? vec2(1.0, 0.0) : vec2(0.0, 1.0)) * s;
    return max(q.x, q.y) - re;
}

float circleMap(float x) {
    float c = clamp(x, 0.0, 1.0);
    return 1.0 - sqrt(max(0.0, 1.0 - c * c));
}

vec2 lensOffset(float depth, vec2 grad, float H, float A) {
    if (H <= 0.001 || A <= 0.001 || depth <= 0.0 || depth >= H) {
        return vec2(0.0);
    }
    float t = 1.0 - depth / H;
    return -grad * (circleMap(t) * A);
}

vec3 vibrancy(vec3 c, float s) {
    float l = dot(c, vec3(0.2126, 0.7152, 0.0722));
    return clamp(mix(vec3(l), c, s), 0.0, 1.0);
}

float highlightBand(float depth, float coreWidth, float haloBlur) {
    float core = 1.0 - smoothstep(coreWidth, coreWidth + 0.85, depth);
    float d = max(0.0, depth - coreWidth);
    float halo = exp(-0.5 * (d / haloBlur) * (d / haloBlur)) * 0.42;
    return max(core, halo);
}

void main() {
    vec2 safeSize = max(uSize, vec2(2.0));
    vec2 px = qt_TexCoord0 * safeSize;
    vec2 halfSize = safeSize * 0.5;
    vec2 local = px - halfSize;
    float radius = clamp(uRadius, 1.0, min(halfSize.x, halfSize.y));

    vec2 grad;
    float sd = sdG2Box(local, halfSize - vec2(0.5), radius, grad);
    float coverage = 1.0 - smoothstep(-0.6, 0.6, sd);
    if (coverage <= 0.001) {
        fragColor = vec4(0.0);
        return;
    }

    float depth = max(0.0, -sd);

    // Subtle inward glass-edge refraction on the blurred backdrop sample.
    vec2 offPx = lensOffset(depth, grad, uLensH, uLensA);
    vec2 sampleUv = clamp((px + offPx) / safeSize, vec2(0.002), vec2(0.998));
    vec4 envSample = texture(source, sampleUv);
    vec3 envRgb = envSample.rgb / max(envSample.a, 0.001);
    vec3 fallbackBg = uDark > 0.5 ? vec3(0.055, 0.063, 0.082) : vec3(0.96, 0.965, 0.98);
    envRgb = mix(fallbackBg, clamp(envRgb, 0.0, 1.0), clamp(envSample.a, 0.0, 1.0));

    // Vibrancy lift keeps dark-mode glass luminous and rich rather than muddy gray.
    envRgb = vibrancy(envRgb, max(1.0, uVibrancy));

    // Blend panel tint (Qt passes premultiplied vec4 colors).
    float tintAlpha = clamp(uTint.a, 0.0, 1.0);
    vec3 tintRgb = tintAlpha > 0.001 ? (uTint.rgb / tintAlpha) : fallbackBg;
    vec3 bodyCol = mix(envRgb, tintRgb, tintAlpha);

    // Subtle top-down studio light sheen across the glass plane.
    float vertGrad = clamp(0.5 - local.y / max(safeSize.y, 1.0), 0.0, 1.0);
    if (uDark > 0.5) {
        bodyCol = clamp(bodyCol + vec3(0.045, 0.052, 0.075) * vertGrad * (uElevated > 0.5 ? 1.15 : 0.85), 0.0, 1.0);
    } else {
        bodyCol = mix(bodyCol, vec3(1.0), vertGrad * 0.22);
    }

    // Directional Fresnel sharp-core + halo rim highlight.
    vec2 lightDir = normalize(uLight);
    float primaryFacing = pow(max(0.0, dot(grad, lightDir)), 1.65);
    float bounceFacing = pow(max(0.0, dot(grad, -lightDir)), 2.35) * 0.36;
    float directional = 0.16 + 0.84 * (primaryFacing + bounceFacing);
    float band = highlightBand(depth, 0.65, 1.9);
    float innerChamfer = (1.0 - smoothstep(1.0, 7.0, depth)) * smoothstep(0.15, 1.3, depth);

    vec3 rimCol = uDark > 0.5 ? vec3(0.95, 0.97, 1.0) : vec3(1.0, 1.0, 1.0);
    if (uHighlighted > 0.5) {
        vec3 accRgb = uAccent.rgb / max(uAccent.a, 0.001);
        rimCol = mix(rimCol, mix(accRgb, vec3(1.0), 0.32), 0.48);
    }

    float rimAmt = clamp(directional * band * uRimStrength, 0.0, 0.88);
    float chamferAmt = (0.22 + 0.78 * primaryFacing) * innerChamfer * uRimStrength * (uDark > 0.5 ? 0.16 : 0.22);

    if (uDark > 0.5) {
        bodyCol = clamp(bodyCol + rimCol * (rimAmt + chamferAmt), 0.0, 1.0);
    } else {
        float outerHairline = 1.0 - smoothstep(0.05, 1.25, depth);
        float darkContour = outerHairline * (1.0 - primaryFacing * 0.72) * 0.11;
        bodyCol = mix(bodyCol, vec3(0.40, 0.45, 0.58), darkContour);
        bodyCol = mix(bodyCol, rimCol, clamp(rimAmt * 0.85 + chamferAmt, 0.0, 0.90));
    }

    fragColor = vec4(bodyCol * coverage, coverage) * qt_Opacity;
}
