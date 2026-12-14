# Providers, authentication and setup

B3 connects to 41 providers through one OpenAI-compatible client shape.
This page is the user-facing contract for `b3_agent/providers.py` and
`b3_agent/auth.py` (lane 1). It is original B3 documentation; provider
names and endpoints are facts about those services.

## Commands

| Command | Behaviour |
| --- | --- |
| `/providers` | List every catalogue provider (setup-wizard order, Nous first), with auth type and masked connection status. |
| `/connect <provider>` | Connect by canonical id or alias (`codex`, `qwen`, `gemini`, `claude`, `lm-studio`, `aws`, `gcp`, ...). Prompt for a base URL when the profile has none (custom, Azure, Bedrock without a region), prompt for a key only when one is needed, allow a blank key when `key_optional`, verify with a model-listing ping before saving, then store the credential. |
| `/disconnect [provider]` | Remove the stored credential and clear the active key (`auth.disconnect`). Environment variables are the user's own and are reported, not deleted. |
| `/auth` | Masked status for every provider (`auth.auth_status_all`): connected via env/store/config, local no-key, expired-will-refresh, expired-reconnect, or not connected. Secrets are shown as `********last4` only. |

Setup (`B3 setup`) must offer the same list as `/providers`
(`providers.setup_profiles()`), not a hardcoded subset.

## Credential rules

- Resolution order: provider environment variable, then the credential
  store (`credentials.json` in the B3 data directory, atomic writes,
  `0600` file / `0700` directory where supported), then config.
- Switching providers never carries the previous provider's key, base URL
  or model across (`apply_profile` clears stale state).
- Local providers (Ollama, LM Studio, generic local) need no key. The
  placeholder value sent to them is never treated as a real credential
  and is never sent to a remote provider.
- Custom endpoints may be no-key: leave the key blank.
- Plain `http://` to a public host is refused (the key would leak);
  local/LAN http is allowed. Base URLs with embedded credentials, a query
  string or a fragment are refused.
- OAuth: B3 supports the device-code grant and authorization-code + PKCE
  with a `client_id` **you registered**, plus refresh-token rotation
  handling. B3 never impersonates another app's OAuth client (ChatGPT/
  Codex and Qwen subscription logins are tied to those vendors' own
  clients); for those, use your own API key or a custom base URL you are
  entitled to use. The catalogue notes say this at connect time.
- Nous: sign in at the Nous Portal in your browser, add credits, create
  or copy your own Nous API key there, and paste it into B3 (hidden
  input). B3 never sees your portal password.

## Model listing and ping verification

`list_models(base_url, api_key, provider=...)` calls `GET {base}/models`
with the right auth header per provider (Bearer, Anthropic `x-api-key`,
Azure `api-key`; nothing for local placeholders), parses `data`/`models`/
`items` and bare lists, strips Gemini `models/` prefixes, de-duplicates
and sorts. Errors carry the HTTP status only, never the key.
`ping_provider(...)` wraps it as `(ok, detail)` for connect-time
verification. Fallback (`chat_with_fallback`) retries only transient
errors (408/409/425/429/5xx/timeout/connection), never auth or validation
errors, and always restores the original model.

## Provider audit table

Status key: **done** = catalogue/auth behaviour matches the reference
behaviour; **adapted** = same user outcome through B3's OpenAI-compatible
transport, with the difference stated; **skipped** = not possible without
impersonating a vendor client or a transport B3 does not have, stated
honestly instead of pretending.

