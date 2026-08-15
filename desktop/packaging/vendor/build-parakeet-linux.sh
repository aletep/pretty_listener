#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUTPUT_DIR="${1:-}"
if [[ -z "$OUTPUT_DIR" ]]; then
    echo "Usage: packaging/vendor/build-parakeet-linux.sh OUTPUT_DIR" >&2
    exit 2
fi
OUTPUT_DIR="$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve())' "$OUTPUT_DIR")"
SOURCE_REVISION=5be7bfb104802131e61fe679b3f1401b27270216
GGML_REVISION=c03b4e2bcece5134827881af90242086daf75be5
SENTENCEPIECE_REVISION=17d7580d6407802f85855d2cc9190634e2c95624
BUILDER_IMAGE="quay.io/pypa/manylinux_2_28_x86_64@sha256:f854c50adf7b7a325bc4794316f3758d387a41d61f9e2ebca0f26c7dc8f761d4"
RUNTIME_ARCHIVE="$OUTPUT_DIR/nemo-speech-1.0.0-linux-x64-cpu.tar.xz"
SOURCE_ARCHIVE="$OUTPUT_DIR/nemo-speech-1.0.0-source-$SOURCE_REVISION.tar.xz"
RECEIPT="$OUTPUT_DIR/nemo-speech-1.0.0-linux-x64-cpu-build-receipt.json"
for path in "$RUNTIME_ARCHIVE" "$SOURCE_ARCHIVE" "$RECEIPT"; do
    [[ ! -e "$path" ]] || { echo "Refusing to overwrite existing output: $path" >&2; exit 2; }
done
command -v buildah >/dev/null || { echo "buildah is required" >&2; exit 2; }
command -v git >/dev/null || { echo "git is required" >&2; exit 2; }
command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 2; }

WORK="$(mktemp -d "${TMPDIR:-/tmp}/pretty-listener-parakeet-source.XXXXXX")"
CONTAINER=""
cleanup() {
    if [[ -n "$CONTAINER" ]]; then
        buildah rm "$CONTAINER" >/dev/null 2>&1 || true
    fi
    rm -rf "$WORK"
}
trap cleanup EXIT

git clone --filter=blob:none --no-checkout https://github.com/NVIDIA/NeMo-Speech.cpp.git "$WORK/source"
git -C "$WORK/source" fetch --depth 1 origin "$SOURCE_REVISION"
git -C "$WORK/source" checkout --detach "$SOURCE_REVISION"
git -C "$WORK/source" submodule update --init --depth 1 ggml
[[ "$(git -C "$WORK/source" rev-parse HEAD)" == "$SOURCE_REVISION" ]]
[[ "$(git -C "$WORK/source/ggml" rev-parse HEAD)" == "$GGML_REVISION" ]]

mkdir -p "$WORK/source-export/ggml" "$WORK/source-export/third_party/sentencepiece-runtime"
git -C "$WORK/source" archive HEAD | tar -xf - -C "$WORK/source-export"
git -C "$WORK/source/ggml" archive HEAD | tar -xf - -C "$WORK/source-export/ggml"
git clone --filter=blob:none --no-checkout https://github.com/google/sentencepiece.git "$WORK/sentencepiece"
git -C "$WORK/sentencepiece" fetch --depth 1 origin "$SENTENCEPIECE_REVISION"
git -C "$WORK/sentencepiece" checkout --detach "$SENTENCEPIECE_REVISION"
git -C "$WORK/sentencepiece" archive HEAD | tar -xf - -C "$WORK/source-export/third_party/sentencepiece-runtime"

CONTAINER="$(buildah from "$BUILDER_IMAGE")"
buildah copy "$CONTAINER" "$WORK/source" /src
buildah copy "$CONTAINER" "$WORK/sentencepiece" /sentencepiece-source
buildah copy "$CONTAINER" "$WORK/source-export" /source-export
buildah copy "$CONTAINER" \
    "$ROOT/packaging/vendor/package_source_build.py" \
    /package_source_build.py
