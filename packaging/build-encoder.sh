#!/usr/bin/env bash
# Run on Ubuntu with mingw-w64, git, nasm, make, pkg-config, meson and ninja-build.
set -euo pipefail
project="$(cd "$(dirname "$0")/.." && pwd)"
output="$project/build/windows-tools"
build_dir="$(mktemp -d)"
trap 'rm -rf "$build_dir"' EXIT
cd "$build_dir"
mkdir -p "$output/bin" "$output/sources" "$output/licenses" "$build_dir/prefix"
prefix="$build_dir/prefix"
cross=x86_64-w64-mingw32
export SOURCE_DATE_EPOCH=1764547200
clone_source() {
    local name=$1 url=$2 ref=$3
    git clone --quiet --depth 1 --branch "$ref" "$url" "$name"
    git -C "$name" rev-parse HEAD > "$output/sources/$name.commit"
    git -C "$name" archive --format=tar.gz --prefix="$name/" HEAD > "$output/sources/$name.tar.gz"
}
clone_source FFmpeg https://github.com/FFmpeg/FFmpeg.git n8.0.1
clone_source zlib https://github.com/madler/zlib.git v1.3.1
clone_source dav1d https://github.com/videolan/dav1d.git 1.5.5
test "$(git -C dav1d rev-parse HEAD)" = "6c7bee685677fd997a431302be4fea8ea4017606"
# Pin the x264 stable ABI to a specific commit.
git clone --quiet --branch stable --single-branch https://github.com/mirror/x264.git x264
git -C x264 checkout --quiet --detach 31e19f92
git -C x264 rev-parse HEAD > "$output/sources/x264.commit"
git -C x264 archive --format=tar.gz --prefix=x264/ HEAD > "$output/sources/x264.tar.gz"
cp "$project/packaging/build-encoder.sh" "$output/sources/build-encoder.sh"
cp FFmpeg/COPYING.GPLv2 "$output/licenses/FFmpeg-GPL-2.txt"
cp x264/COPYING "$output/licenses/x264-GPL-2.txt"
cp zlib/LICENSE "$output/licenses/zlib.txt"
cp dav1d/COPYING "$output/licenses/dav1d.txt"
export PKG_CONFIG_LIBDIR="$prefix/lib/pkgconfig"
export PKG_CONFIG_PATH=
(
    cd zlib
    make -j"$(nproc)" -f win32/Makefile.gcc PREFIX="$cross-" libz.a
    mkdir -p "$prefix/include" "$prefix/lib"
    cp zlib.h zconf.h "$prefix/include/"
    cp libz.a "$prefix/lib/"
)
(
    cd x264
    ./configure --host="$cross" --cross-prefix="$cross-" --prefix="$prefix" --enable-static --disable-cli --disable-opencl
    make -j"$(nproc)"
    make install
)
(
    # FFmpeg's built-in AV1 decoder needs hardware acceleration. Statically
    # bundle the VideoLAN software decoder, including 10-bit phone footage.
    meson setup dav1d-build dav1d --cross-file "dav1d/package/crossfiles/$cross.meson" \
        --prefix="$prefix" --libdir=lib --buildtype=release --default-library=static \
        -Denable_tools=false -Denable_tests=false -Denable_examples=false
    meson compile -C dav1d-build -j "$(nproc)"
    meson install -C dav1d-build
    pkg-config --modversion dav1d
)
(
    cd FFmpeg
    config=(--target-os=mingw32 --arch=x86_64 --enable-cross-compile \
        --cross-prefix="$cross-" --pkg-config=pkg-config --pkg-config-flags=--static \
        --extra-cflags="-I$prefix/include" --extra-ldflags="-L$prefix/lib -static" \
        --disable-autodetect --disable-network --disable-devices --enable-indev=lavfi --disable-doc --disable-debug \
        --disable-ffplay --disable-shared --enable-static --enable-gpl --enable-libx264 --enable-zlib \
        --enable-libdav1d)
    ./configure "${config[@]}"
    make -j"$(nproc)" ffmpeg.exe ffprobe.exe
    cp ffmpeg.exe ffprobe.exe "$output/bin/"
    # Keep the base executable independent of optional Windows Media Foundation
    # DLLs (Windows N and older/unsupported drivers can still use the CPU path).
    make distclean
    # FFmpeg 8.0.1 mfenc uses D3D11 types even with software input.
    ./configure "${config[@]}" --enable-d3d11va --enable-mediafoundation
    grep -qx "#define CONFIG_D3D11VA 1" config.h
    grep -qx "#define CONFIG_H264_MF_ENCODER 1" config_components.h
    make -j"$(nproc)" ffmpeg.exe
    cp ffmpeg.exe "$output/bin/ffmpeg-hw.exe"
)
"$cross-objdump" -p "$output/bin/ffmpeg.exe" | awk '/DLL Name/{print $3}' > "$output/licenses/ffmpeg-imports.txt"
"$cross-objdump" -p "$output/bin/ffmpeg-hw.exe" | awk '/DLL Name/{print $3}' > "$output/licenses/ffmpeg-hw-imports.txt"
(cd "$output" && sha256sum bin/*.exe sources/*.tar.gz > SHA256SUMS)
