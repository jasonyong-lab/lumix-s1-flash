#include "sd_lut_internal.h"

#include <string.h>

#define SD_LUT_STREAM_CHUNK 512u
#define SD_LUT_PATH_CAPACITY (SD_LUT_DIR_CAPACITY + SD_LUT_NAME_CAPACITY)
#define SD_LUT_WIRE_FLAGS (LUT_FLAG_ENABLE | LUT_FLAG_COMMIT_NOW | LUT_FLAG_BYPASS)

_Static_assert(sizeof(lut_wire_hdr_t) == 32, "LUT wire header size");
_Static_assert(sizeof(sd_lut_catalog_t) <= 8192, "Catalog storage budget");

uint32_t sd_lut_crc32_update(uint32_t crc, const uint8_t *bytes, size_t length)
{
    while (length-- != 0) {
        crc ^= *bytes++;
        for (unsigned bit = 0; bit < 8; ++bit) {
            uint32_t mask = 0u - (crc & 1u);
            crc = (crc >> 1) ^ (UINT32_C(0xedb88320) & mask);
        }
    }
    return crc;
}

uint32_t sd_lut_name_hash(const char *name)
{
    uint32_t hash = UINT32_C(2166136261);
    while (*name != '\0') {
        hash ^= (uint8_t)*name++;
        hash *= UINT32_C(16777619);
    }
    return hash;
}

sd_lut_result_t sd_lut_read_exact(const fs_hal_t *fs, void *file, uint8_t *bytes,
                                  size_t length)
{
    while (length != 0) {
        size_t read = 0;
        fs_hal_result_t result = fs->fread(fs->ctx, file, bytes, length, &read);
        if (result == FS_HAL_END && read == 0)
            return SD_LUT_INVALID_DATA;
        if (result != FS_HAL_OK || read == 0 || read > length)
            return SD_LUT_IO;
        bytes += read;
        length -= read;
    }
    return SD_LUT_OK;
}

sd_lut_result_t sd_lut_read_end(const fs_hal_t *fs, void *file)
{
    uint8_t extra;
    size_t read = 0;
    fs_hal_result_t result = fs->fread(fs->ctx, file, &extra, 1, &read);
    if (result == FS_HAL_END && read == 0)
        return SD_LUT_OK;
    return result == FS_HAL_OK && read == 1 ? SD_LUT_INVALID_DATA : SD_LUT_IO;
}

static void bypass(sd_lut_catalog_t *catalog)
{
    catalog->selected = false;
    if (catalog->sink.bypass != NULL)
        catalog->sink.bypass(catalog->sink.ctx);
}

void sd_lut_catalog_invalidate(sd_lut_catalog_t *catalog)
{
    if (catalog != NULL) {
        catalog->count = 0;
        catalog->page_start = 0;
        catalog->page_length = 0;
        bypass(catalog);
    }
}

sd_lut_result_t sd_lut_catalog_init(sd_lut_catalog_t *catalog, const fs_hal_t *fs,
                                    const char *directory,
                                    const sd_lut_sink_t *sink)
{
    if (catalog == NULL)
        return SD_LUT_INVALID_ARGUMENT;

    *catalog = (sd_lut_catalog_t){0};
    if (sink != NULL && sink->bypass != NULL) {
        catalog->sink = *sink;
        bypass(catalog);
    }
    if (fs == NULL || fs->opendir == NULL || fs->readdir == NULL ||
        fs->closedir == NULL || fs->fopen == NULL || fs->fread == NULL ||
        fs->fclose == NULL || directory == NULL || sink == NULL ||
        sink->bypass == NULL || sink->begin == NULL || sink->write == NULL ||
        sink->commit == NULL)
        return SD_LUT_INVALID_ARGUMENT;

    size_t length = strlen(directory);
    if (length == 0 || length >= sizeof(catalog->directory))
        return SD_LUT_INVALID_ARGUMENT;
    memcpy(catalog->directory, directory, length + 1);
    catalog->fs = fs;
    return SD_LUT_OK;
}

