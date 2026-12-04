#ifndef CAPY_MODEL_H
#define CAPY_MODEL_H
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct { uint32_t kind; const uint8_t *data; size_t len; } capy_chat_part_v1;
typedef struct {
    uint32_t role, multipart;
    const capy_chat_part_v1 *parts;
    size_t count;
} capy_chat_message_v1;

/* cdecl, synchronous. owner is the borrowed, live spawned-process HANDLE.
 * paths is a UTF-8 JSON array of trusted absolute installation paths.
 * role: 0 system, 1 user, 2 assistant. kind: 0 UTF-8 text, 1 PNG, 2 JPEG.
 * multipart: 0 single text string, 1 an ordered array of parts.
 * original_grant is called on this thread; return exactly 1 when still valid.
 * result: positive UTF-8 byte count, -1 unsupported before dispatch, -2 denied,
 * -3 deadline, -4 terminal transport/ABI/reply error. Only -1 permits fallback.
 * output must have space for 2,000,000 bytes. It is written only on success.
 * Options: configured Gemma alias, stream=false, temperature=0.2, no schema.
 */
int32_t capy_private_chat_v1(void *owner, uint32_t pid, uint16_t port,
    const uint8_t *paths, size_t paths_len, const capy_chat_message_v1 *messages,
    size_t count, uint32_t max_tokens, uint8_t (*original_grant)(void *), void *context,
    uint8_t *output, size_t capacity);

#ifdef __cplusplus
}
#endif
#endif
