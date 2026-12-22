#include "sd_lut_state.h"

#include <stdio.h>
#include <string.h>

#define MOCK_ASSET_COUNT 257u
#define MOCK_STATE_PATH "0:/lut-state"
#define WIRE_HEADER_SIZE 32u

typedef struct {
    char name[SD_LUT_NAME_CAPACITY];
    uint8_t header[WIRE_HEADER_SIZE];
    size_t length;
    size_t corrupt_at;
    bool regular_file;
} mock_entry_t;

typedef struct {
    mock_entry_t entries[MOCK_ASSET_COUNT + 2];
    size_t entry_count;
    const char *directory;
    bool present;
    bool dir_open;
    size_t dir_position;
    bool file_open;
    enum { MOCK_ASSET, MOCK_READ_STATE, MOCK_WRITE_STATE } file_kind;
    const mock_entry_t *asset;
    const char *last_asset_name;
    size_t file_position;
    size_t header_only_reads;
    size_t unplug_at_dir_entry;
    size_t unplug_at_asset_byte;
    size_t unplug_at_state_byte;
    size_t read_limit;
    size_t write_limit;
    bool fail_close;
    bool state_exists;
    uint8_t state[272];
    size_t state_length;
} mock_fs_t;

typedef struct {
    mock_fs_t *fs;
    lut_wire_hdr_t header;
    size_t staged_bytes;
    size_t largest_chunk;
    size_t reject_after;
    unsigned commits;
    uint16_t strength;
    bool staging;
    bool active;
    bool reject_commit;
    bool check_pattern;
} mock_sink_t;

static mock_fs_t storage;
static mock_sink_t output;
static fs_hal_t hal;
static sd_lut_catalog_t catalog;

#define CHECK(condition) do {                                                \
    if (!(condition)) {                                                      \
        fprintf(stderr, "%s:%d: %s\n", __func__, __LINE__, #condition);         \
        return false;                                                        \
    }                                                                        \
} while (0)

static void put_le32(uint8_t *bytes, uint32_t value)
{
    for (unsigned i = 0; i < 4; ++i)
        bytes[i] = (uint8_t)(value >> (8u * i));
}

static void add_entry(const char *name, uint8_t grid, uint8_t format)
{
    mock_entry_t *entry = &storage.entries[storage.entry_count++];
    strcpy(entry->name, name);
    bool packed = format == 1;
    uint32_t length = (uint32_t)grid * grid * grid * (packed ? 4u : 6u);
    /* Independent zlib vectors for payload bytes 00 01 ... ff 00 ... . */
    uint32_t crc = grid == 17
        ? (packed ? UINT32_C(0x50ae162c) : UINT32_C(0xf667d0b7))
        : (packed ? UINT32_C(0xf28af16e) : UINT32_C(0x48590bb7));
    memcpy(entry->header, "1LUT", 4);
    entry->header[4] = 1;
    entry->header[6] = grid;
    entry->header[7] = format;
    put_le32(entry->header + 8, length);
    put_le32(entry->header + 12, crc);
    entry->header[16] = LUT_FLAG_ENABLE;
    entry->length = WIRE_HEADER_SIZE + length;
    entry->corrupt_at = SIZE_MAX;
    entry->regular_file = true;
}

static fs_hal_result_t mock_opendir(void *ctx, const char *path, void **dir)
{
    mock_fs_t *fs = ctx;
    if (!fs->present || fs->dir_open || fs->file_open ||
        strcmp(path, fs->directory) != 0)
        return FS_HAL_IO;
    fs->dir_open = true;
    fs->dir_position = 0;
    *dir = &fs->dir_open;
    return FS_HAL_OK;
}

