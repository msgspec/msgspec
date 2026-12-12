/* Portable baseline SIMD helpers for JSON string encode, decode, and skip.
 *
 * Uses baseline x86-64 SSE2 or little-endian ARM64 NEON intrinsics with no
 * extra compiler flags or runtime CPUID dispatch. Targets without SSE2 or
 * little-endian NEON leave MS_HAS_SIMD_STR undefined and run the scalar loops
 * in _core.c unchanged.
 */
#ifndef MS_SIMD_STR_H
#define MS_SIMD_STR_H

#include <stdbool.h>
#include <stdint.h>

#include "common.h"

#if defined(__SSE2__) || defined(_M_X64) || (defined(_M_IX86_FP) && _M_IX86_FP >= 2)
#define MS_SIMD_STR_SSE2 1
#define MS_HAS_SIMD_STR 1
#include <emmintrin.h>
#if defined(_MSC_VER) && !defined(__clang__)
#include <intrin.h>
#endif
#elif defined(_MSC_VER) && !defined(__clang__) && defined(_M_ARM64)
#define MS_SIMD_STR_NEON 1
#define MS_HAS_SIMD_STR 1
#include <arm64_neon.h>
#include <intrin.h>
#elif defined(__aarch64__) && defined(__AARCH64EL__) && defined(__ARM_NEON)
#define MS_SIMD_STR_NEON 1
#define MS_HAS_SIMD_STR 1
#include <arm_neon.h>
#endif

#if defined(MS_SIMD_STR_SSE2)

static MS_INLINE unsigned int
ms_ctz32(uint32_t x) {
#if defined(_MSC_VER) && !defined(__clang__)
    unsigned long idx = 0;
    _BitScanForward(&idx, x);
    return (unsigned int)idx;
#else
    return (unsigned int)__builtin_ctz(x);
#endif
}

/* Copy 16-byte chunks from *src_p into *out_p while no byte requires JSON
 * escaping (`< 0x20`, `'"'`, or `'\\'`). Matches escape_table[256] exactly
 * (0x7F and >= 0x80 do not require escaping).
 *
 * Caller invariant: out_end - *out_p >= (src_end - *src_p) + 1, so storing
 * 16 bytes when src_end - src >= 16 is always in-bounds.
 *
 * Returns true if an escapable byte was found, leaving *src_p and *out_p
 * positioned at that byte (preceding bytes are already written to output).
 * Returns false once fewer than 16 bytes remain.
 */
static MS_INLINE bool
ms_simd_encode_json_cstr(const char **src_p, const char *src_end, char **out_p) {
    const char *src = *src_p;
    if (src_end - src < 16) {
        return false;
    }
    char *out = *out_p;
    const __m128i v_quote = _mm_set1_epi8('"');
    const __m128i v_backslash = _mm_set1_epi8('\\');
    const __m128i v_ctrl = _mm_set1_epi8(31);
    do {
        __m128i v = _mm_loadu_si128((const void *)src);
        __m128i is_quote = _mm_cmpeq_epi8(v, v_quote);
        __m128i is_backslash = _mm_cmpeq_epi8(v, v_backslash);
        __m128i is_ctrl = _mm_cmpeq_epi8(_mm_max_epu8(v, v_ctrl), v_ctrl);
        __m128i special = _mm_or_si128(_mm_or_si128(is_quote, is_backslash), is_ctrl);
        uint32_t mask = (uint32_t)_mm_movemask_epi8(special);
        _mm_storeu_si128((void *)out, v);
        if (MS_UNLIKELY(mask != 0)) {
            unsigned int offset = ms_ctz32(mask);
            *src_p = src + offset;
            *out_p = out + offset;
            return true;
        }
        src += 16;
        out += 16;
    } while (src_end - src >= 16);
    *src_p = src;
    *out_p = out;
    return false;
}

/* Scan 16-byte chunks until `"`, `\`, a control byte (< 0x20), or a non-ASCII
 * byte (>= 0x80). Matches char_is_special_or_nonascii() exactly.
 *
 * In signed 8-bit arithmetic, (int8_t)c < 32 is true iff unsigned c < 32 or
 * unsigned c >= 128, leaving 0x20..0x7F (including 0x7F DEL) unaffected.
 */
static MS_INLINE bool
ms_simd_scan_json_ascii(unsigned char **pos_p, unsigned char *end) {
    unsigned char *p = *pos_p;
    if (end - p < 16) {
        return false;
    }
    const __m128i v_quote = _mm_set1_epi8('"');
    const __m128i v_backslash = _mm_set1_epi8('\\');
    const __m128i v_ctrl = _mm_set1_epi8(32);
    do {
        __m128i v = _mm_loadu_si128((const void *)p);
        __m128i is_quote = _mm_cmpeq_epi8(v, v_quote);
        __m128i is_backslash = _mm_cmpeq_epi8(v, v_backslash);
        __m128i is_ctrl_or_nonascii = _mm_cmplt_epi8(v, v_ctrl);
        __m128i special = _mm_or_si128(
            _mm_or_si128(is_quote, is_backslash), is_ctrl_or_nonascii
        );
        uint32_t mask = (uint32_t)_mm_movemask_epi8(special);
        if (MS_UNLIKELY(mask != 0)) {
            *pos_p = p + ms_ctz32(mask);
            return true;
        }
        p += 16;
    } while (end - p >= 16);
    *pos_p = p;
    return false;
}

/* Scan 16-byte chunks until `"`, `\`, or a control byte (< 0x20), skipping
 * over non-ASCII UTF-8 bytes (>= 0x80). Matches char_is_special() exactly.
 */
