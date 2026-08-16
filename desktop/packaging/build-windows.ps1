param(
    [switch]$Nvidia
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root
$BootstrapExecutable = if (Get-Command py -ErrorAction SilentlyContinue) { "py" } else { "python" }
$BootstrapPrefix = if ($BootstrapExecutable -eq "py") { @("-3.11") } else { @() }

function Invoke-BootstrapPython {
    param([string[]]$Arguments)
    $CommandArguments = @($script:BootstrapPrefix) + $Arguments
    & $script:BootstrapExecutable @CommandArguments
    if ($LASTEXITCODE -ne 0) { throw "Python command failed: $Arguments" }
}

$BootstrapVersion = (Invoke-BootstrapPython -Arguments @("-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')") | Out-String).Trim()
if ($BootstrapVersion -ne "3.11") {
    throw "Python 3.11 is required, found $BootstrapVersion"
}
Invoke-BootstrapPython -Arguments @("packaging/release_tools.py", "check-arch", "x86_64")
$Version = (Invoke-BootstrapPython -Arguments @("packaging/release_tools.py", "version") | Out-String).Trim()
if (-not $Version) { throw "Could not read project version" }
$SummaryAccelerator = if ($Nvidia) { "cuda" } else { "cpu" }
$FlavorSuffix = if ($Nvidia) { "-nvidia" } else { "" }
$ReleaseApiBaseUrl = $env:PRETTY_LISTENER_RELEASE_API_BASE_URL
$ReleaseOidcIssuer = $env:PRETTY_LISTENER_RELEASE_OIDC_ISSUER
$ReleaseOidcClientId = if ($env:PRETTY_LISTENER_RELEASE_OIDC_CLIENT_ID) { $env:PRETTY_LISTENER_RELEASE_OIDC_CLIENT_ID } else { "pretty-listener-desktop" }
if (-not $ReleaseApiBaseUrl -or -not $ReleaseOidcIssuer) {
    throw "Set PRETTY_LISTENER_RELEASE_API_BASE_URL and PRETTY_LISTENER_RELEASE_OIDC_ISSUER to production HTTPS URLs"
}
$FfmpegManifest = if ($env:PRETTY_LISTENER_FFMPEG_MANIFEST) { $env:PRETTY_LISTENER_FFMPEG_MANIFEST } else { Join-Path $Root "packaging/ffmpeg-manifest.json" }
$ParakeetRuntimeManifest = if ($env:PRETTY_LISTENER_PARAKEET_RUNTIME_MANIFEST) { $env:PRETTY_LISTENER_PARAKEET_RUNTIME_MANIFEST } else { Join-Path $Root "packaging/parakeet-runtime-manifest.json" }
$LlamaCudaWheel = if ($env:PRETTY_LISTENER_LLAMA_CUDA_WHEEL) { $env:PRETTY_LISTENER_LLAMA_CUDA_WHEEL } else { Join-Path $Root "packaging/vendor/llama-cpp-cuda/llama_cpp_python-0.3.25-py3-none-win_amd64.whl" }
$LlamaCudaManifest = if ($env:PRETTY_LISTENER_LLAMA_CUDA_MANIFEST) { $env:PRETTY_LISTENER_LLAMA_CUDA_MANIFEST } else { Join-Path $Root "packaging/llama-cuda-wheel-manifest.json" }
Invoke-BootstrapPython -Arguments @(
    "packaging/release_tools.py",
    "validate-cloud-config",
    "--api-base-url", $ReleaseApiBaseUrl,
    "--oidc-issuer", $ReleaseOidcIssuer,
    "--oidc-client-id", $ReleaseOidcClientId
)
Invoke-BootstrapPython -Arguments @(
    "packaging/release_tools.py",
    "check-release-inputs",
    "--ffmpeg-manifest", $FfmpegManifest,
    "--parakeet-runtime-manifest", $ParakeetRuntimeManifest
)
if ($Nvidia) {
    Invoke-BootstrapPython -Arguments @(
        "packaging/release_tools.py",
        "verify-llama-cuda-wheel",
        "--target", "windows-x64",
        "--manifest", $LlamaCudaManifest,
        "--wheel", $LlamaCudaWheel
    )
}
$SignScript = Join-Path $Root "packaging/windows/sign-artifact.ps1"
& $SignScript -CheckConfiguration
if ($LASTEXITCODE -ne 0) { throw "Authenticode signing preflight failed" }

$BuildRoot = Join-Path $Root ".build/windows-x64$FlavorSuffix"
$Venv = Join-Path $BuildRoot "venv"
$Python = Join-Path $Venv "Scripts/python.exe"
$PyInstaller = Join-Path $Venv "Scripts/pyinstaller.exe"
$ReleaseDir = Join-Path $Root "dist/release/$Version"
$PyInstallerDist = Join-Path $BuildRoot "pyinstaller"
$IconsDir = Join-Path $BuildRoot "icons"
$FfmpegDir = if ($env:PRETTY_LISTENER_FFMPEG_DIR) { $env:PRETTY_LISTENER_FFMPEG_DIR } else { Join-Path $Root "packaging/vendor/ffmpeg/windows-x64/bin" }
$Capabilities = Join-Path $BuildRoot "build-capabilities.json"
$CloudConfig = Join-Path $BuildRoot "cloud-config.json"
$ParakeetRuntimeSourceDir = if ($env:PRETTY_LISTENER_PARAKEET_RUNTIME_SOURCE_DIR) { $env:PRETTY_LISTENER_PARAKEET_RUNTIME_SOURCE_DIR } else { Join-Path $Root "packaging/vendor/parakeet-runtime/windows-x64-cpu" }
$ParakeetRuntimeDir = Join-Path $BuildRoot "parakeet-runtime/windows-x64-cpu"

New-Item -ItemType Directory -Force $BuildRoot, $ReleaseDir, $IconsDir | Out-Null
Invoke-BootstrapPython -Arguments @(
    "packaging/fetch_ffmpeg_bundle.py",
    "--manifest", $FfmpegManifest,
    "--target", "windows-x64",
    "--output", $FfmpegDir
)
Remove-Item -Recurse -Force $Venv -ErrorAction SilentlyContinue
Invoke-BootstrapPython -Arguments @("-m", "venv", $Venv)
& $Python -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }
& $Python packaging/release_tools.py write-cloud-config --output $CloudConfig --api-base-url $ReleaseApiBaseUrl --oidc-issuer $ReleaseOidcIssuer --oidc-client-id $ReleaseOidcClientId
if ($LASTEXITCODE -ne 0) { throw "Production cloud config generation failed" }
if ($Nvidia) {
    & $Python packaging/release_tools.py verify-llama-cuda-wheel --target windows-x64 --manifest $LlamaCudaManifest --wheel $LlamaCudaWheel
    if ($LASTEXITCODE -ne 0) { throw "llama.cpp CUDA wheel verification failed" }
    & $Python -m pip install --force-reinstall --no-deps $LlamaCudaWheel
    if ($LASTEXITCODE -ne 0) { throw "llama.cpp CUDA wheel installation failed" }
}
& $Python -m pip install -c "packaging/locks/windows-py311.txt" ".[windows,dev,build]"
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }
& $Python packaging/release_tools.py verify-installed-package-data
if ($LASTEXITCODE -ne 0) { throw "Installed package data verification failed" }
if ($Nvidia) {
    & $Python -c 'from pretty_listener.runtime import probe_builtin_summary_accelerator; detected = probe_builtin_summary_accelerator(); assert detected == "cuda", f"llama.cpp CUDA runtime probe returned {detected}"'
    if ($LASTEXITCODE -ne 0) { throw "llama.cpp CUDA runtime probe failed" }
}
& $Python packaging/release_tools.py check-clean
if ($LASTEXITCODE -ne 0) { throw "Release builds require a clean working tree" }
& $Python -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "Tests failed" }
& $Python packaging/prepare_icons.py --source packaging/assets/pretty-listener-1024.png --destination $IconsDir
if ($LASTEXITCODE -ne 0) { throw "Icon generation failed" }
& $Python packaging/release_tools.py verify-ffmpeg --target windows-x64 --manifest $FfmpegManifest --binary-dir $FfmpegDir
if ($LASTEXITCODE -ne 0) { throw "FFmpeg verification failed" }
Remove-Item -Recurse -Force $ParakeetRuntimeDir -ErrorAction SilentlyContinue
& $Python packaging/release_tools.py stage-parakeet-runtime --target windows-x64-cpu --manifest $ParakeetRuntimeManifest --runtime-dir $ParakeetRuntimeSourceDir --output $ParakeetRuntimeDir
if ($LASTEXITCODE -ne 0) { throw "Parakeet runtime verification failed" }
& $Python packaging/release_tools.py write-capabilities --output $Capabilities --platform windows --architecture x86_64 --audio-backend WASAPI --summary-accelerator $SummaryAccelerator --binary-dir $FfmpegDir --parakeet-runtime-dir $ParakeetRuntimeDir
if ($LASTEXITCODE -ne 0) { throw "Capability manifest generation failed" }

