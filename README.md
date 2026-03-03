# Zhihu Favorites Scraper

Download all items in a Zhihu favorites list and save each item as a local `.txt` file.

## Setup

```bash
uv sync
```

## Usage

```bash
# Example: use favorites URL and a raw Cookie header string
uv run zhihu-fav \
  --fav-url "https://www.zhihu.com/favlist/123456" \
  --cookie "<paste your Cookie header here>" \
  --out-dir ./output
```

You can also pass a cookie file:

```bash
uv run zhihu-fav \
  --fav-id 123456 \
  --cookie-file ./cookies.txt \
  --out-dir ./output
```

## Notes

- You must be logged in and provide valid cookies if the favorites list is private.
- The scraper only saves items of type `article` and `answer` by default. Use `--types all` to save everything it can parse.
- If the default API endpoint fails, you can override it with `--items-api`.
- Use `--workers` to control concurrent downloads (default: 4).

## Common Options

- `--fav-url` or `--fav-id`: favorites list URL or ID.
- `--cookie` or `--cookie-file`: cookies for authenticated access.
- `--out-dir`: output directory for `.txt` files.
- `--types`: comma-separated content types (default: `article,answer`).
- `--items-api`: override the items API endpoint template, e.g. `https://www.zhihu.com/api/v4/favlists/{id}/items`.
- `--workers`: concurrent download workers (default: 4).
