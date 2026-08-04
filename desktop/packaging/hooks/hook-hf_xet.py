from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

datas = collect_data_files("hf_xet")
binaries = collect_dynamic_libs("hf_xet")
hiddenimports = ["hf_xet.hf_xet"]
