# Obsidian Vault RAG Setup (Copilot & Smart Connections)

Connect Obsidian RAG plugins to your `home-inference-rig` gateway using its OpenAI-compatible `/v1` API over any transport (localhost, SSH tunnel, reverse proxy, or Tailscale Serve).

## Gateway Parameters

| Setting | Value |
| --- | --- |
| **Base URL** | `${GATEWAY_URL}/v1` (e.g. `http://127.0.0.1:8080/v1` for localhost/SSH tunnel, or `https://<your-gateway-host>/v1`) |
| **API Key** | Your `SERVER_API_KEY` (export as `OPENAI_API_KEY` if referencing an env var) |
| **Chat Model (Heavy)** | `qwen3.8-27b` (`32768` context) |
| **Chat Model (Light)** | `kev-9b-v2` (`16384` context) |
| **Embedding Model** | `qwen3-vl-embedding-2b` (`8192` context, `light` group) |

> Because `qwen3-vl-embedding-2b` and `kev-9b-v2` are in the `light` group, vault indexing and lightweight chat co-reside without evicting `heavy` models.

---

## Option A: Copilot for Obsidian

1. Open **Settings → Community Plugins → Copilot → Model**.
2. **Add Custom Chat Model:**
   - **Provider:** `3rd party (openai-format)`
   - **Base URL:** `${GATEWAY_URL}/v1`
   - **Model Name:** `qwen3.8-27b` (or `kev-9b-v2`)
   - **API Key:** `<your-SERVER_API_KEY>`
   - **Enable CORS:** Toggle **On** if streaming requests fail with a CORS error (see Electron CORS note below).
3. **Add Custom Embedding Model:**
   - **Provider:** `3rd party (openai-format)`
   - **Base URL:** `${GATEWAY_URL}/v1`
   - **Model Name:** `qwen3-vl-embedding-2b`
   - **API Key:** `<your-SERVER_API_KEY>`
4. Select both custom models as your active chat and embedding models, then run a vault index.

---

## Option B: Smart Connections

1. Open **Settings → Community Plugins → Smart Connections**.
2. Under **Embedding Model**:
   - **Model Platform:** `OpenAI` / `Custom (OpenAI-compatible)`
   - **Endpoint / Base URL:** `${GATEWAY_URL}/v1` (do not append `/embeddings`)
   - **Model Key:** `qwen3-vl-embedding-2b`
   - **API Key:** `<your-SERVER_API_KEY>`
3. Under **Smart Chat** (if enabled):
   - **Model Platform:** `Custom (OpenAI-compatible)`
   - **Endpoint / Base URL:** `${GATEWAY_URL}/v1` (do not append `/chat/completions`)
   - **Model Key:** `qwen3.8-27b` (or `kev-9b-v2`)
   - **API Key:** `<your-SERVER_API_KEY>`

---

## Electron CORS & `requestUrl` Note

Obsidian runs inside Electron, which enforces browser CORS checks on standard `fetch()` calls from plugins.

- **Obsidian `requestUrl`:** Plugins that route requests through Obsidian's built-in `requestUrl` API execute in the Electron/Node host context and bypass browser CORS restrictions automatically.
- **Streaming `fetch()` errors:** Many plugins fall back to browser `fetch()` for SSE chat streaming, which fails if the gateway or reverse proxy does not return `Access-Control-Allow-Origin` headers for `app://obsidian.md` (or `capacitor://localhost` on mobile).
- **Workarounds:**
  1. Enable the plugin's built-in CORS / `requestUrl` compatibility toggle (e.g. **Enable CORS** in Copilot's custom model settings), or
  2. If connecting via a reverse proxy (Caddy/Nginx), allow `OPTIONS` preflight requests, match the request `Origin` against an explicit allowlist (`app://obsidian.md`, `capacitor://localhost`), and return the matched `Access-Control-Allow-Origin` (with `Vary: Origin`) and `Access-Control-Allow-Headers: Authorization, Content-Type` on both preflight and actual responses.