static fs_hal_result_t mock_readdir(void *ctx, void *dir, char *name,
                                    size_t capacity, bool *is_file)
{
    mock_fs_t *fs = ctx;
    if (fs->dir_position == fs->unplug_at_dir_entry)
        fs->present = false;
    if (!fs->present || dir != &fs->dir_open || !fs->dir_open)
        return FS_HAL_IO;
    if (fs->dir_position == fs->entry_count)
        return FS_HAL_END;
    const mock_entry_t *entry = &fs->entries[fs->dir_position++];
    if (strlen(entry->name) >= capacity)
        return FS_HAL_NAME_TOO_LONG;
    strcpy(name, entry->name);
    *is_file = entry->regular_file;
    return FS_HAL_OK;
}

static fs_hal_result_t mock_closedir(void *ctx, void *dir)
{
    mock_fs_t *fs = ctx;
    if (dir != &fs->dir_open || !fs->dir_open)
        return FS_HAL_IO;
    fs->dir_open = false;
    return fs->present ? FS_HAL_OK : FS_HAL_IO;
}

static fs_hal_result_t mock_fopen(void *ctx, const char *path, const char *mode,
                                 void **file)
{
    mock_fs_t *fs = ctx;
    if (!fs->present || fs->file_open || fs->dir_open)
        return FS_HAL_IO;
    if (strcmp(path, MOCK_STATE_PATH) == 0) {
        if (strcmp(mode, "wb") == 0) {
            fs->file_kind = MOCK_WRITE_STATE;
            fs->state_exists = true;
            fs->state_length = 0;
        } else if (strcmp(mode, "rb") == 0 && fs->state_exists) {
            fs->file_kind = MOCK_READ_STATE;
        } else {
            return FS_HAL_NOT_FOUND;
        }
    } else {
        size_t dir_length = strlen(fs->directory);
        if (strcmp(mode, "rb") != 0 ||
            strncmp(path, fs->directory, dir_length) != 0)
            return FS_HAL_NOT_FOUND;
        const char *name = path + dir_length;
        if (fs->directory[dir_length - 1] != '/') {
            if (*name != '/')
                return FS_HAL_NOT_FOUND;
            ++name;
        }
        fs->asset = NULL;
        for (size_t i = 0; i < fs->entry_count; ++i) {
            if (fs->entries[i].regular_file && strcmp(name, fs->entries[i].name) == 0) {
                fs->asset = &fs->entries[i];
                break;
            }
        }
        if (fs->asset == NULL)
            return FS_HAL_NOT_FOUND;
        fs->file_kind = MOCK_ASSET;
        fs->last_asset_name = fs->asset->name;
    }
    fs->file_position = 0;
    fs->file_open = true;
    *file = &fs->file_open;
    return FS_HAL_OK;
}

static fs_hal_result_t mock_fread(void *ctx, void *file, void *bytes,
                                 size_t requested, size_t *read)
{
    mock_fs_t *fs = ctx;
    if (fs->file_kind == MOCK_ASSET &&
        fs->file_position >= fs->unplug_at_asset_byte)
        fs->present = false;
    if (!fs->present || file != &fs->file_open || !fs->file_open ||
        fs->file_kind == MOCK_WRITE_STATE)
        return FS_HAL_IO;
    size_t length = fs->file_kind == MOCK_ASSET ? fs->asset->length : fs->state_length;
    if (fs->file_position == length) {
        *read = 0;
        return FS_HAL_END;
    }
    size_t available = length - fs->file_position;
    if (requested > available)
        requested = available;
    if (requested > fs->read_limit)
        requested = fs->read_limit;
    uint8_t *out = bytes;
    for (size_t i = 0; i < requested; ++i) {
        size_t position = fs->file_position + i;
        if (fs->file_kind == MOCK_READ_STATE) {
            out[i] = fs->state[position];
        } else if (position < WIRE_HEADER_SIZE) {
            out[i] = fs->asset->header[position];
        } else {
            out[i] = (uint8_t)(position - WIRE_HEADER_SIZE);
            if (position == fs->asset->corrupt_at)
                out[i] ^= 1;
        }
    }
    fs->file_position += requested;
    *read = requested;
    return FS_HAL_OK;
}

