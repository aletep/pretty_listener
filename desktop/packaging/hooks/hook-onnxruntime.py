from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

datas = collect_data_files("onnxruntime")
binaries = collect_dynamic_libs("onnxruntime")
hiddenimports = [
    "onnxruntime.capi._pybind_state",
    "onnxruntime.capi.onnxruntime_pybind11_state",
]