# This script is evaluated by bash inside the container, not by the host shell.
# shellcheck disable=SC2016
buildah run --network none "$CONTAINER" -- bash -euo pipefail -c '
    test "$(git -C /src rev-parse HEAD)" = 5be7bfb104802131e61fe679b3f1401b27270216
    test "$(git -C /src/ggml rev-parse HEAD)" = c03b4e2bcece5134827881af90242086daf75be5
    # buildah copy changes mtimes without changing content. Refresh the copied
    # indexes so ggml CMake does not mislabel a clean pinned checkout as -dirty.
    git -C /src update-index --refresh
    git -C /src/ggml update-index --refresh
    git -C /src diff --quiet --ignore-submodules=none HEAD --
    git -C /src/ggml diff --quiet HEAD --
    test "$(gcc -dumpfullversion -dumpversion | cut -d. -f1)" -ge 13
    cmake_version="$(cmake --version | head -n1 | awk "{print \$3}")"
    printf "%s\n%s\n" "3.26" "$cmake_version" | sort -V -C
    command -v make >/dev/null
    export CC=gcc CXX=g++ SOURCE_DATE_EPOCH=1786037794
    export CFLAGS="-O3 -DNDEBUG -ffile-prefix-map=/src=. -fdebug-prefix-map=/src=."
    export CXXFLAGS="$CFLAGS"
    cmake -G "Unix Makefiles" -S /sentencepiece-source -B /build/sentencepiece \
        -DCMAKE_BUILD_TYPE=Release \
        -DSPM_BUILD_TEST=OFF \
        -DSPM_ENABLE_SHARED=OFF \
        -DSPM_ENABLE_TCMALLOC=OFF \
        -DCMAKE_POLICY_VERSION_MINIMUM=3.5
    cmake --build /build/sentencepiece --target sentencepiece-static --parallel 4
    install -d /deps/sentencepiece/lib /deps/sentencepiece/include
    install -m 0644 /build/sentencepiece/src/libsentencepiece.a \
        /deps/sentencepiece/lib/libsentencepiece.a
    install -m 0644 /sentencepiece-source/src/sentencepiece_processor.h \
        /deps/sentencepiece/include/sentencepiece_processor.h
    LICENSE_DIR=/deps/sentencepiece/share/licenses/nemo-speech/third_party/sentencepiece
    install -Dm0644 /sentencepiece-source/LICENSE "$LICENSE_DIR/LICENSE"
    install -Dm0644 /sentencepiece-source/third_party/absl/LICENSE \
        "$LICENSE_DIR/absl-LICENSE"
    install -Dm0644 /sentencepiece-source/third_party/darts_clone/LICENSE \
        "$LICENSE_DIR/darts-clone-LICENSE"
    install -Dm0644 /sentencepiece-source/third_party/protobuf-lite/LICENSE \
        "$LICENSE_DIR/protobuf-lite-LICENSE"
    cd /src
    cmake --preset cpu-asr -G "Unix Makefiles" \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INSTALL_PREFIX=/install \
        -DCMAKE_INSTALL_LIBDIR=lib \
        -DGGML_NATIVE=OFF \
        -DNEMO_SPEECH_GGML_PATCHED=OFF \
        -DNEMO_SPEECH_BUILD_ASR=ON \
        -DNEMO_SPEECH_BUILD_DIAR=ON \
        -DNEMO_SPEECH_BUILD_TTS=OFF \
        -DNEMO_SPEECH_BUILD_NMT=OFF \
        -DNEMO_SPEECH_DEPENDENCY_PREFIX=/deps \
        -DCMAKE_EXE_LINKER_FLAGS="-pthread -Wl,--build-id=sha1" \
        -DCMAKE_SHARED_LINKER_FLAGS="-pthread -Wl,--build-id=sha1"
    cmake --build --preset cpu-asr --parallel 4
    cmake --install build/cpu-asr
    mkdir -p /out/bin /out/lib /out/share/licenses/nemo-speech/third_party
    cp -a /install/bin/. /out/bin/
    cp -a /install/lib/. /out/lib/
    cp -a /install/share/licenses/nemo-speech/. /out/share/licenses/nemo-speech/
    cp -a /deps/sentencepiece/share/licenses/nemo-speech/third_party/sentencepiece \
        /out/share/licenses/nemo-speech/third_party/
    /out/bin/nemo-speech --version | grep -Fx "nemo-speech 1.0.0"
    strings /out/lib/libggml-base.so.0.12.0 | grep -Fx c03b4e2
    ! strings /out/lib/libggml-base.so.0.12.0 | grep -F c03b4e2-dirty
    ! ldd /out/lib/libnemo_speech_asr.so | grep -i sentencepiece
    ! ldd /out/bin/nemo-speech | grep "not found"
    find /out -type f -exec touch -d @1786037794 {} +
    find /out -type d -exec touch -d @1786037794 {} +
'