static fs_hal_result_t mock_fwrite(void *ctx, void *file, const void *bytes,
                                  size_t requested, size_t *written)
{
    mock_fs_t *fs = ctx;
    if (fs->file_position >= fs->unplug_at_state_byte)
        fs->present = false;
    if (!fs->present || file != &fs->file_open || !fs->file_open ||
        fs->file_kind != MOCK_WRITE_STATE)
        return FS_HAL_IO;
    if (requested > fs->write_limit)
        requested = fs->write_limit;
    if (requested > sizeof(fs->state) - fs->file_position)
        return FS_HAL_IO;
    memcpy(fs->state + fs->file_position, bytes, requested);
    fs->file_position += requested;
    fs->state_length = fs->file_position;
    *written = requested;
    return FS_HAL_OK;
}

static fs_hal_result_t mock_fclose(void *ctx, void *file)
{
    mock_fs_t *fs = ctx;
    if (file != &fs->file_open || !fs->file_open)
        return FS_HAL_IO;
    fs->file_open = false;
    if (fs->file_kind == MOCK_ASSET && fs->file_position == WIRE_HEADER_SIZE)
        ++fs->header_only_reads;
    return fs->present && !fs->fail_close ? FS_HAL_OK : FS_HAL_IO;
}

static void sink_bypass(void *ctx)
{
    mock_sink_t *sink = ctx;
    sink->active = false;
    sink->staging = false;
    sink->staged_bytes = 0;
}

static bool sink_begin(void *ctx, const lut_wire_hdr_t *header)
{
    mock_sink_t *sink = ctx;
    if (sink->active || sink->staging || header->magic != LUT_WIRE_MAGIC ||
        header->version != LUT_WIRE_VERSION)
        return false;
    sink->header = *header;
    sink->staging = true;
    return true;
}

static bool sink_write(void *ctx, const uint8_t *bytes, size_t length)
{
    mock_sink_t *sink = ctx;
    if (!sink->staging || sink->active || length == 0 || length > 512 ||
        length > sink->header.payload_size - sink->staged_bytes ||
        sink->staged_bytes >= sink->reject_after)
        return false;
    if (sink->check_pattern) {
        for (size_t i = 0; i < length; ++i) {
            if (bytes[i] != (uint8_t)(sink->staged_bytes + i))
                return false;
        }
    }
    if (length > sink->largest_chunk)
        sink->largest_chunk = length;
    sink->staged_bytes += length;
    return true;
}

static bool sink_commit(void *ctx, uint16_t strength, bool enabled)
{
    mock_sink_t *sink = ctx;
    if (!sink->staging || sink->active || sink->fs->file_open ||
        sink->staged_bytes != sink->header.payload_size || sink->reject_commit)
        return false;
    sink->staging = false;
    sink->active = enabled;
    sink->strength = strength;
    ++sink->commits;
    return true;
}

static bool attach(void)
{
    const sd_lut_sink_t sink = {&output, sink_bypass, sink_begin, sink_write,
                                sink_commit};
    return sd_lut_catalog_init(&catalog, &hal, storage.directory, &sink) == SD_LUT_OK;
}

static bool reset(const char *directory)
{
    memset(&storage, 0, sizeof(storage));
    storage.directory = directory;
    storage.present = true;
    storage.unplug_at_dir_entry = SIZE_MAX;
    storage.unplug_at_asset_byte = SIZE_MAX;
    storage.unplug_at_state_byte = SIZE_MAX;
    storage.read_limit = 73;
    storage.write_limit = 5;
    hal = (fs_hal_t){&storage, mock_opendir, mock_readdir, mock_closedir,
                     mock_fopen, mock_fread, mock_fwrite, mock_fclose};
    output = (mock_sink_t){.fs = &storage, .reject_after = SIZE_MAX, .check_pattern = true};
    return attach();
}

