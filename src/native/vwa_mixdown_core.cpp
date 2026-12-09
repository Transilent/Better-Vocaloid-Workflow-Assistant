/* Pure MIT C++17 5-slot vocal mixdown DSP core (zero GPL dependencies).
 *
 * Implements:
 *   1. RBJ double-precision Transposed Direct Form II biquads (HP/LP/Bell/LowShelf/HighShelf)
 *   2. Causal stereo-linked 1-pole Compressor & soft-knee Gate
 *   3. Classic MIT/public-domain Jezar Freeverb 8-comb + 4-allpass stereo room reverb + pre-delay
 *   4. Zero-latency split-band VocalDeesser
 *   5. Stereo-linked -1.0 dBFS PeakGuard limiter (100 ms release)
 *   6. Unified 5-slot single-call VwaMixChain with smooth gain/width parameter ramping
 */
#if !defined(VWA_MIXDOWN_STATIC) && !defined(VWA_MIXDOWN_BUILD_DLL)
#define VWA_MIXDOWN_BUILD_DLL
#endif
#include "vwa_mixdown_core.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <new>
#include <vector>

namespace {

constexpr double kPi = 3.14159265358979323846;
constexpr double kLn10Over20 = 0.11512925464970228420;  // ln(10) / 20
constexpr double kDenormalThresh = 1e-24;
constexpr double kDeesserMaxReductionDb = 6.0;

inline double flush_denormal(double v) noexcept {
    return (std::fabs(v) < kDenormalThresh || !std::isfinite(v)) ? 0.0 : v;
}

inline double clamp_d(double v, double lo, double hi) noexcept {
    return v < lo ? lo : (v > hi ? hi : v);
}

/* --- 1. RBJ Double-Precision Biquad (Transposed Direct Form II) --- */
struct BiquadState {
    double b0 = 1.0, b1 = 0.0, b2 = 0.0;
    double a1 = 0.0, a2 = 0.0;
    int32_t channels = 2;
    std::vector<double> z1;
    std::vector<double> z2;

    void configure(int32_t type, double freq_hz, double gain_db, double q_val, int32_t sample_rate, int32_t ch) {
        channels = std::max(1, ch);
        const double sr = std::max(8000.0, static_cast<double>(sample_rate));
        const double freq = clamp_d(freq_hz, 5.0, sr * 0.45);
        const double q = (type == VWA_FILTER_LOWPASS)
            ? 0.70710678118654752440  /* exact 2nd-order Butterworth */
            : clamp_d(q_val, 0.1, 20.0);
        const double omega = 2.0 * kPi * freq / sr;
        const double sn = std::sin(omega);
        const double cs = std::cos(omega);
        const double alpha = sn / (2.0 * q);
        const double amp = std::pow(10.0, clamp_d(gain_db, -36.0, 36.0) / 40.0);

        double rb0 = 1.0, rb1 = 0.0, rb2 = 0.0, ra0 = 1.0, ra1 = 0.0, ra2 = 0.0;
        switch (type) {
            case VWA_FILTER_HIGHPASS:
                rb0 = (1.0 + cs) * 0.5;
                rb1 = -(1.0 + cs);
                rb2 = (1.0 + cs) * 0.5;
                ra0 = 1.0 + alpha;
                ra1 = -2.0 * cs;
                ra2 = 1.0 - alpha;
                break;
            case VWA_FILTER_LOWPASS:
                rb0 = (1.0 - cs) * 0.5;
                rb1 = 1.0 - cs;
                rb2 = (1.0 - cs) * 0.5;
                ra0 = 1.0 + alpha;
                ra1 = -2.0 * cs;
                ra2 = 1.0 - alpha;
                break;
            case VWA_FILTER_BELL:
                rb0 = 1.0 + alpha * amp;
                rb1 = -2.0 * cs;
                rb2 = 1.0 - alpha * amp;
                ra0 = 1.0 + alpha / amp;
                ra1 = -2.0 * cs;
                ra2 = 1.0 - alpha / amp;
                break;
            case VWA_FILTER_LOWSHELF: {
                const double root_a = std::sqrt(amp);
                rb0 = amp * ((amp + 1.0) - (amp - 1.0) * cs + 2.0 * root_a * alpha);
                rb1 = 2.0 * amp * ((amp - 1.0) - (amp + 1.0) * cs);
                rb2 = amp * ((amp + 1.0) - (amp - 1.0) * cs - 2.0 * root_a * alpha);
                ra0 = (amp + 1.0) + (amp - 1.0) * cs + 2.0 * root_a * alpha;
                ra1 = -2.0 * ((amp - 1.0) + (amp + 1.0) * cs);
                ra2 = (amp + 1.0) + (amp - 1.0) * cs - 2.0 * root_a * alpha;
                break;
            }
            case VWA_FILTER_HIGHSHELF:
            default: {
                const double root_a = std::sqrt(amp);
                rb0 = amp * ((amp + 1.0) + (amp - 1.0) * cs + 2.0 * root_a * alpha);
                rb1 = -2.0 * amp * ((amp - 1.0) + (amp + 1.0) * cs);
                rb2 = amp * ((amp + 1.0) + (amp - 1.0) * cs - 2.0 * root_a * alpha);
                ra0 = (amp + 1.0) - (amp - 1.0) * cs + 2.0 * root_a * alpha;
                ra1 = 2.0 * ((amp - 1.0) - (amp + 1.0) * cs);
                ra2 = (amp + 1.0) - (amp - 1.0) * cs - 2.0 * root_a * alpha;
                break;
            }
        }
        if (std::fabs(ra0) < 1e-15 || !std::isfinite(ra0)) {
            b0 = 1.0; b1 = b2 = a1 = a2 = 0.0;
        } else {
            const double inv = 1.0 / ra0;
            b0 = rb0 * inv;
            b1 = rb1 * inv;
            b2 = rb2 * inv;
            a1 = ra1 * inv;
            a2 = ra2 * inv;
        }
        if (static_cast<int32_t>(z1.size()) != channels) {
            z1.assign(channels, 0.0);
            z2.assign(channels, 0.0);
        }
    }

