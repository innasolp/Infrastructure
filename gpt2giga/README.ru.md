## Запуск `gpt2giga` в Docker

[`gpt2giga`](https://github.com/ai-forever/gpt2giga) — это локальный прокси-сервер, который преобразует запросы в форматах **OpenAI API** (`/v1/chat/completions`, `/v1/responses`) и **Anthropic Messages** (`/v1/messages`) в формат API GigaChat, автоматически управляя обновлением 30-минутных OAuth-токенов.

### 1. Подготовка конфигурации

Создайте отдельную директорию (например, `gpt2giga`) и добавьте в неё два файла: `.env` и `docker-compose.yml`.

#### Файл `.env`

```env
# Authorization Key (в формате Base64) из личного кабинета GigaChat Studio
GIGACHAT_CREDENTIALS=your_base64_authorization_key

# Область доступа:
# GIGACHAT_API_PERS — для физических лиц
# GIGACHAT_API_B2B или GIGACHAT_API_CORP — для юридических лиц
GIGACHAT_SCOPE=GIGACHAT_API_PERS

# Проверка SSL-сертификатов включена (значение по умолчанию).
# В актуальных upstream-образах корневой сертификат Минцифры уже включён,
# поэтому при включённой проверке вручную его устанавливать не нужно.
# Для старых кэшированных образов учтите: SDK использует собственный CA-бандл
# (certifi), а не системное доверенное хранилище контейнера, поэтому монтирование
# сертификата в /usr/local/share/ca-certificates не даёт эффекта. Вместо этого
# смонтируйте файл сертификата только для чтения (см. необязательный раздел
# `volumes` в docker-compose.yml) и укажите в GIGACHAT_CA_BUNDLE_FILE его путь
# внутри контейнера (либо обновите образ).
GIGACHAT_VERIFY_SSL_CERTS=True

# Путь к корневому сертификату Минцифры внутри контейнера.
# Раскомментируйте вместе с соответствующим монтированием `volumes` (только для
# чтения) в docker-compose.yml — нужно только для старых кэшированных образов.
# GIGACHAT_CA_BUNDLE_FILE=/certs/russian_trusted_root_ca.pem

# Модель по умолчанию, если клиент не передал имя модели явно
GIGACHAT_MODEL=GigaChat-2-Max

# Включить авторизацию клиентов по API-ключу для локального прокси
GPT2GIGA_ENABLE_API_KEY_AUTH=true

# Уникальный ключ, который вы генерируете сами, для защиты локального прокси
# (указывается в настройках ИИ-агента). Не используйте опубликованное значение из примера.
GPT2GIGA_API_KEY=your_generated_unique_api_key

# Сетевые настройки внутри контейнера
GPT2GIGA_HOST=0.0.0.0
GPT2GIGA_PORT=8090
```

> **Примечание:** В поле `GIGACHAT_CREDENTIALS` указывается именно **Authorization Key** (Base64), сгенерированный в кабинете разработчика, а не `Client Secret`.

#### Файл `docker-compose.yml`

```yaml
services:
  gpt2giga:
    image: gigateam/gpt2giga:latest
    container_name: gpt2giga
    restart: unless-stopped
    env_file:
      - .env
    ports:
      - "127.0.0.1:8090:8090"
    # Необязательно: только для старых кэшированных образов без корневого
    # сертификата Минцифры. Смонтируйте файл сертификата с хоста только для чтения
    # и раскомментируйте GIGACHAT_CA_BUNDLE_FILE в .env.
    # volumes:
    #   - ./russian_trusted_root_ca.pem:/certs/russian_trusted_root_ca.pem:ro
```

> **Необязательный файл сертификата (только для старых кэшированных образов):** Закомментированный раздел `volumes` выше монтирует файл с хоста в контейнер. Скачайте корневой сертификат **Russian Trusted Root CA** из официального источника Минцифры (например, <https://gu-st.ru/content/Other/doc/russian_trusted_root_ca.cer>) и сохраните его как `russian_trusted_root_ca.pem` в той же директории, что и `docker-compose.yml`, **до** запуска `docker compose up`. Если файл отсутствует, Docker создаст по этому пути директорию, а не файл, и монтирование не сработает как задумано.

> **Примечание:** Привязка `"127.0.0.1:8090:8090"` ограничивает доступ к прокси только локальной машиной — это рекомендуемый вариант. Для доступа с других устройств **не** открывайте прокси напрямую на всех интерфейсах (`"8090:8090"`) по незашифрованному HTTP — оставьте привязку к localhost и разместите прокси за обратным прокси с терминацией TLS (например, Nginx, Caddy, Traefik) либо используйте аутентифицированный шифрованный туннель. SSH-проброс портов работает как есть, так как на удалённой стороне он подключается к localhost. Однако VPN, такой как WireGuard или Tailscale, лишь добавляет сетевой интерфейс и **сам по себе** не публикует порт, привязанный к loopback, на VPN-адресе: добавьте явный шаг проброса (например, `tailscale serve 8090`, чтобы опубликовать порт localhost в tailnet) либо привяжите прокси к адресу VPN-интерфейса вместо `127.0.0.1`. При использовании `tailscale serve` удалённые клиенты должны подключаться по HTTPS-URL, который выводит Serve (например, `https://<machine>.<tailnet>.ts.net`), а не к `localhost`-URL, приведённым ниже: добавляйте `/v1` для OpenAI-совместимых клиентов (`https://<machine>.<tailnet>.ts.net/v1`) и не добавляйте его для Anthropic-совместимых клиентов. `localhost`-URL ниже остаются валидными для клиентов, запущенных на том же хосте. Если вы выбираете привязку к адресу VPN-интерфейса, в URL для проверки работоспособности и подключения клиентов ниже нужно использовать этот VPN-адрес вместо `localhost` (например, `http://<vpn-address>:8090`); как вариант, сохраните отдельную привязку к loopback, чтобы приведённые ниже URL с `localhost` оставались рабочими.

### 2. Запуск и проверка

Запустите контейнер в фоновом режиме из директории с `docker-compose.yml`:

```bash
docker compose up -d
```

Проверьте доступность сервиса:

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:8090/health
```

Ожидаемый ответ: `200` (эндпоинт `/health` при успехе возвращает пустое тело).

Для просмотра логов контейнера используйте:

```bash
docker logs -f gpt2giga
```

### 3. Подключение к ИИ-агентам

После запуска прокси доступны следующие параметры подключения:

* **OpenAI-совместимые клиенты** (Cline, Kilo Code, Open Interpreter, Codex, Goose):
  * **Base URL:** `http://localhost:8090/v1`
  * **API Key:** `your_generated_unique_api_key` *(значение `GPT2GIGA_API_KEY` из `.env`)*
  * **Model:** `GigaChat-2-Max` или `GigaChat-3-Ultra`
* **Anthropic-совместимые клиенты** (Claude Code):
  * **Base URL:** `http://localhost:8090` *(без `/v1`)*
  * **API Key:** `your_generated_unique_api_key`
  * **Model:** `GigaChat-2-Max` — укажите её явно (например, `claude --model GigaChat-2-Max`); иначе Claude Code передаёт в upstream имя модели Claude по умолчанию, которое GigaChat не распознаёт