static bool is_bypassed(void)
{
    sd_lut_selection_t selection;
    return !output.active && !output.staging && output.staged_bytes == 0 &&
           !sd_lut_catalog_selection(&catalog, &selection) &&
           !storage.dir_open && !storage.file_open;
}

static void populate_shuffled(void)
{
    for (unsigned i = 0; i < MOCK_ASSET_COUNT; ++i) {
        unsigned rank = (i * 97u + 37u) % MOCK_ASSET_COUNT;
        char name[32];
        (void)snprintf(name, sizeof(name), "lut-%03u.binlut", rank);
        add_entry(name, rank % 7u == 0 ? 33 : 17, (uint8_t)(rank % 3u));
    }
}

static bool test_sorted_catalog_257(void)
{
    CHECK(reset("0:/LUTS"));
    populate_shuffled();
    add_entry("ignore.txt", 17, 0);
    add_entry("directory.binlut", 17, 0);
    storage.entries[MOCK_ASSET_COUNT + 1].regular_file = false;
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    CHECK(sd_lut_catalog_count(&catalog) == MOCK_ASSET_COUNT);
    CHECK(storage.header_only_reads == MOCK_ASSET_COUNT);
    CHECK(output.commits == 0 && is_bypassed());
    for (unsigned i = 0; i < MOCK_ASSET_COUNT; ++i) {
        char expected[32];
        (void)snprintf(expected, sizeof(expected), "lut-%03u.binlut", i);
        const char *name;
        CHECK(sd_lut_catalog_name(&catalog, i, &name) == SD_LUT_OK);
        CHECK(strcmp(name, expected) == 0);
    }
    const char *name;
    CHECK(sd_lut_catalog_name(&catalog, SIZE_MAX, &name) == SD_LUT_NOT_FOUND);
    CHECK(name == NULL);
    return true;
}

static bool load_rank(unsigned rank, uint8_t grid, uint8_t format)
{
    CHECK(reset("0:/LUTS/"));
    populate_shuffled();
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    storage.read_limit = 17;
    CHECK(sd_lut_catalog_load(&catalog, rank, 537, true) == SD_LUT_OK);
    char expected[32];
    (void)snprintf(expected, sizeof(expected), "lut-%03u.binlut", rank);
    CHECK(strcmp(storage.last_asset_name, expected) == 0);
    CHECK(output.header.grid_size == grid && output.header.pixel_fmt == format);
    CHECK(output.commits == 1 && output.active && output.strength == 537);
    CHECK(output.largest_chunk == 512 && output.staged_bytes == output.header.payload_size);
    sd_lut_selection_t selection;
    CHECK(sd_lut_catalog_selection(&catalog, &selection));
    CHECK(selection.enabled && selection.strength_permille == 537);
    return true;
}

static bool test_load_first(void) { return load_rank(0, 33, 0); }
static bool test_load_fifth(void) { return load_rank(4, 17, 1); }
static bool test_load_hundredth(void) { return load_rank(99, 17, 0); }
static bool test_load_hundred_fiftieth(void) { return load_rank(149, 17, 2); }

static bool test_empty_directory(void)
{
    CHECK(reset("0:/LUTS"));
    add_entry("one.binlut", 17, 2);
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    CHECK(sd_lut_catalog_load(&catalog, 0, 1000, true) == SD_LUT_OK);
    storage.entry_count = 0;
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    CHECK(sd_lut_catalog_count(&catalog) == 0);
    CHECK(sd_lut_catalog_load(&catalog, 0, 1000, true) == SD_LUT_NOT_FOUND);
    CHECK(is_bypassed());
    return true;
}

