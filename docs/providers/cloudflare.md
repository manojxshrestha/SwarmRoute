# Cloudflare Workers AI

Cloudflare Workers AI offers an OpenAI-compatible endpoint on the Workers Free plan with a daily Neuron allocation. SwarmRoute uses the account's Workers AI catalog to expose only free-plan Text Generation models.

## At a glance

| Item | Value |
|---|---|
| Official site | [cloudflare.com](https://www.cloudflare.com) |
| Workers AI docs | [developers.cloudflare.com/workers-ai](https://developers.cloudflare.com/workers-ai/) |
| Workers AI dashboard | [dash.cloudflare.com → Workers AI](https://dash.cloudflare.com/?to=/:account/ai/workers-ai) |
| REST API getting started | [Get API token and Account ID](https://developers.cloudflare.com/workers-ai/get-started/rest-api/) |
| API tokens | [dash.cloudflare.com/profile/api-tokens](https://dash.cloudflare.com/profile/api-tokens) |
| Create token docs | [Create API token](https://developers.cloudflare.com/fundamentals/api/get-started/create-token/) |
| Find Account ID | [Find account and zone IDs](https://developers.cloudflare.com/fundamentals/account/find-account-and-zone-ids/) |
| Pricing / free allocation | [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/) |
| Rate limits | [Workers AI limits](https://developers.cloudflare.com/workers-ai/platform/limits/) |
| API base URL | `https://api.cloudflare.com/client/v4/accounts/<ACCOUNT_ID>/ai/v1` |
| SwarmRoute env vars | `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID` |
| SwarmRoute model namespace | `cloudflare/<model-id>` |

## Free-tier limits and reset time

- **Free allocation:** **10,000 Neurons per day per account**, shared across Workers AI usage.
- **Text Generation rate limit:** **300 requests per minute** per task type by default.
- **Reset time:** **00:00 UTC daily**. Cloudflare's pricing page states all limits reset daily at 00:00 UTC.
- Paid-only models require the Workers Paid plan and have different limits (standard Workers AI billing: 20 RPM; prepaid AI Gateway credits: 50 RPM). SwarmRoute excludes those models.

## Getting the token and Account ID

1. Open the [Workers AI dashboard](https://dash.cloudflare.com/?to=/:account/ai/workers-ai).
2. Select **Use REST API** to create a Workers AI API token, or create a token at [API Tokens](https://dash.cloudflare.com/profile/api-tokens).
3. A custom token needs Workers AI permissions — the official docs specify **Workers AI Read** and **Workers AI Edit**.
4. Copy the **Account ID** from the same page (or from **Workers & Pages → Account Details**).

```bash
SWARM_PROVIDERS=cloudflare
CLOUDFLARE_API_TOKEN=...
CLOUDFLARE_ACCOUNT_ID=...
```

Both values are required. Keep them in `.env` only (`chmod 600 .env`).

## Free model discovery and filtering

SwarmRoute calls the account-specific catalog:

```text
https://api.cloudflare.com/client/v4/accounts/<ACCOUNT_ID>/ai/models/search?per_page=200
```

It keeps models that:

- start with `@cf/`
- have task name `Text Generation`
- do not require Workers Paid (`require_workers_paid` is not true)
- are not decision/safety/guard/moderation models
- are not in SwarmRoute's known non-working list

At the last live check, **13 free-plan Text Generation models** were discovered. Examples:

- `cloudflare/@cf/openai/gpt-oss-120b`
- `cloudflare/@cf/qwen/qwen3.8-27b`
- `cloudflare/@cf/zai-org/glm-4.7-flash`

Some catalog entries that appeared free failed live probes (for example access-request-only models) and are filtered out.

## Notes

- Free allocation and rate limits are account-wide, so rate-limit errors cool down the provider and fail over.
- Tool support is inferred from the catalog's `function_calling` property.
- Model availability and pricing change frequently; SwarmRoute refreshes discovery periodically.

## Official links

- [Cloudflare Workers AI](https://developers.cloudflare.com/workers-ai/)
- [Get started: REST API](https://developers.cloudflare.com/workers-ai/get-started/rest-api/)
- [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)
- [Workers AI limits](https://developers.cloudflare.com/workers-ai/platform/limits/)
- [Create API token](https://developers.cloudflare.com/fundamentals/api/get-started/create-token/)
- [Find Account ID](https://developers.cloudflare.com/fundamentals/account/find-account-and-zone-ids/)