    void reset() noexcept {
        std::fill(z1.begin(), z1.end(), 0.0);
        std::fill(z2.begin(), z2.end(), 0.0);
    }

    inline double step(int32_t c, double x) noexcept {
        const double y = b0 * x + z1[c];
        z1[c] = b1 * x - a1 * y + z2[c];
        z2[c] = b2 * x - a2 * y;
        return y;
    }

    void flush_states() noexcept {
        for (int32_t c = 0; c < channels; ++c) {
            z1[c] = flush_denormal(z1[c]);
            z2[c] = flush_denormal(z2[c]);
        }
    }

    void process_planar(const float* in_p, float* out_p, int32_t frames) noexcept {
        for (int32_t c = 0; c < channels; ++c) {
            const float* src = in_p + static_cast<size_t>(c) * frames;
            float* dst = out_p + static_cast<size_t>(c) * frames;
            double s1 = z1[c];
            double s2 = z2[c];
            for (int32_t i = 0; i < frames; ++i) {
                const double x = static_cast<double>(src[i]);
                const double y = b0 * x + s1;
                s1 = b1 * x - a1 * y + s2;
                s2 = b2 * x - a2 * y;
                dst[i] = static_cast<float>(y);
            }
            z1[c] = flush_denormal(s1);
            z2[c] = flush_denormal(s2);
        }
    }
};

/* --- 2. Causal 1-Pole Envelope Follower --- */
struct OnePoleEnv {
    double decay = 0.0;
    double one_minus_decay = 1.0;
    double value = 0.0;

    void configure(int32_t sample_rate, double seconds) noexcept {
        const double tc = std::max(1e-6, seconds) * std::max(8000.0, static_cast<double>(sample_rate));
        decay = std::exp(-1.0 / tc);
        one_minus_decay = -std::expm1(-1.0 / tc);
    }

    void reset() noexcept { value = 0.0; }

    inline double step(double x) noexcept {
        value = decay * value + one_minus_decay * x;
        return value;
    }

    void flush() noexcept { value = flush_denormal(value); }
};

/* --- 3. Stereo-Linked Causal Compressor --- */
struct CompressorState {
    double threshold_db = -18.0;
    double slope = 0.5;
    int32_t channels = 2;
    OnePoleEnv fast;
    OnePoleEnv slow;

    void configure(double thresh_db, double ratio, double attack_ms, double release_ms, int32_t sr, int32_t ch) noexcept {
        threshold_db = clamp_d(thresh_db, -80.0, 0.0);
        const double r = clamp_d(ratio, 1.0, 20.0);
        slope = 1.0 - 1.0 / r;
        channels = std::max(1, ch);
        fast.configure(sr, clamp_d(attack_ms, 0.1, 500.0) / 1000.0);
        slow.configure(sr, clamp_d(release_ms, 1.0, 5000.0) / 1000.0);
    }

    void reset() noexcept {
        fast.reset();
        slow.reset();
    }

    void process_planar(const float* in_p, float* out_p, int32_t frames) noexcept {
        for (int32_t i = 0; i < frames; ++i) {
            double linked = 0.0;
            for (int32_t c = 0; c < channels; ++c) {
                const double a = std::fabs(static_cast<double>(in_p[static_cast<size_t>(c) * frames + i]));
                if (a > linked) linked = a;
            }
            const double level_db = 20.0 * std::log10(linked > 1e-12 ? linked : 1e-12);
            const double raw_red = level_db > threshold_db ? slope * (level_db - threshold_db) : 0.0;
            const double f = fast.step(raw_red);
            const double s = slow.step(raw_red);
            const double att_db = f > s ? f : s;
            const float gain = static_cast<float>(std::exp(-kLn10Over20 * att_db));
            for (int32_t c = 0; c < channels; ++c) {
                out_p[static_cast<size_t>(c) * frames + i] =
                    in_p[static_cast<size_t>(c) * frames + i] * gain;
            }
        }
        fast.flush();
        slow.flush();
    }