| Provider | Auth | Base URL / env | Status |
| --- | --- | --- | --- |
| nous | API key from Nous Portal | `inference-api.nousresearch.com/v1`, `NOUS_API_KEY` | done |
| openrouter | API key | `openrouter.ai/api/v1`, `OPENROUTER_API_KEY` | done |
| openai | API key | `api.openai.com/v1`, `OPENAI_API_KEY` (+`OPENAI_BASE_URL`) | done |
| openai-codex | external OAuth | ChatGPT subscription | skipped: vendor-client OAuth; use `openai` API key (notes say so) |
| anthropic | API key (`ANTHROPIC_API_KEY`/`ANTHROPIC_TOKEN`) | `api.anthropic.com/v1`, listing via `x-api-key` | adapted: OpenAI-compatible path, no Messages-only features |
| google-gemini | API key (`GEMINI_API_KEY`/`GOOGLE_API_KEY`) | `generativelanguage.googleapis.com/v1beta/openai` | done |
| xai | API key | `api.x.ai/v1`, `XAI_API_KEY` | done |
| deepseek | API key | `api.deepseek.com/v1`, `DEEPSEEK_API_KEY` | done |
| alibaba | API key | DashScope intl compatible-mode, `DASHSCOPE_API_KEY`, `DASHSCOPE_BASE_URL` for regions | done |
| alibaba-coding-plan | API key | `coding-intl.dashscope.aliyuncs.com/v1`, `ALIBABA_CODING_PLAN_API_KEY` | done |
| qwen-oauth | external OAuth / own key | `portal.qwen.ai/v1`, `QWEN_API_KEY` | skipped: vendor-client OAuth; own Qwen/DashScope key works |
| kimi-coding | API key | `api.kimi.com/coding/v1`, `KIMI_API_KEY` | adapted: OpenAI-compatible coding path; Moonshot platform keys need `custom` |
| minimax | API key | `api.minimax.io/v1`, `MINIMAX_API_KEY`, `MINIMAX_BASE_URL` for CN | adapted: OpenAI-compatible path |
| zai | API key | `api.z.ai/api/paas/v4`, `GLM_API_KEY`/`ZAI_API_KEY` | done |
| ollama | local, no key | `localhost:11434/v1`, `OLLAMA_HOST` honoured | done |
| ollama-cloud | API key | `ollama.com/v1`, `OLLAMA_API_KEY` | done |
| lmstudio | local, no key | `127.0.0.1:1234/v1`, `LM_API_KEY`/`LM_BASE_URL` | done |
| local | local, no key | `localhost:1234/v1`, `LOCAL_BASE_URL` | done |
| custom | optional key | user base URL, `CUSTOM_BASE_URL`/`CUSTOM_API_KEY` | done |
| actual | API key | `api.actual.inc/v1`, `ACTUAL_API_KEY` | done |
| ai-gateway | API key | `ai-gateway.vercel.sh/v1`, `AI_GATEWAY_API_KEY` | done |
| arcee | API key | `api.arcee.ai/api/v1`, `ARCEEAI_API_KEY` | done |
| azure-foundry | resource key | user endpoint `AZURE_FOUNDRY_BASE_URL`, `AZURE_FOUNDRY_API_KEY` | adapted: no Entra ID sign-in in generic client |
| bedrock | Bedrock API key / region | `bedrock-runtime.<AWS_REGION>.amazonaws.com`, `AWS_BEARER_TOKEN_BEDROCK` | adapted: IAM SigV4 signing not in generic client |
| commandcode | API key | `api.commandcode.ai/provider/v1`, `COMMANDCODE_API_KEY` | done |
| deepinfra | API key | `api.deepinfra.com/v1/openai`, `DEEPINFRA_API_KEY` | done |
| fireworks | API key | `api.fireworks.ai/inference/v1`, `FIREWORKS_API_KEY` | done |
| gmi | API key | `api.gmi-serving.com/v1`, `GMI_API_KEY` | done |
| huggingface | API key | `router.huggingface.co/v1`, `HF_TOKEN` | done |
| kilocode | API key | `api.kilo.ai/api/gateway`, `KILOCODE_API_KEY` | done |
| meta-ai | API key | `api.meta.ai/v1`, `MODEL_API_KEY` | done |
| nebius | API key | `api.tokenfactory.nebius.com/v1`, `NEBIUS_API_KEY` | done |
| novita | API key | `api.novita.ai/openai`, `NOVITA_API_KEY` | done |
| nvidia | API key | `integrate.api.nvidia.com/v1`, `NVIDIA_API_KEY` | done |
| opencode-zen | API key | `opencode.ai/zen/v1`, `OPENCODE_ZEN_API_KEY` | done |
| router | API key | `api.router.com/v1`, `ROUTER_API_KEY` | done |
| stepfun | API key | `api.stepfun.ai/step_plan/v1`, `STEPFUN_API_KEY`, `STEPFUN_BASE_URL` | done |
| tencent | API key | `tokenhub.tencentmaas.com/v1`, `TENCENT_TOKENHUB_API_KEY` | done |
| upstage | API key | `api.upstage.ai/v1`, `UPSTAGE_API_KEY` | done |
| vertex | API key / project endpoint | `aiplatform.googleapis.com/v1`, `VERTEX_BASE_URL`, `GOOGLE_CLOUD_API_KEY` | adapted: ADC/service-account minting not in generic client |
| xiaomi | API key | `api.xiaomimimo.com/v1`, `XIAOMI_API_KEY`/`MIMO_API_KEY` | done |