static unsigned char ascii_fold(unsigned char byte)
{
    if (byte >= 'A' && byte <= 'Z')
        return (unsigned char)(byte + ('a' - 'A'));
    return byte;
}

static int name_compare(const char *left, const char *right)
{
    for (;;) {
        unsigned char a = ascii_fold((unsigned char)*left++);
        unsigned char b = ascii_fold((unsigned char)*right++);
        if (a != b || a == '\0')
            return (int)a - (int)b;
    }
}

/* Keep the smallest page of names strictly after the previous page's tail. */
static sd_lut_result_t scan_page(sd_lut_catalog_t *catalog, const char *after)
{
    const fs_hal_t *fs = catalog->fs;
    void *dir = NULL;
    catalog->page_length = 0;
    if (fs->opendir(fs->ctx, catalog->directory, &dir) != FS_HAL_OK ||
        dir == NULL)
        return SD_LUT_IO;

    sd_lut_result_t result = SD_LUT_OK;
    for (;;) {
        char name[SD_LUT_NAME_CAPACITY];
        bool is_file = false;
        fs_hal_result_t read = fs->readdir(fs->ctx, dir, name, sizeof(name),
                                           &is_file);
        if (read == FS_HAL_END)
            break;
        if (read != FS_HAL_OK) {
            result = read == FS_HAL_NAME_TOO_LONG ? SD_LUT_INVALID_DATA : SD_LUT_IO;
            break;
        }
        if (!is_file)
            continue;
        const char *end = memchr(name, '\0', sizeof(name));
        if (end == NULL || end == name || strpbrk(name, "/\\:") != NULL) {
            result = SD_LUT_INVALID_DATA;
            break;
        }
        const size_t suffix_length = sizeof(".binlut") - 1u;
        if ((size_t)(end - name) <= suffix_length ||
            name_compare(end - suffix_length, ".binlut") != 0 ||
            (after != NULL && name_compare(name, after) <= 0))
            continue;

        size_t index = 0;
        while (index < catalog->page_length &&
               name_compare(catalog->page[index], name) < 0)
            ++index;
        if (index < catalog->page_length &&
            name_compare(catalog->page[index], name) == 0) {
            result = SD_LUT_CONFLICT;
            break;
        }
        if (index == SD_LUT_PAGE_ENTRIES)
            continue;
        if (catalog->page_length < SD_LUT_PAGE_ENTRIES)
            ++catalog->page_length;
        size_t move = catalog->page_length - index - 1;
        if (move != 0) {
            memmove(catalog->page[index + 1], catalog->page[index],
                    move * sizeof(catalog->page[0]));
        }
        memcpy(catalog->page[index], name, (size_t)(end - name) + 1);
    }
    if (fs->closedir(fs->ctx, dir) != FS_HAL_OK)
        return SD_LUT_IO;
    return result;
}

static sd_lut_result_t open_asset(const sd_lut_catalog_t *catalog,
                                  const char *name, void **file)
{
    char path[SD_LUT_PATH_CAPACITY];
    size_t length = strlen(catalog->directory);
    memcpy(path, catalog->directory, length);
    if (path[length - 1] != '/')
        path[length++] = '/';
    strcpy(path + length, name);

    const fs_hal_t *fs = catalog->fs;
    fs_hal_result_t result = fs->fopen(fs->ctx, path, "rb", file);
    if (result == FS_HAL_NOT_FOUND)
        return SD_LUT_NOT_FOUND;
    return result == FS_HAL_OK && *file != NULL ? SD_LUT_OK : SD_LUT_IO;
}

