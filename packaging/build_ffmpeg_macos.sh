#!/bin/bash
# Rebuild the separately replaceable GPL media tools with software H.264 encoding used by youtube download gui.
# Requirements: macOS with Xcode Command Line Tools, make, Python 3, Meson, Ninja; NASM for Intel assembly.
# Set NASM_BINARY, MESON_BINARY, and NINJA_BINARY when those build tools are not on PATH.
# Usage: ./build_ffmpeg_macos.sh SOURCE_DIR OUTPUT_DIR BUILD_DIR ["arm64 x86_64"]
set -eu
YDG_SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -f "$YDG_SCRIPT_DIR/ffmpeg-9.1.tar.xz" ]; then YDG_DEFAULT_SOURCES="$YDG_SCRIPT_DIR"; else YDG_DEFAULT_SOURCES="$YDG_SCRIPT_DIR/sources"; fi
YDG_SOURCE_DIR="${1:-$YDG_DEFAULT_SOURCES}"
YDG_OUTPUT_DIR="${2:-/tmp/ydg-media-tools}"
YDG_BUILD_DIR="${3:-/tmp/ydg-media-build}"
YDG_ARCHES="${4:-arm64 x86_64}"
YDG_JOBS="${YDG_JOBS:-4}"
mkdir -p "$YDG_SOURCE_DIR" "$YDG_OUTPUT_DIR" "$YDG_BUILD_DIR"
YDG_SOURCE_DIR="$(cd "$YDG_SOURCE_DIR" && pwd)"
YDG_OUTPUT_DIR="$(cd "$YDG_OUTPUT_DIR" && pwd)"
YDG_BUILD_DIR="$(cd "$YDG_BUILD_DIR" && pwd)"
# FFmpeg passes these paths into compiler flag strings and make rules.
case "$YDG_OUTPUT_DIR" in *[[:space:]]*) echo "Use an output path without spaces, such as /tmp/ydg-media-tools" >&2; exit 2;; esac
case "$YDG_BUILD_DIR" in *[[:space:]]*) echo "Use a build path without spaces, such as /tmp/ydg-media-build" >&2; exit 2;; esac
YDG_FFMPEG_SHA=1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433
YDG_LAME_SHA=ddfe36cab873794038ae2c1210557ad34857a4b6bdc515785d1da9e175b1da1e
YDG_X264_COMMIT=0480cb05fa188d37ae87e8f4fd8f1aea3711f7ee
YDG_X264_SHA=d0967a1348c85dfde363bb52610403be898171493100561efa0dd05d5fd1ae50
YDG_PKGCONF_SHA=644361ada2942be05655d4452eb018791647c31bba429b287f1f68deb2dc6840
YDG_DAV1D_VERSION=1.5.5
YDG_DAV1D_SHA=afc5378daba30eafd11d7b4f0ec863270d7b175f38393a2e1e0ff76f3a45c8b9
YDG_MESON="${MESON_BINARY:-$(command -v meson || true)}"
YDG_NINJA="${NINJA_BINARY:-$(command -v ninja || true)}"
if [ ! -x "$YDG_MESON" ] || [ ! -x "$YDG_NINJA" ]; then
  echo "Meson and Ninja are required build-only tools. Set MESON_BINARY and NINJA_BINARY or add them to PATH." >&2
  exit 2
fi
[ "$(shasum -a 256 "$YDG_SOURCE_DIR/ffmpeg-9.1.tar.xz" | cut -d' ' -f1)" = "$YDG_FFMPEG_SHA" ]
[ "$(shasum -a 256 "$YDG_SOURCE_DIR/lame-3.100.tar.gz" | cut -d' ' -f1)" = "$YDG_LAME_SHA" ]
[ "$(shasum -a 256 "$YDG_SOURCE_DIR/x264-$YDG_X264_COMMIT.tar.gz" | cut -d' ' -f1)" = "$YDG_X264_SHA" ]
[ "$(shasum -a 256 "$YDG_SOURCE_DIR/dav1d-$YDG_DAV1D_VERSION.tar.bz2" | cut -d' ' -f1)" = "$YDG_DAV1D_SHA" ]
# pkgconf is a build-only tool, built privately if pkg-config is unavailable.
if command -v pkg-config >/dev/null 2>&1; then
  YDG_PKG_CONFIG="$(command -v pkg-config)"
