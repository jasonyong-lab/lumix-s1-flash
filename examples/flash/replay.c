/* Synthetic S1FT round trip. No device I/O. */
#include <assert.h>
#include <stddef.h>
#include <stdio.h>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#include <sys/stat.h>
#endif
#include <string.h>
#include "flash_panel.h"

typedef char ft_events_offset[(offsetof(struct ft_buffer, events) == 60) ? 1 : -1];

static uint32_t now;
uint32_t ft_port_tick(void) { return now; }

static void check(unsigned row, const char *want)
{
    char text[24];
    char *end = ft_panel_text(row, text);
    assert(!strcmp(text, want) && end == text + strlen(want));
}

static void jpeg(uint32_t time, unsigned status, unsigned width)
{
    now = time;
    struct ft_record *r = ft_cdu_begin('A', width | (4000u << 16), 0);
    now += 2;
    ft_cdu_end(r, status);
}

int main(int argc, char **argv)
{
    if (argc != 2) return 2;
    ft_init();
    ft_panel_press(FT_RECORD, 1);
    check(FT_RECORD, "NO HOOK");
    now = 0xfffffff0u;
    ft_panel_press(FT_RECORD, 3);
    check(FT_PROFILE, "B SINGLE M");
    check(FT_RECORD, "STOP");
    now = 10;
    ft_key_event(0, 0x800, 0, 0, 0);
    jpeg(20, 6, 6000);
    jpeg(30, 1, 640);
    jpeg(60, 1, 6000);
    jpeg(260, 1, 6000);
    now = 320;
    ft_key_event(0, 0, 0, 0x800, 0);
    jpeg(470, 1, 6000);
    ft_panel_press(FT_RECORD, 3);
    ft_panel_press(FT_RECORD, 3);
    check(FT_RECORD, "RAW JPG");
    check(FT_FIRST, "50");
    check(FT_GAPS, "200/210");
#ifdef _WIN32
    /* Older MinGW runtimes reject C11 fopen mode x. Keep exclusive creation. */
    int fd = _open(argv[1], _O_BINARY | _O_WRONLY | _O_CREAT | _O_EXCL,
                   _S_IREAD | _S_IWRITE);
    if (fd < 0) return 3;
    FILE *out = _fdopen(fd, "wb");
    if (!out) _close(fd);
#else
    FILE *out = fopen(argv[1], "wbx");
#endif
    if (!out) return 3;
    size_t size = offsetof(struct ft_buffer, events) + g_flash_trace.count * sizeof(struct ft_record);
    if (fwrite(&g_flash_trace, 1, size, out) != size || fclose(out)) return 4;
    ft_panel_press(FT_PROFILE, 3);
    check(FT_RECORD, "REPLACE?");
    ft_panel_press(FT_RECORD, 3);
    check(FT_PROFILE, "C MULTI M");
    ft_key_event(0, 0x800, 0, 0, 0);
    jpeg(600, 1, 6000);
    jpeg(620, 5, 6000);
    ft_key_event(0, 0, 0, 0x800, 0);
    ft_panel_press(FT_RECORD, 3);
    check(FT_RECORD, "RETRY");
    check(FT_FIRST, "-");
    assert(ft_control(1, 1, 3) == 0);
    for (unsigned i = 0; i <= FT_CAPACITY; ++i)
        ft_key_event(0, 0x800, 0, 0, 0);
    assert(!ft_enabled());
    ft_panel_press(FT_RECORD, 3);
    check(FT_RECORD, "OVERFLOW");
    check(FT_GAPS, "-");
    return 0;
}
