// Restrained L2 Liquid Glass directional Fresnel bevel shader for VWA floating panels
// (UiGlassSurface: Spotlight, popovers, dialogs, menus, toasts, floating docks).
// Pure analytic rounded-rect SDF bevel (zero FBO / zero texture sampling overhead).
// Adapted from CNDY1390/liquid-glass-surfaces (Apache-2.0) & Kyant0/Shapes (Apache-2.0).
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

float sdRR(vec2 p, vec2 b, float r) {
    vec2 q = abs(p) - b + vec2(r);
    return min(max(q.x, q.y), 0.0) + length(max(q, 0.0)) - r;
}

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

void main() {
    vec2 safeSize = max(uSize, vec2(2.0));
    vec2 px = qt_TexCoord0 * safeSize;
    vec2 halfSize = safeSize * 0.5;
    vec2 local = px - halfSize;
    float radius = clamp(uRadius, 1.0, min(halfSize.x, halfSize.y));

    float sd = sdRR(local, halfSize - vec2(0.5), radius);
    if (sd > 1.0) {
        fragColor = vec4(0.0);
        return;
    }

    float depth = max(0.0, -sd);
    float insideMask = 1.0 - smoothstep(-0.5, 0.5, sd);
    vec2 grad = gradRR(local, halfSize - vec2(0.5), radius);
    vec2 lightDir = normalize(uLight);

    // Primary overhead Fresnel specular catchlight + softer opposite-corner glass bounce.
    float primaryFacing = pow(max(0.0, dot(grad, lightDir)), 1.55);
    float bounceFacing = pow(max(0.0, dot(grad, -lightDir)), 2.2) * 0.42;
    float bevelBand = smoothstep(2.6, 0.25, depth) * insideMask;
    float outerHairline = smoothstep(1.35, 0.1, depth) * insideMask;

    // Subtle 3-5px inner optical chamfer sheen right inside the glass edge.
    float innerChamfer = smoothstep(7.5, 1.2, depth) * smoothstep(0.2, 1.5, depth) * insideMask;

    float rimFactor = (0.14 + 0.86 * (primaryFacing + bounceFacing)) * bevelBand * uRimStrength;
    float chamferFactor = (0.25 + 0.75 * primaryFacing) * innerChamfer * uRimStrength * (uDark > 0.5 ? 0.18 : 0.24);

    vec3 rimCol = uDark > 0.5 ? vec3(0.95, 0.97, 1.0) : vec3(1.0, 1.0, 1.0);
    if (uHighlighted > 0.5) {
        vec3 accRgb = uAccent.rgb / max(uAccent.a, 0.001);
        rimCol = mix(rimCol, mix(accRgb, vec3(1.0), 0.35), 0.42);
    }

    float alpha = clamp(rimFactor + chamferFactor, 0.0, 0.92);
    // Crisp subtle contour on light panels so white-on-white glass panels stay defined.
    if (uDark < 0.5) {
        float darkContour = outerHairline * (1.0 - primaryFacing * 0.7) * 0.12;
        vec3 contourCol = vec3(0.42, 0.46, 0.58);
        vec3 col = rimCol * alpha + contourCol * darkContour * (1.0 - alpha);
        float finalA = alpha + darkContour * (1.0 - alpha);
        fragColor = vec4(col, finalA) * qt_Opacity;
        return;
    }

    fragColor = vec4(rimCol * alpha, alpha) * qt_Opacity;
}
