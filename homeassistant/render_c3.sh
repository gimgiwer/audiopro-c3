#!/bin/sh
# Use the enabled MA child, never the universal player itself.
set -eu
export LC_ALL=C
child=${1:-}
case "$child" in
media_player.audio_pro_c3 | media_player. | *[!a-z0-9._]* | *.*.*) ;;
media_player.*)
	sed "/^[[:space:]]*#/!s/media_player\\.audio_pro_c3_ma/$child/g" "$(dirname "$0")/audiopro_c3.yaml"
	exit 0
	;;
esac
echo "Usage: $0 media_player.CHILD" >&2
exit 2
