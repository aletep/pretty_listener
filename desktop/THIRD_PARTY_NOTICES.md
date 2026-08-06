# Third-Party Notices

Pretty Listener is distributed with third-party Python and native libraries. Their
license files are included by the package metadata collected during the release build.

## FFmpeg

Release artifacts bundle `ffmpeg` and `ffprobe` from an LGPL-only build. The exact
version, binary archive URL, archive SHA-256, build configuration, and corresponding
source archive URL are recorded by `packaging/ffmpeg-manifest.json` and copied into
release provenance. FFmpeg is a separate work and is available from
<https://ffmpeg.org/> under the terms selected by its build configuration.

No GPL-only FFmpeg components may be enabled in Pretty Listener release binaries.
The packaging scripts reject binaries whose pinned hashes do not match the release
manifest. GNU Lesser General Public License 2.1 and 3.0 texts, together with the
GNU General Public License 3.0 terms incorporated by LGPL 3.0, are bundled in the
`licenses` directory. The manifest identifies the terms selected by each binary.

## Qt, CTranslate2, ONNX Runtime, llama.cpp, and other libraries

See the installed package metadata and bundled license files for the precise versions
and terms. Models downloaded after installation are not part of Pretty Listener's
release archives and retain their own licenses.
