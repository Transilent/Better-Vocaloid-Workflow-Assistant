// L3 Liquid Glass interactive pill shader (G2 continuous-curvature capsule/squircle,
// convex edge lens refraction, 7-tap rim spectral dispersion, press-magnified content,
// and sharp-core/halo Fresnel rim lighting).
// Adapted from CNDY1390/liquid-glass-surfaces (Apache-2.0) and Kyant0/AndroidLiquidGlass
// (Apache-2.0) for Qt 6 RHI / ShaderEffect (Vulkan-style GLSL 440 -> qsb).
#version 440

layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float uRadius;
    float uPress;
    float uLensH;
    float uLensA;
    float uChroma;
    float uHighlightAlpha;
    float uDark;
    vec2 uSize;
    vec2 uPillCenter;
    vec2 uPillHalf;
    vec2 uPillScale;
    vec2 uLight;
    float uStaticGlass; // std140 padding before uTint; segmented control only.
    vec4 uTint;
    vec4 uAccentTint;
    vec4 uBackdrop;
};

layout(binding = 1) uniform sampler2D source;

// Analytic G2 continuous-curvature SDF: full-pill capsules stay circular (k=2.0),
// while rounded-rect pills (such as sidebar nav capsules) gain G2 squircle corners.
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
    float halo = exp(-0.5 * (d / haloBlur) * (d / haloBlur)) * 0.44;
    return max(core, halo);
}

float rimLight(vec2 local, vec2 halfSize, vec2 grad, float depth) {
    float band = highlightBand(depth, 0.62, 1.75) * smoothstep(-0.4, 0.25, depth);
    vec2 lightDir = normalize(uLight);
    float facing = pow(abs(dot(grad, lightDir)), 1.35);
    float ambientRim = 0.26 + 0.74 * facing;
    float topBias = mix(0.84, 1.24, clamp(0.5 - local.y / max(halfSize.y * 2.0, 1.0), 0.0, 1.0));
    return band * ambientRim * topBias * uHighlightAlpha;
}

vec3 sampleComposited(vec2 uv) {
    vec4 s = texture(source, clamp(uv, vec2(0.001), vec2(0.999)));
    return clamp(s.rgb + uBackdrop.rgb * (1.0 - s.a), 0.0, 1.0);
}

// 7-tap spectral chromatic dispersion matching liquid-glass-surfaces wavelength spread.
// Executed only inside the narrow outer refraction rim (depth < H); interior glyphs stay 100% crisp.
vec3 sampleDispersed7(vec2 baseUv, vec2 dispUv) {
    vec3 c0 = sampleComposited(baseUv + dispUv * 1.00);
    vec3 c1 = sampleComposited(baseUv + dispUv * 0.667);
    vec3 c2 = sampleComposited(baseUv + dispUv * 0.333);
    vec3 c3 = sampleComposited(baseUv);
    vec3 c4 = sampleComposited(baseUv - dispUv * 0.333);
    vec3 c5 = sampleComposited(baseUv - dispUv * 0.667);
    vec3 c6 = sampleComposited(baseUv - dispUv * 1.00);

    vec3 acc = vec3(0.0);
    acc += c0 * vec3(0.38, 0.04, 0.00);
    acc += c1 * vec3(0.32, 0.14, 0.00);
    acc += c2 * vec3(0.20, 0.26, 0.04);
    acc += c3 * vec3(0.08, 0.32, 0.12);
    acc += c4 * vec3(0.02, 0.18, 0.26);
    acc += c5 * vec3(0.00, 0.06, 0.30);
    acc += c6 * vec3(0.00, 0.00, 0.28);
    return clamp(acc, 0.0, 1.0);
}