## Dispatch needs for the core lane (agent.py / cli.py / advanced.py / connect.py)

Lane 1 owns `providers.py`, `auth.py`, their tests and this page. The
following exact wiring is needed in core-owned files; lane 1 did not edit
them:

1. **Setup wizard list**: replace the hardcoded wizard options with
   `providers.setup_profiles()` (all 41, Nous first), keeping the
   existing numeric shortcuts working if they are documented.
2. **`/providers`**: render `setup_profiles()` with
   `auth.connected_status(profile.name)` per row (masked).
3. **`/connect <name>`**: resolve with `providers.get_profile(name)`
   (aliases included). If `resolve_base_url(profile)` raises, prompt for
   a base URL and pass `base_url=` to `apply_profile`. Prompt for a key
   only when `profile.needs_key`; accept blank when
   `profile.key_optional` or the provider is local/custom. Show
   `profile.notes` and `profile.auth_url` before prompting. Verify with
   `providers.ping_provider(base_url, key, provider=profile.name)`
   before saving (local providers too, so a dead Ollama/LM Studio server
   is reported at connect time). On success store with
   `CredentialStore().set(profile.name, key)` (a bare string is accepted)
   and save config; on ping failure, do not overwrite the previous
   working config/credential.
4. **`/disconnect [name]`**: call `auth.disconnect(config, provider=name)`
   and save config.
5. **`/auth`**: print `auth.auth_status_all()`; `/auth <name>` prints
   `auth.connected_status(name)`.
6. **Chat path**: resolve the secret with `auth.resolve_credential(config)`
   (env > store > config) instead of trusting `config.api_key` alone,
   and refresh an expired OAuth token via `auth.refresh_token(...)` when
   a refresh token and the user's own client_id are configured.
7. **Model picker**: use `providers.list_models(base_url, key,
   provider=profile.name)` so Anthropic/Azure headers and local
   placeholders are handled; surface its `RuntimeError` message as-is
   (it never contains the key).


## OpenRouter: verified free tool-capable models

B3 does **not** default to `openrouter/free`: that id is a router whose
models-API description says it "selects free models at random", so the
routed model may not support tool calls. Instead the OpenRouter default
is a concrete model verified against the public models API
(`GET https://openrouter.ai/api/v1/models`, no key needed for listing;
each model also checked at `/api/v1/models/<id>/endpoints`).

Verified 2026-12-14 — pricing `prompt`/`completion` both `"0"` and
`tools` + `tool_choice` in `supported_parameters`, ranked by OpenRouter
top-weekly use among free tool-capable models:

| Rank | Model | Context | Weekly tokens |
| --- | --- | --- | --- |
| 1 (default, newest: 2026-12-08) | `meta/muse-ember-1.1:free` | 1,048,576 | 16.3T |
| 2 | `nvidia/nemotron-3-ultra-550b-a55b:free` | 1,000,000 | 3.97T |
| 3 | `nvidia/nemotron-3.5-super-vl:free` | 1,000,000 | 2.46T |

These live in `OPENROUTER_RECOMMENDED_FREE_MODELS` /
`OPENROUTER_DEFAULT_MODEL` in `b3_agent/providers.py` and are shown by
the provider listing and doctor. The free catalogue churns, so treat the
list as a dated snapshot: `list_model_details(...)` keeps
pricing/`supported_parameters` from `/models`,
`rank_free_tool_models(details)` re-ranks live free tool-capable models
(newest first, routers/`~latest` aliases excluded), and
`recommended_models("openrouter")` returns the picker order. Model-picker
wiring (core lane) should prefer these details over bare `list_models`
ids for OpenRouter so non-tool models can be warned about in the picker.

Choosing `openrouter/free` explicitly, or any model whose `/models`
record lacks `tools` in `supported_parameters`
(`tool_capability_warning(provider, model, details)`), produces a
warning at connect time and in doctor, because B3 tool calls may fail
on such a model.
