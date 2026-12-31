/**
 * QML JavaScript adaptation of CNDY1390/liquid-glass-surfaces src/geometry.ts
 * https://github.com/CNDY1390/liquid-glass-surfaces
 * Based on Kyant0/Shapes. Adapted for uniform radii and cached SVG outlines.
 * Source: https://github.com/Kyant0/Shapes/blob/032af02e0ee88bd050d77997f25dd8adc2c49e1d/shapes/src/commonMain/kotlin/com/kyant/shapes/ContinuousCurvatureRoundedRectangleCornerBuilder.kt
 * SPDX-License-Identifier: Apache-2.0
 */
.pragma library

const SQRT_2 = 1.4142135623730951
const FRAC_PI_4 = 0.7853981633974483
const FRAC_1_SQRT_2 = 0.7071067811865476

class ContinuousCurvatureRoundedRectangleCornerBuilder {
  constructor() {
    this.extendedFraction = 2.0 / 3.0
    const arcFraction = 0.5
    this.theta = (1.0 - arcFraction) * FRAC_PI_4
    this.cos = Math.cos(this.theta)
    this.sin = Math.sin(this.theta)
    this.cot = 1.0 / Math.tan(this.theta)
    this.cos2 = this.cos * this.cos
    this.sin2 = this.sin * this.sin
    this.cos3 = this.cos2 * this.cos
    this.sin3 = this.sin2 * this.sin

    const { cos, sin, cot, cos2, sin2, cos3, sin3 } = this
    this.k0 =
      27.0 * (SQRT_2 - 6.0 * cos + 6.0 * SQRT_2 * cos2 - 4.0 * cos3) * cot +
      2.0 * sin * (-9.0 + 2.0 * (SQRT_2 - 2.0 * sin) * sin3 + 2.0 * SQRT_2 * cos * (9.0 + sin2) - 2.0 * cos2 * (9.0 + 2.0 * sin2))
    this.k1 =
      -81.0 * (-2.0 + SQRT_2 + 4.0 * (-1.0 + SQRT_2) * cos + 2.0 * (-2.0 + SQRT_2) * cos2) * cot -
      4.0 * sin * (-9.0 + 9.0 * SQRT_2 + SQRT_2 * sin3 + (-2.0 + SQRT_2) * cos * (9.0 + sin2))
    this.k2 =
      9.0 * (9.0 * (-4.0 + 3.0 * SQRT_2 + (-6.0 + 4.0 * SQRT_2) * cos) * cot + (-6.0 + 4.0 * SQRT_2) * sin)
    this.k3 =
      27.0 * (10.0 - 7.0 * SQRT_2) * cot

    this.cache = [
      [this.buildEvenCornerBezierPoints(0.0), this.buildUnevenCornerBezierPoints(0.0, 1.0)],
      [this.buildUnevenCornerBezierPoints(1.0, 0.0), this.buildEvenCornerBezierPoints(1.0)],
    ]
  }

  getCornerBezierPoints(tH = 1.0, tV = 1.0) {
    if (tH !== 0.0 && tH !== 1.0) return this.buildCornerBezierPoints(tH, tV)
    if (tV !== 0.0 && tV !== 1.0) return this.buildCornerBezierPoints(tH, tV)
    return this.cache[tH][tV]
  }

  buildCornerBezierPoints(tH = 1.0, tV = 1.0) {
    return tH === tV
      ? this.buildEvenCornerBezierPoints(tH)
      : this.buildUnevenCornerBezierPoints(tH, tV)
  }

  buildEvenCornerBezierPoints(t = 1.0) {
    const { extendedFraction, sin, cos, cot, sin2, cos2, sin3, k0, k1, k2, k3 } = this
    const k = extendedFraction * t

    const kappa = solveCubicSingle(k3, k2, k1 + 8.0 * (-k) * sin3 * sin, k0)

    const x3 = FRAC_1_SQRT_2 + (-FRAC_1_SQRT_2 + sin) / kappa
    const y3 = 1.0 - FRAC_1_SQRT_2 + (FRAC_1_SQRT_2 - cos) / kappa
    const x2 = x3 - y3 * cot
    const x1 = x2 - 1.5 * kappa * y3 * y3 / sin3
    const x0 = -k

    const x6 = 1.0 - y3
    const y6 = 1.0 - x3
    const y7 = 1.0 - x2
    const y8 = 1.0 - x1
    const y9 = 1.0 - x0

    const a = 1.5 * kappa
    const g = cos2 - sin2
    const x36 = x6 - x3
    const y36 = y6 - y3
    const c = -(cos * y36 - sin * x36)
    const lambda = (-g + Math.sqrt(g * g - 4.0 * a * c)) / (2.0 * a)
    const x4 = x3 + lambda * cos
    const y4 = y3 + lambda * sin
    const x5 = x6 - lambda * sin
    const y5 = y6 - lambda * cos

    return [x0, 0.0, x1, 0.0, x2, 0.0, x3, y3, x4, y4, x5, y5, x6, y6, 1.0, y7, 1.0, y8, 1.0, y9]
  }

