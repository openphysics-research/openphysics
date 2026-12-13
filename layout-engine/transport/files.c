#define _POSIX_C_SOURCE 200809L
#include "generation.h"
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#ifdef _WIN32
#include <windows.h>
#include <io.h>

static FILE *open_layout_file(const char *path, int writing) {
    int count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0);
    if (!count) return NULL;
    wchar_t *wide = malloc((size_t)count * sizeof(*wide));
    if (!wide) return NULL;
    FILE *file = NULL;
    if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide, count))
        file = _wfopen(wide, writing ? L"wb" : L"rb");
    free(wide);
    return file;
}
#else
static FILE *open_layout_file(const char *path, int writing) {
    return fopen(path, writing ? "wb" : "rb");
}
#endif

int load_layout_bytes(const char *path, lb_writer *out) {
    FILE *f = open_layout_file(path, 0);
    if (!f) return 1;
#ifdef _WIN32
    struct _stat64 info;
    int stat_failed = _fstat64(_fileno(f), &info);
#else
    struct stat info;
    int stat_failed = fstat(fileno(f), &info);
#endif
    lb_writer b = {0};
    int failed = 1;
    /* Bound allocations at the external file boundary, before reading counts. */
    if (stat_failed || info.st_size < 0 ||
        (uint64_t)info.st_size > UINT64_C(1073741824) || (uint64_t)info.st_size > SIZE_MAX)
        goto done;
    b.length = b.capacity = (size_t)info.st_size;
    b.data = b.length ? malloc(b.length) : NULL;
    if ((b.length && !b.data) || fread(b.data, 1, b.length, f) != b.length ||
        fgetc(f) != EOF || ferror(f)) goto done;
    failed = 0;
done:
    if (fclose(f)) failed = 1;
    if (failed) lb_free_writer(&b);
    else *out = b;
    return failed;
}

int save_layout_bytes(const char *path, const lb_writer *bytes) {
    if (bytes->error || bytes->length > UINT64_C(1073741824)) return 1;
    FILE *f = open_layout_file(path, 1);
    if (!f) return 1;
    int failed = bytes->length && fwrite(bytes->data, 1, bytes->length, f) != bytes->length;
    if (fclose(f)) failed = 1;
    return failed;
}
