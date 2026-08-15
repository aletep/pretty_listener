# Third-Party Notices

Pretty Listener is distributed with third-party Python and native libraries. Release
artifacts include this notice, explicit license texts for native payloads, and selected
Python distribution metadata and license files collected by the packaging recipe.

## FFmpeg

Release artifacts bundle `ffmpeg` and `ffprobe` from an LGPL-only build. The exact
version, binary archive URL/size/hash, FFmpeg source revision/archive/size/hash,
build-recipe revision/archive/size/hash, build configuration, and executable hashes are recorded by
`packaging/ffmpeg-manifest.json` and copied into release provenance. FFmpeg is a separate
work and is available from
<https://ffmpeg.org/> under the terms selected by its build configuration.

No GPL-only FFmpeg components may be enabled in Pretty Listener release binaries.
The packaging scripts reject binaries whose pinned hashes do not match the release
manifest. GNU Lesser General Public License 2.1 and 3.0 texts, together with the
GNU General Public License 3.0 terms incorporated by LGPL 3.0, are bundled in the
`licenses` directory. The manifest identifies the terms selected by each binary.

For faster-whisper, Pretty Listener invokes this verified `ffmpeg` executable to
decode files as mono 16 kHz float32 PCM, then passes the resulting NumPy array to the
model. The upstream PyAV package is not distributed in frozen release artifacts.
Its `av` package, `av.libs` private FFmpeg libraries, and x264/x265 codec libraries
are explicitly excluded and checked both during PyInstaller analysis and against the
finished unpacked payload. A Pretty Listener import-only `av` stub allows the
MIT-licensed faster-whisper package to load; it contains no PyAV code and exposes no
decoding API.

## Qt, CTranslate2, ONNX Runtime, llama.cpp, and other libraries

See the installed package metadata and bundled license files for the precise versions
and terms. Models downloaded after installation are not part of Pretty Listener's
release archives and retain their own licenses.

Optional NVIDIA-flavored Linux and Windows artifacts use the MIT-licensed upstream
`llama-cpp-python` CUDA wheel recorded in
`packaging/llama-cuda-wheel-manifest.json`. The wheel does not redistribute the
NVIDIA display driver or CUDA runtime libraries; users provide those separately under
NVIDIA's applicable terms.

## pyannote Community-1

Offline media diarization can use `pyannote/speaker-diarization-community-1` at
the pinned revision recorded in the local install manifest. The model is downloaded
only after the user accepts its Hugging Face access conditions. Model weights are
licensed under CC BY 4.0; `pyannote.audio` source code is MIT licensed. The model is
not included in Pretty Listener release archives. Model card and attribution:
<https://huggingface.co/pyannote/speaker-diarization-community-1>.

## NVIDIA Parakeet TDT v3 and NeMo-Speech.cpp

The optional/default Parakeet transcription backend downloads
`nvidia/parakeet-tdt-0.6b-v3` at the pinned revision recorded in the local
install manifest. Model weights are licensed under CC BY 4.0 and are not
included in Pretty Listener release archives. Model card and attribution:
<https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3>.

Native inference uses NVIDIA NeMo-Speech.cpp, licensed under Apache 2.0, from a
pinned source revision. Release provenance also binds the pinned GGML and SentencePiece
revisions, digest-pinned native build environment, toolchain receipt, source archive,
binary archive, and complete runtime file map. A packaged runtime includes its `LICENSE`,
`NOTICE`, and complete third-party notices beside the native libraries. Source and
attribution:
<https://github.com/NVIDIA/NeMo-Speech.cpp>.