static MS_INLINE bool
ms_simd_scan_json_unicode(unsigned char **pos_p, unsigned char *end) {
    unsigned char *p = *pos_p;
    if (end - p < 16) {
        return false;
    }
    const __m128i v_quote = _mm_set1_epi8('"');
    const __m128i v_backslash = _mm_set1_epi8('\\');
    const __m128i v_ctrl = _mm_set1_epi8(31);
    do {
        __m128i v = _mm_loadu_si128((const void *)p);
        __m128i is_quote = _mm_cmpeq_epi8(v, v_quote);
        __m128i is_backslash = _mm_cmpeq_epi8(v, v_backslash);
        __m128i is_ctrl = _mm_cmpeq_epi8(_mm_max_epu8(v, v_ctrl), v_ctrl);
        __m128i special = _mm_or_si128(_mm_or_si128(is_quote, is_backslash), is_ctrl);
        uint32_t mask = (uint32_t)_mm_movemask_epi8(special);
        if (MS_UNLIKELY(mask != 0)) {
            *pos_p = p + ms_ctz32(mask);
            return true;
        }
        p += 16;
    } while (end - p >= 16);
    *pos_p = p;
    return false;
}

#elif defined(MS_SIMD_STR_NEON)

static MS_INLINE unsigned int
ms_ctz64(uint64_t x) {
#if defined(_MSC_VER) && !defined(__clang__)
    unsigned long idx = 0;
    _BitScanForward64(&idx, x);
    return (unsigned int)idx;
#else
    return (unsigned int)__builtin_ctzll(x);
#endif
}

/* Collapse a 16-byte 0x00/0xFF comparison mask into a 64-bit little-endian
 * nibble mask (4 bits per lane). Lane i is non-zero iff nibble i is 0xF, so
 * the first matching byte index is ms_ctz64(mask) >> 2.
 */
static MS_INLINE uint64_t
ms_neon_nibble_mask(uint8x16_t special) {
    uint8x8_t narrowed = vshrn_n_u16(vreinterpretq_u16_u8(special), 4);
    return vget_lane_u64(vreinterpret_u64_u8(narrowed), 0);
}

static MS_INLINE bool
ms_simd_encode_json_cstr(const char **src_p, const char *src_end, char **out_p) {
    const char *src = *src_p;
    if (src_end - src < 16) {
        return false;
    }
    char *out = *out_p;
    const uint8x16_t v_quote = vdupq_n_u8('"');
    const uint8x16_t v_backslash = vdupq_n_u8('\\');
    const uint8x16_t v_ctrl = vdupq_n_u8(32);
    do {
        uint8x16_t v = vld1q_u8((const uint8_t *)src);
        uint8x16_t is_quote = vceqq_u8(v, v_quote);
        uint8x16_t is_backslash = vceqq_u8(v, v_backslash);
        uint8x16_t is_ctrl = vcltq_u8(v, v_ctrl);
        uint8x16_t special = vorrq_u8(vorrq_u8(is_quote, is_backslash), is_ctrl);
        uint64_t mask = ms_neon_nibble_mask(special);
        vst1q_u8((uint8_t *)out, v);
        if (MS_UNLIKELY(mask != 0)) {
            unsigned int offset = ms_ctz64(mask) >> 2;
            *src_p = src + offset;
            *out_p = out + offset;
            return true;
        }
        src += 16;
        out += 16;
    } while (src_end - src >= 16);
    *src_p = src;
    *out_p = out;
    return false;
}

static MS_INLINE bool
ms_simd_scan_json_ascii(unsigned char **pos_p, unsigned char *end) {
    unsigned char *p = *pos_p;
    if (end - p < 16) {
        return false;
    }
    const uint8x16_t v_quote = vdupq_n_u8('"');
    const uint8x16_t v_backslash = vdupq_n_u8('\\');
    const int8x16_t v_ctrl = vdupq_n_s8(32);
    do {
        uint8x16_t v = vld1q_u8((const uint8_t *)p);
        uint8x16_t is_quote = vceqq_u8(v, v_quote);
        uint8x16_t is_backslash = vceqq_u8(v, v_backslash);
        uint8x16_t is_ctrl_or_nonascii = vcltq_s8(vreinterpretq_s8_u8(v), v_ctrl);
        uint8x16_t special = vorrq_u8(
            vorrq_u8(is_quote, is_backslash), is_ctrl_or_nonascii
        );
        uint64_t mask = ms_neon_nibble_mask(special);
        if (MS_UNLIKELY(mask != 0)) {
            *pos_p = p + (ms_ctz64(mask) >> 2);
            return true;
        }
        p += 16;
    } while (end - p >= 16);
    *pos_p = p;
    return false;
}

static MS_INLINE bool
ms_simd_scan_json_unicode(unsigned char **pos_p, unsigned char *end) {
    unsigned char *p = *pos_p;
    if (end - p < 16) {
        return false;
    }
    const uint8x16_t v_quote = vdupq_n_u8('"');
    const uint8x16_t v_backslash = vdupq_n_u8('\\');
    const uint8x16_t v_ctrl = vdupq_n_u8(32);
    do {
        uint8x16_t v = vld1q_u8((const uint8_t *)p);
        uint8x16_t is_quote = vceqq_u8(v, v_quote);
        uint8x16_t is_backslash = vceqq_u8(v, v_backslash);
        uint8x16_t is_ctrl = vcltq_u8(v, v_ctrl);
        uint8x16_t special = vorrq_u8(vorrq_u8(is_quote, is_backslash), is_ctrl);
        uint64_t mask = ms_neon_nibble_mask(special);
        if (MS_UNLIKELY(mask != 0)) {
            *pos_p = p + (ms_ctz64(mask) >> 2);
            return true;
        }
        p += 16;
    } while (end - p >= 16);
    *pos_p = p;
    return false;
}

#endif

#endif
