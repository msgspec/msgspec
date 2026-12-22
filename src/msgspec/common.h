#ifndef MS_COMMON_H
#define MS_COMMON_H

#ifdef __GNUC__
#define MS_LIKELY(pred) __builtin_expect(!!(pred), 1)
#define MS_UNLIKELY(pred) __builtin_expect(!!(pred), 0)
#else
#define MS_LIKELY(pred) (pred)
#define MS_UNLIKELY(pred) (pred)
#endif

#if defined(__GNUC__) && !defined(__OPTIMIZE__)
/* At -O0 (debug, sanitizer and coverage builds) the locals of each
 * force-inlined function occupy separate slots in the caller's frame, which
 * multiplies the stack used per level of nested containers. */
#define MS_INLINE inline
#define MS_NOINLINE __attribute__((noinline))
#elif defined(__GNUC__)
#define MS_INLINE __attribute__((always_inline)) inline
#define MS_NOINLINE __attribute__((noinline))
#elif defined(_MSC_VER)
#define MS_INLINE __forceinline
#define MS_NOINLINE __declspec(noinline)
#else
#define MS_INLINE inline
#define MS_NOINLINE
#endif

#endif
