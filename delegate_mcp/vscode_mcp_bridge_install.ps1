$extDir = "$env:USERPROFILE\.vscode\extensions"
$oldDir = "$extDir\vscode-mcp-bridge"
$tmpDir = "$env:TEMP\mcp-ide-bridge-pkg"
$vsixPath = "$env:TEMP\mcp-ide-bridge-0.1.0.vsix"

if (Test-Path $tmpDir) { Remove-Item $tmpDir -Recurse -Force }
New-Item -ItemType Directory -Path "$tmpDir\extension" | Out-Null

# Копируем ваш текущий extension.js
Copy-Item "$oldDir\extension.js" "$tmpDir\extension\extension.js" -Force

# Удаляем старую папку и запись в .obsolete, если она туда попала
if (Test-Path $oldDir) { Remove-Item $oldDir -Recurse -Force }
$obsoleteFile = "$extDir\.obsolete"
if (Test-Path $obsoleteFile) {
    $obs = Get-Content $obsoleteFile -Raw | ConvertFrom-Json
    if ($obs.PSObject.Properties["local.mcp-ide-bridge-0.1.0"]) {
        $obs.PSObject.Properties.Remove("local.mcp-ide-bridge-0.1.0")
        [System.IO.File]::WriteAllText($obsoleteFile, ($obs | ConvertTo-Json -Compress), (New-Object System.Text.UTF8Encoding $false))
    }
}

$utf8NoBom = New-Object System.Text.UTF8Encoding $false

$pkgJson = @'
{
  "name": "mcp-ide-bridge",
  "displayName": "MCP IDE Bridge",
  "publisher": "local",
  "version": "0.1.0",
  "engines": {
    "vscode": "^1.80.0"
  },
  "capabilities": {
    "untrustedWorkspaces": {
      "supported": true
    }
  },
  "activationEvents": [
    "onStartupFinished"
  ],
  "main": "./extension.js",
  "contributes": {
    "commands": [
      {
        "command": "mcpBridge.sendResult",
        "title": "MCP Bridge: Отправить ответ из буфера обмена"
      }
    ],
    "keybindings": [
      {
        "command": "mcpBridge.sendResult",
        "key": "ctrl+alt+m"
      }
    ]
  }
}
'@

$contentTypes = @'
<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension=".json" ContentType="application/json" />
  <Default Extension=".js" ContentType="application/javascript" />
  <Default Extension=".vsixmanifest" ContentType="text/xml" />
</Types>
'@

$vsixManifest = @'
<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
  <Metadata>
    <Identity Language="en-US" Id="mcp-ide-bridge" Version="0.1.0" Publisher="local" />
    <DisplayName>MCP IDE Bridge</DisplayName>
    <Description>Local HTTP bridge for MCP Model Delegator</Description>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code" />
  </Installation>
  <Dependencies />
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true" />
  </Assets>
</PackageManifest>
'@

[System.IO.File]::WriteAllText("$tmpDir\extension\package.json", $pkgJson, $utf8NoBom)
[System.IO.File]::WriteAllText("$tmpDir\[Content_Types].xml", $contentTypes, $utf8NoBom)
[System.IO.File]::WriteAllText("$tmpDir\extension.vsixmanifest", $vsixManifest, $utf8NoBom)

# Упаковываем в .vsix с прямыми слэшами в путях ZIP
if (Test-Path $vsixPath) { Remove-Item $vsixPath -Force }
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::Open($vsixPath, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    foreach ($rel in @("[Content_Types].xml", "extension.vsixmanifest", "extension/package.json", "extension/extension.js")) {
        $src = Join-Path $tmpDir ($rel -replace "/", "\")
        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $src, $rel) | Out-Null
    }
} finally {
    $zip.Dispose()
}

code --install-extension $vsixPath --force