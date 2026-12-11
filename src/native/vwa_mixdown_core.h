/* Pure MIT C/C++17 native 5-slot vocal mixdown DSP core ABI (vwa_mixdown_core.dll). */
#ifndef VWA_MIXDOWN_CORE_H
#define VWA_MIXDOWN_CORE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#if defined(VWA_MIXDOWN_STATIC)
#  define VWA_MIX_API
#elif defined(_WIN32)
#  if defined(VWA_MIXDOWN_BUILD_DLL)
#    define VWA_MIX_API __declspec(dllexport)
#  else
#    define VWA_MIX_API __declspec(dllimport)
#  endif
#else
#  define VWA_MIX_API __attribute__((visibility("default")))
#endif

#define VWA_MIXDOWN_CORE_ABI_VERSION 1

typedef enum VwaFilterType {
    VWA_FILTER_HIGHPASS  = 0,
    VWA_FILTER_LOWPASS   = 1,
    VWA_FILTER_BELL      = 2,
    VWA_FILTER_LOWSHELF  = 3,
    VWA_FILTER_HIGHSHELF = 4
} VwaFilterType;

typedef struct VwaEqBandSpec {
    int32_t type;       /* VwaFilterType */
    int32_t enabled;    /* 0 = bypassed, nonzero = active */
    double  freq_hz;
    double  gain_db;
    double  q;
} VwaEqBandSpec;

typedef struct VwaMixChainParams {
    /* Slot 1: De-esser */
    float deesser_strength;      /* 0.0 .. 1.0 */
    /* Slot 2: 4-band RBJ EQ */
    VwaEqBandSpec eq_bands[4];
    /* Slot 3: Gate */
    int32_t gate_enabled;
    float   gate_threshold_db;   /* e.g. -60 .. -10 */
    /* Slot 4: Compressor */
    int32_t comp_enabled;
    float   comp_threshold_db;
    float   comp_ratio;
    float   comp_attack_ms;
    float   comp_release_ms;
    /* Slot 5: Stereo Reverb + Pre-delay */
    int32_t reverb_enabled;
    float   reverb_room_size;    /* 0.0 .. 1.0 */
    float   reverb_damping;      /* 0.0 .. 1.0 */
    float   reverb_wet;          /* 0.0 .. 1.0 */
    float   reverb_dry;          /* 0.0 .. 1.0 */
    float   reverb_width;        /* 0.0 .. 1.0 */
    float   reverb_predelay_ms;  /* 0.0 .. 250.0 */
    float   reverb_low_cut_hz;   /* <= 0 disables */
    float   reverb_high_cut_hz;  /* <= 0 disables */
    /* Output stage */
    float   output_gain_linear;  /* default 1.0 */
    float   stereo_width;        /* default 1.0 */
    int32_t limiter_enabled;     /* 1 = -1.0 dBFS PeakGuard */
    float   limiter_ceiling_db;  /* default -1.0 */
} VwaMixChainParams;

typedef struct VwaBiquadHandle     VwaBiquadHandle;
typedef struct VwaCompressorHandle VwaCompressorHandle;
typedef struct VwaReverbHandle     VwaReverbHandle;
typedef struct VwaDeesserHandle    VwaDeesserHandle;
typedef struct VwaLimiterHandle    VwaLimiterHandle;
typedef struct VwaMixChainHandle   VwaMixChainHandle;

VWA_MIX_API int32_t vwa_mixdown_core_abi(void);

/* --- Modular Biquad (planar channels x frames float32) --- */
VWA_MIX_API VwaBiquadHandle* vwa_mix_biquad_create(
    int32_t type, double freq_hz, double gain_db, double q, int32_t sample_rate, int32_t channels);
VWA_MIX_API void vwa_mix_biquad_reset(VwaBiquadHandle* h);
VWA_MIX_API int32_t vwa_mix_biquad_process(
    VwaBiquadHandle* h, const float* in_planar, float* out_planar, int32_t frames);
VWA_MIX_API void vwa_mix_biquad_destroy(VwaBiquadHandle* h);

/* --- Modular Compressor (planar channels x frames float32) --- */
VWA_MIX_API VwaCompressorHandle* vwa_mix_comp_create(
    double threshold_db, double ratio, double attack_ms, double release_ms,
    int32_t sample_rate, int32_t channels);
VWA_MIX_API void vwa_mix_comp_reset(VwaCompressorHandle* h);
VWA_MIX_API int32_t vwa_mix_comp_process(
    VwaCompressorHandle* h, const float* in_planar, float* out_planar, int32_t frames);
VWA_MIX_API void vwa_mix_comp_destroy(VwaCompressorHandle* h);

/* --- Modular Freeverb Stereo Room Reverb (planar channels x frames float32) --- */
VWA_MIX_API VwaReverbHandle* vwa_mix_reverb_create(
    double room_size, double damping, double wet_level, double dry_level, double width,
    int32_t sample_rate, int32_t channels);
VWA_MIX_API void vwa_mix_reverb_reset(VwaReverbHandle* h);
VWA_MIX_API int32_t vwa_mix_reverb_process(
    VwaReverbHandle* h, const float* in_planar, float* out_planar, int32_t frames);
VWA_MIX_API void vwa_mix_reverb_destroy(VwaReverbHandle* h);

/* --- Modular Vocal De-Esser (interleaved frames x channels float32) --- */
VWA_MIX_API VwaDeesserHandle* vwa_mix_deesser_create(int32_t sample_rate, int32_t channels);
VWA_MIX_API void vwa_mix_deesser_reset(VwaDeesserHandle* h);
VWA_MIX_API int32_t vwa_mix_deesser_process(
    VwaDeesserHandle* h, const float* in_interleaved, float* out_interleaved,
    int32_t frames, float strength, float* out_peak_reduction_db);
VWA_MIX_API void vwa_mix_deesser_destroy(VwaDeesserHandle* h);

/* --- Modular PeakGuard Limiter (interleaved frames x channels float32) --- */
VWA_MIX_API VwaLimiterHandle* vwa_mix_limiter_create(int32_t sample_rate, int32_t channels, double ceiling_db);
VWA_MIX_API void vwa_mix_limiter_reset(VwaLimiterHandle* h);
VWA_MIX_API int32_t vwa_mix_limiter_process(
    VwaLimiterHandle* h, const float* in_interleaved, float* out_interleaved, int32_t frames);
VWA_MIX_API void vwa_mix_limiter_destroy(VwaLimiterHandle* h);

/* --- Unified 5-Slot Single-Call Vocal Mixdown Chain (interleaved frames x channels float32) --- */
VWA_MIX_API VwaMixChainHandle* vwa_mix_chain_create(int32_t sample_rate, int32_t channels);
VWA_MIX_API void vwa_mix_chain_reset(VwaMixChainHandle* h);
VWA_MIX_API int32_t vwa_mix_chain_configure(VwaMixChainHandle* h, const VwaMixChainParams* params);
VWA_MIX_API int32_t vwa_mix_chain_process(
    VwaMixChainHandle* h, const float* in_interleaved, float* out_interleaved,
    int32_t frames, float* out_deesser_reduction_db);
VWA_MIX_API void vwa_mix_chain_destroy(VwaMixChainHandle* h);

#ifdef __cplusplus
}
#endif

#endif /* VWA_MIXDOWN_CORE_H */
