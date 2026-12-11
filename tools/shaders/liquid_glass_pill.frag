// Liquid Glass pill fragment shader for VWA Qt Quick 6 (UiSegmentedControl pilot).
// Optical refraction, capsule SDF, chromatic dispersion, and Fresnel rim lighting
// adapted from CNDY1390/liquid-glass-surfaces (Apache-2.0) and Kyant0/AndroidLiquidGlass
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
    vec4 uTint;
    vec4 uAccentTint;
    vec4 uBackdrop;
};

layout(binding = 1) uniform sampler2D source;

// Rounded-rectangle signed distance (from CNDY1390/liquid-glass-surfaces sdRR).
float sdRR(vec2 p, vec2 b, float r) {
    vec2 q = abs(p) - b + vec2(r);
    return min(max(q.x, q.y), 0.0) + length(max(q, 0.0)) - r;
}

// Analytic outward gradient of sdRR (unit normal on boundary).
vec2 gradRR(vec2 p, vec2 b, float r) {
    vec2 s = vec2(p.x < 0.0 ? -1.0 : 1.0, p.y < 0.0 ? -1.0 : 1.0);
    vec2 q = abs(p) - b + vec2(r);
    vec2 g;
    if (q.x > 0.0 || q.y > 0.0) {
        vec2 c = max(q, 0.0);
        g = c / max(length(c), 1e-4);
    } else {
        g = (q.x > q.y) ? vec2(1.0, 0.0) : vec2(0.0, 1.0);
    }
    return g * s;
}

// Convex circular lens profile (from Kyant0 / liquid-glass-surfaces).
float circleMap(float x) {
    float c = clamp(x, 0.0, 1.0);
    return 1.0 - sqrt(max(0.0, 1.0 - c * c));
}

// Inward optical displacement in pixels near the capsule rim.
vec2 lensOffset(float sd, vec2 grad, float H, float A) {
    if (H <= 0.001 || A <= 0.001) {
        return vec2(0.0);
    }
    float depth = -sd;
    if (depth >= H || depth <= 0.0) {
        return vec2(0.0);
    }
    float t = 1.0 - depth / H;
    return -grad * (circleMap(t) * A);
}

// Saturation / vibrancy boost inside the glass lens.
vec3 vibrancy(vec3 c, float s) {
    float l = dot(c, vec3(0.2126, 0.7152, 0.0722));
    return clamp(mix(vec3(l), c, s), 0.0, 1.0);
}

// Directional Fresnel specular rim highlight along the inner glass bevel.
// Tuned for full-capsule concentric geometry so rounded ends catch a crisp meniscus arc.
float rimLight(vec2 local, vec2 halfSize, vec2 grad, float depth) {
    float band = smoothstep(2.35, 0.35, depth) * smoothstep(-0.4, 0.35, depth);
    vec2 lightDir = normalize(uLight);
    float facing = pow(abs(dot(grad, lightDir)), 1.25);
    float ambientRim = 0.30 + 0.70 * facing;
    float topBias = mix(0.84, 1.22, clamp(0.5 - local.y / max(halfSize.y * 2.0, 1.0), 0.0, 1.0));
    return band * ambientRim * topBias * uHighlightAlpha;
}

vec3 sampleComposited(vec2 uv) {
    vec4 s = texture(source, clamp(uv, vec2(0.001), vec2(0.999)));
    return clamp(s.rgb + uBackdrop.rgb * (1.0 - s.a), 0.0, 1.0);
}