else
  [ "$(shasum -a 256 "$YDG_SOURCE_DIR/pkgconf-1.8.1.tar.xz" | cut -d' ' -f1)" = "$YDG_PKGCONF_SHA" ]
  if [ ! -x "$YDG_BUILD_DIR/host-tools/bin/pkgconf" ]; then
    tar -xf "$YDG_SOURCE_DIR/pkgconf-1.8.1.tar.xz" -C "$YDG_BUILD_DIR"
    (cd "$YDG_BUILD_DIR/pkgconf-1.8.1"; ./configure --prefix="$YDG_BUILD_DIR/host-tools" --disable-shared --disable-dependency-tracking; make -j "$YDG_JOBS"; make install)
  fi
  YDG_PKG_CONFIG="$YDG_BUILD_DIR/host-tools/bin/pkgconf"
fi
for YDG_ARCH in $YDG_ARCHES; do
  case "$YDG_ARCH" in arm64) YDG_HOST=aarch64-apple-darwin; YDG_CPU_FAMILY=aarch64;; x86_64) YDG_HOST=x86_64-apple-darwin; YDG_CPU_FAMILY=x86_64;; *) exit 2;; esac
  YDG_X264_AS=/usr/bin/clang
  if [ "$YDG_ARCH" = x86_64 ]; then
    YDG_X264_AS="${NASM_BINARY:-$(command -v nasm || true)}"
    if [ -z "$YDG_X264_AS" ] || [ ! -x "$YDG_X264_AS" ]; then
      echo "Intel x264 assembly requires NASM 2.13+. Set NASM_BINARY or add NASM to PATH." >&2
      exit 2
    fi
  fi
  YDG_PREFIX="$YDG_OUTPUT_DIR/$YDG_ARCH"
  YDG_BUILD="$YDG_BUILD_DIR/$YDG_ARCH"
  mkdir -p "$YDG_PREFIX" "$YDG_BUILD"
  if [ ! -d "$YDG_BUILD/lame-3.100" ]; then tar -xf "$YDG_SOURCE_DIR/lame-3.100.tar.gz" -C "$YDG_BUILD"; fi
  if [ ! -d "$YDG_BUILD/ffmpeg-9.1" ]; then tar -xf "$YDG_SOURCE_DIR/ffmpeg-9.1.tar.xz" -C "$YDG_BUILD"; fi
  if [ ! -d "$YDG_BUILD/x264-$YDG_X264_COMMIT" ]; then tar -xf "$YDG_SOURCE_DIR/x264-$YDG_X264_COMMIT.tar.gz" -C "$YDG_BUILD"; fi
  if [ ! -d "$YDG_BUILD/dav1d-$YDG_DAV1D_VERSION" ]; then tar -xf "$YDG_SOURCE_DIR/dav1d-$YDG_DAV1D_VERSION.tar.bz2" -C "$YDG_BUILD"; fi
  # LAME 3.100 exports an obsolete, undefined symbol on modern Apple linkers.
  # This one-line export-list correction is also recorded in lame-export.patch.
  sed -i '' '/^lame_init_old$/d' "$YDG_BUILD/lame-3.100/include/libmp3lame.sym"
  (
    cd "$YDG_BUILD/lame-3.100"
    CC=/usr/bin/clang CFLAGS="-O2 -arch $YDG_ARCH -mmacosx-version-min=11.0" \
      LDFLAGS="-arch $YDG_ARCH -mmacosx-version-min=11.0" \
      ./configure --prefix="$YDG_PREFIX" --build=aarch64-apple-darwin --host="$YDG_HOST" \
      --disable-dependency-tracking --disable-debug --disable-frontend \
      --disable-static --enable-shared --without-libiconv-prefix
    make clean
    make -j "$YDG_JOBS"
    make install
  )
  install_name_tool -id @rpath/libmp3lame.0.dylib "$YDG_PREFIX/lib/libmp3lame.0.dylib"
  (
    cd "$YDG_BUILD/x264-$YDG_X264_COMMIT"
    CC=/usr/bin/clang AS="$YDG_X264_AS" CFLAGS="-O2 -arch $YDG_ARCH -mmacosx-version-min=11.0" \
      LDFLAGS="-arch $YDG_ARCH -mmacosx-version-min=11.0" \
      ./configure --prefix="$YDG_PREFIX" --host="$YDG_HOST" --enable-shared --enable-pic \
      --disable-cli --disable-opencl --bit-depth=8
    make -j "$YDG_JOBS"
    make install
  )
  # dav1d supplies software AV1 decoding for both 8-bit and high-bit-depth sources.
  cat > "$YDG_BUILD/dav1d-cross.ini" <<EOF