$env:PRETTY_LISTENER_FFMPEG_DIR = $FfmpegDir
$env:PRETTY_LISTENER_FFMPEG_MANIFEST = $FfmpegManifest
$env:PRETTY_LISTENER_BUILD_CAPABILITIES = $Capabilities
$env:PRETTY_LISTENER_CLOUD_CONFIG = $CloudConfig
$env:PRETTY_LISTENER_PARAKEET_RUNTIME_DIR = $ParakeetRuntimeDir
$env:PRETTY_LISTENER_PARAKEET_RUNTIME_TARGET = "windows-x64-cpu"
$env:PRETTY_LISTENER_ICON = Join-Path $IconsDir "pretty-listener.ico"
$env:PRETTY_LISTENER_BUILD_MODE = "onedir"
$env:PRETTY_LISTENER_EXECUTABLE_NAME = "PrettyListener"
$env:PRETTY_LISTENER_DISTRIBUTION_NAME = "PrettyListener"
Remove-Item -Recurse -Force $PyInstallerDist -ErrorAction SilentlyContinue
& $PyInstaller --noconfirm --clean --distpath $PyInstallerDist --workpath (Join-Path $BuildRoot "work-onedir") packaging/pretty_listener.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller onedir failed" }
& $Python packaging/release_tools.py verify-no-bundled-nvidia-runtime --root (Join-Path $PyInstallerDist "PrettyListener")
if ($LASTEXITCODE -ne 0) { throw "Packaged payload contains external NVIDIA runtime libraries" }
& $Python packaging/release_tools.py verify-no-bundled-pyav --root (Join-Path $PyInstallerDist "PrettyListener")
if ($LASTEXITCODE -ne 0) { throw "Packaged payload contains PyAV or private codec libraries" }

