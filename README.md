# Frembed Shortcut Resolver

Resolves Frembed-style embed URLs into direct `.m3u8` / `.mp4` streams using 7 hidden API shortcuts — no browser or Playwright needed.

## Shortcuts used

| ID | Shortcut | What it does |
|----|----------|--------------|
| SC-1 | `GET /api/films?id=&idType=tmdb` | Hidden JSON API — returns all server link slots |
| SC-2 | Slot URL with `redirects=False` | Reads `302 Location` header, skips body entirely |
| SC-3 | Manual redirect chain | Walks each hop, records provider URLs |
| SC-4 | `?mu=` telemetry leak | Media URL encoded inside analytics ping params |
| SC-5 | Dean-Edwards packer | Decodes `eval(function(p,a,c,k,e,d){...})` JS |
| SC-6 | Base64 auto-decode | Detects and decodes raw b64 response bodies |
| SC-7 | Same-origin JS bootstrap | Fetches player JS files from same domain |

## Deploy to Render (one-click)

1. Fork or push this folder to a GitHub repo
2. Go to [render.com](https://render.com) → **New → Web Service**
3. Connect your GitHub repo
4. Render auto-detects `render.yaml` — click **Deploy**
5. Done. Your API is live at `https://<your-app>.onrender.com`

## API

```
GET /api/resolve?url=https://frembed.one/embed/movie/218
GET /api/resolve?url=https://frembed.one/embed/tv/1396&timeout=30
GET /health
```

## Run locally

```bash
pip install -r requirements.txt
python app.py
# open http://localhost:5000
```
