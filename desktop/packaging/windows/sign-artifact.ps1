[CmdletBinding(DefaultParameterSetName = "Artifact")]
param(
    [Parameter(ParameterSetName = "Artifact", Position = 0, Mandatory = $true)]
    [string]$Path,
    [Parameter(ParameterSetName = "Check", Mandatory = $true)]
    [switch]$CheckConfiguration,
    [Parameter(ParameterSetName = "Artifact")]
    [switch]$VerifyOnly
)

$ErrorActionPreference = "Stop"

function Find-SignTool {
    if ($env:PRETTY_LISTENER_WINDOWS_SIGNTOOL) {
        $configured = Get-Item -LiteralPath $env:PRETTY_LISTENER_WINDOWS_SIGNTOOL -ErrorAction Stop
        return $configured.FullName
    }
    $command = Get-Command signtool.exe -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $kitsRoot = Join-Path ${env:ProgramFiles(x86)} "Windows Kits\10\bin"
    if (Test-Path -LiteralPath $kitsRoot) {
        $candidate = Get-ChildItem -LiteralPath $kitsRoot -Filter signtool.exe -File -Recurse |
            Where-Object { $_.FullName -match '\\x64\\signtool\.exe$' } |
            Sort-Object FullName -Descending |
            Select-Object -First 1
        if ($candidate) { return $candidate.FullName }
    }
    throw "signtool.exe was not found. Install the Windows 10/11 SDK or set PRETTY_LISTENER_WINDOWS_SIGNTOOL."
}

$Thumbprint = ($env:PRETTY_LISTENER_WINDOWS_CERTIFICATE_SHA1 -replace '\s', '').ToUpperInvariant()
if ($Thumbprint -notmatch '^[0-9A-F]{40}$') {
    throw "PRETTY_LISTENER_WINDOWS_CERTIFICATE_SHA1 must be an exact 40-hex certificate thumbprint."
}
$TimestampUrl = $env:PRETTY_LISTENER_WINDOWS_TIMESTAMP_URL
$TimestampUri = $null
if (-not [Uri]::TryCreate($TimestampUrl, [UriKind]::Absolute, [ref]$TimestampUri) -or $TimestampUri.Scheme -ne "https") {
    throw "PRETTY_LISTENER_WINDOWS_TIMESTAMP_URL must be an absolute HTTPS RFC 3161 timestamp URL."
}
$UseMachineStore = $env:PRETTY_LISTENER_WINDOWS_CERTIFICATE_MACHINE_STORE -eq "1"
$StorePath = if ($UseMachineStore) { "Cert:\LocalMachine\My" } else { "Cert:\CurrentUser\My" }
$Certificate = Get-ChildItem -LiteralPath $StorePath -CodeSigningCert |
    Where-Object { $_.Thumbprint -eq $Thumbprint } |
    Select-Object -First 1
if (-not $Certificate -or -not $Certificate.HasPrivateKey) {
    throw "The configured code-signing certificate/private key was not found in $StorePath."
}
if ($Certificate.NotAfter -le [DateTime]::UtcNow) {
    throw "The configured Windows code-signing certificate is expired."
}
if ($Certificate.NotBefore -gt [DateTime]::UtcNow) {
    throw "The configured Windows code-signing certificate is not valid yet."
}
$SignTool = Find-SignTool
if ($CheckConfiguration) {
    Write-Host "Authenticode preflight passed for certificate $Thumbprint."
    exit 0
}

$ResolvedPath = (Resolve-Path -LiteralPath $Path).Path
if (-not $VerifyOnly) {
    $SignArguments = @(
        "sign", "/sha1", $Thumbprint, "/s", "My", "/fd", "SHA256",
        "/tr", $TimestampUrl, "/td", "SHA256", "/d", "Pretty Listener"
    )
    if ($UseMachineStore) { $SignArguments += "/sm" }
    $SignArguments += $ResolvedPath
    & $SignTool @SignArguments
    if ($LASTEXITCODE -ne 0) { throw "Authenticode signing failed: $ResolvedPath" }
}

& $SignTool verify /pa /all /tw /v $ResolvedPath
if ($LASTEXITCODE -ne 0) {
    throw "Authenticode verification or RFC 3161 timestamp verification failed: $ResolvedPath"
}
$Signature = Get-AuthenticodeSignature -LiteralPath $ResolvedPath
if ($Signature.Status -ne [System.Management.Automation.SignatureStatus]::Valid) {
    throw "PowerShell Authenticode validation failed: $ResolvedPath ($($Signature.Status))"
}
if (-not $Signature.SignerCertificate -or $Signature.SignerCertificate.Thumbprint -ne $Thumbprint) {
    throw "Authenticode signer identity mismatch: $ResolvedPath"
}
if (-not $Signature.TimeStamperCertificate) {
    throw "Authenticode RFC 3161 timestamp is missing: $ResolvedPath"
}
