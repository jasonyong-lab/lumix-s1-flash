/* SPDX-License-Identifier: GPL-2.0-only
 * The compiler can lower aggregate initializers/copies to these calls even
 * in a freestanding build. Never branch into a camera libc. */
#include <stddef.h>
#ifndef S1_HOST_TEST
void *memcpy(void *restrict dst, const void *restrict src, size_t n)
{
    unsigned char *d = dst;
    const unsigned char *s = src;
    while (n--) *d++ = *s++;
    return dst;
}
void *memset(void *dst, int c, size_t n)
{
    unsigned char *d = dst;
    while (n--) *d++ = (unsigned char)c;
    return dst;
}
#endif
