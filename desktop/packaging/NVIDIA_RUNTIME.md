# NVIDIA runtime contract

Pretty Listener has two independent local NVIDIA paths on Linux and Windows. They
must not be inferred from each other:

| Feature | Default release | NVIDIA release flavor | Host requirement |
| --- | --- | --- | --- |
| Whisper transcription (`ctranslate2==4.7.2`) | CUDA-capable binary with CPU fallback | Same binary | NVIDIA driver and CUDA 12.x runtime with cuBLAS 12 |
| Embedded GGUF summary (`llama-cpp-python==0.3.25`) | CPU binary | CUDA 12.4 upstream wheel | NVIDIA driver and CUDA 12.x runtime with CUDA Runtime, cuBLAS, and cuBLASLt |
| Parakeet TDT v3 Q8 | CPU | CPU | None |

The default Linux and Windows builders install `llama-cpp-python` from its source
distribution without `GGML_CUDA`, and therefore correctly write
`builtin_summary_accelerator=cpu`. Installing a display driver after the application
is packaged cannot turn that binary into a CUDA build.

The platform release constraints, not `uv.lock`, are authoritative for native
artifacts: they pin CTranslate2 4.7.2 and llama-cpp-python 0.3.25. `uv.lock` is the
broader source/development resolution and can contain newer versions; a change to a
release pin requires repeating this native dependency and runtime audit.

The pinned CTranslate2 Linux and Windows wheels are compiled with `WITH_CUDA=ON`,
`CUDA_DYNAMIC_LOADING=ON`, and `WITH_CUDNN=OFF`. They dynamically load
`libcublas.so.12` on Linux or `cublas64_12.dll` on Windows. Their CUDA runtime is
otherwise linked statically, and the NVIDIA display driver supplies `libcuda.so.1` or
`nvcuda.dll`. This exact release path does not use cuDNN. Re-audit these assumptions
before changing the CTranslate2 pin; general upstream faster-whisper instructions for
other CTranslate2 versions can require cuDNN 9.

Neither standard artifact bundles cuBLAS or the NVIDIA display driver. A system CUDA
12 installation must make the libraries visible to the dynamic loader. The Windows
CTranslate2 wheel honors `CUDA_PATH\bin`; the frozen runtime hook also accepts
`CUDA_HOME`, normalizes it to `CUDA_PATH`, and adds the directory to both `PATH` and
Python's persistent DLL search path before every main or spawned worker starts. The
Linux package launcher adds `${CUDA_PATH:-${CUDA_HOME:-/usr/local/cuda}}/lib64` before
starting the frozen application, and spawned workers inherit it. Distribution packages
that register CUDA libraries with `ldconfig` need no environment override. Missing or
incompatible CUDA libraries leave CPU transcription available.

The PyInstaller specification filters NVIDIA driver, CUDA, and cuDNN runtime
libraries even when dependency analysis discovers them on the CUDA build host. It
retains the CTranslate2 and llama.cpp-owned backend modules, including `ggml-cuda`.
This keeps the external-runtime and licensing boundary identical on Linux and Windows
and prevents an accidental multi-gigabyte redistribution. The builders also scan the
finished Windows/Linux onedir payload and the post-`linuxdeploy` AppDir, so a
transitively copied runtime library fails the release instead of silently changing
that boundary.

## Optional NVIDIA summary artifacts

The NVIDIA flavor is deliberately separate because the reviewed upstream CUDA wheels
are large: approximately 1.56 GB for Linux and 525 MB for Windows before the rest of
the application is packaged. They do not contain the NVIDIA CUDA runtime libraries.
Download the target wheel recorded in `packaging/llama-cuda-wheel-manifest.json` to:

```text
packaging/vendor/llama-cpp-cuda/llama_cpp_python-0.3.25-py3-none-linux_x86_64.whl
packaging/vendor/llama-cpp-cuda/llama_cpp_python-0.3.25-py3-none-win_amd64.whl
```

The builders verify the filename, byte length, and SHA-256 before installation. Build
on a host with a compatible CUDA 12 runtime:

```bash
PRETTY_LISTENER_SUMMARY_ACCELERATOR=cuda packaging/build-linux.sh
```

```powershell
packaging\build-windows.ps1 -Nvidia
```

Linux uses the digest-pinned `nvidia/cuda:12.4.1-runtime-ubuntu22.04` build image.
The resulting artifacts and reports include `nvidia` in their names. If any NVIDIA
artifact is present, the release finalizer requires the complete Linux and Windows
NVIDIA set and verifies that every frozen report declares
`builtin_summary_accelerator=cuda`.

At build time and in packaged `--self-test`, Pretty Listener requires the explicit
`ggml-cuda` backend library. This prevents a CPU, Vulkan, or HIP build from being
mislabeled as NVIDIA CUDA. It deliberately does not gate the build capability on
`llama_supports_gpu_offload`: in the pinned llama.cpp revision that function reports
false when no GPU is visible, including on a valid headless release builder. Source/dev
installs use the same backend probe dynamically. A frozen build uses the reviewed
capability manifest; actual GPU selection separately accounts for device visibility,
runtime health, and available VRAM. The packaged self-test also loads the backend
library itself inside a `spawn` child, matching the summary worker's process model.
Missing CUDA Runtime/cuBLAS/cuBLASLt dependencies therefore fail the NVIDIA artifact
check even when no GPU is visible.

The CTranslate2 self-test has a separate CUDA-runtime check. It is diagnostic-only in
the default CPU flavor and required in the NVIDIA flavor. On a machine with a visible
NVIDIA GPU it resolves the CUDA compute types and loads cuBLAS 12. On a CPU release
builder it still loads cuBLAS before reporting that no GPU is visible. The probe runs
in a `spawn` child, matching the process model used by transcription and summary
workers and verifying that the launcher's environment reaches them. Thus an NVIDIA
artifact fails closed when the external CUDA runtime is missing even on a headless
smoke host, while the same failure remains a non-required diagnostic for default
artifacts.
