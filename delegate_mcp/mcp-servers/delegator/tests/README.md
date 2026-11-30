Команды запуска

Add-Content -Path $PROFILE -Value @'

function pytest-delegator {
    & "$env:USERPROFILE\mcp-servers\delegator\.venv\Scripts\python.exe" -m pytest @args
}
'@

Из корня каталога delegator:

PowerShell

.\.venv\Scripts\python.exe -m pip install pytest pytest-asyncio pytest-aiohttp


# Только быстрые модульные тесты
.\.venv\Scripts\python.exe -m pytest -m unit -v

# Только интеграционные тесты (HTTP-мост, TCP-сокеты, подпроцессы)
.\.venv\Scripts\python.exe -m pytest -m integration -v

# Весь набор тестов
.\.venv\Scripts\python.exe -m pytest -v