$PayloadExe = Join-Path $PyInstallerDist "PrettyListener/PrettyListener.exe"
$PayloadRoot = Join-Path $PyInstallerDist "PrettyListener"
$SignablePayload = Get-ChildItem -LiteralPath $PayloadRoot -File -Recurse |
    Where-Object { $_.Extension.ToLowerInvariant() -in @(".exe", ".dll", ".pyd") }
if (-not $SignablePayload) { throw "PyInstaller payload has no signable PE files" }
foreach ($SignableFile in $SignablePayload) {
    & $SignScript $SignableFile.FullName
    if ($LASTEXITCODE -ne 0) { throw "Payload Authenticode signing failed: $($SignableFile.FullName)" }
}
$SelfTestData = Join-Path $BuildRoot "self-test-onedir"
Remove-Item -Recurse -Force $SelfTestData -ErrorAction SilentlyContinue
& $PayloadExe --self-test --data-dir $SelfTestData --self-test-report (Join-Path $BuildRoot "self-test-windows-onedir.json")
if ($LASTEXITCODE -ne 0) { throw "Packaged onedir self-test failed" }

$env:PRETTY_LISTENER_BUILD_MODE = "onefile"
$env:PRETTY_LISTENER_EXECUTABLE_NAME = "PrettyListener-$Version$FlavorSuffix-windows-x64"
& $PyInstaller --noconfirm --clean --distpath $PyInstallerDist --workpath (Join-Path $BuildRoot "work-onefile") packaging/pretty_listener.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller onefile failed" }
$StandaloneExe = Join-Path $PyInstallerDist "PrettyListener-$Version$FlavorSuffix-windows-x64.exe"
& $SignScript $StandaloneExe
if ($LASTEXITCODE -ne 0) { throw "Packaged onefile Authenticode signing failed" }
$OneFileSelfTestData = Join-Path $BuildRoot "self-test-onefile"
Remove-Item -Recurse -Force $OneFileSelfTestData -ErrorAction SilentlyContinue
& $StandaloneExe --self-test --data-dir $OneFileSelfTestData --self-test-report (Join-Path $ReleaseDir "self-test-windows$FlavorSuffix-onefile.json")
if ($LASTEXITCODE -ne 0) { throw "Packaged onefile self-test failed" }
Copy-Item -Force $StandaloneExe (Join-Path $ReleaseDir "PrettyListener-$Version$FlavorSuffix-windows-x64.exe")

