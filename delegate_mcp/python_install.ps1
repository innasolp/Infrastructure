$ErrorActionPreference = "Stop"

# 1. Установка Python 3.12 через winget, если не найдены версии 3.12 или 3.13
$hasSupportedPy = $false
if (Get-Command py -ErrorAction SilentlyContinue) {
    if ((py -0 2>$null) -match "3\.(12|13)") {
        $hasSupportedPy = $true
    }
}

if (-not $hasSupportedPy) {
    winget install --id Python.Python.3.12 --exact --silent --accept-package-agreements --accept-source-agreements
}

# 2. Выбор интерпретатора (приоритет: Python 3.12 -> 3.13 -> системный python)
$pyExe = $null
$pyArgs = @()

if (Get-Command py -ErrorAction SilentlyContinue) {
    $versions = py -0 2>$null
    if ($versions -match "3\.12") {
        $pyExe = "py"; $pyArgs = @("-3.12")
    } elseif ($versions -match "3\.13") {
        $pyExe = "py"; $pyArgs = @("-3.13")
    }
}

if (-not $pyExe -and (Get-Command python -ErrorAction SilentlyContinue)) {
    $pyExe = "python"
}

if (-not $pyExe) {
    throw "Python не найден в PATH. Откройте новое окно терминала и запустите скрипт повторно."
}

# 3. Пересоздание виртуального окружения в каталоге delegator
$delegatorDir = Join-Path $env:USERPROFILE "mcp-servers\delegator"
$venvDir = Join-Path $delegatorDir ".venv"
New-Item -ItemType Directory -Path $delegatorDir -Force | Out-Null

if (Test-Path $venvDir) {
    Remove-Item $venvDir -Recurse -Force
}

& $pyExe @pyArgs -m venv $venvDir

# 4. Установка пакетов с фиксацией ветки mcp<2 (API FastMCP v1)
$venvPython = Join-Path $venvDir "Scripts\python.exe"
& $venvPython -m pip install --upgrade pip
& $venvPython -m pip install "mcp<2" aiohttp openai

# 5. Проверка версии и импортов
& $venvPython --version
& $venvPython -c "from mcp.server.fastmcp import FastMCP; import aiohttp, openai; print('Environment OK')"