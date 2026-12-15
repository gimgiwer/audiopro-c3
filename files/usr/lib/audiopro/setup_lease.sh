# shellcheck shell=busybox
# Shared by the deliberate Ethernet maintenance arm and the Wi-Fi fallback monitor.
SETUP_STATE=/var/run/c3-setup
SETUP_MAX_SECONDS=600

setup_uptime() { awk '{print int($1)}' /proc/uptime; }

setup_active() {
	local t n
	[ -r "$SETUP_STATE/deadline" ] || return 1
	IFS= read -r t <"$SETUP_STATE/deadline" || return 1
	case "$t" in ''|*[!0-9]*) return 1;; esac
	n=$(setup_uptime)
	[ "$t" -gt "$n" ] && [ "$t" -le "$((n + SETUP_MAX_SECONDS))" ]
}

setup_forget() {
	rm -f "$SETUP_STATE/deadline" "$SETUP_STATE/wireless.before" "$SETUP_STATE/attempt"
	rmdir "$SETUP_STATE" 2>/dev/null || :
}

setup_restore() {
	local stage
	[ -f "$SETUP_STATE/wireless.before" ] || return 0
	stage=$(mktemp /etc/config/.c3-wireless.XXXXXX) || return 1
	if ! cp "$SETUP_STATE/wireless.before" "$stage" ||
			! chmod 600 "$stage" ||
			! mv -f "$stage" /etc/config/wireless; then
		rm -f "$stage"
		return 1
	fi
}