static sd_lut_result_t read_header(const fs_hal_t *fs, void *file,
                                   lut_wire_hdr_t *header)
{
    uint8_t bytes[sizeof(*header)];
    sd_lut_result_t result = sd_lut_read_exact(fs, file, bytes, sizeof(bytes));
    if (result != SD_LUT_OK)
        return result;

    header->magic = sd_lut_get_le32(bytes + offsetof(lut_wire_hdr_t, magic));
    header->version = sd_lut_get_le16(bytes + offsetof(lut_wire_hdr_t, version));
    header->grid_size = bytes[offsetof(lut_wire_hdr_t, grid_size)];
    header->pixel_fmt = bytes[offsetof(lut_wire_hdr_t, pixel_fmt)];
    header->payload_size = sd_lut_get_le32(bytes + offsetof(lut_wire_hdr_t, payload_size));
    header->crc32 = sd_lut_get_le32(bytes + offsetof(lut_wire_hdr_t, crc32));
    header->flags = sd_lut_get_le32(bytes + offsetof(lut_wire_hdr_t, flags));
    memcpy(header->reserved, bytes + offsetof(lut_wire_hdr_t, reserved),
           sizeof(header->reserved));

    if (header->magic != LUT_WIRE_MAGIC || header->version != LUT_WIRE_VERSION ||
        (header->grid_size != 17 && header->grid_size != 33) ||
        header->pixel_fmt > 2 || (header->flags & ~SD_LUT_WIRE_FLAGS) != 0)
        return SD_LUT_INVALID_DATA;

    uint32_t grid = header->grid_size;
    uint32_t bytes_per_point = header->pixel_fmt == 1 ? 4u : 6u;
    if (header->payload_size != grid * grid * grid * bytes_per_point)
        return SD_LUT_INVALID_DATA;
    return SD_LUT_OK;
}

static sd_lut_result_t check_header(const sd_lut_catalog_t *catalog,
                                    const char *name)
{
    void *file = NULL;
    sd_lut_result_t result = open_asset(catalog, name, &file);
    if (result != SD_LUT_OK)
        return result;
    lut_wire_hdr_t header;
    result = read_header(catalog->fs, file, &header);
    if (catalog->fs->fclose(catalog->fs->ctx, file) != FS_HAL_OK)
        return SD_LUT_IO;
    return result;
}

static sd_lut_result_t next_page(sd_lut_catalog_t *catalog)
{
    char after[SD_LUT_NAME_CAPACITY];
    strcpy(after, catalog->page[catalog->page_length - 1]);
    catalog->page_start += catalog->page_length;
    return scan_page(catalog, after);
}

sd_lut_result_t sd_lut_catalog_refresh(sd_lut_catalog_t *catalog)
{
    if (catalog == NULL || catalog->fs == NULL)
        return SD_LUT_INVALID_ARGUMENT;

    sd_lut_catalog_invalidate(catalog);
    sd_lut_result_t result = scan_page(catalog, NULL);
    while (result == SD_LUT_OK) {
        if (catalog->page_length > SIZE_MAX - catalog->page_start) {
            result = SD_LUT_INVALID_DATA;
            break;
        }
        for (size_t i = 0; i < catalog->page_length; ++i) {
            result = check_header(catalog, catalog->page[i]);
            if (result != SD_LUT_OK)
                break;
        }
        if (result != SD_LUT_OK)
            break;
        if (catalog->page_length < SD_LUT_PAGE_ENTRIES) {
            catalog->count = catalog->page_start + catalog->page_length;
            return SD_LUT_OK;
        }
        result = next_page(catalog);
    }
    sd_lut_catalog_invalidate(catalog);
    return result;
}

size_t sd_lut_catalog_count(const sd_lut_catalog_t *catalog)
{
    return catalog == NULL ? 0 : catalog->count;
}

sd_lut_result_t sd_lut_catalog_name(sd_lut_catalog_t *catalog, size_t index,
                                    const char **name)
{
    if (catalog == NULL || catalog->fs == NULL || name == NULL)
        return SD_LUT_INVALID_ARGUMENT;
    *name = NULL;
    if (index >= catalog->count)
        return SD_LUT_NOT_FOUND;

    sd_lut_result_t result = SD_LUT_OK;
    if (index < catalog->page_start) {
        catalog->page_start = 0;
        result = scan_page(catalog, NULL);
    }
    while (result == SD_LUT_OK) {
        size_t expected = catalog->count - catalog->page_start;
        if (expected > SD_LUT_PAGE_ENTRIES)
            expected = SD_LUT_PAGE_ENTRIES;
        if (catalog->page_length != expected) {
            result = SD_LUT_INVALID_DATA;
            break;
        }
        size_t offset = index - catalog->page_start;
        if (offset < catalog->page_length) {
            *name = catalog->page[offset];
            return SD_LUT_OK;
        }
        result = next_page(catalog);
    }
    sd_lut_catalog_invalidate(catalog);
    return result;
}