    void process_interleaved(float* buf, int32_t frames) noexcept {
        for (int32_t i = 0; i < frames; ++i) {
            float* frame = buf + static_cast<size_t>(i) * channels;
            double linked = 0.0;
            for (int32_t c = 0; c < channels; ++c) {
                const double a = std::fabs(static_cast<double>(frame[c]));
                if (a > linked) linked = a;
            }
            const double level_db = 20.0 * std::log10(linked > 1e-12 ? linked : 1e-12);
            const double raw_red = level_db > threshold_db ? slope * (level_db - threshold_db) : 0.0;
            const double f = fast.step(raw_red);
            const double s = slow.step(raw_red);
            const double att_db = f > s ? f : s;
            const float gain = static_cast<float>(std::exp(-kLn10Over20 * att_db));
            for (int32_t c = 0; c < channels; ++c) {
                frame[c] *= gain;
            }
        }
        fast.flush();
        slow.flush();
    }
};

/* --- 4. Classic Freeverb 8-Comb + 4-Allpass Stereo Room Reverb (Public Domain / MIT) --- */
struct CombFilter {
    std::vector<double> buf;
    size_t idx = 0;
    double filter_store = 0.0;

    void init(size_t len) {
        buf.assign(std::max<size_t>(1, len), 0.0);
        idx = 0;
        filter_store = 0.0;
    }

    void reset() noexcept {
        std::fill(buf.begin(), buf.end(), 0.0);
        idx = 0;
        filter_store = 0.0;
    }

    inline double process(double input, double feedback, double damp1, double damp2) noexcept {
        const double output = buf[idx];
        filter_store = flush_denormal(output * damp2 + filter_store * damp1);
        buf[idx] = flush_denormal(input + filter_store * feedback);
        if (++idx >= buf.size()) idx = 0;
        return output;
    }
};

struct AllpassFilter {
    std::vector<double> buf;
    size_t idx = 0;

    void init(size_t len) {
        buf.assign(std::max<size_t>(1, len), 0.0);
        idx = 0;
    }

    void reset() noexcept {
        std::fill(buf.begin(), buf.end(), 0.0);
        idx = 0;
    }

    inline double process(double input) noexcept {
        const double bufout = buf[idx];
        const double output = -input + bufout;
        buf[idx] = flush_denormal(input + bufout * 0.5);
        if (++idx >= buf.size()) idx = 0;
        return output;
    }
};

struct ReverbState {
    static constexpr int kNumCombs = 8;
    static constexpr int kNumAllpasses = 4;
    static constexpr double kFixedGain = 0.015;
    static constexpr double kScaleWet = 3.0;
    static constexpr double kScaleDamping = 0.4;
    static constexpr double kScaleRoom = 0.28;
    static constexpr double kOffsetRoom = 0.70;
    static constexpr int kStereoSpread = 23;

    int32_t sample_rate = 44100;
    int32_t channels = 2;
    double feedback = 0.84;
    double damp1 = 0.2;
    double damp2 = 0.8;
    double wet1 = 1.0;
    double wet2 = 0.0;
    double dry = 0.0;

    CombFilter comb_l[kNumCombs];
    CombFilter comb_r[kNumCombs];
    AllpassFilter ap_l[kNumAllpasses];
    AllpassFilter ap_r[kNumAllpasses];

    void init(int32_t sr, int32_t ch) {
        sample_rate = std::max(8000, sr);
        channels = std::max(1, ch);
        const double ratio = static_cast<double>(sample_rate) / 44100.0;
        static constexpr int kCombTunings[kNumCombs] = {1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617};
        static constexpr int kApTunings[kNumAllpasses] = {556, 441, 341, 225};
        const int spread = std::max(1, static_cast<int>(std::lround(kStereoSpread * ratio)));
        for (int i = 0; i < kNumCombs; ++i) {
            const size_t base = static_cast<size_t>(std::max(1L, std::lround(kCombTunings[i] * ratio)));
            comb_l[i].init(base);
            comb_r[i].init(base + static_cast<size_t>(spread));
        }
        for (int i = 0; i < kNumAllpasses; ++i) {
            const size_t base = static_cast<size_t>(std::max(1L, std::lround(kApTunings[i] * ratio)));
            ap_l[i].init(base);
            ap_r[i].init(base + static_cast<size_t>(spread));
        }
    }

