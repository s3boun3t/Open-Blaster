/* SPDX-License-Identifier: GPL-2.0-only */
#include "tone.h"

#include <errno.h>
#include <fenv.h>
#include <float.h>
#include <math.h>
#include <string.h>

#if defined(__FAST_MATH__) || __FINITE_MATH_ONLY__
#error "Tone synthesis requires strict floating-point arithmetic"
#endif
_Static_assert(DBL_MANT_DIG == 53 && DBL_MAX_EXP == 1024, "binary64 required");

enum { FRAMES = 240, DURATION = 28800, RAMP = 960 };

uint32_t ob_tone_abi_v1(void)
{
    return UINT32_C(0x00010000);
}

int ob_tone_fill_v1(uint32_t channels, int32_t channel_index,
                    uint32_t frequency_hz, uint64_t start_frame,
                    uint8_t *out, size_t capacity)
{
    if ((channels != 2 && channels != 6) || channel_index < -1 ||
        channel_index >= (int32_t)channels || !out)
        return -EINVAL;
    if (channel_index >= 0 && frequency_hz != 80 && frequency_hz != 440)
        return -EINVAL;
    if (channel_index >= 0 && start_frame > UINT64_MAX - (FRAMES - 1))
        return -EOVERFLOW;

    size_t stride = 2 * channels;
    size_t size = stride * FRAMES;
    if (capacity < size)
        return -ENOSPC;
    if (capacity > PTRDIFF_MAX || (uintptr_t)out > UINTPTR_MAX - capacity)
        return -EOVERFLOW;

    if (channel_index == -1 || start_frame >= DURATION) {
        memset(out, 0, size);
        return 0;
    }

    /* Python round uses ties-to-even. Perform the complete calculation in
     * the same rounding mode, preserving the caller's floating environment. */
    fenv_t saved;
    if (feholdexcept(&saved))
        return -ENOTSUP;
    if (fesetround(FE_TONEAREST)) {
        fesetenv(&saved);
        return -ENOTSUP;
    }

    memset(out, 0, size);
    const double tau = 0x1.921fb54442d18p+2;
    const double angular = tau * frequency_hz;
    for (size_t i = 0; i < FRAMES; ++i) {
        uint64_t frame = start_frame + i;
        if (frame >= DURATION)
            break;
        double envelope = 1.;
        if (frame < RAMP)
            envelope = (double)frame / RAMP;
        else if (frame > DURATION - RAMP)
            envelope = (double)(DURATION - frame) / RAMP;

        double phase = angular * (double)frame / 48000.;
        int16_t sample = (int16_t)nearbyint(128. * envelope * sin(phase));
        uint16_t bits = (uint16_t)sample;
        size_t offset = stride * i + 2 * (size_t)channel_index;
        out[offset] = (uint8_t)bits;
        out[offset + 1] = (uint8_t)(bits >> 8);
    }

    return fesetenv(&saved) ? -ENOTSUP : 0;
}
