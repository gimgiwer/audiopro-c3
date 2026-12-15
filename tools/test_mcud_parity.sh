#!/bin/sh
set -eu

if [ "$#" -ne 3 ]; then
	echo "Usage: $0 ROM-RUNTIME BASELINE-C CANDIDATE" >&2
	exit 2
fi
root=$(CDPATH='' cd -P "$(dirname -- "$0")" && pwd)
rt=$(realpath -- "$1")
base=$(realpath -- "$2")
candidate=$(realpath -- "$3")
for path in "$rt/bin/ubus" "$rt/sbin/ubusd" "$base" "$candidate"; do
	test -x "$path" || {
		echo "Missing executable: $path" >&2
		exit 1
	}
done
for bin in "$base" "$candidate"; do
	readelf -h "$bin" | grep -q 'o32.*mips32r2'
	readelf -l "$bin" | grep -q '/lib/ld-musl-mipsel-sf.so.1]'
	if readelf -d "$bin" | grep -Eq 'RPATH|RUNPATH|TEXTREL'; then
		echo "Unexpected runtime link flags in $bin" >&2
		exit 1
	fi
done
# Keep room for the original daemon plus JFFS2 traffic on a 3.56 MiB overlay.
test "$(stat -c %s -- "$candidate")" -le 524288 || {
	echo 'Candidate exceeds 512 KiB.' >&2
	exit 1
}
timeout 25s bwrap --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib \
	--symlink usr/lib /lib64 --ro-bind "$rt" /rt --ro-bind "$base" /baseline \
	--ro-bind "$candidate" /candidate --ro-bind "$root/test_mcud_parity.py" /test.py \
	--dev /dev --proc /proc --tmpfs /tmp --dir /etc --dir /var/run/ubus \
	--unshare-user --uid 0 --gid 0 --unshare-pid --unshare-net --die-with-parent --chdir /tmp /usr/bin/python3 -I /test.py