void main() {
    vec2 safeSize = max(uSize, vec2(1.0));
    vec2 px = qt_TexCoord0 * safeSize;
    vec2 invScale = 1.0 / max(uPillScale, vec2(0.5));
    vec2 local = (px - uPillCenter) * invScale;
    vec2 halfSize = max(uPillHalf, vec2(4.0));
    float radius = clamp(uRadius, 1.0, min(halfSize.x, halfSize.y));

    float sd = sdRR(local, halfSize, radius);

    // Soft contact drop shadow outside the pill, deepening when pressed/lifted.
    vec2 shadowOffset = vec2(0.0, mix(1.2, 2.8, uPress));
    float shadowSpread = mix(3.2, 6.0, uPress);
    float shadowSd = sdRR(local - shadowOffset, halfSize - vec2(0.5), max(1.0, radius - 0.5));
    float shadowMask = (1.0 - smoothstep(-0.5, shadowSpread, shadowSd)) * smoothstep(-0.6, 0.6, sd);
    float shadowAlpha = shadowMask * mix(uDark > 0.5 ? 0.34 : 0.13, uDark > 0.5 ? 0.50 : 0.22, uPress);

    // Smooth anti-aliased pill coverage.
    float coverage = 1.0 - smoothstep(-0.65, 0.65, sd);
    if (coverage <= 0.001 && shadowAlpha <= 0.001) {
        fragColor = vec4(0.0);
        return;
    }

    vec4 outColor = vec4(0.0, 0.0, 0.0, shadowAlpha);

    if (coverage > 0.001) {
        vec2 grad = gradRR(local, halfSize, radius);
        float depth = max(0.0, -sd);

        // Convex edge refraction intensifies gently when lifted/pressed.
        float H = uLensH * mix(1.0, 1.32, uPress);
        float A = uLensA * mix(1.0, 1.55, uPress);
        vec2 offPx = lensOffset(sd, grad, H, A);

        // Subtle glass thickness magnification when lifted (keeps center text crisp at rest).
        vec2 magPx = -local * (uPress * 0.032);
        vec2 baseUv = (px + offPx + magPx) / safeSize;

        // 3-tap spectral chromatic dispersion near capsule corners/rim.
        float cornerFactor = clamp((local.x * local.y) / max(halfSize.x * halfSize.y, 1.0), -1.0, 1.0);
        float chromaStrength = uChroma * mix(1.0, 1.65, uPress);
        vec2 dispUv = (offPx / safeSize) * (chromaStrength * (0.35 + 0.65 * abs(cornerFactor)));

        vec3 sR = sampleComposited(baseUv + dispUv);
        vec3 sG = sampleComposited(baseUv);
        vec3 sB = sampleComposited(baseUv - dispUv);
        vec3 refracted = vec3(sR.r, sG.g, sB.b);

        // Boost optical vibrancy slightly inside the liquid lens.
        refracted = vibrancy(refracted, mix(1.08, 1.18, uPress));

        // Contrast-preserving glass body tint (Qt 6 ShaderEffect premultiplies color uniforms).
        float luma = dot(refracted, vec3(0.2126, 0.7152, 0.0722));
        vec3 tintRgb = uTint.rgb / max(uTint.a, 0.001);
        float tintStrength = uTint.a * mix(1.0, 0.82, uPress);
        vec3 glassBody;
        if (uDark > 0.5) {
            vec3 lifted = refracted + tintRgb * tintStrength * (1.0 - refracted);
            // Subtle cool studio sheen from top to bottom.
            float vertGrad = clamp(0.5 - local.y / max(halfSize.y * 2.0, 1.0), 0.0, 1.0);
            glassBody = lifted + vec3(0.06, 0.065, 0.09) * (vertGrad * mix(0.65, 1.0, uPress)) * (1.0 - refracted);
        } else {
            float bgProtect = smoothstep(0.32, 0.72, luma);
            glassBody = mix(refracted, tintRgb, tintStrength * bgProtect);
            float vertGrad = clamp(0.5 - local.y / max(halfSize.y * 2.0, 1.0), 0.0, 1.0);
            glassBody = mix(glassBody, vec3(1.0), vertGrad * 0.18 * bgProtect);
        }

        // Subtle interactive accent press glow centered inside the pill.
        if (uPress > 0.005) {
            vec2 normP = local / max(halfSize, vec2(1.0));
            float radial = exp(-dot(normP, normP) * 1.45);
            vec3 accentRgb = uAccentTint.rgb / max(uAccentTint.a, 0.001);
            float glowAmt = uPress * radial * uAccentTint.a;
            if (uDark > 0.5) {
                glassBody += accentRgb * glowAmt * (1.0 - refracted * 0.45);
            } else {
                float bgProtect = smoothstep(0.28, 0.68, luma);
                glassBody = mix(glassBody, accentRgb, glowAmt * 0.36 * bgProtect);
            }
        }

        // Directional Fresnel rim highlight + inner hairline border.
        float rim = rimLight(local, halfSize, grad, depth);
        vec3 rimColor = uDark > 0.5 ? vec3(0.95, 0.96, 1.0) : vec3(1.0, 1.0, 1.0);
        glassBody = clamp(glassBody + rimColor * rim, 0.0, 1.0);

        // Subtle outer edge definition so light-on-light pills keep a crisp contour.
        float outerEdge = smoothstep(1.4, 0.1, depth) * smoothstep(-0.35, 0.25, depth);
        if (uDark < 0.5) {
            glassBody = mix(glassBody, vec3(0.72, 0.75, 0.85), outerEdge * 0.26);
        } else {
            glassBody = clamp(glassBody + vec3(0.18, 0.20, 0.28) * outerEdge * 0.48, 0.0, 1.0);
        }

        // Composite pill over soft drop shadow (premultiplied alpha).
        vec4 pillPremul = vec4(glassBody * coverage, coverage);
        outColor = pillPremul + outColor * (1.0 - coverage);
    }

    fragColor = outColor * qt_Opacity;
}