static bool test_late_duplicate(void)
{
    for (unsigned alias = 0; alias < 2; ++alias) {
        CHECK(reset("0:/LUTS"));
        populate_shuffled();
        add_entry(alias ? "LUT-239.BINLUT" : "lut-239.binlut", 17, 2);
        CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_CONFLICT);
        CHECK(sd_lut_catalog_count(&catalog) == 0 && is_bypassed());
    }
    return true;
}

static bool test_case_folded_names(void)
{
    CHECK(reset("0:/LUTS"));
    add_entry("z.BINLUT", 33, 1);
    add_entry("B.binlut", 17, 0);
    add_entry("a.binlut", 17, 1);
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    const char *name;
    CHECK(sd_lut_catalog_name(&catalog, 0, &name) == SD_LUT_OK &&
          strcmp(name, "a.binlut") == 0);
    CHECK(sd_lut_catalog_name(&catalog, 1, &name) == SD_LUT_OK &&
          strcmp(name, "B.binlut") == 0);
    CHECK(sd_lut_catalog_load(&catalog, 2, 1, true) == SD_LUT_OK);
    CHECK(strcmp(storage.last_asset_name, "z.BINLUT") == 0);
    CHECK(output.header.payload_size == 143748);
    return true;
}

static bool test_exact_page_boundary(void)
{
    CHECK(reset("0:/LUTS"));
    populate_shuffled();
    storage.entry_count = 2 * SD_LUT_PAGE_ENTRIES;
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    CHECK(sd_lut_catalog_count(&catalog) == 2 * SD_LUT_PAGE_ENTRIES);
    CHECK(sd_lut_catalog_load(&catalog, storage.entry_count - 1, 1000, true) == SD_LUT_OK);
    CHECK(sd_lut_catalog_load(&catalog, storage.entry_count, 1000, true) == SD_LUT_NOT_FOUND);
    CHECK(is_bypassed());
    return true;
}

static bool test_max_name_and_path(void)
{
    char directory[SD_LUT_DIR_CAPACITY];
    memset(directory, 'd', sizeof(directory) - 1);
    directory[sizeof(directory) - 1] = '\0';
    CHECK(reset(directory));
    char name[SD_LUT_NAME_CAPACITY];
    memset(name, 'n', sizeof(name));
    memcpy(name + sizeof(name) - sizeof(".binlut"), ".binlut", sizeof(".binlut"));
    add_entry(name, 17, 1);
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    CHECK(sd_lut_catalog_load(&catalog, 0, 500, true) == SD_LUT_OK);
    CHECK(sd_lut_state_save(&catalog, MOCK_STATE_PATH) == SD_LUT_OK);
    CHECK(storage.state_length == 271);
    CHECK(attach());
    CHECK(sd_lut_state_restore(&catalog, MOCK_STATE_PATH) == SD_LUT_OK);
    CHECK(output.active && strcmp(storage.last_asset_name, name) == 0);
    return true;
}

static bool test_corrupt_headers(void)
{
    const uint8_t invalid_fields[] = {0, 4, 6, 7, 8, 19};
    for (size_t i = 0; i <= sizeof(invalid_fields); ++i) {
        CHECK(reset("0:/LUTS"));
        add_entry("bad.binlut", 17, 0);
        if (i == sizeof(invalid_fields))
            storage.entries[0].length = WIRE_HEADER_SIZE - 1;
        else
            storage.entries[0].header[invalid_fields[i]] ^= 0x80;
        CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_INVALID_DATA);
        CHECK(sd_lut_catalog_count(&catalog) == 0 && is_bypassed());
    }
    return true;
}

