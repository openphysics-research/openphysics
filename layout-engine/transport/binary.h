#pragma once
#include <stddef.h>
#include <stdint.h>

/* Private little-endian transport primitives. Errors latch; constructors use
 * temporary owners and publish only after the enclosing reader is complete. */
typedef struct {
    const uint8_t *data;
    size_t length, position;
    int error;
} lb_reader;
typedef struct {
    uint8_t *data;
    size_t length, capacity;
    int error;
} lb_writer;

uint8_t lb_read_u8(lb_reader *r);
uint32_t lb_read_u32(lb_reader *r);
uint64_t lb_read_u64(lb_reader *r);
int64_t lb_read_i64(lb_reader *r);
void lb_read_bytes(lb_reader *r, void *out, size_t size);
/* Allocate zeroed host records after checking the minimum wire size remaining.
 * Does not consume bytes. Zero count returns NULL without an error. */
void *lb_read_alloc(lb_reader *r, size_t count, size_t size, size_t wire_size);
void lb_write_u8(lb_writer *w, uint8_t value);
void lb_write_u32(lb_writer *w, uint32_t value);
void lb_write_u64(lb_writer *w, uint64_t value);
void lb_write_i64(lb_writer *w, int64_t value);
void lb_write_bytes(lb_writer *w, const void *data, size_t size);
void lb_free_writer(lb_writer *w);
