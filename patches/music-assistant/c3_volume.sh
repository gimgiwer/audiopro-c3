#!/bin/sh
set -eu

host=${HA_HOST:-ha}
container=${CONTAINER:-app_d5369777_music_assistant}
action=${1:---check}
restart=${2:-}
script=$(dirname "$0")/c3_volume.py

usage() {
	echo "Usage: $0 [--check | --apply [--restart] | --rollback [--restart]]" >&2
	exit 2
}

[ "$#" -le 2 ] || usage
case "$action:$restart" in
--check: | --apply: | --apply:--restart | --rollback: | --rollback:--restart) ;;
*) usage ;;
esac
case "$container" in
'' | -* | *[!a-zA-Z0-9._-]*) usage ;;
esac

remote() {
	timeout 50s ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=5 -- "$host" "$@"
}

# Pin the exact container across the source check, edit and optional restart.
id=$(remote "docker inspect --type container --format '{{.Id}}' '$container'" </dev/null)
case "$id" in
*[!0-9a-f]* | '') exit 2 ;;
esac
[ "${#id}" -eq 64 ] || exit 2
remote "docker exec -i '$id' /app/venv/bin/python -B - '$action'" <"$script"
if [ "$restart" = "--restart" ]; then
	remote "docker restart '$id'" </dev/null
fi
