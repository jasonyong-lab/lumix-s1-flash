#ifndef S1_FLASH_PANEL_H
#define S1_FLASH_PANEL_H
#include "flash_trace.h"

enum { FT_PROFILE, FT_RECORD, FT_FIRST, FT_GAPS };
void ft_panel_init(void);
void ft_panel_press(unsigned row, uint32_t sources);
/* Caller provides at least 24 bytes. Returns end pointer before NUL. */
char *ft_panel_text(unsigned row, char *out);

/* Shared internally by the menu and recorder. No lock in the event path. */
int ft_try_lock(void);
void ft_unlock(void);
int ft_start_locked(uint32_t profile, uint32_t sources);
#endif
