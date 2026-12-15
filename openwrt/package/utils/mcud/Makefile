include $(TOPDIR)/rules.mk

PKG_NAME:=mcud
PKG_VERSION:=1.0.0
PKG_RELEASE:=1

PKG_BUILD_DIR:=$(BUILD_DIR)/$(PKG_NAME)-$(PKG_VERSION)

include $(INCLUDE_DIR)/package.mk

define Package/mcud
  SECTION:=utils
  CATEGORY:=Utilities
  TITLE:=Linkplay Secondary MCU Hardware Supervisor Daemon for Audio Pro C3
  DEPENDS:=+alsa-lib +libmosquitto +libubus +libblobmsg-json +libubox
endef

define Package/mcud/description
  Hardware Supervisor Daemon for Audio Pro Addon C3 (Linkplay A28 V01).
  Manages TAS57xx/TPA3116D2 hardware master volume with psychoacoustic curve,
  top panel buttons, battery & charging status ADC, input source switching (Wi-Fi/BT/AUX),
  ubus RPC API, watchdog, auto-sleep, and Home Assistant MQTT Discovery.
endef

define Build/Prepare
	mkdir -p $(PKG_BUILD_DIR)
	$(CP) ./src/* $(PKG_BUILD_DIR)/
endef

ifneq ($(strip $(MCUD_UART_LIB)),)
  # Resolve the C soft-float helpers before Rust's compiler_builtins archive.
  MCUD_UART_CFLAGS:=-DMCUD_RUST_UART
  MCUD_UART_LDFLAGS:=-Wl,--gc-sections -lgcc_s "$(MCUD_UART_LIB)"
endif

ifneq ($(strip $(MCUD_NATIVE_BIN)),)
# The native candidate must pass tools/test_mcud_parity.sh before packaging.
# Preserve the already stripped, tested native ELF through IPK packaging.
RSTRIP := :
define Build/Compile
	$(INSTALL_BIN) "$(MCUD_NATIVE_BIN)" $(PKG_BUILD_DIR)/mcud
endef
else
define Build/Compile
	$(TARGET_CC) $(TARGET_CFLAGS) -Wall -Wextra $(MCUD_UART_CFLAGS) \
		-o $(PKG_BUILD_DIR)/mcud $(PKG_BUILD_DIR)/mcud.c \
		$(TARGET_LDFLAGS) $(MCUD_UART_LDFLAGS) -lasound -lmosquitto -lubus -lubox -lblobmsg_json
endef
endif

# These two used to be duplicated in the image's files/ tree, which is copied
# over the rootfs after packages install and therefore won. They drifted: the
# image copy lost the -A/-Q/-G block, so a fresh flash would have shipped mcud
# with no Music Assistant CLI at all. One copy only, right here.
define Package/mcud/install
	$(INSTALL_DIR) $(1)/usr/bin
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/mcud $(1)/usr/bin/
	$(INSTALL_DIR) $(1)/etc/init.d
	$(INSTALL_BIN) ./files/mcud.init $(1)/etc/init.d/mcud
	$(INSTALL_DIR) $(1)/etc/config
	$(INSTALL_CONF) ./files/mcud.config $(1)/etc/config/mcud
endef

$(eval $(call BuildPackage,mcud))

