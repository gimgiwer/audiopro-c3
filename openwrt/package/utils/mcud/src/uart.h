#ifndef MCUD_UART_H
#define MCUD_UART_H

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

/* Zero-initialize once. Consume frame before the next byte. */
struct mcud_uart {
  uint32_t tail;
  uint8_t used;
  char frame[128];
};

#ifdef MCUD_RUST_UART
extern bool mcud_uart_push(struct mcud_uart *rx, uint8_t byte);
#else
static inline bool mcud_uart_push(struct mcud_uart *rx, uint8_t byte) {
  size_t len = rx->used;
  if (byte == '\r' || byte == '\n' || byte == '&') {
    rx->used = 0;
    rx->tail = 0;
  } else if (byte < 32 || byte > 126) {
    rx->used = 0;
    rx->tail = 0;
    return false;
  } else {
    /* Track the header even while discarding noise or an oversized frame. */
    rx->tail = (rx->tail << 8) | byte;
    if (rx->tail != UINT32_C(0x4d43552b)) { /* MCU+ */
      if (len) {
        if (len < sizeof(rx->frame))
          rx->frame[len] = (char)byte;
        if (len < UINT8_MAX)
          rx->used++;
      }
      return false;
    }
    memcpy(rx->frame, "MCU+", 4);
    rx->used = 4;
    if (len < 3)
      return false;
    len -= 3; /* M, C and U were counted in the preceding frame */
  }
  if (len <= 4 || len >= sizeof(rx->frame))
    return false;
  rx->frame[len] = '\0';
  return true;
}
#endif
#endif
