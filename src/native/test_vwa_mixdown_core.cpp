#include "vwa_mixdown_core.h"

#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

static int fail(const char* msg) {
    std::fprintf(stderr, "FAIL: %s\n", msg);
    return 1;
}

int main() {
    if (vwa_mixdown_core_abi() != VWA_MIXDOWN_CORE_ABI_VERSION) {
        return fail("ABI mismatch");
    }

    constexpr int32_t sr = 48000;
    constexpr int32_t ch = 2;
    constexpr int32_t n = 48000;  // 1 second

    /* 1. Bell EQ gain accuracy at center frequency (1 kHz +6 dB) */
    {
        auto* eq = vwa_mix_biquad_create(VWA_FILTER_BELL, 1000.0, 6.0, 1.0, sr, ch);
        if (!eq) return fail("biquad create");
        std::vector<float> in(static_cast<size_t>(ch) * n);
        std::vector<float> out(static_cast<size_t>(ch) * n);
        for (int32_t i = 0; i < n; ++i) {
            float v = 0.2f * std::sin(2.0f * 3.14159265f * 1000.0f * i / sr);
            in[i] = v;
            in[n + i] = v;
        }
        if (vwa_mix_biquad_process(eq, in.data(), out.data(), n) != 0) return fail("biquad process");
        double in_rms = 0.0, out_rms = 0.0;
        for (int32_t i = n / 2; i < n; ++i) {
            in_rms += in[i] * in[i];
            out_rms += out[i] * out[i];
        }
        double gain_db = 10.0 * std::log10(out_rms / in_rms);
        vwa_mix_biquad_destroy(eq);
        if (std::fabs(gain_db - 6.0) > 0.05) {
            std::fprintf(stderr, "EQ gain mismatch: %.4f dB\n", gain_db);
            return fail("EQ gain mismatch");
        }
    }

    /* 2. Compressor steady-state reduction (-20 dB thresh, 4:1 on -8 dBFS -> ~9 dB reduction) */
    {
        auto* comp = vwa_mix_comp_create(-20.0, 4.0, 5.0, 50.0, sr, ch);
        if (!comp) return fail("comp create");
        std::vector<float> in(static_cast<size_t>(ch) * n, 0.398107f); // -8 dBFS DC
        std::vector<float> out(static_cast<size_t>(ch) * n);
        if (vwa_mix_comp_process(comp, in.data(), out.data(), n) != 0) return fail("comp process");
        double last_db = 20.0 * std::log10(std::fabs(out[n - 1]));
        vwa_mix_comp_destroy(comp);
        if (std::fabs(last_db - (-17.0)) > 0.15) {
            std::fprintf(stderr, "Compressor level mismatch: %.4f dBFS (expected -17.0)\n", last_db);
            return fail("comp mismatch");
        }
    }

    /* 3. Reverb finite decay & zero NaN/Inf */
    {
        auto* rev = vwa_mix_reverb_create(0.58, 0.52, 1.0, 0.0, 0.9, sr, ch);
        if (!rev) return fail("reverb create");
        std::vector<float> in(static_cast<size_t>(ch) * n, 0.0f);
        std::vector<float> out(static_cast<size_t>(ch) * n, 0.0f);
        in[0] = 1.0f;
        in[n] = 1.0f;
        if (vwa_mix_reverb_process(rev, in.data(), out.data(), n) != 0) return fail("reverb process");
        double peak = 0.0;
        for (float v : out) {
            if (!std::isfinite(v)) return fail("reverb produced NaN/Inf");
            peak = std::max(peak, static_cast<double>(std::fabs(v)));
        }
        vwa_mix_reverb_destroy(rev);
        if (peak <= 1e-4) return fail("reverb produced silence");
    }

    /* 4. Unified 5-slot chain + PeakGuard ceiling + realtime benchmark */
    {
        auto* chain = vwa_mix_chain_create(sr, ch);
        if (!chain) return fail("chain create");
        VwaMixChainParams p{};
        p.deesser_strength = 0.5f;
        p.eq_bands[0] = {VWA_FILTER_HIGHPASS, 1, 90.0, 0.0, 0.707};
        p.eq_bands[1] = {VWA_FILTER_LOWSHELF, 1, 260.0, -1.5, 0.707};
        p.eq_bands[2] = {VWA_FILTER_BELL, 1, 3200.0, 2.5, 0.8};
        p.eq_bands[3] = {VWA_FILTER_HIGHSHELF, 1, 10000.0, 1.5, 0.707};
        p.gate_enabled = 1;
        p.gate_threshold_db = -55.0f;
        p.comp_enabled = 1;
        p.comp_threshold_db = -18.0f;
        p.comp_ratio = 3.0f;
        p.comp_attack_ms = 10.0f;
        p.comp_release_ms = 100.0f;
        p.reverb_enabled = 1;
        p.reverb_room_size = 0.58f;
        p.reverb_damping = 0.52f;
        p.reverb_wet = 0.18f;
        p.reverb_dry = 1.0f;
        p.reverb_width = 0.9f;
        p.reverb_predelay_ms = 24.0f;
        p.reverb_low_cut_hz = 220.0f;
        p.reverb_high_cut_hz = 7500.0f;
        p.output_gain_linear = 2.0f; // drive into limiter
        p.stereo_width = 1.0f;
        p.limiter_enabled = 1;
        p.limiter_ceiling_db = -1.0f;
        vwa_mix_chain_configure(chain, &p);

        std::vector<float> in(static_cast<size_t>(n) * ch);
        std::vector<float> out(static_cast<size_t>(n) * ch);
        for (int32_t i = 0; i < n; ++i) {
            float v = 0.7f * std::sin(2.0f * 3.14159265f * 440.0f * i / sr)
                    + 0.25f * std::sin(2.0f * 3.14159265f * 6800.0f * i / sr);
            in[i * 2] = v;
            in[i * 2 + 1] = v;
        }
        float deess_db = 0.0f;
        auto t0 = std::chrono::steady_clock::now();
        constexpr int32_t blk = 512;
        for (int32_t off = 0; off < n; off += blk) {
            int32_t count = std::min(blk, n - off);
            if (vwa_mix_chain_process(chain, in.data() + off * 2, out.data() + off * 2, count, &deess_db) != 0)
                return fail("chain process");
        }
        auto t1 = std::chrono::steady_clock::now();
        double ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
        double max_peak = 0.0;
        for (float v : out) {
            if (!std::isfinite(v)) return fail("chain produced NaN/Inf");
            max_peak = std::max(max_peak, static_cast<double>(std::fabs(v)));
        }
        vwa_mix_chain_destroy(chain);
        const double ceiling = std::pow(10.0, -1.0 / 20.0);
        if (max_peak > ceiling + 1e-4) {
            std::fprintf(stderr, "Limiter ceiling exceeded: %.6f > %.6f\n", max_peak, ceiling);
            return fail("limiter ceiling exceeded");
        }
        std::printf("PASS: vwa_mixdown_core (1s stereo 48kHz 5-slot chain in %.2f ms = %.1fx realtime, peak=%.5f, deess=%.2f dB)\n",
                    ms, 1000.0 / std::max(0.01, ms), max_peak, deess_db);
    }
    return 0;
}
