param(
    [string]$SourceDir = 'dist\Orbyn',
    [string]$OutputDir = 'dist\release',
    # Also pack these local models (already pulled on this PC) and the Ollama
    # installer, for a computer that never connects to the internet:
    #   pwsh -File tools/make_release.ps1 -Model qwen3:4b-instruct -OllamaSetup OllamaSetup.exe
    [string[]]$Model = @(),
    [string]$OllamaSetup
)
# Pack the built app as one zip to copy to another laptop: unzip, double-click
# Install.cmd. Run tools/build_orbyn.ps1 first. Nothing is uploaded.
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Join-Path $PSScriptRoot '..')
if (-not (Test-Path -LiteralPath (Join-Path $SourceDir 'Orbyn.exe'))) {
    throw "No build at $SourceDir. Run tools\build_orbyn.ps1 first."
}
$version = [regex]::Match((Get-Content -Raw 'ghostcursor\__init__.py'), '__version__ = "([^"]+)"').Groups[1].Value
$commit = (git rev-parse --short HEAD).Trim()
if (git status --porcelain --untracked-files=no) { $commit += '-modified' }
$kind = if ($Model) { 'offline' } else { 'windows-x64' }
$name = "Orbyn-$version-$kind-$commit"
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
                Copy-Item -LiteralPath (Join-Path $store "blobs\$blob") -Destination (Join-Path $kit "blobs\$blob")
            }
        }
        if ($OllamaSetup) { Copy-Item -LiteralPath $OllamaSetup -Destination (Join-Path $root 'OllamaSetup.exe') }
    }
    $zip = Join-Path ([IO.Path]::GetFullPath($OutputDir)) "$name.zip"
    Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
    # .NET, not Compress-Archive: that stops at 2 GB, and a model is larger.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $level = if ($Model) { 'NoCompression' } else { 'Optimal' }
    [IO.Compression.ZipFile]::CreateFromDirectory($stage, $zip, $level, $false)
    $hash = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLower()
    Set-Content -LiteralPath "$zip.sha256" -Value "$hash  $name.zip" -Encoding ascii
    Write-Host "Release: $zip ($([math]::Round((Get-Item -LiteralPath $zip).Length / 1MB)) MB)"
    Write-Host "SHA-256: $hash"
} finally {
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
}
