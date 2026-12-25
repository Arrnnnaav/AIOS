param(
    [string]$SourceDir = 'dist\Orbyn',
    [string]$OutputDir = 'dist\release',
    # Also pack these local models (already pulled on this PC) and the Ollama
    # installer, for a computer that never connects to the internet:
    #   pwsh -File tools/make_release.ps1 -Model qwen3:4b-instruct -OllamaSetup OllamaSetup.exe
    [string[]]$Model = @(),
    [string]$OllamaSetup,
    # A folder holding "hub" (the Whisper model, as Hugging Face caches it) and
    # "kws" (the wake-word model), so voice works without a first download.
    [string]$VoiceDir,
    # Leave a folder to copy to a USB stick instead of a zip: a zip over 4 GB
    # does not fit on a FAT32 stick, and needs the space twice.
    [switch]$Folder
)
# Pack the built app to copy to another laptop: open it, double-click
# Install.cmd. Run tools/build_orbyn.ps1 first. Nothing is uploaded.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Join-Path $PSScriptRoot '..')
if (-not (Test-Path -LiteralPath (Join-Path $SourceDir 'Orbyn.exe'))) {
    throw "No build at $SourceDir. Run tools\build_orbyn.ps1 first."
}
$version = [regex]::Match((Get-Content -Raw 'ghostcursor\__init__.py'), '__version__ = "([^"]+)"').Groups[1].Value
$commit = (git rev-parse --short HEAD).Trim()
if (git status --porcelain --untracked-files=no) { $commit += '-modified' }
$kind = if ($Model) { 'offline' } elseif ($VoiceDir) { 'windows-x64-voice' } else { 'windows-x64' }
$name = "Orbyn-$version-$kind-$commit"

function Copy-Big([string]$From, [string]$To) {
    # Gigabytes: a hard link takes no space, where the drive allows one.
    try { New-Item -ItemType HardLink -Path $To -Target ([IO.Path]::GetFullPath($From)) -ErrorAction Stop | Out-Null }
    catch { Copy-Item -LiteralPath $From -Destination $To }
}

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$stage = Join-Path ([IO.Path]::GetFullPath($OutputDir)) (".stage-" + [guid]::NewGuid().ToString('N'))
$root = Join-Path $stage $name
New-Item -ItemType Directory -Path $root | Out-Null
try {
    Copy-Item -LiteralPath $SourceDir -Destination (Join-Path $root 'Orbyn') -Recurse
    Copy-Item -LiteralPath 'tools\Install-Orbyn.ps1', 'tools\Install.cmd', 'tools\Uninstall.cmd', 'docs\INSTALL.txt', 'docs\TRIAL.md' -Destination $root
    if ($Model) {
        $store = if ($env:OLLAMA_MODELS) { $env:OLLAMA_MODELS } else { Join-Path $env:USERPROFILE '.ollama\models' }
        $kit = Join-Path $root 'models'
        foreach ($m in $Model) {
            $family, $tag = $m.Split(':', 2)
            if (-not $tag) { $tag = 'latest' }
            $rel = "manifests\registry.ollama.ai\library\$family\$tag"
            $manifest = Join-Path $store $rel
            if (-not (Test-Path -LiteralPath $manifest)) { throw "Model $m is not on this PC: ollama pull $m" }
            New-Item -ItemType Directory -Force -Path (Split-Path (Join-Path $kit $rel)), (Join-Path $kit 'blobs') | Out-Null
            Copy-Item -LiteralPath $manifest -Destination (Join-Path $kit $rel)
            $parts = Get-Content -Raw -LiteralPath $manifest | ConvertFrom-Json
            foreach ($digest in @($parts.config.digest) + @($parts.layers.digest)) {
                $blob = $digest.Replace(':', '-')
                Copy-Big (Join-Path $store "blobs\$blob") (Join-Path $kit "blobs\$blob")
            }
        }
        if ($OllamaSetup) {
            Copy-Big $OllamaSetup (Join-Path $root 'OllamaSetup.exe')
        }
    }
    if ($VoiceDir) {
        foreach ($part in 'hub', 'kws') {
            if (-not (Test-Path -LiteralPath (Join-Path $VoiceDir $part))) { throw "No $part folder in $VoiceDir." }
            Copy-Item -LiteralPath (Join-Path $VoiceDir $part) -Destination (Join-Path $root "voice\$part") -Recurse
        }
    }
    if ($Folder) {
        $sums = Get-ChildItem -LiteralPath $root -Recurse -File | ForEach-Object {
            '{0}  {1}' -f (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLower(), $_.FullName.Substring($root.Length + 1)
        }
        Set-Content -LiteralPath (Join-Path $root 'SHA256SUMS.txt') -Value $sums -Encoding utf8
        $final = Join-Path ([IO.Path]::GetFullPath($OutputDir)) $name
        if (Test-Path -LiteralPath $final) { throw "$final is already there; remove it first." }
        Move-Item -LiteralPath $root -Destination $final
        $size = (Get-ChildItem -LiteralPath $final -Recurse -File | Measure-Object Length -Sum).Sum
        Write-Host "Release folder: $final ($([math]::Round($size / 1MB)) MB)"
        return
    }
    $zip = Join-Path ([IO.Path]::GetFullPath($OutputDir)) "$name.zip"
    Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
    # .NET, not Compress-Archive: that stops at 2 GB, and a model is larger.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $level = if ($Model) { 'NoCompression' } else { 'Optimal' }
    try { [IO.Compression.ZipFile]::CreateFromDirectory($stage, $zip, $level, $false) }
    catch {  # a full disk leaves half a zip that looks finished
        Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
        throw
    }
    $hash = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLower()
    Set-Content -LiteralPath "$zip.sha256" -Value "$hash  $name.zip" -Encoding ascii
    Write-Host "Release: $zip ($([math]::Round((Get-Item -LiteralPath $zip).Length / 1MB)) MB)"
    Write-Host "SHA-256: $hash"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
}