    void set_params(double room_size, double damping, double wet_level, double dry_level, double width) noexcept {
        const double rs = clamp_d(room_size, 0.0, 1.0);
        const double dp = clamp_d(damping, 0.0, 1.0);
        const double wl = clamp_d(wet_level, 0.0, 2.0) * kScaleWet;
        const double wd = clamp_d(width, 0.0, 1.0);
        feedback = rs * kScaleRoom + kOffsetRoom;
        damp1 = dp * kScaleDamping;
        damp2 = 1.0 - damp1;
        wet1 = wl * (wd * 0.5 + 0.5);
        wet2 = wl * ((1.0 - wd) * 0.5);
        dry = clamp_d(dry_level, 0.0, 2.0);
    }

    void reset() noexcept {
        for (int i = 0; i < kNumCombs; ++i) {
            comb_l[i].reset();
            comb_r[i].reset();
        }
        for (int i = 0; i < kNumAllpasses; ++i) {
            ap_l[i].reset();
            ap_r[i].reset();
        }
    }

    inline void step_stereo(double in_l, double in_r, double& out_l, double& out_r) noexcept {
        const double mono = (in_l + in_r) * kFixedGain;
        double acc_l = 0.0;
        double acc_r = 0.0;
        for (int k = 0; k < kNumCombs; ++k) {
            acc_l += comb_l[k].process(mono, feedback, damp1, damp2);
            acc_r += comb_r[k].process(mono, feedback, damp1, damp2);
        }
        for (int k = 0; k < kNumAllpasses; ++k) {
            acc_l = ap_l[k].process(acc_l);
            acc_r = ap_r[k].process(acc_r);
        }
        out_l = acc_l * wet1 + acc_r * wet2 + in_l * dry;
        out_r = acc_r * wet1 + acc_l * wet2 + in_r * dry;
    }

    void process_planar(const float* in_p, float* out_p, int32_t frames) noexcept {
        if (channels == 1) {
            for (int32_t i = 0; i < frames; ++i) {
                const double x = static_cast<double>(in_p[i]);
                double ol = 0.0, or_ = 0.0;
                step_stereo(x, x, ol, or_);
                out_p[i] = static_cast<float>(0.5 * (ol + or_));
            }
            return;
        }
        const float* in_l = in_p;
        const float* in_r = in_p + frames;
        float* out_l = out_p;
        float* out_r = out_p + frames;
        for (int32_t i = 0; i < frames; ++i) {
            double ol = 0.0, or_ = 0.0;
            step_stereo(static_cast<double>(in_l[i]), static_cast<double>(in_r[i]), ol, or_);
            out_l[i] = static_cast<float>(ol);
            out_r[i] = static_cast<float>(or_);
        }
    }
};

/* --- 5. Zero-Latency Split-Band Vocal De-Esser --- */
struct DeesserState {
    int32_t sample_rate = 44100;
    int32_t channels = 2;
    BiquadState det_hp1;
    BiquadState det_hp2;
    BiquadState det_lp;
    BiquadState split_lp;
    OnePoleEnv power_hi;
    OnePoleEnv power_tot;
    OnePoleEnv baseline;
    OnePoleEnv attack;
    OnePoleEnv release;

    void init(int32_t sr, int32_t ch) {
        sample_rate = std::max(8000, sr);
        channels = std::max(1, ch);
        const double low_hz = std::min(4800.0, sample_rate * 0.30);
        const double high_hz = std::min(10500.0, sample_rate * 0.45);
        det_hp1.configure(VWA_FILTER_HIGHPASS, low_hz, 0.0, 0.707, sample_rate, channels);
        det_hp2.configure(VWA_FILTER_HIGHPASS, low_hz, 0.0, 0.707, sample_rate, channels);
        det_lp.configure(VWA_FILTER_LOWPASS, high_hz, 0.0, 0.707, sample_rate, channels);
        split_lp.configure(VWA_FILTER_LOWPASS, low_hz, 0.0, 0.707, sample_rate, channels);
        power_hi.configure(sample_rate, 0.003);
        power_tot.configure(sample_rate, 0.003);
        baseline.configure(sample_rate, 0.160);
        attack.configure(sample_rate, 0.003);
        release.configure(sample_rate, 0.028);
    }

    void reset() noexcept {
        det_hp1.reset();
        det_hp2.reset();
        det_lp.reset();
        split_lp.reset();
        power_hi.reset();
        power_tot.reset();
        baseline.reset();
        attack.reset();
        release.reset();
    }

