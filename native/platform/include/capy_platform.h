#ifndef CAPY_PLATFORM_H
#define CAPY_PLATFORM_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum capy_overlay_result_v1 {
    CAPY_OVERLAY_ACCEPTED = 0,
    CAPY_OVERLAY_ABSENT = 1,
    CAPY_OVERLAY_INVALID_COMMAND = 2,
    CAPY_OVERLAY_AMBIGUOUS = 3,
    CAPY_OVERLAY_TARGET_CHANGED = 4,
    CAPY_OVERLAY_DELIVERY_UNCONFIRMED = 5,
    CAPY_OVERLAY_REJECTED = 6,
    CAPY_OVERLAY_UNVERIFIED = 7,
    CAPY_OVERLAY_DISCOVERY_UNAVAILABLE = 8,
    CAPY_OVERLAY_INTERNAL_ERROR = 9
};

/* Blocking, C calling convention. Pass ASCII bytes without a terminator.
 * A zero-length command warms the existing host (data may be NULL).
 * Other commands: show, show VIEW, hide, prep, quit. Maximum 63 bytes.
 * Only ABSENT allows the caller to use its existing absent-host startup.
 * ACCEPTED means queued by WinForms. It does not indicate WebView paint.
 */
int32_t capy_overlay_send_v1(const uint8_t *data, size_t length);

#ifdef __cplusplus
}
#endif

#endif
