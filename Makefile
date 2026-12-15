# Cross-compilation Makefile for MT7628 MIPS32 LE utilities

CC := zig cc -target mipsel-linux-musleabi
CFLAGS := -static -Os -march=24kc -mtune=24kc -fno-stack-protector

# mcud normally builds inside OpenWrt (openwrt/package/utils/mcud). This target is
# only for a quick syntax/size check outside the buildroot.
MCUD_SRC := openwrt/package/utils/mcud/src/mcud.c

GENERATED := bin/mcud bin/aec_bridge

all: $(GENERATED)

bin:
	mkdir -p bin

# The SDK and optional Rust archive can change between invocations.
.PHONY: bin/mcud
bin/mcud: $(MCUD_SRC) | bin
ifneq ($(strip $(OPENWRT_BUILDROOT) $(MCUD_UART_LIB) $(wildcard openwrt-src/staging_dir)),)
	./tools/build_mcud.sh "$<" "$@"
else
	$(CC) $(CFLAGS) -o $@ $< -lasound -lmosquitto -lubus -lubox -lblobmsg_json
endif

bin/aec_bridge: services/aec_bridge.c | bin
	$(CC) $(CFLAGS) -o $@ $< -lasound -lpthread

# Historical tools require /dev/mem, which is not enabled on the C3.
bin/i2s_dump: src/i2s_dump.c | bin
	$(CC) $(CFLAGS) -o $@ $<

bin/i2s_tiny: src/i2s_tiny.c | bin
	$(CC) -static -nostdlib -Os -fno-builtin -fno-stack-protector -fno-asynchronous-unwind-tables -Wl,-e,_start -o $@ $<

clean:
	rm -f -- $(GENERATED) bin/i2s_dump bin/i2s_tiny

.PHONY: all clean
