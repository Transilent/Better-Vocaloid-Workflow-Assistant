.pragma library
// Closed-form damped spring & liquid pill kinematics for VWA UiSegmentedControl.
// Adapted from CNDY1390/liquid-glass-surfaces (src/glass/springs.js & motion.js, Apache-2.0).

var SUB_DT = 1.0 / 240.0
var MAX_FRAME_DT = 0.05

function createSpring(value, stiffness, dampingRatio, threshold) {
    return {
        value: value,
        target: value,
        velocity: 0.0,
        stiffness: stiffness,
        dampingRatio: dampingRatio,
        threshold: threshold !== undefined ? threshold : 0.001
    }
}

function snapSpring(spring, value) {
    spring.value = value
    spring.target = value
    spring.velocity = 0.0
}

function stepSpring(spring, dt) {
    if (dt <= 0) return spring.value
    var x0 = spring.value - spring.target
    var v0 = spring.velocity
    var omega = Math.sqrt(spring.stiffness)
    var zeta = spring.dampingRatio

    var x, v
    if (zeta < 1.0 - 1e-6) {
        var wd = omega * Math.sqrt(1.0 - zeta * zeta)
        var decay = Math.exp(-zeta * omega * dt)
        var cos = Math.cos(wd * dt)
        var sin = Math.sin(wd * dt)
        var A = x0
        var B = (v0 + zeta * omega * x0) / wd
        x = decay * (A * cos + B * sin)
        v = decay * ((B * wd - A * zeta * omega) * cos - (A * wd + B * zeta * omega) * sin)
    } else if (zeta > 1.0 + 1e-6) {
        var sq = Math.sqrt(zeta * zeta - 1.0)
        var r1 = -omega * (zeta - sq)
        var r2 = -omega * (zeta + sq)
        var c2 = (v0 - r1 * x0) / (r2 - r1)
        var c1 = x0 - c2
        var e1 = Math.exp(r1 * dt)
        var e2 = Math.exp(r2 * dt)
        x = c1 * e1 + c2 * e2
        v = c1 * r1 * e1 + c2 * r2 * e2
    } else {
        var e = Math.exp(-omega * dt)
        var C1 = x0
        var C2 = v0 + omega * x0
        x = e * (C1 + C2 * dt)
        v = e * (C2 - omega * (C1 + C2 * dt))
    }

    spring.value = spring.target + x
    spring.velocity = v

    if (Math.abs(x) < spring.threshold && Math.abs(v) < spring.threshold * omega) {
        spring.value = spring.target
        spring.velocity = 0.0
    }
    return spring.value
}

function isSettled(spring) {
    return spring.value === spring.target && spring.velocity === 0.0
}

function createPillMotion(initialX) {
    return {
        x: createSpring(initialX, 760.0, 0.88, 0.08),
        press: createSpring(0.0, 900.0, 1.0, 0.002),
        scaleX: createSpring(1.0, 260.0, 0.62, 0.0008),
        scaleY: createSpring(1.0, 260.0, 0.72, 0.0008),
        vel: createSpring(0.0, 280.0, 0.55, 0.5),
        lastX: initialX,
        dragging: false
    }
}

function snapPillMotion(motion, x) {
    snapSpring(motion.x, x)
    snapSpring(motion.press, 0.0)
    snapSpring(motion.scaleX, 1.0)
    snapSpring(motion.scaleY, 1.0)
    snapSpring(motion.vel, 0.0)
    motion.lastX = x
    motion.dragging = false
}

function stepPillMotion(motion, rawDt, targetX, pressed, dragX, isDragging, pressedScaleX, pressedScaleY) {
    var dt = Math.min(Math.max(rawDt || 0.016, 0.001), MAX_FRAME_DT)
    motion.dragging = isDragging
    motion.x.target = isDragging ? dragX : targetX
    motion.press.target = pressed ? 1.0 : 0.0
    motion.scaleX.target = pressed ? pressedScaleX : 1.0
    motion.scaleY.target = pressed ? pressedScaleY : 1.0

    var steps = Math.max(1, Math.round(dt / SUB_DT))
    var subDt = dt / steps
    for (var i = 0; i < steps; i++) {
        stepSpring(motion.x, subDt)
        stepSpring(motion.press, subDt)
        stepSpring(motion.scaleX, subDt)
        stepSpring(motion.scaleY, subDt)

        var instVel = (motion.x.value - motion.lastX) / subDt
        motion.lastX = motion.x.value
        motion.vel.target = Math.max(-1800.0, Math.min(1800.0, instVel))
        stepSpring(motion.vel, subDt)
    }

    // Subtle velocity-driven squash & stretch (matches liquid-glass-surfaces feel,
    // scaled gently so desktop 34px controls stay crisp and never feel rubbery).
    var vNorm = Math.min(1.0, Math.abs(motion.vel.value) / 1400.0)
    var stretchX = 1.0 + vNorm * 0.065
    var squashY = 1.0 - vNorm * 0.045

    return {
        x: motion.x.value,
        press: motion.press.value,
        scaleX: motion.scaleX.value * stretchX,
        scaleY: motion.scaleY.value * squashY,
        settled: !pressed && !isDragging
            && isSettled(motion.x)
            && isSettled(motion.press)
            && isSettled(motion.scaleX)
            && isSettled(motion.scaleY)
            && Math.abs(motion.vel.value) < 2.0
    }
}
