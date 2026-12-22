#ifndef SD_LUT_FS_HAL_H
#define SD_LUT_FS_HAL_H

#include <stdbool.h>
#include <stddef.h>

typedef enum {
    FS_HAL_OK,
    FS_HAL_END,
    FS_HAL_NOT_FOUND,
    FS_HAL_IO,
    FS_HAL_NAME_TOO_LONG,
} fs_hal_result_t;

/*
 * Open returns OK with a non-NULL handle, or an error without a handle.
 * Close consumes the handle even on failure, including after removal.
 * readdir returns a complete NUL-terminated basename on OK and END at EOF.
 * Return NAME_TOO_LONG instead of shortening a name. is_file is true only
 * for regular files. The adapter must report media loss as IO, including
 * during iteration and reads, where END means normal exhaustion.
 * fread/fwrite use byte counts. OK means progress in [1, requested].
 * fread returns END with zero bytes at EOF. "rb" reads; "wb" truncates or
 * creates the file. A successful write close reports the adapter's flush.
 */
typedef struct {
    void *ctx;
    fs_hal_result_t (*opendir)(void *ctx, const char *path, void **dir);
    fs_hal_result_t (*readdir)(void *ctx, void *dir, char *name, size_t capacity,
                              bool *is_file);
    fs_hal_result_t (*closedir)(void *ctx, void *dir);
    fs_hal_result_t (*fopen)(void *ctx, const char *path, const char *mode,
                            void **file);
    fs_hal_result_t (*fread)(void *ctx, void *file, void *bytes, size_t requested,
                            size_t *read);
    fs_hal_result_t (*fwrite)(void *ctx, void *file, const void *bytes,
                             size_t requested, size_t *written);
    fs_hal_result_t (*fclose)(void *ctx, void *file);
} fs_hal_t;

#endif
