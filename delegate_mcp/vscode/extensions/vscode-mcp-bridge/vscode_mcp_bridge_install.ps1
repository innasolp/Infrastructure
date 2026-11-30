param(
    [string]$SourceDir = $PSScriptRoot,
    [string]$ExtensionCli = "code"
)
$ErrorActionPreference = "Stop"

function Get-McpBridgeLanguage {
    foreach ($candidate in @($env:MCP_BRIDGE_LANG, $env:DELEGATOR_LANG, [System.Globalization.CultureInfo]::CurrentUICulture.TwoLetterISOLanguageName)) {
        if ([string]::IsNullOrWhiteSpace($candidate)) { continue }
        $code = ($candidate -replace '-', '_').Split('_')[0].Split('.')[0].ToLowerInvariant()
        if ($code -in @('ru', 'en')) { return $code }
    }
    return 'en'
}

$script:McpBridgeLang = Get-McpBridgeLanguage
$script:McpBridgeMessages = @{}

function Load-McpBridgeMessages {
    foreach ($lang in @($script:McpBridgeLang, 'en')) {
        $file = Join-Path $SourceDir "locales/$lang.json"
        if (-not (Test-Path $file)) { continue }
        try {
            $json = [System.IO.File]::ReadAllText($file, [System.Text.Encoding]::UTF8)
            $script:McpBridgeMessages[$lang] = $json | ConvertFrom-Json
        } catch {
            $script:McpBridgeMessages[$lang] = $null
        }
    }
}

function Get-McpBridgeMessage {
    param(
        [Parameter(Mandatory = $true)][string]$Key,
        [hashtable]$Values = @{}
    )

    $template = $null
    foreach ($lang in @($script:McpBridgeLang, 'en')) {
        $data = $script:McpBridgeMessages[$lang]
        if ($null -eq $data) { continue }
        $node = $data
        foreach ($part in $Key.Split('.')) {
            if ($null -eq $node) { break }
            $node = $node.$part
        }
        if ($null -ne $node) {
            $template = [string]$node
            break
        }
    }
    if ($null -eq $template) { return $Key }
    foreach ($entry in $Values.GetEnumerator()) {
        $template = $template.Replace("{$($entry.Key)}", [string]$entry.Value)
    }
    return $template
}

Load-McpBridgeMessages

$required = @("extension.js", "package.json", "i18n.js")
foreach ($file in $required) {
    if (-not (Test-Path (Join-Path $SourceDir $file))) {
        throw (Get-McpBridgeMessage -Key 'install.source_file_not_found' -Values @{ path = (Join-Path $SourceDir $file) })
    }
}

$localeSourceDir = Join-Path $SourceDir "locales"
$localeJsonFiles = @(Get-ChildItem -Path $localeSourceDir -Filter *.json -ErrorAction SilentlyContinue)
if ($localeJsonFiles.Count -eq 0) {
    throw (Get-McpBridgeMessage -Key 'install.locales_missing' -Values @{ path = $localeSourceDir })
}

$tmpDir = Join-Path $env:TEMP "mcp-ide-bridge-v0.3.0"
$vsixPath = Join-Path $env:TEMP "mcp-ide-bridge-0.3.0.vsix"
if (Test-Path $tmpDir) { Remove-Item $tmpDir -Recurse -Force }
New-Item -ItemType Directory -Path (Join-Path $tmpDir "extension") -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $tmpDir "extension/locales") -Force | Out-Null
Copy-Item (Join-Path $SourceDir "extension.js") (Join-Path $tmpDir "extension/extension.js") -Force
Copy-Item (Join-Path $SourceDir "package.json") (Join-Path $tmpDir "extension/package.json") -Force
Copy-Item (Join-Path $SourceDir "i18n.js") (Join-Path $tmpDir "extension/i18n.js") -Force
foreach ($localeFile in $localeJsonFiles) {
    Copy-Item $localeFile.FullName (Join-Path $tmpDir "extension/locales") -Force
}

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
    <Identity Language="en-US" Id="mcp-ide-bridge" Version="0.3.0" Publisher="local" />
    <DisplayName>MCP IDE Bridge</DisplayName>
    <Description>Local HTTP bridge for MCP Model Delegator</Description>
  </Metadata>
  <Installation><InstallationTarget Id="Microsoft.VisualStudio.Code" /></Installation>
  <Dependencies />
  <Assets><Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true" /></Assets>
</PackageManifest>
'@
[System.IO.File]::WriteAllText((Join-Path $tmpDir "[Content_Types].xml"), $contentTypes, $utf8)
[System.IO.File]::WriteAllText((Join-Path $tmpDir "extension.vsixmanifest"), $manifest, $utf8)

if (Test-Path $vsixPath) { Remove-Item $vsixPath -Force }
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::Open($vsixPath, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    $entries = @("[Content_Types].xml", "extension.vsixmanifest", "extension/package.json", "extension/extension.js", "extension/i18n.js")
    foreach ($localeFile in $localeJsonFiles) {
        $entries += "extension/locales/$($localeFile.Name)"
    }
    foreach ($rel in $entries) {
        $src = Join-Path $tmpDir ($rel -replace "/", "\")
        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $src, $rel) | Out-Null
    }
} finally { $zip.Dispose() }

& $ExtensionCli --install-extension $vsixPath --force
if ($LASTEXITCODE -ne 0) { throw (Get-McpBridgeMessage -Key 'install.install_failed' -Values @{ code = $LASTEXITCODE }) }
Write-Host (Get-McpBridgeMessage -Key 'install.installed')
