// L2 Liquid Glass directional Fresnel bevel shader with G2 continuous-curvature
// corners (Apple Squircle) and sharp-core + exponential-halo specular highlight.
// Adapted from CNDY1390/liquid-glass-surfaces (Apache-2.0) & Kyant0/Shapes (Apache-2.0).
// Pure analytic SDF (zero FBO / zero texture sampling overhead).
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
    vec2 uSize;
    vec2 uLight;
    vec4 uAccent;
};

// Analytic G2 continuous-curvature corner SDF (transitions smoothly from Apple
// squircle p=2.72 on panels to true semicircle p=2.0 on full-pill capsules).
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

// Sharp specular core + exponential optical halo (from liquid-glass-surfaces highlightBand).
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
    if (sd > 1.2) {
        fragColor = vec4(0.0);
        return;
    }

    float depth = max(0.0, -sd);
    float insideMask = 1.0 - smoothstep(-0.55, 0.45, sd);
    vec2 lightDir = normalize(uLight);

    // 45-degree directional overhead catchlight + gentle opposite-corner glass bounce.
    float primaryFacing = pow(max(0.0, dot(grad, lightDir)), 1.65);
    float bounceFacing = pow(max(0.0, dot(grad, -lightDir)), 2.35) * 0.36;
    float directional = 0.14 + 0.86 * (primaryFacing + bounceFacing);

    float band = highlightBand(depth, 0.65, 1.85) * insideMask;
    float innerChamfer = (1.0 - smoothstep(1.0, 6.5, depth)) * smoothstep(0.15, 1.3, depth) * insideMask;
    float outerHairline = (1.0 - smoothstep(0.05, 1.25, depth)) * insideMask;

    float rimFactor = directional * band * uRimStrength;
    float chamferFactor = (0.22 + 0.78 * primaryFacing) * innerChamfer * uRimStrength * (uDark > 0.5 ? 0.15 : 0.22);

    vec3 rimCol = uDark > 0.5 ? vec3(0.95, 0.97, 1.0) : vec3(1.0, 1.0, 1.0);
    if (uHighlighted > 0.5) {
        vec3 accRgb = uAccent.rgb / max(uAccent.a, 0.001);
        rimCol = mix(rimCol, mix(accRgb, vec3(1.0), 0.32), 0.46);
    }

    float alpha = clamp(rimFactor + chamferFactor, 0.0, 0.90);
    if (uDark < 0.5) {
        float darkContour = outerHairline * (1.0 - primaryFacing * 0.72) * 0.11;
        vec3 contourCol = vec3(0.40, 0.45, 0.58);
        vec3 col = rimCol * alpha + contourCol * darkContour * (1.0 - alpha);
        float finalA = alpha + darkContour * (1.0 - alpha);
        fragColor = vec4(col, finalA) * qt_Opacity;
        return;
    }

    fragColor = vec4(rimCol * alpha, alpha) * qt_Opacity;
}
