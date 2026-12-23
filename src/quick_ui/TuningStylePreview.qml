import QtQuick
import QtQuick.Layouts

Canvas {
    required property QtObject theme
    required property var dataView
    function t(value) { return quickTranslation.text(value) }
    id: compositeCanvas
    objectName: "styleCompositePreview"
    Layout.fillWidth: true; Layout.preferredHeight: 138
    readonly property var features: compositeCanvas.dataView.features || ({})
    readonly property var baseFeatures: compositeCanvas.dataView.baseline || null
    readonly property var learnedCurves: compositeCanvas.dataView.learnedCurves || ({})
    readonly property bool hasReference: !!compositeCanvas.dataView.hasSources
    onFeaturesChanged: requestPaint()
    onBaseFeaturesChanged: requestPaint()
    onLearnedCurvesChanged: requestPaint()
    onHasReferenceChanged: requestPaint()
    onWidthChanged: requestPaint()
    onHeightChanged: requestPaint()
    Connections {
        target: compositeCanvas.theme
        function onDarkChanged() { compositeCanvas.requestPaint() }
    }
    function pulse(x, center, radius) {
        const u = Math.max(0, 1 - Math.abs(x - center) / radius)
        return u * u * (3 - 2 * u)
    }
    function sampleCurve(pts, phase) {
        if (!pts || pts.length < 2) return 0
        if (phase <= pts[0][0]) return pts[0][1]
        const last = pts[pts.length - 1]
        if (phase >= last[0]) return last[1]
        for (let i = 1; i < pts.length; i++) {
            if (phase <= pts[i][0]) {
                const x0 = pts[i - 1][0], y0 = pts[i - 1][1]
                const x1 = pts[i][0], y1 = pts[i][1]
                const t = x1 > x0 ? (phase - x0) / (x1 - x0) : 0
                return y0 + (y1 - y0) * t
            }
        }
        return 0
    }
    // Two connected notes: Note 1 (x: 0.08..0.40, pitch -0.26), Note 2 (x: 0.40..0.92, pitch +0.26)
    function baseNotePitch(x) {
        return x < 0.40 ? -0.26 : 0.26
    }
    function parametricPitch(f, x) {
        const raw = baseNotePitch(x)
        if (!f) return raw
        const connW = Math.max(0.035, (f.connectionMs || 100) / 1400)
        const smooth = 1 / (1 + Math.exp(-(x - 0.40) / (connW * 0.34)))
        const glide = -0.26 + 0.52 * smooth
        const connBlend = Math.min(1, (f.connection || 0) / 25)
        const connOver = (f.connection || 0) / 25 * 0.14 * pulse(x, 0.43, connW * 1.1)
        let p = raw * (1 - connBlend * 0.8) + glide * (connBlend * 0.8) + connOver
        if (x >= 0.08 && x < 0.36) {
            const onsetW = Math.max(0.04, (f.onsetMs || 120) / 1100)
            p += ((f.onset || 0) / 240) * 0.34 * pulse(x, 0.10, onsetW)
        }
        const vibStart = 0.44 + Math.min(0.22, (f.vibratoMs || 300) / 2600)
        if (x > vibStart && x < 0.88) {
            const since = x - vibStart
            const env = Math.min(1, since * 14) * (x > 0.80 ? Math.max(0, (0.88 - x) / 0.08) : 1)
            p += ((f.vibrato || 0) / 60) * 0.22 * env * Math.sin(2 * Math.PI * (f.vibratoRate || 5.3) * since * 2.1)
        }
        if (x > 0.68 && x <= 0.94) {
            const relW = Math.max(0.045, (f.releaseMs || 200) / 1600)
            p += ((f.release || 0) / 240) * 0.34 * pulse(x, 0.90, relW)
        }
        return Math.max(-0.92, Math.min(0.92, p))
    }
    function learnedBaselinePitch(x) {
        const pts = learnedCurves && learnedCurves.pitch ? learnedCurves.pitch : []
        const base = hasReference && baseFeatures ? parametricPitch(baseFeatures, x) : baseNotePitch(x)
        if (!hasReference || pts.length < 5) return base
        // Map real learned per-note relative pitch contour (cents) onto Note 1 & Note 2
        let phase = 0
        if (x < 0.40) phase = Math.max(0, Math.min(1, (x - 0.08) / 0.32))
        else phase = Math.max(0, Math.min(1, (x - 0.40) / 0.52))
        const learnedCents = sampleCurve(pts, phase)
        const learnedOffset = (learnedCents / 240) * 0.38
        return Math.max(-0.92, Math.min(0.92, base + learnedOffset * 0.72))
    }
    function finalCompositePitch(x) {
        const baselineVal = learnedBaselinePitch(x)
        if (!hasReference || !baseFeatures) return parametricPitch(features, x)
        // Apply user's manual slider delta directly on top of the learned reference curve
        const delta = parametricPitch(features, x) - parametricPitch(baseFeatures, x)
        return Math.max(-0.92, Math.min(0.92, baselineVal + delta))
    }
    onPaint: {
        const ctx = getContext("2d")
        ctx.clearRect(0, 0, width, height)
        const plotH = height - 26
        const midY = plotH * 0.50
        const amp = plotH * 0.42
        const yOf = v => midY - v * amp
        const n1x = width * 0.08, n1w = width * 0.32
        const n2x = width * 0.40, n2w = width * 0.52

        // Subtle pitch grid lines
        ctx.strokeStyle = compositeCanvas.theme.dark ? "rgba(255,255,255,0.05)" : "rgba(15,23,42,0.06)"
        ctx.lineWidth = 1
        for (const gv of [-0.52, -0.26, 0, 0.26, 0.52]) {
            const gy = yOf(gv)
            ctx.beginPath(); ctx.moveTo(0, gy); ctx.lineTo(width, gy); ctx.stroke()
        }

        // Two target note blocks (piano roll bars)
        ctx.fillStyle = compositeCanvas.theme.dark ? "rgba(255,255,255,0.07)" : "rgba(15,23,42,0.06)"
        ctx.strokeStyle = compositeCanvas.theme.lineSubtle
        ctx.fillRect(n1x, yOf(-0.26) - 10, n1w, 20)
        ctx.strokeRect(n1x, yOf(-0.26) - 10, n1w, 20)
        ctx.fillRect(n2x, yOf(0.26) - 10, n2w, 20)
        ctx.strokeRect(n2x, yOf(0.26) - 10, n2w, 20)

        // Phase labels along top
        ctx.fillStyle = compositeCanvas.theme.muted
        ctx.font = "10px '" + compositeCanvas.theme.uiFont + "'"
        ctx.fillText(compositeCanvas.t("起音"), n1x + 4, 12)
        ctx.fillText(compositeCanvas.t("衔接"), n2x - 10, 12)
        ctx.fillText(compositeCanvas.t("颤音"), n2x + n2w * 0.36, 12)
        ctx.fillText(compositeCanvas.t("收腔"), n2x + n2w - 28, 12)

        // Shaded delta band between learned reference baseline and final curve
        const steps = 140
        ctx.fillStyle = compositeCanvas.theme.dark ? "rgba(167,139,250,0.18)" : "rgba(124,58,237,0.14)"
        ctx.beginPath()
        for (let i = 0; i <= steps; i++) {
            const x = 0.08 + 0.84 * (i / steps)
            const py = yOf(finalCompositePitch(x))
            if (i === 0) ctx.moveTo(x * width, py); else ctx.lineTo(x * width, py)
        }
        for (let i = steps; i >= 0; i--) {
            const x = 0.08 + 0.84 * (i / steps)
            const by = yOf(learnedBaselinePitch(x))
            ctx.lineTo(x * width, by)
        }
        ctx.closePath()
        ctx.fill()

        // Dashed learned reference baseline (or original straight note pitch)
        ctx.save()
        ctx.setLineDash([4, 3])
        ctx.strokeStyle = compositeCanvas.theme.muted
        ctx.lineWidth = 1.5
        ctx.beginPath()
        for (let i = 0; i <= steps; i++) {
            const x = 0.08 + 0.84 * (i / steps)
            const by = yOf(learnedBaselinePitch(x))
            if (i === 0) ctx.moveTo(x * width, by); else ctx.lineTo(x * width, by)
        }
        ctx.stroke()
        ctx.restore()

        // Solid final synthesized pitch curve
        ctx.strokeStyle = compositeCanvas.theme.accent
        ctx.lineWidth = 2.4
        ctx.beginPath()
        for (let i = 0; i <= steps; i++) {
            const x = 0.08 + 0.84 * (i / steps)
            const py = yOf(finalCompositePitch(x))
            if (i === 0) ctx.moveTo(x * width, py); else ctx.lineTo(x * width, py)
        }
        ctx.stroke()

        // Bottom loudness contour strip (uses real learned loudness envelope when available)
        const stripTop = plotH + 4
        const stripMid = stripTop + 11
        ctx.strokeStyle = compositeCanvas.theme.lineSubtle
        ctx.lineWidth = 1
        ctx.beginPath(); ctx.moveTo(n1x, stripMid); ctx.lineTo(n2x + n2w, stripMid); ctx.stroke()
        const lPts = learnedCurves && learnedCurves.loudness ? learnedCurves.loudness : []
        const loudDelta = ((features.loudness || 0) - (hasReference && baseFeatures ? (baseFeatures.loudness || 0) : 0)) / 12
        const baseLoudVal = x => {
            if (hasReference && lPts.length >= 3) {
                const ph = x < 0.40 ? Math.max(0, Math.min(1, (x - 0.08) / 0.32))
                    : Math.max(0, Math.min(1, (x - 0.40) / 0.52))
                return Math.max(-1, Math.min(1, sampleCurve(lPts, ph) / 12))
            }
            return (hasReference && baseFeatures ? (baseFeatures.loudness || 0) / 12 : 0) * pulse(x, 0.86, 0.22)
        }
        if (hasReference) {
            ctx.save(); ctx.setLineDash([3, 3]); ctx.strokeStyle = compositeCanvas.theme.muted; ctx.lineWidth = 1.2
            ctx.beginPath()
            for (let i = 0; i <= 60; i++) {
                const x = 0.08 + 0.84 * (i / 60)
                const ly = stripMid - baseLoudVal(x) * 8.5
                if (i === 0) ctx.moveTo(x * width, ly); else ctx.lineTo(x * width, ly)
            }
            ctx.stroke(); ctx.restore()
        }
        ctx.strokeStyle = compositeCanvas.theme.accent
        ctx.lineWidth = 1.8
        ctx.beginPath()
        for (let i = 0; i <= 60; i++) {
            const x = 0.08 + 0.84 * (i / 60)
            const lv = Math.max(-1, Math.min(1, baseLoudVal(x) + loudDelta * pulse(x, 0.86, 0.22)))
            const ly = stripMid - lv * 8.5
            if (i === 0) ctx.moveTo(x * width, ly); else ctx.lineTo(x * width, ly)
        }
        ctx.stroke()
    }
}