static bool test_payload_integrity(void)
{
    for (unsigned kind = 0; kind < 4; ++kind) {
        CHECK(reset("0:/LUTS"));
        add_entry("lut.binlut", 17, 0);
        CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
        CHECK(sd_lut_catalog_load(&catalog, 0, 1000, true) == SD_LUT_OK);
        if (kind == 0)
            --storage.entries[0].length;
        else if (kind == 1)
            ++storage.entries[0].length;
        else if (kind == 2)
            storage.entries[0].header[12] ^= 1;
        else {
            storage.entries[0].corrupt_at = WIRE_HEADER_SIZE + 2048u;
            output.check_pattern = false;
        }
        CHECK(sd_lut_catalog_load(&catalog, 0, 1000, true) == SD_LUT_INVALID_DATA);
        CHECK(output.commits == 1 && output.largest_chunk == 512 && is_bypassed());
        CHECK(sd_lut_catalog_count(&catalog) == 0);
    }
    return true;
}

static bool test_removed_during_scan(void)
{
    CHECK(reset("0:/LUTS"));
    populate_shuffled();
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    CHECK(sd_lut_catalog_load(&catalog, 200, 1000, true) == SD_LUT_OK);
    storage.unplug_at_dir_entry = 9;
    const char *name;
    CHECK(sd_lut_catalog_name(&catalog, 0, &name) == SD_LUT_IO);
    CHECK(!storage.present && is_bypassed());
    CHECK(sd_lut_catalog_count(&catalog) == 0);
    return true;
}

static bool test_removed_during_stream(void)
{
    CHECK(reset("0:/LUTS"));
    add_entry("lut.binlut", 33, 2);
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    storage.unplug_at_asset_byte = 2048;
    CHECK(sd_lut_catalog_load(&catalog, 0, 1000, true) == SD_LUT_IO);
    CHECK(!storage.present && output.largest_chunk == 512 && output.commits == 0);
    CHECK(sd_lut_catalog_count(&catalog) == 0 && is_bypassed());
    storage.present = true;
    storage.unplug_at_asset_byte = SIZE_MAX;
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    CHECK(sd_lut_catalog_load(&catalog, 0, 1000, true) == SD_LUT_OK);
    CHECK(output.active);
    return true;
}

static bool test_idle_media_change(void)
{
    CHECK(reset("0:/LUTS"));
    add_entry("lut.binlut", 17, 2);
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    CHECK(sd_lut_catalog_load(&catalog, 0, 1000, true) == SD_LUT_OK);
    storage.present = false;
    sd_lut_catalog_invalidate(&catalog);
    CHECK(sd_lut_catalog_count(&catalog) == 0 && is_bypassed());
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_IO);
    return true;
}

static bool test_close_error_before_commit(void)
{
    CHECK(reset("0:/LUTS"));
    add_entry("lut.binlut", 17, 0);
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    storage.fail_close = true;
    CHECK(sd_lut_catalog_load(&catalog, 0, 1000, true) == SD_LUT_IO);
    CHECK(output.commits == 0 && output.largest_chunk == 512 && is_bypassed());
    return true;
}

static bool test_sink_rejection(void)
{
    CHECK(reset("0:/LUTS"));
    add_entry("lut.binlut", 17, 0);
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    output.reject_after = 512;
    CHECK(sd_lut_catalog_load(&catalog, 0, 1000, true) == SD_LUT_SINK_ERROR);
    CHECK(is_bypassed() && sd_lut_catalog_count(&catalog) == 1);
    output.reject_after = SIZE_MAX;
    output.reject_commit = true;
    CHECK(sd_lut_catalog_load(&catalog, 0, 1000, true) == SD_LUT_SINK_ERROR);
    CHECK(is_bypassed() && output.commits == 0);
    output.reject_commit = false;
    CHECK(sd_lut_catalog_load(&catalog, 0, 1000, true) == SD_LUT_OK && output.active);
    CHECK(sd_lut_catalog_load(&catalog, 0, 1001, true) == SD_LUT_INVALID_ARGUMENT);
    CHECK(is_bypassed());
    return true;
}

