/* Build with mcud's include paths and libraries. Neither endpoint touches
 * hardware. */
#define _GNU_SOURCE
#include <fcntl.h>
#include <time.h>
#include <unistd.h>

static long elapsed_ms = 1000;
static int launches;

static int test_clock(clockid_t clock, struct timespec *ts) {
  (void)clock;
  ts->tv_sec = elapsed_ms / 1000;
  ts->tv_nsec = elapsed_ms % 1000 * 1000000;
  return 0;
}

#define main mcud_main
#define clock_gettime test_clock
#define fork() (++launches)
#define open(...) (-1)
#include "../openwrt/package/utils/mcud/src/mcud.c"
#undef open
#undef fork
#undef clock_gettime
#undef main

#define CHECK(expr)                                                            \
  do {                                                                         \
    if (!(expr)) {                                                             \
      fprintf(stderr, "Failed: %s\n", #expr);                                  \
      exit(1);                                                                 \
    }                                                                          \
  } while (0)
#define ID "02:22:33:44:55:66 "
#define STATUS ID "status - 1 tags:alKd\n"

static int panel[2], cli[2];

static void expect(int ms, const char *input, const char *expected) {
  char got[512];
  elapsed_ms += ms;
  CHECK(write(panel[1], input, strlen(input)) == (ssize_t)strlen(input));
  uart_read_cb(&g_uart_ufd, ULOOP_READ);
  ssize_t n = recv(cli[1], got, sizeof(got) - 1, MSG_DONTWAIT);
  if (n < 0 && errno == EAGAIN)
    n = 0;
  CHECK(n >= 0);
  got[n] = '\0';
  if (strcmp(got, expected)) {
    fprintf(stderr, "At %ld ms, %sExpected CLI [%s]; got [%s]\n", elapsed_ms,
            input, expected, got);
    exit(1);
  }
}

int main(void) {
  CHECK(socketpair(AF_UNIX, SOCK_STREAM, 0, panel) == 0);
  CHECK(socketpair(AF_UNIX, SOCK_STREAM, 0, cli) == 0);
  g_log_level = LOG_LEVEL_WARN;
  g_uart_fd = g_uart_ufd.fd = panel[0];
  g_ma_fd = cli[0];
  snprintf(g_ma_id, sizeof(g_ma_id), "02:22:33:44:55:66");
  g_ma_owns_volume = g_ma_power = g_ma_mode = 1;

  expect(0, "MCU+KEY+001\n", "");
  expect(30, "MCU+PLY+PUS\n", ID "button play_pause\n" STATUS);
  expect(119, "MCU+KEY+PLPA\n", "");
  expect(1, "MCU+PLY+PUS\n", ID "button play_pause\n" STATUS);
  expect(120, "M", "");
  expect(0, "CU+PLY+PUS\r\n", ID "button play_pause\n" STATUS);
  expect(120, "MC", "");
  expect(0, "U+PLY+PUS&", ID "button play_pause\n" STATUS);
  expect(120, "MCU", "");
  expect(0, "+PLY+PUS\n", ID "button play_pause\n" STATUS);
  expect(120, "MCU+PLY+PRV\n", ID "button rew\n" STATUS);
  expect(120, "MCU+PLY+NXT\n", ID "button fwd\n" STATUS);
  expect(120, "MCU+PLY-PUS\n", ID "button pause\n" STATUS);
  expect(120, "MCU+PLY-PLA\n", ID "button play\n" STATUS);
  expect(120, "MCU+M2S+012\n", ID "button pause\n" STATUS);
  expect(120, "MCU+PLY+PUS\n", "");
  expect(120, "MCU+M2S+013\n", "");
  g_ma_power = g_ma_mode = 0;
  expect(120, "MCU+PLY+PUS\n", "");
  expect(120, "MCU+PLM+000\nMCU+PLY+PUS\n",
         ID "power 1\n" ID "button play\n" STATUS);
  g_ma_fd = -1;
  expect(120, "MCU+PLY+PUS\n", "");
  CHECK(launches == 1);
  g_ma_owns_volume = 0;
  expect(120, "MCU+PLY+PUS\n", "");
  CHECK(launches == 2);
  return 0;
}
