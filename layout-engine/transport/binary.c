#include "binary.h"
#include <stdlib.h>
#include <string.h>

void lb_read_bytes(lb_reader *r, void *out, size_t size) {
    if (r->error) return;
    if (size > r->length - r->position) { r->error = 1; return; }
    if (size) memcpy(out, r->data + r->position, size);
    r->position += size;
}
uint8_t lb_read_u8(lb_reader *r) {
    uint8_t value = 0;
    lb_read_bytes(r, &value, 1);
    return value;
}
uint32_t lb_read_u32(lb_reader *r) {
    uint8_t b[4] = {0};
    lb_read_bytes(r, b, sizeof b);
    return (uint32_t)b[0] | (uint32_t)b[1] << 8 | (uint32_t)b[2] << 16 |
           (uint32_t)b[3] << 24;
}
uint64_t lb_read_u64(lb_reader *r) {
    uint64_t lo = lb_read_u32(r), hi = lb_read_u32(r);
    return lo | hi << 32;
}
int64_t lb_read_i64(lb_reader *r) {
    uint64_t bits = lb_read_u64(r);
    int64_t value;
    memcpy(&value, &bits, sizeof value);
    return value;
}
void *lb_read_alloc(lb_reader *r, size_t count, size_t size, size_t wire_size) {
    if (r->error || !count) return NULL;
    if ((size && count > SIZE_MAX / size) ||
        (wire_size && count > (r->length - r->position) / wire_size)) {
        r->error = 1;
        return NULL;
    }
    void *p = calloc(count, size);
    if (!p) r->error = 1;
    return p;
}
void lb_write_bytes(lb_writer *w, const void *data, size_t size) {
    if (w->error) return;
    if (size > SIZE_MAX - w->length) { w->error = 1; return; }
    size_t required = w->length + size;
    if (required > w->capacity) {
        size_t capacity = w->capacity ? w->capacity : 256;
        while (capacity < required) {
            if (capacity > SIZE_MAX / 2) { capacity = required; break; }
            capacity *= 2;
        }
        uint8_t *grown = realloc(w->data, capacity);
        if (!grown) { w->error = 1; return; }
        w->data = grown;
        w->capacity = capacity;
    }
    if (size) memcpy(w->data + w->length, data, size);
    w->length = required;
}
void lb_write_u8(lb_writer *w, uint8_t value) { lb_write_bytes(w, &value, 1); }
void lb_write_u32(lb_writer *w, uint32_t value) {
    uint8_t b[4];
    for (unsigned i = 0; i < 4; ++i) b[i] = (uint8_t)(value >> (8 * i));
    lb_write_bytes(w, b, sizeof b);
}
void lb_write_u64(lb_writer *w, uint64_t value) {
    lb_write_u32(w, (uint32_t)value);
    lb_write_u32(w, (uint32_t)(value >> 32));
}
void lb_write_i64(lb_writer *w, int64_t value) { lb_write_u64(w, (uint64_t)value); }
void lb_free_writer(lb_writer *w) { free(w->data); *w = (lb_writer){0}; }