static sd_lut_result_t stream_payload(sd_lut_catalog_t *catalog, void *file,
                                      const lut_wire_hdr_t *header)
{
    if (!catalog->sink.begin(catalog->sink.ctx, header))
        return SD_LUT_SINK_ERROR;

    uint8_t chunk[SD_LUT_STREAM_CHUNK];
    uint32_t crc = SD_LUT_CRC32_INIT;
    uint32_t remaining = header->payload_size;
    while (remaining != 0) {
        size_t length = remaining < sizeof(chunk) ? remaining : sizeof(chunk);
        sd_lut_result_t result = sd_lut_read_exact(catalog->fs, file, chunk, length);
        if (result != SD_LUT_OK)
            return result;
        crc = sd_lut_crc32_update(crc, chunk, length);
        if (!catalog->sink.write(catalog->sink.ctx, chunk, length))
            return SD_LUT_SINK_ERROR;
        remaining -= (uint32_t)length;
    }
    if (~crc != header->crc32)
        return SD_LUT_INVALID_DATA;
    return sd_lut_read_end(catalog->fs, file);
}

sd_lut_result_t sd_lut_catalog_load(sd_lut_catalog_t *catalog, size_t index,
                                    uint16_t strength_permille, bool enabled)
{
    if (catalog == NULL || catalog->fs == NULL)
        return SD_LUT_INVALID_ARGUMENT;
    bypass(catalog);
    if (strength_permille > SD_LUT_MAX_STRENGTH)
        return SD_LUT_INVALID_ARGUMENT;

    const char *name;
    sd_lut_result_t result = sd_lut_catalog_name(catalog, index, &name);
    if (result != SD_LUT_OK)
        return result;

    void *file = NULL;
    result = open_asset(catalog, name, &file);
    if (result == SD_LUT_OK) {
        lut_wire_hdr_t header;
        result = read_header(catalog->fs, file, &header);
        if (result == SD_LUT_OK)
            result = stream_payload(catalog, file, &header);
        if (catalog->fs->fclose(catalog->fs->ctx, file) != FS_HAL_OK)
            result = SD_LUT_IO;
    }
    if (result == SD_LUT_OK &&
        !catalog->sink.commit(catalog->sink.ctx, strength_permille, enabled))
        result = SD_LUT_SINK_ERROR;

    if (result == SD_LUT_OK) {
        catalog->selection = (sd_lut_selection_t){sd_lut_name_hash(name),
                                                  strength_permille, enabled};
        strcpy(catalog->selected_name, name);
        catalog->selected = true;
    } else if (result == SD_LUT_SINK_ERROR) {
        bypass(catalog);
    } else {
        sd_lut_catalog_invalidate(catalog);
    }
    return result;
}

bool sd_lut_catalog_selection(const sd_lut_catalog_t *catalog,
                               sd_lut_selection_t *selection)
{
    if (catalog == NULL || selection == NULL || !catalog->selected)
        return false;
    *selection = catalog->selection;
    return true;
}

sd_lut_result_t sd_lut_load_matching(sd_lut_catalog_t *catalog, const char *name,
                                     uint16_t strength_permille, bool enabled)
{
    for (size_t index = 0; index < catalog->count; ++index) {
        const char *candidate;
        sd_lut_result_t result = sd_lut_catalog_name(catalog, index, &candidate);
        if (result != SD_LUT_OK)
            return result;
        int order = name_compare(candidate, name);
        if (order >= 0) {
            if (order == 0 && strcmp(candidate, name) == 0)
                return sd_lut_catalog_load(catalog, index, strength_permille,
                                           enabled);
            break;
        }
    }
    return SD_LUT_NOT_FOUND;
}
