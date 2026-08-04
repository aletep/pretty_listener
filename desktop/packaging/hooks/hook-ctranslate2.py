from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

datas = collect_data_files("ctranslate2")
binaries = collect_dynamic_libs("ctranslate2")
hiddenimports = ["ctranslate2._ext"]
