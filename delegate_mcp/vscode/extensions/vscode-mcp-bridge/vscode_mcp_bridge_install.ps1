param(
    [string]$SourceDir = $PSScriptRoot,
    [string]$ExtensionCli = "code"
)
$ErrorActionPreference = "Stop"

$required = @("extension.js", "package.json")
foreach ($file in $required) {
    if (-not (Test-Path (Join-Path $SourceDir $file))) {
        throw "Не найден исходный файл: $(Join-Path $SourceDir $file)"
    }
}

$stagingDir = Join-Path $env:TEMP "mcp-ide-bridge-$(New-Guid)"
$vsixPath = Join-Path $stagingDir "mcp-ide-bridge-0.2.0.vsix"
New-Item -ItemType Directory -Path (Join-Path $stagingDir "extension") -Force | Out-Null
Copy-Item (Join-Path $SourceDir "extension.js") (Join-Path $stagingDir "extension/extension.js") -Force
Copy-Item (Join-Path $SourceDir "package.json") (Join-Path $stagingDir "extension/package.json") -Force

try {
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    $contentTypes = @'
<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="json" ContentType="application/json" />
  <Default Extension="js" ContentType="application/javascript" />
  <Default Extension="vsixmanifest" ContentType="text/xml" />
</Types>
'@
    $manifest = @'
<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
  <Metadata>
    <Identity Language="en-US" Id="mcp-ide-bridge" Version="0.2.0" Publisher="local" />
    <DisplayName>MCP IDE Bridge</DisplayName>
    <Description>Local HTTP bridge for MCP Model Delegator</Description>
  </Metadata>
  <Installation><InstallationTarget Id="Microsoft.VisualStudio.Code" /></Installation>
  <Dependencies />
  <Assets><Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true" /></Assets>
</PackageManifest>
'@
    [System.IO.File]::WriteAllText((Join-Path $stagingDir "[Content_Types].xml"), $contentTypes, $utf8)
    [System.IO.File]::WriteAllText((Join-Path $stagingDir "extension.vsixmanifest"), $manifest, $utf8)

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [System.IO.Compression.ZipFile]::Open($vsixPath, [System.IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($rel in @("[Content_Types].xml", "extension.vsixmanifest", "extension/package.json", "extension/extension.js")) {
            $src = Join-Path $stagingDir ($rel -replace "/", "\")
            [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $src, $rel) | Out-Null
        }
    } finally { $zip.Dispose() }

    & $ExtensionCli --install-extension $vsixPath --force
    if ($LASTEXITCODE -ne 0) { throw "VS Code не смог установить расширение (exit code $LASTEXITCODE)" }
    Write-Host "MCP IDE Bridge 0.2.0 установлен. Перезапустите окна VS Code."
} finally {
    if (Test-Path $stagingDir) { Remove-Item $stagingDir -Recurse -Force }
}