$Iscc = if ($env:ISCC_EXE) { $env:ISCC_EXE } else { "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" }
if (-not (Test-Path $Iscc)) { throw "Inno Setup 6 was not found. Set ISCC_EXE." }
$InnoSignCommand = 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $SignScript + '" $f'
& $Iscc "/Sprettylistenersign=$InnoSignCommand" "/DMyAppVersion=$Version" "/DArtifactFlavor=$FlavorSuffix" "/DPayloadDir=$(Join-Path $PyInstallerDist 'PrettyListener')" "/DReleaseDir=$ReleaseDir" "/DAppIcon=$(Join-Path $IconsDir 'pretty-listener.ico')" "packaging/windows/PrettyListener.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }

$SetupExe = Join-Path $ReleaseDir "PrettyListener-$Version$FlavorSuffix-windows-x64-setup.exe"
& $SignScript $SetupExe -VerifyOnly
if ($LASTEXITCODE -ne 0) { throw "Installer Authenticode verification failed" }
$InstallSmokeDir = Join-Path $BuildRoot "installed-setup"
Remove-Item -Recurse -Force $InstallSmokeDir -ErrorAction SilentlyContinue
$Uninstaller = Join-Path $InstallSmokeDir "unins000.exe"
$UninstallFailed = $false
try {
    & $SetupExe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /NOICONS "/DIR=$InstallSmokeDir"
    if ($LASTEXITCODE -ne 0) { throw "Installer smoke installation failed" }
    $InstalledExe = Join-Path $InstallSmokeDir "PrettyListener.exe"
    $SetupSelfTestData = Join-Path $BuildRoot "self-test-setup"
    Remove-Item -Recurse -Force $SetupSelfTestData -ErrorAction SilentlyContinue
    & $InstalledExe --self-test --data-dir $SetupSelfTestData --self-test-report (Join-Path $ReleaseDir "self-test-windows$FlavorSuffix-setup.json")
    if ($LASTEXITCODE -ne 0) { throw "Installed application self-test failed" }
}
finally {
    if (Test-Path $Uninstaller) {
        & $SignScript $Uninstaller -VerifyOnly
        if ($LASTEXITCODE -ne 0) { throw "Signed uninstaller verification failed" }
        & $Uninstaller /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
        $UninstallFailed = $LASTEXITCODE -ne 0
    }
}
if ($UninstallFailed) { throw "Installer smoke uninstall failed" }
$SigningReport = Join-Path $ReleaseDir "signing-windows$FlavorSuffix.json"
& $Python packaging/release_tools.py write-signing-report --output $SigningReport --platform windows --method authenticode-sha256-rfc3161 --identity $env:PRETTY_LISTENER_WINDOWS_CERTIFICATE_SHA1 --artifact (Join-Path $ReleaseDir "PrettyListener-$Version$FlavorSuffix-windows-x64.exe") --artifact $SetupExe
if ($LASTEXITCODE -ne 0) { throw "Windows signing report generation failed" }
Write-Host "Windows artifacts: $ReleaseDir"