static bool test_reboot_restore(void)
{
    static const uint8_t expected[] = {
        0x53, 0x4c, 0x53, 0x31, 0x59, 0x90, 0x9d, 0xed,
        0xa7, 0x02, 0x01, 0x0e, 0x6c, 0x75, 0x74, 0x2d,
        0x31, 0x34, 0x39, 0x2e, 0x62, 0x69, 0x6e, 0x6c,
        0x75, 0x74, 0x84, 0x5d, 0xc5, 0xd8,
    };
    CHECK(reset("0:/LUTS"));
    populate_shuffled();
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    CHECK(sd_lut_catalog_load(&catalog, 149, 679, true) == SD_LUT_OK);
    CHECK(sd_lut_state_save(&catalog, MOCK_STATE_PATH) == SD_LUT_OK);
    CHECK(storage.state_length == sizeof(expected));
    CHECK(memcmp(storage.state, expected, sizeof(expected)) == 0);
    /* Remove a preceding entry, so the restored name has a different rank. */
    storage.entries[0].regular_file = false;
    CHECK(attach());
    CHECK(is_bypassed() && sd_lut_catalog_count(&catalog) == 0);
    CHECK(sd_lut_state_restore(&catalog, MOCK_STATE_PATH) == SD_LUT_OK);
    CHECK(strcmp(storage.last_asset_name, "lut-149.binlut") == 0);
    const char *restored_name;
    CHECK(sd_lut_catalog_name(&catalog, 148, &restored_name) == SD_LUT_OK);
    CHECK(strcmp(restored_name, "lut-149.binlut") == 0);
    CHECK(output.active && output.strength == 679 && output.commits == 2);
    sd_lut_selection_t selection;
    CHECK(sd_lut_catalog_selection(&catalog, &selection));
    CHECK(selection.filename_hash == UINT32_C(0xed9d9059));
    return true;
}

static bool test_restore_disabled(void)
{
    CHECK(reset("0:/LUTS"));
    add_entry("lut.binlut", 17, 1);
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    CHECK(sd_lut_catalog_load(&catalog, 0, 0, false) == SD_LUT_OK);
    CHECK(sd_lut_state_save(&catalog, MOCK_STATE_PATH) == SD_LUT_OK);
    CHECK(attach());
    CHECK(sd_lut_state_restore(&catalog, MOCK_STATE_PATH) == SD_LUT_OK);
    sd_lut_selection_t selection;
    CHECK(sd_lut_catalog_selection(&catalog, &selection));
    CHECK(!selection.enabled && selection.strength_permille == 0 && !output.active);
    return true;
}

static bool test_deleted_and_hash_collision(void)
{
    CHECK(reset("0:/LUTS"));
    add_entry("b1ee4438aed8.binlut", 17, 0);
    add_entry("a7b7d3e217eb.binlut", 17, 1);
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    CHECK(sd_lut_catalog_load(&catalog, 0, 1000, true) == SD_LUT_OK);
    sd_lut_selection_t other;
    CHECK(sd_lut_catalog_selection(&catalog, &other));
    CHECK(sd_lut_catalog_load(&catalog, 1, 1000, true) == SD_LUT_OK);
    sd_lut_selection_t saved;
    CHECK(sd_lut_catalog_selection(&catalog, &saved));
    CHECK(other.filename_hash == saved.filename_hash);
    CHECK(sd_lut_state_save(&catalog, MOCK_STATE_PATH) == SD_LUT_OK);
    CHECK(attach());
    CHECK(sd_lut_state_restore(&catalog, MOCK_STATE_PATH) == SD_LUT_OK);
    CHECK(strcmp(storage.last_asset_name, storage.entries[0].name) == 0);
    storage.entries[0].regular_file = false;
    CHECK(attach());
    CHECK(sd_lut_state_restore(&catalog, MOCK_STATE_PATH) == SD_LUT_NOT_FOUND);
    CHECK(sd_lut_catalog_count(&catalog) == 1 && is_bypassed());
    return true;
}

