/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef OB_TONE_H
#define OB_TONE_H
#include <stddef.h>
#include <stdint.h>
/* Major in upper 16 bits, minor in lower 16 bits. No public structs. */
uint32_t ob_tone_abi_v1(void);
int ob_tone_fill_v1(uint32_t channels, int32_t channel_index,
                    uint32_t frequency_hz, uint64_t start_frame,
                    uint8_t *out, size_t capacity);
#endif
