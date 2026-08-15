from __future__ import annotations

import os
import sys
from pathlib import Path

from pretty_listener.faster_whisper_compat import install_frozen_av_stub


root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
bin_dir = root / "bin"
if bin_dir.is_dir():
    os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")

if sys.platform.startswith("win"):
    cuda_root = next(
        (
            Path(value)
            for value in (
                os.environ.get("CUDA_PATH"),
                os.environ.get("CUDA_HOME"),
            )
            if value and (Path(value) / "bin").is_dir()
        ),
        None,
    )
    if cuda_root is not None:
        cuda_bin = cuda_root / "bin"
        if cuda_bin.is_dir():
            # CTranslate2 4.7.2 reads CUDA_PATH itself. PATH is inherited by every
            # frozen ``spawn`` child; add_dll_directory also covers Python 3.8+
            # DLL search semantics in this process. Keep its handle alive on sys.
            os.environ["CUDA_PATH"] = str(cuda_root)
            current_path = os.environ.get("PATH", "")
            path_entries = current_path.split(os.pathsep) if current_path else []
            if str(cuda_bin) not in path_entries:
                os.environ["PATH"] = (
                    str(cuda_bin)
                    + (os.pathsep + current_path if current_path else "")
                )
            add_directory = getattr(os, "add_dll_directory", None)
            if callable(add_directory):
                handle = add_directory(str(cuda_bin))
                handles = getattr(
                    sys,
                    "_pretty_listener_dll_directory_handles",
                    None,
                )
                if handles is None:
                    handles = []
                    setattr(
                        sys,
                        "_pretty_listener_dll_directory_handles",
                        handles,
                    )
                handles.append(handle)

certificate = root / "certifi" / "cacert.pem"
if certificate.is_file():
    os.environ.setdefault("SSL_CERT_FILE", str(certificate))
    os.environ.setdefault("REQUESTS_CA_BUNDLE", str(certificate))

# faster-whisper imports its optional PyAV decoder eagerly. Release artifacts
# deliberately exclude PyAV and instead pass NumPy PCM decoded by our verified
# LGPL FFmpeg bundle, so install the import-only guard before application code.
install_frozen_av_stub()
