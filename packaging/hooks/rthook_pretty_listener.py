from __future__ import annotations

import os
from pathlib import Path
import sys


root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
bin_dir = root / "bin"
if bin_dir.is_dir():
    os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")

certificate = root / "certifi" / "cacert.pem"
if certificate.is_file():
    os.environ.setdefault("SSL_CERT_FILE", str(certificate))
    os.environ.setdefault("REQUESTS_CA_BUNDLE", str(certificate))