void main() {
    vec2 safeSize = max(uSize, vec2(1.0));
    vec2 px = qt_TexCoord0 * safeSize;
    vec2 invScale = 1.0 / max(uPillScale, vec2(0.5));
    vec2 local = (px - uPillCenter) * invScale;
    vec2 halfSize = max(uPillHalf, vec2(4.0));
    float radius = clamp(uRadius, 1.0, min(halfSize.x, halfSize.y));

    vec2 grad;
    float sd = sdG2Box(local, halfSize, radius, grad);

    float optics = mix(clamp(uPress, 0.0, 1.0), 1.0, uStaticGlass);
    float coverage = 1.0 - smoothstep(-0.65, 0.65, sd);
    if (optics <= 0.0) {
        fragColor = uTint * coverage * qt_Opacity;
        return;
    }

    // Soft contact drop shadow outside the pill, deepening when pressed/lifted.
    vec2 shadowOffset = vec2(0.0, mix(1.2, 2.8, uPress));
    float shadowSpread = mix(3.2, 6.2, uPress);
    vec2 shadowGrad;
    float shadowSd = sdG2Box(local - shadowOffset, halfSize - vec2(0.5), max(1.0, radius - 0.5), shadowGrad);
    float shadowMask = (1.0 - smoothstep(-0.5, shadowSpread, shadowSd)) * smoothstep(-0.6, 0.6, sd);
    float shadowAlpha = optics * shadowMask * mix(uDark > 0.5 ? 0.34 : 0.13, uDark > 0.5 ? 0.52 : 0.22, uPress);

    if (coverage <= 0.001 && shadowAlpha <= 0.001) {
        fragColor = vec4(0.0);
        return;
    }

    vec4 outColor = vec4(0.0, 0.0, 0.0, shadowAlpha);

    if (coverage > 0.001) {
        float depth = max(0.0, -sd);

        // Convex edge refraction intensifies smoothly on press/drag.
        float H = optics * uLensH * mix(1.0, 1.35, uPress);
        float A = optics * uLensA * mix(1.0, 1.58, uPress);
        vec2 offPx = lensOffset(depth, grad, H, A);

        // Interactive content magnification while pressed (0% at rest so glyphs stay razor-sharp).
        vec2 magPx = -local * (uPress * 0.052);
        vec2 baseUv = (px + offPx + magPx) / safeSize;

        vec3 refracted;
        float dispMag = length(offPx);
        if (dispMag > 0.08 && uChroma > 0.005) {
            float cornerFactor = clamp((local.x * local.y) / max(halfSize.x * halfSize.y, 1.0), -1.0, 1.0);
            float chromaStrength = optics * uChroma * mix(0.85, 1.75, uPress);
            vec2 dispUv = (offPx / safeSize) * (chromaStrength * (0.38 + 0.62 * abs(cornerFactor)));
            refracted = sampleDispersed7(baseUv, dispUv);
        } else {
            refracted = sampleComposited(baseUv);
        }

        // Optical vibrancy boost inside the liquid lens (higher on press).
        refracted = vibrancy(refracted, mix(1.12, 1.26, uPress));

        // Contrast-preserving glass body tint (Qt 6 ShaderEffect premultiplies color uniforms).
        float luma = dot(refracted, vec3(0.2126, 0.7152, 0.0722));
        vec3 tintRgb = uTint.rgb / max(uTint.a, 0.001);
        float tintStrength = uTint.a * mix(1.0, 0.78, uPress);
        vec3 glassBody;
        if (uDark > 0.5) {
            vec3 lifted = refracted + tintRgb * tintStrength * (1.0 - refracted);
            float vertGrad = clamp(0.5 - local.y / max(halfSize.y * 2.0, 1.0), 0.0, 1.0);
            glassBody = lifted + vec3(0.055, 0.062, 0.088) * (vertGrad * mix(0.65, 1.05, uPress)) * (1.0 - refracted);
        } else {
            float bgProtect = smoothstep(0.32, 0.72, luma);
            glassBody = mix(refracted, tintRgb, tintStrength * bgProtect);
            float vertGrad = clamp(0.5 - local.y / max(halfSize.y * 2.0, 1.0), 0.0, 1.0);
            glassBody = mix(glassBody, vec3(1.0), vertGrad * 0.18 * bgProtect);
        }

        // Interactive accent press glow centered inside the pill.
        if (uPress > 0.005) {
            vec2 normP = local / max(halfSize, vec2(1.0));
            float radial = exp(-dot(normP, normP) * 1.45);
            vec3 accentRgb = uAccentTint.rgb / max(uAccentTint.a, 0.001);
            float glowAmt = uPress * radial * uAccentTint.a;
            if (uDark > 0.5) {
                glassBody += accentRgb * glowAmt * (1.0 - refracted * 0.42);
            } else {
                float bgProtect = smoothstep(0.28, 0.68, luma);
                glassBody = mix(glassBody, accentRgb, glowAmt * 0.36 * bgProtect);
            }
        }

        // Sharp-core + halo directional Fresnel rim highlight.
        float rim = optics * rimLight(local, halfSize, grad, depth);
        vec3 rimColor = uDark > 0.5 ? vec3(0.95, 0.97, 1.0) : vec3(1.0, 1.0, 1.0);
        glassBody = clamp(glassBody + rimColor * rim, 0.0, 1.0);

        float outerEdge = optics * (1.0 - smoothstep(0.08, 1.3, depth)) * smoothstep(-0.35, 0.25, depth);
        if (uDark < 0.5) {
            glassBody = mix(glassBody, vec3(0.70, 0.74, 0.84), outerEdge * 0.24);
        } else {
            glassBody = clamp(glassBody + vec3(0.18, 0.20, 0.28) * outerEdge * 0.44, 0.0, 1.0);
        }

        vec4 pillPremul = mix(uTint, vec4(glassBody, 1.0), optics) * coverage;
        outColor = pillPremul + outColor * (1.0 - coverage);
    }

    fragColor = outColor * qt_Opacity;
}
