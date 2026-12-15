#include "uart.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static void check(const void *stream, size_t size, const char *const *expected,
                  size_t count) {
  const unsigned char *bytes = stream;
  struct mcud_uart rx = {0};
  size_t seen = 0;
  for (size_t i = 0; i < size; i++) {
    if (mcud_uart_push(&rx, bytes[i])) {
      assert(seen < count);
      assert(strcmp(rx.frame, expected[seen]) == 0);
      seen++;
    }
  }
  assert(seen == count);
}

int main(void) {
  const char buttons[] =
      "boot\0MMCU+PLY+PUS\r\n&MCU+VOL+042MCU+PRE+003&MCU+KEY+001\n";
  const char *events[] = {"MCU+PLY+PUS", "MCU+VOL+042", "MCU+PRE+003",
                          "MCU+KEY+001"};
  check(buttons, sizeof(buttons) - 1, events, 4);

  const char invalid[] =
      "MCU+\nMCU+MCU+PLY+PUS\0x\nMCU+VER+01\xff\nMCU+PLY+PUS";
  check(invalid, sizeof(invalid) - 1, NULL, 0);

  const char suffix[] = "MCU+PLY+PUS\n";
  char burst[1024];
  memset(burst, 'A', sizeof(burst));
  memcpy(burst, "MCU+KEY+001", 11);
  for (size_t size = 127; size <= 1000; size++) {
    memcpy(burst + size, suffix, sizeof(suffix));
    if (size == 127) {
      char max_frame[128];
      memcpy(max_frame, burst, 127);
      max_frame[127] = '\0';
      const char *both[] = {max_frame, "MCU+PLY+PUS"};
      check(burst, size + sizeof(suffix) - 1, both, 2);
    } else {
      check(burst, size + sizeof(suffix) - 1, events, 1);
    }
    memset(burst + size, 'A', sizeof(suffix));
  }
  puts("UART frame tests passed");
}
