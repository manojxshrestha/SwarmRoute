# Google Gemini

SwarmRoute connects to Gemini through its OpenAI-compatible endpoint and uses Gemini's native metadata endpoint for discovery. The free tier covers selected Flash/Flash-Lite models; paid-only Pro/Omni/image/audio/Live and embedding families are excluded.

## At a glance

| Item | Value |
|---|---|
| Official site | [ai.google.dev](https://ai.google.dev) |
| API key page | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) |
| Gemini API docs | [ai.google.dev/gemini-api/docs](https://ai.google.dev/gemini-api/docs) |
| Models list | [ai.google.dev/gemini-api/docs/models](https://ai.google.dev/gemini-api/docs/models) |
| Rate-limit docs | [ai.google.dev/gemini-api/docs/rate-limits](https://ai.google.dev/gemini-api/docs/rate-limits) |
| Pricing / free tier | [ai.google.dev/gemini-api/docs/pricing](https://ai.google.dev/gemini-api/docs/pricing) |
| OpenAI-compatible base URL | `https://generativelanguage.googleapis.com/v1beta/openai` |
| Native discovery URL | `https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000` |
| SwarmRoute env var | `GEMINI_API_KEY` |
| SwarmRoute model namespace | `gemini/<model-id>` |

## Free-tier limits and reset time

- Rate limits are measured in **RPM** (requests per minute), **TPM** (tokens per minute), and **RPD** (requests per day).
- Limits **vary by model**. Check the live table on [Gemini API rate limits](https://ai.google.dev/gemini-api/docs/rate-limits).
- **Reset time:** Requests-per-day (**RPD**) quotas reset at **midnight Pacific time** (07:00 UTC during PDT, 08:00 UTC during PST).
- Limits are applied **per project, not per API key**. Multiple API keys inside the same Google Cloud project share the same quota.
- Free-tier pricing and availability are documented on the [Gemini API pricing page](https://ai.google.dev/gemini-api/docs/pricing).

## Setup in SwarmRoute

```bash
SWARM_PROVIDERS=gemini
GEMINI_API_KEY=...
```

Create the key in [Google AI Studio](https://aistudio.google.com/apikey) and keep it in `.env` only.

## Verified free models

SwarmRoute keeps only live-discovered models in this verified set that support `generateContent`:

| Model ID | Namespaced ID |
|---|---|
| `gemini-2.5-flash` | `gemini/gemini-2.5-flash` |
| `gemini-2.5-flash-lite` | `gemini/gemini-2.5-flash-lite` |
| `gemini-flash-lite-latest` | `gemini/gemini-flash-lite-latest` |
| `gemini-3-flash-preview` | `gemini/gemini-3-flash-preview` |
| `gemini-3.1-flash-lite-preview` | `gemini/gemini-3.1-flash-lite-preview` |
| `gemini-3.1-flash-lite` | `gemini/gemini-3.1-flash-lite` |
| `gemini-3.5-flash-lite` | `gemini/gemini-3.5-flash-lite` |

Preview models can be replaced or removed. Because SwarmRoute intersects the verified set with live discovery, removed models disappear automatically.

## Notes

- **Native discovery auth:** Gemini's native metadata endpoint expects `x-goog-api-key`. Sending a conflicting default `Authorization: Bearer` header to that endpoint can fail; SwarmRoute strips the default bearer header for native discovery and sends only `x-goog-api-key`. Chat requests use the OpenAI-compatible endpoint as usual.
- **Free-tier data terms:** review Google's free-tier terms and data-use policy before sending sensitive data.
- Free-tier limits are project-wide, so `429` errors are treated as provider-wide: SwarmRoute cools the provider and fails over to another provider/model.
- Paid-only families (Pro/Omni, image, audio, Live, embeddings) are never exposed.

## Official links

- [Google AI for Developers](https://ai.google.dev)
- [Get an API key](https://aistudio.google.com/apikey)
- [Gemini API docs](https://ai.google.dev/gemini-api/docs)
- [Rate limits](https://ai.google.dev/gemini-api/docs/rate-limits)
- [Pricing](https://ai.google.dev/gemini-api/docs/pricing)
