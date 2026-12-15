include $(TOPDIR)/rules.mk

PKG_NAME:=c3-dbat-relay
PKG_VERSION:=0.1.0
PKG_RELEASE:=1

PKG_BUILD_DIR:=$(BUILD_DIR)/$(PKG_NAME)-$(PKG_VERSION)

include $(INCLUDE_DIR)/package.mk

define Package/c3-dbat-relay
  SECTION:=sound
  CATEGORY:=Sound
  TITLE:=Relay C3 audio features to DBAT lights
  DEPENDS:=+alsa-lib +mcud
endef

define Package/c3-dbat-relay/description
  Optional lighting-only relay and ALSA tap. UDP output requires Rust mcud
  with a confirmed live Wi-Fi source lease; the C fallback remains silent.
endef

define Build/Prepare
	mkdir -p $(PKG_BUILD_DIR)
endef

define Build/Compile
	test -f "$(C3_DBAT_RELAY_BIN)" && test -x "$(C3_DBAT_RELAY_BIN)" || { echo "Build and test C3_DBAT_RELAY_BIN first" >&2; exit 1; }
	test -f "$(C3_TAP_SO)" && test -s "$(C3_TAP_SO)" || { echo "Build and test C3_TAP_SO with the dbat-tap feature first" >&2; exit 1; }
	$(INSTALL_BIN) "$(C3_DBAT_RELAY_BIN)" $(PKG_BUILD_DIR)/c3-dbat-relay
	$(INSTALL_BIN) "$(C3_TAP_SO)" $(PKG_BUILD_DIR)/libasound_module_pcm_c3tap.so
endef

define Package/c3-dbat-relay/conffiles
/etc/config/c3-dbat
endef

define Package/c3-dbat-relay/install
	$(INSTALL_DIR) $(1)/usr/bin $(1)/usr/lib/alsa-lib $(1)/etc/init.d $(1)/etc/config
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/c3-dbat-relay $(1)/usr/bin/
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/libasound_module_pcm_c3tap.so $(1)/usr/lib/alsa-lib/
	$(INSTALL_BIN) ./files/c3-dbat.init $(1)/etc/init.d/c3-dbat
	$(INSTALL_CONF) ./files/c3-dbat.config $(1)/etc/config/c3-dbat
endef

$(eval $(call BuildPackage,c3-dbat-relay))