  buildUnevenCornerBezierPoints(tH = 1.0, tV = 1.0) {
    const { extendedFraction, sin, cos, cot, sin2, cos2, sin3, k0, k1, k2, k3 } = this
    const kH = extendedFraction * tH
    const kV = extendedFraction * tV

    const kappa3 = solveCubicSingle(k3, k2, k1 + 8.0 * (-kH) * sin3 * sin, k0)
    const kappa6 = solveCubicSingle(k3, k2, k1 + 8.0 * (-kV) * sin3 * sin, k0)

    const x3 = FRAC_1_SQRT_2 + (-FRAC_1_SQRT_2 + sin) / kappa3
    const y3 = 1.0 - FRAC_1_SQRT_2 + (FRAC_1_SQRT_2 - cos) / kappa3
    const x2 = x3 - y3 * cot
    const x1 = x2 - 1.5 * kappa3 * y3 * y3 / sin3
    const x0 = -kH

    const x3p = FRAC_1_SQRT_2 + (-FRAC_1_SQRT_2 + sin) / kappa6
    const y3p = 1.0 - FRAC_1_SQRT_2 + (FRAC_1_SQRT_2 - cos) / kappa6
    const x2p = x3p - y3p * cot
    const x1p = x2p - 1.5 * kappa6 * y3p * y3p / sin3
    const x0p = -kV
    const x6 = 1.0 - y3p
    const y6 = 1.0 - x3p
    const y7 = 1.0 - x2p
    const y8 = 1.0 - x1p
    const y9 = 1.0 - x0p

    const a = 1.5 * kappa3
    const b = 1.5 * kappa6
    const g = cos2 - sin2
    const x36 = x6 - x3
    const y36 = y6 - y3
    const c = -(cos * y36 - sin * x36)
    const d = sin * y36 - cos * x36
    const p = 2.0 * (d / b)
    const q = g * g * g / (a * b * b)
    const r = (a * d * d + c * g * g) / (a * b * b)
    const lambda6 = solveDepressedQuarticSingle(p, q, r)
    const lambda3 = (-d - b * lambda6 * lambda6) / g
    const x4 = x3 + lambda3 * cos
    const y4 = y3 + lambda3 * sin
    const x5 = x6 - lambda6 * sin
    const y5 = y6 - lambda6 * cos

    return [x0, 0.0, x1, 0.0, x2, 0.0, x3, y3, x4, y4, x5, y5, x6, y6, 1.0, y7, 1.0, y8, 1.0, y9]
  }
}

const builder = new ContinuousCurvatureRoundedRectangleCornerBuilder()
const paths = new Map()

function clamp01(value) {
  return Math.min(1, Math.max(0, value))
}

function formatCoordinate(value) {
  if (!Number.isFinite(value)) throw new RangeError('Geometry exceeds the supported numeric range')
  return Number(value.toFixed(6)).toString()
}

function getSvgPath(width, height, radius) {
  if (![width, height, radius].every(Number.isFinite) || width <= 0 || height <= 0) return ''
  const r = Math.max(0, Math.min(radius, width / 2, height / 2))
  const key = width + ',' + height + ',' + r
  let path = paths.get(key)
  if (path !== undefined) {
    paths.delete(key)
  } else {
    path = buildPath(width, height, r)
    if (paths.size >= 256) paths.delete(paths.keys().next().value)
  }
  paths.set(key, path)
  return path
}

function buildPath(w, h, r) {
  const f = formatCoordinate
  if (!r) return 'M ' + f(w) + ' 0 L ' + f(w) + ' ' + f(h) + ' L 0 ' + f(h) + ' L 0 0 Z'
  if (w === h && r === w / 2) {
    return 'M ' + f(r) + ' 0 A ' + f(r) + ' ' + f(r)
      + ' 0 1 1 ' + f(r) + ' ' + f(h) + ' A ' + f(r)
      + ' ' + f(r) + ' 0 1 1 ' + f(r) + ' 0 Z'
  }

  // Reflect the same three cubic segments clockwise, reversing alternate corners.
  const corner = builder.getCornerBezierPoints(clamp01((w / 2 - r) / r), clamp01((h / 2 - r) / r))
  let path = ''
  for (let i = 0; i < 4; ++i) {
    const sx = i < 2 ? r : -r
    const sy = i === 0 || i === 3 ? r : -r
    const x = (sx > 0 ? w : 0) - sx
    const y = sy > 0 ? 0 : h
    for (let j = 0; j < 10; ++j) {
      const k = (i % 2 ? 9 - j : j) * 2
      path += j === 0 ? (i === 0 ? 'M ' : ' L ') : (j % 3 === 1 ? ' C ' : ' ')
      path += f(x + corner[k] * sx) + ' ' + f(y + corner[k + 1] * sy)
    }
  }
  return path + ' Z'
}

// Polynomial solvers used only to derive the control points above.
function solveCubicSingle(a, b, c, d) {
  const f = ((3 * c) / a - (b * b) / (a * a)) / 3
  const g = (
    (2 * b * b * b) / (a * a * a)
    - (9 * b * c) / (a * a)
    + (27 * d) / a
  ) / 27
  const h = (g * g) / 4 + (f * f * f) / 27
  const sqrtH = Math.sqrt(h)
  return Math.cbrt(-g / 2 + sqrtH) + Math.cbrt(-g / 2 - sqrtH) - b / (3 * a)
}

function solveDepressedQuarticSingle(p, q, r) {
  const b = -p / 2
  const c = -r
  const d = (r * p) / 2 - (q * q) / 8
  const f = (3 * c - b * b) / 3
  const g = (2 * b * b * b - 9 * b * c + 27 * d) / 27
  const rr = Math.sqrt((-f * f * f) / 27)
  const phi = Math.acos(-g / (2 * rr))
  const y = 2 * Math.sqrt(-f / 3) * Math.cos(phi / 3)
  const z = y - b / 3
  const u = Math.sqrt(2 * z - p)
  return (u - Math.sqrt(u * u - 4 * (z + q / (2 * u)))) / 2
}
