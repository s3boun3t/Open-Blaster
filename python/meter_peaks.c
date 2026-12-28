/* SPDX-License-Identifier: GPL-2.0-only */
#include <math.h>
#include <stddef.h>
#include <stdint.h>

/* Read unaligned little-endian samples. The magnitude of -32768 is 32768. */
static inline unsigned magnitude(const unsigned char *p)
{
    unsigned v = p[0] | (p[1] << 8);
    return v < 32768 ? v : 65536 - v;
}

/* Keep the accumulated peaks across reads, left in the low word. */
uint64_t ob_peaks_s16le_v1(const unsigned char *data, size_t size, uint64_t prior)
{
    uint32_t left = prior, right = prior >> 32;
    while (size >= 4) {
        unsigned a = magnitude(data), b = magnitude(data + 2);
        if (a > left)
            left = a;
        if (b > right)
            right = b;
        data += 4;
        size -= 4;
    }
    return ((uint64_t)right << 32) | left;
}

/* Same contract as stereo, with six independent unsigned peaks in PCM order. */
void ob_peaks_s16le_51_v1(const unsigned char *data, size_t size, uint32_t peaks[6])
{
    while (size >= 12) {
        for (unsigned i = 0; i < 6; i++) {
            unsigned sample = magnitude(data + 2 * i);
            if (sample > peaks[i])
                peaks[i] = sample;
        }
        data += 12;
        size -= 12;
    }
}

struct ob_wave_front {
    double radius, spread, alpha, weight, glow;
};

struct ob_wave_state {
    int64_t last_us;
    double phase, level;
};

/* Phase is distance travelled in units of one crossing. Integrate the
 * filtered speed, never multiply the entire age by a new speed. */
unsigned ob_speaker_waves_v2(struct ob_wave_state *state, double distance, int64_t now_us,
                             double db, int testing, struct ob_wave_front fronts[4])
{
    if (!isfinite(distance) || distance <= 38 || (!testing && (!isfinite(db) || db <= -60))) {
        state->last_us = -1;
        return 0;
    }
    const double target = testing ? 1.0 : fmin(1.0, (db + 60.0) / 60.0);
    if (now_us < 0) {
        state->last_us = -1;
        fronts[0] = (struct ob_wave_front){34, .42, .8, 1 + 2 * target, 0};
        return 1;
    }
    if (state->last_us < 0) {
        state->phase = 0;
        state->level = target;
    } else if (now_us > state->last_us) {
        double seconds = (now_us - state->last_us) / 1e6;
        if (testing) {
            state->phase += seconds / .75;
        } else {
            /* Exact integral of a 160 ms exponential smoother. The frequency
             * ranges from one crossing per 3 s to one per 1.6 s. */
            const double tau = .16;
            double change = (target - state->level) * -expm1(-seconds / tau);
            double integral = target * seconds - tau * change;
            state->phase += seconds / 3 + integral * (1 / 1.6 - 1.0 / 3);
            state->level += change;
        }
        if (state->phase >= 2)
            state->phase -= floor(state->phase) - 1;
    }
    state->last_us = now_us;
    const unsigned limit = testing ? 3 : 4;
    const double level = state->level;
    double latest = floor(state->phase * limit);
    unsigned count = 0;
    for (; count < limit && count <= latest; count++) {
        double t = state->phase - (latest - count) / limit;
        fronts[count] = (struct ob_wave_front){
            28 + (distance - 38) * t, .52 - .28 * t,
            (1 - t) * (.26 + .74 * level), 1 + 2 * level, (1 - t) * level * .10
        };
    }
    return count;
}
