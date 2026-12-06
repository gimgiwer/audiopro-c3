# Cross-compilation Makefile for MT7628 MIPS32 LE utilities

CC := zig cc -target mipsel-linux-musleabi
CFLAGS := -static -Os -march=24kc -mtune=24kc -fno-stack-protector

# mcud normally builds inside OpenWrt (openwrt/package/utils/mcud). This target is
# only for a quick syntax/size check outside the buildroot.
MCUD_SRC := openwrt/package/utils/mcud/src/mcud.c

all: bin/i2s_dump bin/i2s_tiny bin/telnetd bin/mcud bin/aec_bridge

bin:
	mkdir -p bin

bin/mcud: $(MCUD_SRC) | bin
	@if [ -n "$(OPENWRT_BUILDROOT)" ] && [ -x tools/build_mcud.sh ]; then \
		./tools/build_mcud.sh $< $@; \
	else \
		$(CC) $(CFLAGS) -o $@ $< -lasound -lmosquitto -lubus -lubox -lblobmsg_json; \
	fi

bin/aec_bridge: services/aec_bridge.c | bin
	$(CC) $(CFLAGS) -o $@ $< -lasound -lpthread

bin/i2s_dump: src/i2s_dump.c | bin
	$(CC) $(CFLAGS) -o $@ $<

bin/i2s_tiny: src/i2s_tiny.c | bin
	$(CC) -static -nostdlib -Os -fno-builtin -fno-stack-protector -fno-asynchronous-unwind-tables -Wl,-e,_start -o $@ $<

bin/telnetd: src/telnetd.c | bin
	$(CC) $(CFLAGS) -o $@ $<

clean:
	rm -rf bin

.PHONY: all clean
