# imejis for Python

The official [imejis](https://imejis.io) SDK. Turn a design into an image with
your own text, images and data: get the bytes, a public URL, an expiring
signed URL, or every size of the design at once.

- Sync and async clients, fully typed
- Python 3.9+, built on `httpx`
- Retries, timeouts and typed errors built in

```bash
pip install imejis
```

## Quick start

Create a render key under **Settings > API keys** in imejis, and copy a
design's render code from its API panel (it looks like `etpd-V1CzPXpw`).

```python
from imejis import Imejis

imejis = Imejis(api_key="...")  # or set IMEJIS_API_KEY

image = imejis.render(
    "etpd-V1CzPXpw",
    {"title.text": "Summer sale", "photo.image": "https://example.com/shoes.jpg"},
)
image.save("sale.png")
```

## Authentication

| Credential         | Argument       | What it can do                                                          |
| ------------------ | -------------- | ----------------------------------------------------------------------- |
| Render key         | `api_key`      | Render any design in its workspace                                      |
| OAuth access token | `access_token` | Everything: list and search designs, read fields and sizes, and render |

With an access token the SDK finds one of the account's render keys (or
creates one named `imejis SDK`) the first time it renders, and reuses it. Use
an access token when you act for an imejis user, for example in an app or an
AI agent that signed them in with OAuth; see
[api.imejis.io/auth.md](https://api.imejis.io/auth.md).

## Render

Overrides are keyed `layer.property`, the dot paths `designs.fields()`
returns. Nested dicts work too: `{"title": {"text": "Hi", "color": "#fff"}}`.
Anything you leave out keeps the design's value.

```python
# Bytes (nothing stored)
image = imejis.render(
    "etpd-V1CzPXpw",
    {"title.text": "Hi"},
    format="jpeg",  # png (default), jpeg, webp or pdf
    quality=85,     # 1-100, for jpeg
    size="story",   # one of the design's sizes; omit for the main size
)
image.data          # bytes
image.content_type  # "image/jpeg"
image.warnings      # e.g. an override key that matched no layer

# A public, permanent URL hosted by imejis
url = imejis.render_to_url("etpd-V1CzPXpw", {"title.text": "Hi"}).url

# A private URL that expires (minutes, 1 to 10080; default 60)
signed = imejis.render_signed_url("etpd-V1CzPXpw", expires_in=30)
signed.url, signed.expires_at
```

With an access token you can pass the design id from `designs.list()`
instead of the render code; the SDK looks the code up once and caches it.

### Every size at once

```python
result = imejis.render_all_sizes("etpd-V1CzPXpw", {"title.text": "Hi"})
for r in result.results:
    print(r.size, r.url if r.ok else r.error)
```

Without `sizes`, it renders the main size plus every other size of the
design. Name them to pick some: `sizes=["master", "story"]`. Pass
`delivery="signed"` (and `expires_in`) for expiring URLs.

### Bulk

Up to 25 renders of any designs, sizes and values in one call, returned in
input order. A failed item does not stop the others.

```python
from imejis import BulkItem

batch = imejis.render_bulk(
    [
        BulkItem(design="etpd-V1CzPXpw", overrides={"title.text": "Alice"}),
        {"design": "etpd-V1CzPXpw", "overrides": {"title.text": "Bob"}, "size": "story"},
    ],
    format="webp",
)
print(batch.succeeded, batch.failed)
```

## Designs

These need an access token.

```python
page = imejis.designs.list(page=1, limit=50)  # newest first
for design in imejis.designs.iterate():
    print(design.name)

matches = imejis.designs.search("summer sale")  # exact names first

config = imejis.designs.config(page.designs[0].id)
config.render_code  # "etpd-V1CzPXpw"
config.fields       # [FieldSpec(key="title.text", kind="text", default_value="Hello", ...)]
config.sizes        # [SizeVariation(id="master", name="Master", width=1200, height=630), ...]
```

## Async

`AsyncImejis` has the same methods, awaited:

```python
import asyncio
from imejis import AsyncImejis

async def main() -> None:
    async with AsyncImejis(api_key="...") as imejis:
        images = await asyncio.gather(
            *(imejis.render_to_url("etpd-V1CzPXpw", {"title.text": n}) for n in ["Ann", "Ben"])
        )
        print([i.url for i in images])

asyncio.run(main())
```

## Errors

Every failure is an `ImejisError` with `status`, `body` and `request_id`.
Catch the common cases by type:

```python
from imejis import AuthenticationError, NotFoundError, RateLimitError

try:
    imejis.render("etpd-V1CzPXpw")
except RateLimitError:
    ...  # the workspace's render quota is used up
except NotFoundError:
    ...  # wrong render code, or a design in another workspace
except AuthenticationError:
    ...  # bad or expired key / token
```

| Class                   | When                                                    |
| ----------------------- | ------------------------------------------------------- |
| `BadRequestError`       | 400                                                     |
| `AuthenticationError`   | 401                                                     |
| `PermissionDeniedError` | 403                                                     |
| `NotFoundError`         | 404                                                     |
| `GoneError`             | 410, a design from the retired editor                   |
| `RateLimitError`        | 429, render quota used up                               |
| `InternalServerError`   | 5xx                                                     |
| `ConnectionError`       | no response; `TimeoutError` when `timeout` passed       |
| `ImejisConfigError`     | the SDK was called wrongly (checked before any request) |

## Options

```python
Imejis(
    api_key="...",
    access_token="...",
    timeout=60.0,                 # seconds per request
    max_retries=2,                # network errors, 5xx, and 429 with Retry-After
    render_key_name="imejis SDK", # the key an access token reuses or creates
    http_client=httpx.Client(),   # proxies, custom transports, tests
)
```

A 429 for a spent render quota is not retried, since waiting a few seconds
cannot help. Each render (and each item of a bulk call) uses one render from
the workspace's quota; failed renders are refunded.

## License

MIT
