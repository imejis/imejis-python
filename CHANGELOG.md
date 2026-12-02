# Changelog

## 0.1.0

First release.

- `Imejis` (sync) and `AsyncImejis` clients, with an API key (render key) or an OAuth access token.
- `designs.list()`, `designs.iterate()`, `designs.search()`, `designs.config()`, `designs.fields()`, `designs.sizes()`.
- `render()` (bytes), `render_to_url()` (public URL), `render_signed_url()` (expiring URL).
- `render_all_sizes()` and `render_bulk()` (up to 25 renders a call).
- Typed errors, retries with backoff, timeouts.
