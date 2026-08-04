param(
    [switch]$AllowDirty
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

$BuildRoot = Join-Path $Root ".build/windows-x64"
$Venv = Join-Path $BuildRoot "venv"
$Python = Join-Path $Venv "Scripts/python.exe"
$PyInstaller = Join-Path $Venv "Scripts/pyinstaller.exe"
$ReleaseDir = Join-Path $Root "dist/release/$Version"
$PyInstallerDist = Join-Path $BuildRoot "pyinstaller"
$IconsDir = Join-Path $BuildRoot "icons"
$FfmpegDir = if ($env:PRETTY_LISTENER_FFMPEG_DIR) { $env:PRETTY_LISTENER_FFMPEG_DIR } else { Join-Path $Root "packaging/vendor/ffmpeg/windows-x64/bin" }
$FfmpegManifest = if ($env:PRETTY_LISTENER_FFMPEG_MANIFEST) { $env:PRETTY_LISTENER_FFMPEG_MANIFEST } else { Join-Path $Root "packaging/ffmpeg-manifest.json" }
$Capabilities = Join-Path $BuildRoot "build-capabilities.json"

New-Item -ItemType Directory -Force $BuildRoot, $ReleaseDir, $IconsDir | Out-Null
if (-not (Test-Path $Python)) {
    Invoke-BootstrapPython -Arguments @("-m", "venv", $Venv)
}
& $Python -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }
& $Python -m pip install -c "packaging/locks/windows-py311.txt" -e ".[windows,dev,build]"
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed" }
if (-not $AllowDirty) {
    & $Python packaging/release_tools.py check-clean
    if ($LASTEXITCODE -ne 0) { throw "Release builds require a clean working tree" }
}
& $Python -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "Tests failed" }
& $Python packaging/prepare_icons.py --source packaging/assets/pretty-listener-1024.png --destination $IconsDir
if ($LASTEXITCODE -ne 0) { throw "Icon generation failed" }
& $Python packaging/release_tools.py verify-ffmpeg --target windows-x64 --manifest $FfmpegManifest --binary-dir $FfmpegDir
if ($LASTEXITCODE -ne 0) { throw "FFmpeg verification failed" }
& $Python packaging/release_tools.py write-capabilities --output $Capabilities --platform windows --architecture x86_64 --audio-backend WASAPI --summary-accelerator cpu --binary-dir $FfmpegDir
if ($LASTEXITCODE -ne 0) { throw "Capability manifest generation failed" }

$env:PRETTY_LISTENER_FFMPEG_DIR = $FfmpegDir
$env:PRETTY_LISTENER_FFMPEG_MANIFEST = $FfmpegManifest
$env:PRETTY_LISTENER_BUILD_CAPABILITIES = $Capabilities
$env:PRETTY_LISTENER_ICON = Join-Path $IconsDir "pretty-listener.ico"
$env:PRETTY_LISTENER_BUILD_MODE = "onedir"
$env:PRETTY_LISTENER_EXECUTABLE_NAME = "PrettyListener"
$env:PRETTY_LISTENER_DISTRIBUTION_NAME = "PrettyListener"
Remove-Item -Recurse -Force $PyInstallerDist -ErrorAction SilentlyContinue
& $PyInstaller --noconfirm --clean --distpath $PyInstallerDist --workpath (Join-Path $BuildRoot "work-onedir") packaging/pretty_listener.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller onedir failed" }

$PayloadExe = Join-Path $PyInstallerDist "PrettyListener/PrettyListener.exe"
$SelfTestData = Join-Path $BuildRoot "self-test-onedir"
& $PayloadExe --self-test --data-dir $SelfTestData --self-test-report (Join-Path $BuildRoot "self-test-windows-onedir.json")
if ($LASTEXITCODE -ne 0) { throw "Packaged onedir self-test failed" }

$env:PRETTY_LISTENER_BUILD_MODE = "onefile"
$env:PRETTY_LISTENER_EXECUTABLE_NAME = "PrettyListener-$Version-windows-x64"
& $PyInstaller --noconfirm --clean --distpath $PyInstallerDist --workpath (Join-Path $BuildRoot "work-onefile") packaging/pretty_listener.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller onefile failed" }
$StandaloneExe = Join-Path $PyInstallerDist "PrettyListener-$Version-windows-x64.exe"
& $StandaloneExe --self-test --data-dir (Join-Path $BuildRoot "self-test-onefile") --self-test-report (Join-Path $ReleaseDir "self-test-windows-onefile.json")
if ($LASTEXITCODE -ne 0) { throw "Packaged onefile self-test failed" }
Copy-Item -Force $StandaloneExe (Join-Path $ReleaseDir "PrettyListener-$Version-windows-x64.exe")

$Iscc = if ($env:ISCC_EXE) { $env:ISCC_EXE } else { "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" }
if (-not (Test-Path $Iscc)) { throw "Inno Setup 6 was not found. Set ISCC_EXE." }
& $Iscc "/DMyAppVersion=$Version" "/DPayloadDir=$(Join-Path $PyInstallerDist 'PrettyListener')" "/DReleaseDir=$ReleaseDir" "/DAppIcon=$(Join-Path $IconsDir 'pretty-listener.ico')" "packaging/windows/PrettyListener.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }

$SetupExe = Join-Path $ReleaseDir "PrettyListener-$Version-windows-x64-setup.exe"
$InstallSmokeDir = Join-Path $BuildRoot "installed-setup"
Remove-Item -Recurse -Force $InstallSmokeDir -ErrorAction SilentlyContinue
$Uninstaller = Join-Path $InstallSmokeDir "unins000.exe"
$UninstallFailed = $false
try {
    & $SetupExe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /NOICONS "/DIR=$InstallSmokeDir"
    if ($LASTEXITCODE -ne 0) { throw "Installer smoke installation failed" }
    $InstalledExe = Join-Path $InstallSmokeDir "PrettyListener.exe"
    & $InstalledExe --self-test --data-dir (Join-Path $BuildRoot "self-test-setup") --self-test-report (Join-Path $ReleaseDir "self-test-windows-setup.json")
    if ($LASTEXITCODE -ne 0) { throw "Installed application self-test failed" }
}
finally {
    if (Test-Path $Uninstaller) {
        & $Uninstaller /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
        $UninstallFailed = $LASTEXITCODE -ne 0
    }
}
if ($UninstallFailed) { throw "Installer smoke uninstall failed" }
Write-Host "Windows artifacts: $ReleaseDir"
