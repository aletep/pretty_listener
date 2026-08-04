# Release vendor inputs

Production builds require verified LGPL-only `ffmpeg` and `ffprobe` binaries:

```text
packaging/vendor/ffmpeg/windows-x64/bin/ffmpeg.exe
packaging/vendor/ffmpeg/windows-x64/bin/ffprobe.exe
packaging/vendor/ffmpeg/linux-x64/bin/ffmpeg
packaging/vendor/ffmpeg/linux-x64/bin/ffprobe
packaging/vendor/ffmpeg/macos-arm64/bin/ffmpeg
packaging/vendor/ffmpeg/macos-arm64/bin/ffprobe
packaging/vendor/ffmpeg/macos-x86_64/bin/ffmpeg
packaging/vendor/ffmpeg/macos-x86_64/bin/ffprobe
```

Fill `packaging/ffmpeg-manifest.json` with the exact binary archive URL/hash,
corresponding source archive URL/hash, build configuration, and hashes of the
extracted tools. The release scripts refuse unverified or placeholder data.
`packaging/register_ffmpeg_bundle.py` computes those hashes from the downloaded
binary/source archives and extracted directory so they do not need to be entered by
hand.

Linux AppImage packaging also expects an executable pinned `linuxdeploy` at:

```text
packaging/vendor/tools/linuxdeploy-x86_64.AppImage
```

These large third-party binaries are intentionally not committed to this source tree.
They can be supplied elsewhere with `PRETTY_LISTENER_FFMPEG_DIR`,
`PRETTY_LISTENER_FFMPEG_MANIFEST`, and `PRETTY_LISTENER_LINUXDEPLOY`.