# These variables and substitutions are intentionally expanded in the container.
# shellcheck disable=SC2016
buildah run --network none "$CONTAINER" -- bash -euo pipefail -c \
    'required_glibc="$(readelf --version-info /out/bin/nemo-speech /out/lib/*.so /out/lib/*.so.* | grep -oE "GLIBC_[0-9.]+" | sort -Vu | tail -n1)"
    required_glibcxx="$(readelf --version-info /out/bin/nemo-speech /out/lib/*.so /out/lib/*.so.* | grep -oE "GLIBCXX_[0-9.]+" | sort -Vu | tail -n1)"
    test -n "$required_glibc" && test -n "$required_glibcxx"
    printf "%s\n%s\n" "$required_glibc" GLIBC_2.28 | sort -V -C
    printf "%s\n%s\n" "$required_glibcxx" GLIBCXX_3.4.30 | sort -V -C
    ggml_build_commit="$(strings /out/lib/libggml-base.so.0.12.0 | grep -Fx c03b4e2)"
    printf "{\"compiler\":\"gcc %s\",\"cmake\":\"%s\",\"build_tool\":\"%s\",\"libc\":\"%s\",\"required_glibc\":\"%s\",\"required_glibcxx\":\"%s\",\"ggml_build_commit\":\"%s\",\"archive_python\":\"%s\",\"archive_xz\":\"%s\"}\n" "$(gcc -dumpfullversion -dumpversion)" "$(cmake --version | head -n1 | awk "{print \$3}")" "$(make --version | head -n1)" "$(ldd --version | head -n1)" "$required_glibc" "$required_glibcxx" "$ggml_build_commit" "$(python3 --version)" "$(xz --version | head -n1)" > /toolchain.json'
# Archive commands also run in the isolated container and must retain their variables.
# shellcheck disable=SC2016
buildah run --network none "$CONTAINER" -- bash -euo pipefail -c '
    mkdir -p /artifacts
    python3 /package_source_build.py archive \
        --source /out \
        --output /artifacts/nemo-speech-1.0.0-linux-x64-cpu.tar.xz \
        --root-name nemo-speech-1.0.0-linux-x64-cpu \
        --source-date-epoch 1786037794
    python3 /package_source_build.py archive \
        --source /source-export \
        --output /artifacts/nemo-speech-1.0.0-source-5be7bfb104802131e61fe679b3f1401b27270216.tar.xz \
        --root-name nemo-speech-1.0.0-source-5be7bfb104802131e61fe679b3f1401b27270216 \
        --source-date-epoch 1786037794
    python3 /package_source_build.py receipt \
        --output /artifacts/nemo-speech-1.0.0-linux-x64-cpu-build-receipt.json \
        --target linux-x64-cpu \
        --source-revision 5be7bfb104802131e61fe679b3f1401b27270216 \
        --ggml-revision c03b4e2bcece5134827881af90242086daf75be5 \
        --sentencepiece-revision 17d7580d6407802f85855d2cc9190634e2c95624 \
        --source-date-epoch 1786037794 \
        --builder-image quay.io/pypa/manylinux_2_28_x86_64@sha256:f854c50adf7b7a325bc4794316f3758d387a41d61f9e2ebca0f26c7dc8f761d4 \
        --build-configuration "cmake_preset=cpu-asr;generator=Unix Makefiles;build_type=Release;ggml_patched=OFF;ggml_native=OFF;sentencepiece=static;install_libdir=lib;linker_flags=-pthread,-Wl,--build-id=sha1" \
        --runtime-archive /artifacts/nemo-speech-1.0.0-linux-x64-cpu.tar.xz \
        --source-archive /artifacts/nemo-speech-1.0.0-source-5be7bfb104802131e61fe679b3f1401b27270216.tar.xz \
        --runtime-dir /out \
        --toolchain-json "$(cat /toolchain.json)"
'
mkdir -p "$OUTPUT_DIR"
buildah run --network none "$CONTAINER" -- tar -C /artifacts -cf - \
    nemo-speech-1.0.0-linux-x64-cpu.tar.xz \
    "nemo-speech-1.0.0-source-$SOURCE_REVISION.tar.xz" \
    nemo-speech-1.0.0-linux-x64-cpu-build-receipt.json \
    > "$WORK/artifacts.tar"
tar -xf "$WORK/artifacts.tar" -C "$OUTPUT_DIR"
sha256sum "$RUNTIME_ARCHIVE" "$SOURCE_ARCHIVE" "$RECEIPT"
echo "Publish both archives at immutable HTTPS URLs, then register linux-x64-cpu with register_parakeet_runtime.py."