    float process_interleaved(const float* in_buf, float* out_buf, int32_t frames, float strength) noexcept {
        const double st = clamp_d(static_cast<double>(strength), 0.0, 1.0);
        if (st <= 0.0 || frames <= 0) {
            if (out_buf != in_buf && frames > 0) {
                std::memcpy(out_buf, in_buf, static_cast<size_t>(frames) * channels * sizeof(float));
            }
            return 0.0f;
        }
        double peak_red_db = 0.0;
        for (int32_t i = 0; i < frames; ++i) {
            const float* src = in_buf + static_cast<size_t>(i) * channels;
            float* dst = out_buf + static_cast<size_t>(i) * channels;
            double band_e = 0.0;
            double total_e = 0.0;
            double low_vals[8];
            const int32_t nch = std::min(channels, 8);
            for (int32_t c = 0; c < nch; ++c) {
                const double x = static_cast<double>(src[c]);
                total_e += x * x;
                const double b = det_lp.step(c, det_hp2.step(c, det_hp1.step(c, x)));
                band_e += b * b;
                low_vals[c] = split_lp.step(c, x);
            }
            const double p_hi = power_hi.step(2.5 * band_e);
            const double p_tot = power_tot.step(total_e);
            const double denom = p_tot > 1e-12 ? p_tot : 1e-12;
            const double hi_frac = std::min(1.0, p_hi / denom);
            const double base = baseline.step(hi_frac);
            const double thresh = std::max(0.18, 1.25 * base);
            double target = clamp_d((hi_frac - thresh) / 0.38, 0.0, 1.0);
            target *= clamp_d((p_hi - 2e-6) / 6e-5, 0.0, 1.0);
            const double f = attack.step(target);
            const double s = release.step(target);
            const double red_db = std::min(1.0, f > s ? f : s) * (kDeesserMaxReductionDb * st);
            if (red_db > peak_red_db) peak_red_db = red_db;
            const double cut = 1.0 - std::exp(-kLn10Over20 * red_db);
            for (int32_t c = 0; c < nch; ++c) {
                const double x = static_cast<double>(src[c]);
                dst[c] = static_cast<float>(x - (x - low_vals[c]) * cut);
            }
        }
        det_hp1.flush_states();
        det_hp2.flush_states();
        det_lp.flush_states();
        split_lp.flush_states();
        power_hi.flush();
        power_tot.flush();
        baseline.flush();
        attack.flush();
        release.flush();
        return static_cast<float>(peak_red_db);
    }
};

/* --- 6. Stereo-Linked PeakGuard Limiter --- */
struct LimiterState {
    int32_t channels = 2;
    double decay = 0.9997;
    double ceiling = 0.8912509381337456; /* -1.0 dBFS */
    double env = 0.0;

    void configure(int32_t sr, int32_t ch, double ceiling_db) noexcept {
        channels = std::max(1, ch);
        const double rate = std::max(8000.0, static_cast<double>(sr));
        decay = std::exp(-1.0 / (0.100 * rate));
        ceiling = std::pow(10.0, clamp_d(ceiling_db, -24.0, 0.0) / 20.0);
    }

    void reset() noexcept { env = 0.0; }

    void process_interleaved(const float* in_buf, float* out_buf, int32_t frames) noexcept {
        for (int32_t i = 0; i < frames; ++i) {
            const float* src = in_buf + static_cast<size_t>(i) * channels;
            float* dst = out_buf + static_cast<size_t>(i) * channels;
            double peak = 0.0;
            for (int32_t c = 0; c < channels; ++c) {
                const double a = std::fabs(static_cast<double>(src[c]));
                if (a > peak) peak = a;
            }
            const double decayed = env * decay;
            env = peak > decayed ? peak : decayed;
            const float gain = (env > ceiling) ? static_cast<float>(ceiling / env) : 1.0f;
            for (int32_t c = 0; c < channels; ++c) {
                dst[c] = src[c] * gain;
            }
        }
        env = flush_denormal(env);
    }
};

/* --- 7. Sample-Exact Pre-Delay Ring Buffer --- */
struct PredelayRing {
    int32_t channels = 2;
    int32_t delay_frames = 0;
    size_t cursor = 0;
    std::vector<float> ring;

    void configure(int32_t ch, int32_t frames) {
        channels = std::max(1, ch);
        const int32_t wanted = std::max(0, frames);
        if (wanted != delay_frames) {
            delay_frames = wanted;
            cursor = 0;
            ring.assign(static_cast<size_t>(std::max(1, delay_frames)) * channels, 0.0f);
        }
    }

    void reset() noexcept {
        std::fill(ring.begin(), ring.end(), 0.0f);
        cursor = 0;
    }

    inline void push_pop(const float* in_frame, float* out_frame) noexcept {
        if (delay_frames <= 0) {
            for (int32_t c = 0; c < channels; ++c) out_frame[c] = in_frame[c];
            return;
        }
        float* slot = ring.data() + cursor * static_cast<size_t>(channels);
        for (int32_t c = 0; c < channels; ++c) {
            const float delayed = slot[c];
            slot[c] = in_frame[c];
            out_frame[c] = delayed;
        }
        if (++cursor >= static_cast<size_t>(delay_frames)) cursor = 0;
    }
};

} // namespace

struct VwaBiquadHandle     { BiquadState state; };
struct VwaCompressorHandle { CompressorState state; };
struct VwaReverbHandle     { ReverbState state; };
struct VwaDeesserHandle    { DeesserState state; };
struct VwaLimiterHandle    { LimiterState state; };

