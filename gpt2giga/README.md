## Running `gpt2giga` with Docker

[`gpt2giga`](https://github.com/ai-forever/gpt2giga) is a local proxy server that translates **OpenAI API** (`/v1/chat/completions`, `/v1/responses`) and **Anthropic Messages** (`/v1/messages`) requests into the GigaChat API format while automatically handling 30-minute OAuth token refreshes.

### 1. Configuration Setup

Create a dedicated directory (e.g., `gpt2giga`) and create two files inside it: `.env` and `docker-compose.yml`.

#### `.env` file

```env
# Base64 Authorization Key from your GigaChat Studio dashboard
GIGACHAT_CREDENTIALS=your_base64_authorization_key

# Access scope:
# GIGACHAT_API_PERS — for individual accounts
# GIGACHAT_API_B2B or GIGACHAT_API_CORP — for business/enterprise accounts
GIGACHAT_SCOPE=GIGACHAT_API_PERS

# Keep SSL certificate verification enabled (default).
# Recent upstream images already bundle the Russian Trusted Root CA, so with
# verification enabled you do not need to install it manually.
# For older cached images, note that the SDK uses its own CA bundle (certifi),
# not the container's system trust store: mounting the CA into
# /usr/local/share/ca-certificates has no effect. Instead mount the CA file
# read-only (see the optional `volumes` entry in docker-compose.yml) and point
# GIGACHAT_CA_BUNDLE_FILE at its path inside the container (or update the image).
GIGACHAT_VERIFY_SSL_CERTS=True

# Path inside the container to the Russian Trusted Root CA file.
# Uncomment together with the matching read-only `volumes` mount in
# docker-compose.yml — only needed for older cached images that lack the CA.
# GIGACHAT_CA_BUNDLE_FILE=/certs/russian_trusted_root_ca.pem

# Default model used when the client does not specify one explicitly
GIGACHAT_MODEL=GigaChat-2-Max

# Enable client API-key authentication for the local proxy
GPT2GIGA_ENABLE_API_KEY_AUTH=true

# A unique API key you generate yourself to protect the local proxy
# (used in your AI agent settings). Do not reuse the published example value.
GPT2GIGA_API_KEY=your_generated_unique_api_key

# Host and port inside the container
GPT2GIGA_HOST=0.0.0.0
GPT2GIGA_PORT=8090
```

> **Note:** Make sure to paste the **Authorization Key** (Base64 string) generated in your developer dashboard into `GIGACHAT_CREDENTIALS`, not the `Client Secret`.

#### `docker-compose.yml` file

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
    # Optional: only for older cached images without the Russian Trusted Root CA.
    # Mount the host CA file read-only and uncomment GIGACHAT_CA_BUNDLE_FILE in .env.
    # volumes:
    #   - ./russian_trusted_root_ca.pem:/certs/russian_trusted_root_ca.pem:ro
```

> **Optional CA file (older cached images only):** The commented `volumes` entry above mounts a host file into the container. Download the **Russian Trusted Root CA** certificate from the official Ministry of Digital Development source (e.g. <https://gu-st.ru/content/Other/doc/russian_trusted_root_ca.cer>) and save it as `russian_trusted_root_ca.pem` in the same directory as `docker-compose.yml` **before** running `docker compose up`. If the file does not exist, Docker creates a directory at that path instead of a file, and the bind mount will not work as intended.

> **Note:** Binding to `"127.0.0.1:8090:8090"` restricts proxy access to localhost only, which is the recommended setting. To reach the proxy from other devices, do **not** expose it directly on all interfaces (`"8090:8090"`) over plain HTTP — instead keep the localhost binding and place the proxy behind a TLS-terminating reverse proxy (e.g. Nginx, Caddy, Traefik), or use an authenticated encrypted tunnel. SSH port forwarding works as-is because the remote side connects to localhost. A VPN such as WireGuard or Tailscale, however, only adds a network interface and does **not** by itself publish a loopback-bound port on the VPN address: add an explicit forwarding step (e.g. `tailscale serve 8090` to publish the localhost port over the tailnet) or bind the proxy to the VPN interface address instead of `127.0.0.1`. When you use `tailscale serve`, remote clients must connect through the HTTPS URL that Serve prints (e.g. `https://<machine>.<tailnet>.ts.net`) instead of the `localhost` URLs below; append `/v1` for OpenAI-compatible clients (`https://<machine>.<tailnet>.ts.net/v1`) and omit it for Anthropic-compatible clients. The `localhost` URLs below remain valid for clients running on the same host. If you choose the VPN-interface binding, the health-check and client URLs below must use that VPN address instead of `localhost` (e.g. `http://<vpn-address>:8090`); alternatively, keep a separate loopback binding so the `localhost` URLs below remain valid.

### 2. Start and Verify

Start the container in detached mode from the directory containing `docker-compose.yml`:

```bash
docker compose up -d
```

Verify that the proxy is up and healthy:

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:8090/health
```

Expected output: `200` (the `/health` endpoint returns an empty body on success).

To inspect container logs:

```bash
docker logs -f gpt2giga
```

### 3. Connecting AI Agents

Once running, use the following connection settings in your tools:

* **OpenAI-compatible clients** (Cline, Kilo Code, Open Interpreter, Codex, Goose):
  * **Base URL:** `http://localhost:8090/v1`
  * **API Key:** `your_generated_unique_api_key` *(matches `GPT2GIGA_API_KEY` in `.env`)*
  * **Model:** `GigaChat-2-Max` or `GigaChat-3-Ultra`
* **Anthropic-compatible clients** (Claude Code):
  * **Base URL:** `http://localhost:8090` *(without `/v1`)*
  * **API Key:** `your_generated_unique_api_key`
  * **Model:** `GigaChat-2-Max` — select it explicitly (e.g. `claude --model GigaChat-2-Max`); otherwise Claude Code forwards its default Claude model name, which GigaChat does not recognize