static bool test_missing_and_bad_state(void)
{
    CHECK(reset("0:/LUTS"));
    add_entry("lut.binlut", 17, 0);
    CHECK(sd_lut_state_restore(&catalog, MOCK_STATE_PATH) == SD_LUT_NOT_FOUND);
    CHECK(is_bypassed());
    CHECK(sd_lut_catalog_load(&catalog, 0, 337, true) == SD_LUT_OK);
    CHECK(sd_lut_state_save(&catalog, MOCK_STATE_PATH) == SD_LUT_OK);
    storage.state[8] ^= 1;
    CHECK(sd_lut_state_restore(&catalog, MOCK_STATE_PATH) == SD_LUT_INVALID_DATA);
    CHECK(is_bypassed());
    storage.state[8] ^= 1;
    ++storage.state_length;
    CHECK(sd_lut_state_restore(&catalog, MOCK_STATE_PATH) == SD_LUT_INVALID_DATA);
    CHECK(is_bypassed());
    storage.state_length -= 2;
    CHECK(sd_lut_state_restore(&catalog, MOCK_STATE_PATH) == SD_LUT_INVALID_DATA);
    CHECK(is_bypassed());
    return true;
}

static bool test_removed_during_save(void)
{
    CHECK(reset("0:/LUTS"));
    add_entry("lut.binlut", 17, 0);
    CHECK(sd_lut_catalog_refresh(&catalog) == SD_LUT_OK);
    CHECK(sd_lut_catalog_load(&catalog, 0, 337, true) == SD_LUT_OK);
    CHECK(sd_lut_state_save(&catalog, MOCK_STATE_PATH) == SD_LUT_OK);
    storage.unplug_at_state_byte = 10;
    CHECK(sd_lut_state_save(&catalog, MOCK_STATE_PATH) == SD_LUT_IO);
    CHECK(!storage.present && storage.state_length == 10 && is_bypassed());
    storage.present = true;
    CHECK(attach());
    CHECK(sd_lut_state_restore(&catalog, MOCK_STATE_PATH) == SD_LUT_INVALID_DATA);
    CHECK(is_bypassed());
    return true;
}

int main(void)
{
    const struct {
        const char *name;
        bool (*run)(void);
    } tests[] = {
        {"257 sorted entries, headers and filtering", test_sorted_catalog_257},
        {"load entry 1", test_load_first},
        {"load entry 5", test_load_fifth},
        {"load entry 100", test_load_hundredth},
        {"load entry 150", test_load_hundred_fiftieth},
        {"empty directory", test_empty_directory},
        {"late exact and case-folded duplicates", test_late_duplicate},
        {"case-folded sort and suffix", test_case_folded_names},
        {"exact page boundary", test_exact_page_boundary},
        {"maximum name and path", test_max_name_and_path},
        {"malformed and truncated headers", test_corrupt_headers},
        {"truncated, oversized and CRC-invalid payloads", test_payload_integrity},
        {"card removal during indexing", test_removed_during_scan},
        {"card removal during streaming and reinsertion", test_removed_during_stream},
        {"idle media change", test_idle_media_change},
        {"file close failure before commit", test_close_error_before_commit},
        {"sink errors and invalid strength", test_sink_rejection},
        {"cold boot restoration after rank changes", test_reboot_restore},
        {"restore disabled selection", test_restore_disabled},
        {"deleted selection and hash collision", test_deleted_and_hash_collision},
        {"missing, corrupt and torn state", test_missing_and_bad_state},
        {"card removal during save", test_removed_during_save},
    };
    unsigned passed = 0;
    unsigned failed = 0;
    for (size_t i = 0; i < sizeof(tests) / sizeof(tests[0]); ++i) {
        bool pass = tests[i].run();
        printf("%s %s\n", pass ? "PASS" : "FAIL", tests[i].name);
        if (pass)
            ++passed;
        else
            ++failed;
    }
    printf("%u passed, %u failed, catalog storage %zu bytes\n", passed, failed,
           sizeof(catalog));
    return failed != 0;
}