struct VwaMixChainHandle {
    int32_t sample_rate = 44100;
    int32_t channels = 2;
    VwaMixChainParams params{};
    bool configured = false;

    DeesserState deesser;
    BiquadState eq[4];
    bool eq_enabled[4] = {false, false, false, false};
    OnePoleEnv gate_env;
    double gate_thresh = 0.0;
    CompressorState comp;
    BiquadState rev_hp;
    BiquadState rev_lp;
    bool rev_hp_on = false;
    bool rev_lp_on = false;
    PredelayRing predelay;
    ReverbState reverb;
    LimiterState limiter;
    double prev_gain = 1.0;
    double prev_width = 1.0;
    std::vector<float> scratch;

    void init(int32_t sr, int32_t ch) {
        sample_rate = std::max(8000, sr);
        channels = std::max(1, std::min(ch, 8));
        deesser.init(sample_rate, channels);
        gate_env.configure(sample_rate, 0.012);
        reverb.init(sample_rate, channels);
        limiter.configure(sample_rate, channels, -1.0);
        predelay.configure(channels, 0);
    }

    void reset() noexcept {
        deesser.reset();
        for (int i = 0; i < 4; ++i) eq[i].reset();
        gate_env.reset();
        comp.reset();
        rev_hp.reset();
        rev_lp.reset();
        predelay.reset();
        reverb.reset();
        limiter.reset();
    }

    void configure(const VwaMixChainParams& p) {
        params = p;
        for (int i = 0; i < 4; ++i) {
            eq_enabled[i] = p.eq_bands[i].enabled != 0;
            if (eq_enabled[i]) {
                eq[i].configure(p.eq_bands[i].type, p.eq_bands[i].freq_hz,
                                p.eq_bands[i].gain_db, p.eq_bands[i].q,
                                sample_rate, channels);
            }
        }
        gate_thresh = std::pow(10.0, clamp_d(p.gate_threshold_db, -96.0, 0.0) / 20.0);
        if (p.comp_enabled) {
            comp.configure(p.comp_threshold_db, p.comp_ratio,
                           p.comp_attack_ms, p.comp_release_ms,
                           sample_rate, channels);
        }
        if (p.reverb_enabled) {
            rev_hp_on = p.reverb_low_cut_hz > 5.0f;
            rev_lp_on = p.reverb_high_cut_hz > 5.0f && p.reverb_high_cut_hz < sample_rate * 0.48f;
            if (rev_hp_on) rev_hp.configure(VWA_FILTER_HIGHPASS, p.reverb_low_cut_hz, 0.0, 0.707, sample_rate, channels);
            if (rev_lp_on) rev_lp.configure(VWA_FILTER_LOWPASS, p.reverb_high_cut_hz, 0.0, 0.707, sample_rate, channels);
            const int32_t delay_f = static_cast<int32_t>(std::floor(
                clamp_d(p.reverb_predelay_ms, 0.0, 250.0) * sample_rate / 1000.0 + 0.5));
            predelay.configure(channels, delay_f);
            reverb.set_params(p.reverb_room_size, p.reverb_damping,
                              p.reverb_wet, 0.0, p.reverb_width);
        }
        if (p.limiter_enabled) {
            limiter.configure(sample_rate, channels, p.limiter_ceiling_db);
        }
        if (!configured) {
            prev_gain = p.output_gain_linear;
            prev_width = p.stereo_width;
            configured = true;
        }
    }

