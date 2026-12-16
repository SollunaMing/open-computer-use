#!/bin/sh
# Run from the OCU checkout: sh packaging/k3/build.sh LABWC_SRC OUT [CROSS_FILE]
set -eu
umask 022
src=$(realpath -e "$1")
out=$(realpath -m "$2")
version=${VERSION:-1.1.6+k3.7~m3.33}
test "$(git -C "$src" rev-parse HEAD)" = 6b51cfbad474435ec91f461d4ca41c31d798d1fa
test -z "$(git -C "$src" status --porcelain)"
dpkg --validate-version "$version"
export SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH:-1797292800}
mkdir -p "$out"
build=$(mktemp -d "$out/build.XXXXXXXX")
export TMPDIR="$build" TMP="$build" TEMP="$build"
if [ "$#" = 3 ]; then
    cross=$(realpath -e "$3")
    (cd "$src" && scripts/k3-build.sh "$build/labwc" "$cross")
else
    (cd "$src" && scripts/k3-build.sh "$build/labwc")
fi
pkg=k3-ocu-lxqt
root=$build/root
lib=$root/usr/lib/k3-ocu
doc=$root/usr/share/doc/$pkg
mkdir -p "$lib" "$doc" "$root/DEBIAN" "$root/usr/share/wayland-sessions"
install -m755 "$build/labwc/labwc" "$lib/labwc"
GOOS=linux GOARCH=riscv64 CGO_ENABLED=0 go -C apps/OpenComputerUseLinux build -mod=readonly \
    -buildvcs=false -trimpath -ldflags='-s -w' -o "$lib/open-computer-use" .
for binary in "$lib/labwc" "$lib/open-computer-use"; do
    LC_ALL=C readelf -h "$binary" | grep -q 'Machine:.*RISC-V'
done
install -m644 packaging/k3/session.py scripts/linux-labwc-session.py scripts/labwc_mcp_client.py "$lib/"
install -m644 packaging/k3/k3-ocu.desktop "$root/usr/share/wayland-sessions/"
install -m644 packaging/k3/smoke-client.py packaging/k3/scroll-client.py scripts/tests/linux-labwc-mcp-smoke.py "$doc/"
install -m644 packaging/k3/text-client.py packaging/k3/window-client.py packaging/k3/drop-client.py "$doc/"
install -m644 packaging/k3/file-client.py "$doc/"
install -m644 packaging/k3/semantic.py "$doc/"
install -m644 LICENSE "$doc/copyright"
install -m644 "$src/LICENSE" "$doc/labwc-license"
for mod in github.com/godbus/dbus/v5 github.com/jezek/xgb; do
    directory=$(go -C apps/OpenComputerUseLinux list -mod=readonly -m -f '{{.Dir}}' "$mod")
    install -m644 "$directory/LICENSE" "$doc/$(basename "$directory")-license"
done
cat > "$root/DEBIAN/control" <<EOF
Package: $pkg
Version: $version
Architecture: riscv64
Section: x11
Priority: optional
Maintainer: K3 OCU maintainers <SollunaMing@users.noreply.github.com>
Depends: python3 (>= 3.11), lxqt-session, dbus-user-session, labwc, libwlroots-0.19, libxml2-16, libsfdo0, libwayland-server0, libxkbcommon0, libglib2.0-0t64, libcairo2, libpangocairo-1.0-0, libpango-1.0-0, libinput10, libpixman-1-0, libpng16-16t64, librsvg2-2, libc6
Description: Optional native Wayland LXQt login with private stdio MCP
 Installs a matched compositor and MCP service without replacing system labwc.
EOF
dpkg-deb -Zxz -z5 --root-owner-group --build "$root" "$out/${pkg}_${version}_riscv64.deb"