[binaries]
c = '/usr/bin/clang'
ar = '/usr/bin/ar'
strip = '/usr/bin/strip'
nasm = '$YDG_X264_AS'
pkg-config = '$YDG_PKG_CONFIG'
[host_machine]
system = 'darwin'
cpu_family = '$YDG_CPU_FAMILY'
cpu = '$YDG_ARCH'
endian = 'little'
[properties]
needs_exe_wrapper = true
[built-in options]
c_args = ['-O2', '-arch', '$YDG_ARCH', '-mmacosx-version-min=11.0']
c_link_args = ['-arch', '$YDG_ARCH', '-mmacosx-version-min=11.0']
EOF
  YDG_DAV1D_BUILD="$YDG_BUILD/dav1d-meson"
  if [ -f "$YDG_DAV1D_BUILD/meson-private/coredata.dat" ]; then
    YDG_MESON_MODE=--reconfigure
  else
    YDG_MESON_MODE=
  fi
  PATH="$(dirname "$YDG_NINJA"):$(dirname "$YDG_X264_AS"):$PATH" "$YDG_MESON" setup $YDG_MESON_MODE \
    "$YDG_DAV1D_BUILD" "$YDG_BUILD/dav1d-$YDG_DAV1D_VERSION" \
    --prefix="$YDG_PREFIX" --libdir=lib --cross-file="$YDG_BUILD/dav1d-cross.ini" \
    --buildtype=release --default-library=shared -Denable_tools=false -Denable_tests=false \
    -Denable_examples=false -Denable_docs=false -Denable_asm=true -Dbitdepths=8,16
  "$YDG_NINJA" -C "$YDG_DAV1D_BUILD" -j "$YDG_JOBS"
  "$YDG_MESON" install -C "$YDG_DAV1D_BUILD" --no-rebuild
  (
    cd "$YDG_BUILD/ffmpeg-9.1"
    PKG_CONFIG_PATH="$YDG_PREFIX/lib/pkgconfig" ./configure --pkg-config="$YDG_PKG_CONFIG" --prefix="$YDG_PREFIX" --cc=/usr/bin/clang --target-os=darwin --arch="$YDG_ARCH" \
      --enable-cross-compile --disable-autodetect --enable-gpl --disable-nonfree \
      --enable-shared --disable-static --install-name-dir=@rpath \
      --disable-doc --disable-debug --disable-ffplay --disable-avdevice \
      --disable-indevs --disable-outdevs --disable-x86asm \
      --disable-encoders --enable-encoder=libx264,libmp3lame,aac,flac,pcm_s16le \
      --disable-filters --enable-filter=aresample,aformat,anull,format,scale,null,atrim,trim,setpts,asetpts,asettb,settb \
      --enable-libx264 --enable-libmp3lame --enable-libdav1d --enable-securetransport --enable-zlib --enable-bzlib --enable-iconv --extra-libs=-liconv \
      --extra-cflags="-O2 -arch $YDG_ARCH -mmacosx-version-min=11.0 -I$YDG_PREFIX/include" \
      --extra-ldflags="-arch $YDG_ARCH -mmacosx-version-min=11.0 -L$YDG_PREFIX/lib -Wl,-rpath,@executable_path/../lib -Wl,-rpath,@loader_path"
    make -j "$YDG_JOBS"
    make install
  )
  # Repair any absolute build prefix that appears in dylib dependency load commands.
  python3 - "$YDG_PREFIX" <<'PY'
import pathlib, subprocess, sys
prefix=pathlib.Path(sys.argv[1])
paths=[prefix/'bin/ffmpeg',prefix/'bin/ffprobe']+[p for p in (prefix/'lib').glob('*.dylib') if not p.is_symlink()]
for path in paths:
    lines=subprocess.check_output(['otool','-L',str(path)],text=True).splitlines()[1:]
    for line in lines:
        dep=line.strip().split(' (compatibility version ',1)[0]
        if dep.startswith(str(prefix)+'/'):
            subprocess.run(['install_name_tool','-change',dep,'@rpath/'+pathlib.Path(dep).name,str(path)],check=True)
    if path.suffix=='.dylib':
        subprocess.run(['install_name_tool','-id','@rpath/'+path.name,str(path)],check=True)
    subprocess.run(['codesign','--force','--sign','-',str(path)],check=True)
PY
  "$YDG_PREFIX/bin/ffmpeg" -L > "$YDG_PREFIX/FFMPEG-LICENSE-REPORT.txt" 2>&1
  "$YDG_PREFIX/bin/ffmpeg" -buildconf > "$YDG_PREFIX/FFMPEG-BUILD-CONFIG.txt" 2>&1
  "$YDG_PREFIX/bin/ffprobe" -version > "$YDG_PREFIX/FFPROBE-VERSION.txt" 2>&1
  printf 'Finished %s media tools at %s\n' "$YDG_ARCH" "$YDG_PREFIX"
done