    int32_t process(const float* in_buf, float* out_buf, int32_t frames, float* out_deess_db) noexcept {
        if (!in_buf || !out_buf || frames < 0) return -1;
        if (frames == 0) {
            if (out_deess_db) *out_deess_db = 0.0f;
            return 0;
        }
        const size_t total = static_cast<size_t>(frames) * channels;
        if (scratch.size() < total) {
            try { scratch.resize(total); } catch (...) { return -2; }
        }
        /* Slot 1: De-esser */
        const float deess_red = deesser.process_interleaved(
            in_buf, scratch.data(), frames, params.deesser_strength);
        if (out_deess_db) *out_deess_db = deess_red;

        /* Slot 2: 4-band RBJ EQ */
        for (int b = 0; b < 4; ++b) {
            if (!eq_enabled[b]) continue;
            for (int32_t i = 0; i < frames; ++i) {
                float* f = scratch.data() + static_cast<size_t>(i) * channels;
                for (int32_t c = 0; c < channels; ++c) {
                    f[c] = static_cast<float>(eq[b].step(c, static_cast<double>(f[c])));
                }
            }
            eq[b].flush_states();
        }

        /* Slot 3: Gate */
        if (params.gate_enabled && gate_thresh > 0.0) {
            for (int32_t i = 0; i < frames; ++i) {
                float* f = scratch.data() + static_cast<size_t>(i) * channels;
                double peak = 0.0;
                for (int32_t c = 0; c < channels; ++c) {
                    const double a = std::fabs(static_cast<double>(f[c]));
                    if (a > peak) peak = a;
                }
                const double env = gate_env.step(peak);
                const float g = static_cast<float>(clamp_d(env / gate_thresh, 0.0, 1.0));
                for (int32_t c = 0; c < channels; ++c) f[c] *= g;
            }
            gate_env.flush();
        }

        /* Slot 4: Compressor */
        if (params.comp_enabled) {
            comp.process_interleaved(scratch.data(), frames);
        }

        /* Slot 5: Stereo Reverb + Pre-delay (wet added onto dry * reverb_dry) */
        if (params.reverb_enabled) {
            const float dry_mix = static_cast<float>(clamp_d(params.reverb_dry, 0.0, 2.0));
            for (int32_t i = 0; i < frames; ++i) {
                float* f = scratch.data() + static_cast<size_t>(i) * channels;
                float delayed[8] = {};
                predelay.push_pop(f, delayed);
                double rl = static_cast<double>(delayed[0]);
                double rr = channels > 1 ? static_cast<double>(delayed[1]) : rl;
                if (rev_hp_on) {
                    rl = rev_hp.step(0, rl);
                    rr = channels > 1 ? rev_hp.step(1, rr) : rl;
                }
                if (rev_lp_on) {
                    rl = rev_lp.step(0, rl);
                    rr = channels > 1 ? rev_lp.step(1, rr) : rl;
                }
                double wl = 0.0, wr = 0.0;
                reverb.step_stereo(rl, rr, wl, wr);
                if (channels == 1) {
                    f[0] = f[0] * dry_mix + static_cast<float>(0.5 * (wl + wr));
                } else {
                    f[0] = f[0] * dry_mix + static_cast<float>(wl);
                    f[1] = f[1] * dry_mix + static_cast<float>(wr);
                }
            }
            if (rev_hp_on) rev_hp.flush_states();
            if (rev_lp_on) rev_lp.flush_states();
        }

        /* Smooth per-block gain & stereo width ramp (eliminates slider zipper noise) */
        const double target_gain = clamp_d(params.output_gain_linear, 0.0, 8.0);
        const double target_width = clamp_d(params.stereo_width, 0.0, 2.0);
        const double inv_n = 1.0 / static_cast<double>(frames);
        for (int32_t i = 0; i < frames; ++i) {
            const double t = static_cast<double>(i + 1) * inv_n;
            const double g = prev_gain + (target_gain - prev_gain) * t;
            const double w = prev_width + (target_width - prev_width) * t;
            float* f = scratch.data() + static_cast<size_t>(i) * channels;
            if (channels >= 2 && std::fabs(w - 1.0) > 1e-6) {
                const double mid = 0.5 * (f[0] + f[1]);
                const double side = 0.5 * (f[0] - f[1]) * w;
                f[0] = static_cast<float>((mid + side) * g);
                f[1] = static_cast<float>((mid - side) * g);
            } else {
                for (int32_t c = 0; c < channels; ++c) f[c] = static_cast<float>(f[c] * g);
            }
        }
        prev_gain = target_gain;
        prev_width = target_width;

        /* Output limiter */
        if (params.limiter_enabled) {
            limiter.process_interleaved(scratch.data(), out_buf, frames);
        } else {
            std::memcpy(out_buf, scratch.data(), total * sizeof(float));
        }
        return 0;
    }
};

