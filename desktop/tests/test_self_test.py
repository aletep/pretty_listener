from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

from pretty_listener import faster_whisper_compat, self_test
from pretty_listener.runtime import BuildCapabilities


class SelfTestTest(unittest.TestCase):
    @staticmethod
    def _ctranslate2_module(device_count: int) -> types.ModuleType:
        module = types.ModuleType("ctranslate2")
        module.__version__ = "4.7.2"
        module.get_cuda_device_count = lambda: device_count
        module.get_supported_compute_types = lambda *_args, **_kwargs: {
            "float16",
            "int8_float16",
        }
        return module

    def test_cuda_runtime_probe_loads_cublas_without_a_visible_gpu(self) -> None:
        module = self._ctranslate2_module(0)
        with (
            mock.patch.dict(sys.modules, {"ctranslate2": module}),
            mock.patch.object(
                self_test,
                "_load_cublas_runtime",
                return_value="libcublas.so.12",
            ) as load_cublas,
        ):
            detail = self_test._ctranslate2_cuda_worker_probe()

        self.assertIn("CPU fallback", detail)
        self.assertIn("cuBLAS=libcublas.so.12", detail)
        load_cublas.assert_called_once_with()

    def test_cuda_runtime_probe_loads_cublas_when_gpu_is_visible(self) -> None:
        module = self._ctranslate2_module(1)
        with (
            mock.patch.dict(sys.modules, {"ctranslate2": module}),
            mock.patch.object(
                self_test,
                "_load_cublas_runtime",
                return_value="libcublas.so.12",
            ) as load_cublas,
        ):
            detail = self_test._ctranslate2_cuda_worker_probe()

        self.assertIn("CUDA devices=1", detail)
        self.assertIn("float16,int8_float16", detail)
        load_cublas.assert_called_once_with()

    def test_cuda_runtime_check_runs_in_spawn_worker(self) -> None:
        pool = mock.MagicMock()
        pool.apply.return_value = "cuBLAS=libcublas.so.12"
        context = mock.MagicMock()
        context.Pool.return_value.__enter__.return_value = pool
        with mock.patch.object(
            self_test.multiprocessing,
            "get_context",
            return_value=context,
        ) as get_context:
            detail = self_test._check_ctranslate2_cuda_runtime()

        self.assertEqual("cuBLAS=libcublas.so.12", detail)
        get_context.assert_called_once_with("spawn")
        pool.apply.assert_called_once_with(
            self_test._ctranslate2_cuda_worker_probe
        )

    def test_windows_cublas_probe_uses_cuda_path_bin(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            cuda_root = Path(temp_dir)
            cuda_bin = cuda_root / "bin"
            cuda_bin.mkdir()
            directory_handle = mock.MagicMock()
            with (
                mock.patch.object(sys, "platform", "win32"),
                mock.patch.dict(
                    self_test.os.environ,
                    {"CUDA_PATH": str(cuda_root)},
                    clear=False,
                ),
                mock.patch.object(
                    self_test.os,
                    "add_dll_directory",
                    return_value=directory_handle,
                    create=True,
                ) as add_directory,
                mock.patch("ctypes.WinDLL", create=True) as load_library,
            ):
                detail = self_test._load_cublas_runtime()

        self.assertEqual("cublas64_12.dll", detail)
        add_directory.assert_called_once_with(str(cuda_bin))
        directory_handle.__enter__.assert_called_once_with()
        load_library.assert_called_once_with("cublas64_12.dll")

    def test_llama_self_test_rejects_dishonest_accelerator_manifest(self) -> None:
        module = types.ModuleType("llama_cpp")
        module.llama_supports_gpu_offload = lambda: False
        capabilities = BuildCapabilities(
            platform="linux",
            architecture="x86_64",
            audio_backend="PulseAudio",
            builtin_summary_accelerator="cuda",
            bundled_ffmpeg=True,
            bundled_ffprobe=True,
        )
        with (
            mock.patch.dict(sys.modules, {"llama_cpp": module}),
            mock.patch.object(
                self_test,
                "probe_builtin_summary_accelerator",
                return_value="cpu",
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "declares cuda"):
                self_test._llama_cpp_worker_probe(
                    capabilities.builtin_summary_accelerator
                )

    def test_cuda_flavor_makes_ctranslate_runtime_check_required(self) -> None:
        revision = "1" * 40
        capabilities = BuildCapabilities(
            platform="linux",
            architecture="x86_64",
            audio_backend="PulseAudio",
            builtin_summary_accelerator="cuda",
            bundled_ffmpeg=True,
            bundled_ffprobe=True,
            source_revision=revision,
        )
        observed: dict[str, bool] = {}

        def fake_run_check(name, _callback, *, required=True):
            observed[name] = required
            return self_test.SelfTestCheck(name, True, required, "ok")

        with (
            mock.patch.object(self_test, "build_capabilities", return_value=capabilities),
            mock.patch.object(self_test, "is_frozen", return_value=True),
            mock.patch.object(self_test, "_run_check", side_effect=fake_run_check),
        ):
            report = self_test.run_self_test()

        self.assertTrue(report.success)
        self.assertTrue(observed["ctranslate2_cuda_runtime"])
        self.assertFalse(observed["parakeet_runtime_bundle"])
        self.assertEqual(revision, report.capabilities["source_revision"])

    def test_bundled_parakeet_runtime_makes_bundle_check_required(self) -> None:
        capabilities = BuildCapabilities(
            platform="linux",
            architecture="x86_64",
            audio_backend="PulseAudio",
            builtin_summary_accelerator="cpu",
            bundled_ffmpeg=True,
            bundled_ffprobe=True,
            bundled_parakeet_runtime=True,
            source_revision="2" * 40,
        )
        observed: dict[str, bool] = {}

        def fake_run_check(name, _callback, *, required=True):
            observed[name] = required
            return self_test.SelfTestCheck(name, True, required, "ok")

        with (
            mock.patch.object(self_test, "build_capabilities", return_value=capabilities),
            mock.patch.object(self_test, "is_frozen", return_value=True),
            mock.patch.object(self_test, "_run_check", side_effect=fake_run_check),
        ):
            report = self_test.run_self_test()

        self.assertTrue(report.success)
        self.assertTrue(observed["parakeet_runtime_bundle"])

    def test_frozen_faster_whisper_probe_uses_import_only_av_stub(self) -> None:
        module = types.ModuleType("faster_whisper")
        module.WhisperModel = type("WhisperModel", (), {})
        module.__version__ = "1.2.1"
        missing = object()
        previous_av = sys.modules.pop("av", missing)
        try:
            with (
                mock.patch.dict(sys.modules, {"faster_whisper": module}),
                mock.patch.object(self_test, "is_frozen", return_value=True),
                mock.patch.object(
                    faster_whisper_compat.runtime,
                    "is_frozen",
                    return_value=True,
                ),
            ):
                detail = self_test._check_faster_whisper_runtime()
                installed_av = sys.modules.get("av")
                self.assertTrue(
                    getattr(
                        installed_av,
                        "__pretty_listener_frozen_av_stub__",
                        False,
                    )
                )
                self.assertIn("bundled FFmpeg + NumPy PCM", detail)
        finally:
            sys.modules.pop("av", None)
            if previous_av is not missing:
                sys.modules["av"] = previous_av

    def test_llama_cuda_self_test_loads_backend_and_rejects_missing_runtime(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            package_dir = Path(temp_dir) / "llama_cpp"
            library_dir = package_dir / "lib"
            library_dir.mkdir(parents=True)
            backend = library_dir / "libggml-cuda.so"
            backend.write_bytes(b"native")
            module = types.ModuleType("llama_cpp")
            module.__file__ = str(package_dir / "__init__.py")
            module.llama_supports_gpu_offload = lambda: False
            capabilities = BuildCapabilities(
                platform="linux",
                architecture="x86_64",
                audio_backend="PulseAudio",
                builtin_summary_accelerator="cuda",
                bundled_ffmpeg=True,
                bundled_ffprobe=True,
            )
            with (
                mock.patch.dict(sys.modules, {"llama_cpp": module}),
                mock.patch.object(sys, "platform", "linux"),
                mock.patch.object(
                    self_test,
                    "probe_builtin_summary_accelerator",
                    return_value="cuda",
                ),
                mock.patch(
                    "ctypes.CDLL",
                    side_effect=OSError("libcublasLt.so.12 is missing"),
                ) as load_backend,
            ):
                with self.assertRaisesRegex(RuntimeError, "libcublasLt"):
                    self_test._llama_cpp_worker_probe(
                        capabilities.builtin_summary_accelerator
                    )

            load_backend.assert_called_once_with(str(backend))

    def test_llama_cuda_self_test_runs_in_spawn_worker(self) -> None:
        capabilities = BuildCapabilities(
            platform="windows",
            architecture="x86_64",
            audio_backend="WASAPI",
            builtin_summary_accelerator="cuda",
            bundled_ffmpeg=True,
            bundled_ffprobe=True,
        )
        pool = mock.MagicMock()
        pool.apply.return_value = "llama_cpp loaded, accelerator=cuda"
        context = mock.MagicMock()
        context.Pool.return_value.__enter__.return_value = pool
        with (
            mock.patch.object(
                self_test,
                "build_capabilities",
                return_value=capabilities,
            ),
            mock.patch.object(
                self_test.multiprocessing,
                "get_context",
                return_value=context,
            ) as get_context,
        ):
            detail = self_test._check_llama_cpp()

        self.assertEqual("llama_cpp loaded, accelerator=cuda", detail)
        get_context.assert_called_once_with("spawn")
        pool.apply.assert_called_once_with(
            self_test._llama_cpp_worker_probe,
            ("cuda",),
        )


if __name__ == "__main__":
    unittest.main()