/* --- C ABI Exports --- */
extern "C" {

VWA_MIX_API int32_t vwa_mixdown_core_abi(void) {
    return VWA_MIXDOWN_CORE_ABI_VERSION;
}

VWA_MIX_API VwaBiquadHandle* vwa_mix_biquad_create(
    int32_t type, double freq_hz, double gain_db, double q, int32_t sample_rate, int32_t channels) {
    auto* h = new (std::nothrow) VwaBiquadHandle();
    if (!h) return nullptr;
    h->state.configure(type, freq_hz, gain_db, q, sample_rate, channels);
    return h;
}
VWA_MIX_API void vwa_mix_biquad_reset(VwaBiquadHandle* h) { if (h) h->state.reset(); }
VWA_MIX_API int32_t vwa_mix_biquad_process(
    VwaBiquadHandle* h, const float* in_planar, float* out_planar, int32_t frames) {
    if (!h || !in_planar || !out_planar || frames < 0) return -1;
    if (frames > 0) h->state.process_planar(in_planar, out_planar, frames);
    return 0;
}
VWA_MIX_API void vwa_mix_biquad_destroy(VwaBiquadHandle* h) { delete h; }

VWA_MIX_API VwaCompressorHandle* vwa_mix_comp_create(
    double threshold_db, double ratio, double attack_ms, double release_ms,
    int32_t sample_rate, int32_t channels) {
    auto* h = new (std::nothrow) VwaCompressorHandle();
    if (!h) return nullptr;
    h->state.configure(threshold_db, ratio, attack_ms, release_ms, sample_rate, channels);
    return h;
}
VWA_MIX_API void vwa_mix_comp_reset(VwaCompressorHandle* h) { if (h) h->state.reset(); }
VWA_MIX_API int32_t vwa_mix_comp_process(
    VwaCompressorHandle* h, const float* in_planar, float* out_planar, int32_t frames) {
    if (!h || !in_planar || !out_planar || frames < 0) return -1;
    if (frames > 0) h->state.process_planar(in_planar, out_planar, frames);
    return 0;
}
VWA_MIX_API void vwa_mix_comp_destroy(VwaCompressorHandle* h) { delete h; }

VWA_MIX_API VwaReverbHandle* vwa_mix_reverb_create(
    double room_size, double damping, double wet_level, double dry_level, double width,
    int32_t sample_rate, int32_t channels) {
    auto* h = new (std::nothrow) VwaReverbHandle();
    if (!h) return nullptr;
    h->state.init(sample_rate, channels);
    h->state.set_params(room_size, damping, wet_level, dry_level, width);
    return h;
}
VWA_MIX_API void vwa_mix_reverb_reset(VwaReverbHandle* h) { if (h) h->state.reset(); }
VWA_MIX_API int32_t vwa_mix_reverb_process(
    VwaReverbHandle* h, const float* in_planar, float* out_planar, int32_t frames) {
    if (!h || !in_planar || !out_planar || frames < 0) return -1;
    if (frames > 0) h->state.process_planar(in_planar, out_planar, frames);
    return 0;
}
VWA_MIX_API void vwa_mix_reverb_destroy(VwaReverbHandle* h) { delete h; }

VWA_MIX_API VwaDeesserHandle* vwa_mix_deesser_create(int32_t sample_rate, int32_t channels) {
    auto* h = new (std::nothrow) VwaDeesserHandle();
    if (!h) return nullptr;
    h->state.init(sample_rate, channels);
    return h;
}
VWA_MIX_API void vwa_mix_deesser_reset(VwaDeesserHandle* h) { if (h) h->state.reset(); }
VWA_MIX_API int32_t vwa_mix_deesser_process(
    VwaDeesserHandle* h, const float* in_interleaved, float* out_interleaved,
    int32_t frames, float strength, float* out_peak_reduction_db) {
    if (!h || !in_interleaved || !out_interleaved || frames < 0) return -1;
    const float red = h->state.process_interleaved(in_interleaved, out_interleaved, frames, strength);
    if (out_peak_reduction_db) *out_peak_reduction_db = red;
    return 0;
}
VWA_MIX_API void vwa_mix_deesser_destroy(VwaDeesserHandle* h) { delete h; }

VWA_MIX_API VwaLimiterHandle* vwa_mix_limiter_create(int32_t sample_rate, int32_t channels, double ceiling_db) {
    auto* h = new (std::nothrow) VwaLimiterHandle();
    if (!h) return nullptr;
    h->state.configure(sample_rate, channels, ceiling_db);
    return h;
}
VWA_MIX_API void vwa_mix_limiter_reset(VwaLimiterHandle* h) { if (h) h->state.reset(); }
VWA_MIX_API int32_t vwa_mix_limiter_process(
    VwaLimiterHandle* h, const float* in_interleaved, float* out_interleaved, int32_t frames) {
    if (!h || !in_interleaved || !out_interleaved || frames < 0) return -1;
    if (frames > 0) h->state.process_interleaved(in_interleaved, out_interleaved, frames);
    return 0;
}
VWA_MIX_API void vwa_mix_limiter_destroy(VwaLimiterHandle* h) { delete h; }

VWA_MIX_API VwaMixChainHandle* vwa_mix_chain_create(int32_t sample_rate, int32_t channels) {
    auto* h = new (std::nothrow) VwaMixChainHandle();
    if (!h) return nullptr;
    h->init(sample_rate, channels);
    return h;
}
VWA_MIX_API void vwa_mix_chain_reset(VwaMixChainHandle* h) { if (h) h->reset(); }
VWA_MIX_API int32_t vwa_mix_chain_configure(VwaMixChainHandle* h, const VwaMixChainParams* params) {
    if (!h || !params) return -1;
    h->configure(*params);
    return 0;
}
VWA_MIX_API int32_t vwa_mix_chain_process(
    VwaMixChainHandle* h, const float* in_interleaved, float* out_interleaved,
    int32_t frames, float* out_deesser_reduction_db) {
    if (!h) return -1;
    return h->process(in_interleaved, out_interleaved, frames, out_deesser_reduction_db);
}
VWA_MIX_API void vwa_mix_chain_destroy(VwaMixChainHandle* h) { delete h; }

} // extern "C"
