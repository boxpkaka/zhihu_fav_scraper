import argparse
import hashlib
import json
import re
import sys
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

API_TEMPLATES = [
    "https://www.zhihu.com/api/v4/favlists/{id}/items",
    "https://www.zhihu.com/api/v4/collections/{id}/items",
    "https://api.zhihu.com/collections/{id}/items",
    "https://api.zhihu.com/collections/{id}/answers",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download Zhihu favorites and save as txt files."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--fav-url", help="Favorites list URL")
    group.add_argument("--fav-id", help="Favorites list ID")

    cookie_group = parser.add_mutually_exclusive_group()
    cookie_group.add_argument("--cookie", help="Raw Cookie header string")
    cookie_group.add_argument("--cookie-file", help="Path to cookie file")
    cookie_group.add_argument(
        "--auto-cookie",
        action="store_true",
        help=(
            "Auto-load Zhihu cookies from local browser "
            "(requires browser-cookie3)"
        ),
    )
    parser.add_argument(
        "--browser",
        default="auto",
        choices=[
            "auto",
            "chrome",
            "chromium",
            "brave",
            "edge",
            "firefox",
            "opera",
            "vivaldi",
            "safari",
        ],
        help="Browser for --auto-cookie (default: auto)",
    )

    parser.add_argument(
        "--items-api",
        help=(
            "Override items API endpoint template. Use {id} placeholder, e.g. "
            "https://www.zhihu.com/api/v4/favlists/{id}/items"
        ),
    )
    parser.add_argument(
        "--out-dir",
        default="output",
        help="Output directory for txt files (default: output)",
    )
    parser.add_argument(
        "--types",
        default="article,answer",
        help="Comma-separated content types to save (default: article,answer)",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=20,
        help="Items per page (default: 20)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Delay between page requests in seconds (default: 1.0)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Concurrent download workers (default: 4)",
    )
    proxy_group = parser.add_mutually_exclusive_group()
    proxy_group.add_argument(
        "--proxy",
        help="Proxy URL for both HTTP/HTTPS, e.g. http://127.0.0.1:7890",
    )
    proxy_group.add_argument(
        "--no-proxy",
        action="store_true",
        help="Disable proxy from environment variables",
    )
    parser.add_argument(
        "--max-items",
        type=int,
        default=0,
        help="Max items to download (0 means no limit)",
    )
    return parser.parse_args()


def parse_cookie_header(raw: str) -> Dict[str, str]:
    cookies: Dict[str, str] = {}
    for part in raw.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        cookies[name.strip()] = value.strip()
    return cookies


def parse_netscape_cookie(text: str) -> Dict[str, str]:
    cookies: Dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        name = parts[5]
        value = parts[6]
        cookies[name] = value
    return cookies


def parse_cookiejar(cookiejar) -> Dict[str, str]:
    cookies: Dict[str, str] = {}
    for cookie in cookiejar:
        domain = (cookie.domain or "").lstrip(".")
        if domain and not domain.endswith("zhihu.com"):
            continue
        cookies[cookie.name] = cookie.value
    return cookies


def load_browser_cookiejar(browser: str):
    try:
        import browser_cookie3
    except ImportError as exc:
        raise SystemExit(
            "Auto cookie requires browser-cookie3. Install it with "
            "`uv add browser-cookie3`."
        ) from exc

    loaders = {
        "chrome": browser_cookie3.chrome,
        "chromium": browser_cookie3.chromium,
        "brave": browser_cookie3.brave,
        "edge": browser_cookie3.edge,
        "firefox": browser_cookie3.firefox,
        "opera": browser_cookie3.opera,
        "vivaldi": browser_cookie3.vivaldi,
        "safari": browser_cookie3.safari,
    }

    def try_load(loader):
        return loader(domain_name=".zhihu.com")

    if browser != "auto":
        try:
            return try_load(loaders[browser])
        except Exception as exc:
            raise SystemExit(
                f"Failed to auto-load cookies from {browser}: {exc}"
            ) from exc

    errors: List[str] = []
    for name in ("chrome", "chromium", "brave", "edge", "firefox", "opera", "vivaldi", "safari"):
        try:
            cookiejar = try_load(loaders[name])
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            continue
        if parse_cookiejar(cookiejar):
            return cookiejar

    if errors:
        detail = "; ".join(errors[:3])
        raise SystemExit(
            "Failed to auto-load Zhihu cookies from local browsers. "
            f"Sample errors: {detail}"
        )
    raise SystemExit("Failed to auto-load Zhihu cookies from local browsers.")


def load_cookies(
    cookie: Optional[str],
    cookie_file: Optional[str],
    auto_cookie: bool,
    browser: str,
) -> Dict[str, str]:
    if cookie:
        return parse_cookie_header(cookie)
    if cookie_file:
        content = Path(cookie_file).read_text(encoding="utf-8").strip()
        if content.startswith("# Netscape"):
            return parse_netscape_cookie(content)
        return parse_cookie_header(content)
    if auto_cookie:
        cookiejar = load_browser_cookiejar(browser)
        cookies = parse_cookiejar(cookiejar)
        if cookies:
            return cookies
        raise SystemExit("No Zhihu cookies found in local browser.")
    return {}


def resolve_fav_id_and_type(fav_url: Optional[str], fav_id: Optional[str]) -> Tuple[str, str]:
    if fav_id:
        return fav_id, "unknown"
    url = fav_url or ""
    patterns = [
        ("favlist", r"/favlist/(\d+)"),
        ("favlist", r"/favlists?/(\d+)"),
        ("collection", r"/collection/(\d+)"),
        ("collection", r"/collections?/(\d+)"),
    ]
    for fav_type, pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1), fav_type
    raise SystemExit("Failed to extract favorites ID from URL.")


def build_api_candidates(
    fav_id: str, fav_type: str, override: Optional[str]
) -> List[str]:
    if override:
        return [override.format(id=fav_id)]
    templates = API_TEMPLATES[:]
    if fav_type == "collection":
        templates = [
            "https://www.zhihu.com/api/v4/collections/{id}/items",
            "https://api.zhihu.com/collections/{id}/items",
            "https://api.zhihu.com/collections/{id}/answers",
            "https://www.zhihu.com/api/v4/favlists/{id}/items",
        ]
    elif fav_type == "favlist":
        templates = [
            "https://www.zhihu.com/api/v4/favlists/{id}/items",
            "https://www.zhihu.com/api/v4/collections/{id}/items",
            "https://api.zhihu.com/collections/{id}/items",
            "https://api.zhihu.com/collections/{id}/answers",
        ]
    return [template.format(id=fav_id) for template in templates]


def get_items_from_response(data: dict) -> List[dict]:
    if isinstance(data.get("data"), list):
        return data["data"]
    if isinstance(data.get("items"), list):
        return data["items"]
    return []


def try_endpoint(
    session: requests.Session, url: str, page_size: int
) -> Optional[dict]:
    try:
        resp = session.get(url, params={"offset": 0, "limit": page_size}, timeout=20)
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except json.JSONDecodeError:
        return None
    items = get_items_from_response(data)
    if not isinstance(items, list):
        return None
    return data


def pick_items_api(
    session: requests.Session, candidates: List[str], page_size: int
) -> Tuple[str, Optional[dict]]:
    for url in candidates:
        data = try_endpoint(session, url, page_size)
        if data is not None:
            return url, data
    return "", None


def iter_items(
    session: requests.Session,
    api_url: str,
    page_size: int,
    first_data: Optional[dict],
    delay: float,
    max_items: int,
) -> Iterable[dict]:
    count = 0
    next_url: Optional[str] = None
    offset = 0

    if first_data is not None:
        items = get_items_from_response(first_data)
        for item in items:
            yield item
            count += 1
            if max_items and count >= max_items:
                return
        paging = first_data.get("paging") or {}
        if paging.get("is_end") is True:
            return
        next_url = paging.get("next")
        if not next_url:
            offset += page_size

    while True:
        try:
            if next_url:
                resp = session.get(next_url, timeout=20)
            else:
                resp = session.get(
                    api_url, params={"offset": offset, "limit": page_size}, timeout=20
                )
        except requests.RequestException as exc:
            raise SystemExit(f"Request failed: {exc}") from exc

        if resp.status_code != 200:
            raise SystemExit(f"Items API failed with status {resp.status_code}.")

        try:
            data = resp.json()
        except json.JSONDecodeError:
            raise SystemExit("Items API did not return JSON.")

        items = get_items_from_response(data)
        if not items:
            break

        for item in items:
            yield item
            count += 1
            if max_items and count >= max_items:
                return

        paging = data.get("paging") or {}
        if paging.get("is_end") is True:
            break
        next_url = paging.get("next")
        if not next_url:
            offset += page_size
        if delay:
            time.sleep(delay)


def extract_text_from_html(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    candidates: List[str] = []
    selectors = [
        "div.RichText",
        "div.RichText.ztext",
        "article",
        "main",
    ]
    for selector in selectors:
        for el in soup.select(selector):
            text = el.get_text("\n", strip=True)
            if len(text) >= 200:
                candidates.append(text)

    if candidates:
        text = max(candidates, key=len)
    else:
        text = soup.get_text("\n", strip=True)
    return normalize_text(text)


def extract_title_from_html(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    title = ""
    if soup.title and soup.title.string:
        title = soup.title.string.strip()
    title = re.sub(r"\s*-\s*知乎\s*$", "", title)
    return title.strip()


def normalize_text(text: str) -> str:
    lines = [line.strip() for line in text.splitlines()]
    cleaned: List[str] = []
    for line in lines:
        if not line:
            if cleaned and cleaned[-1] != "":
                cleaned.append("")
            continue
        cleaned.append(line)
    return "\n".join(cleaned).strip()


def sanitize_filename(name: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|]+", "_", name)
    name = re.sub(r"\s+", " ", name).strip()
    if not name:
        return "item"
    return name[:120]


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    idx = 1
    while True:
        candidate = parent / f"{stem}-{idx}{suffix}"
        if not candidate.exists():
            return candidate
        idx += 1


def unwrap_content(item: dict) -> dict:
    for key in ("content", "target", "object", "item"):
        if isinstance(item.get(key), dict):
            return item[key]
    return item


def item_info(item: dict) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    content = unwrap_content(item)
    if not isinstance(content, dict):
        return None, None, None

    content_type = content.get("type")
    url = content.get("url")
    title = content.get("title")

    if content_type == "answer":
        question = content.get("question") or {}
        title = title or question.get("title")
        if not url:
            qid = question.get("id")
            aid = content.get("id")
            if qid and aid:
                url = f"https://www.zhihu.com/question/{qid}/answer/{aid}"
    elif content_type == "article":
        if not url:
            aid = content.get("id")
            if aid:
                url = f"https://zhuanlan.zhihu.com/p/{aid}"
    else:
        if not url:
            url = content.get("url") or content.get("link")

    if not title:
        title = content.get("excerpt")

    return content_type, url, title


def make_session(
    headers: Dict[str, str],
    cookies: Dict[str, str],
    trust_env: bool,
    proxies: Dict[str, str],
) -> requests.Session:
    session = requests.Session()
    session.trust_env = trust_env
    if proxies:
        session.proxies.update(proxies)
    session.headers.update(headers)
    if cookies:
        session.cookies.update(cookies)
    return session


def build_output_path(out_dir: Path, title: str, url: str) -> Path:
    slug = sanitize_filename(title)
    digest = hashlib.md5(url.encode("utf-8")).hexdigest()[:8]
    filename = f"{slug}-{digest}.txt"
    return unique_path(out_dir / filename)


def download_and_save(
    session: requests.Session, url: str, title: str, out_dir: Path
) -> Path:
    resp = session.get(url, timeout=20)
    if resp.status_code != 200:
        raise SystemExit(f"Failed to download {url} (status {resp.status_code}).")
    html = resp.text
    text = extract_text_from_html(html)
    if not title:
        title = extract_title_from_html(html) or url

    out_dir.mkdir(parents=True, exist_ok=True)
    path = build_output_path(out_dir, title, url)
    with path.open("w", encoding="utf-8") as f:
        f.write(title)
        f.write("\n")
        f.write(url)
        f.write("\n\n")
        f.write(text)
    return path


def main() -> None:
    args = parse_args()

    fav_id, fav_type = resolve_fav_id_and_type(args.fav_url, args.fav_id)
    cookies = load_cookies(
        args.cookie,
        args.cookie_file,
        args.auto_cookie,
        args.browser,
    )

    proxy_trust_env = True
    proxy_config: Dict[str, str] = {}
    if args.no_proxy:
        proxy_trust_env = False
    elif args.proxy:
        proxy_trust_env = False
        proxy_config = {
            "http": args.proxy,
            "https": args.proxy,
        }

    session = requests.Session()
    session.trust_env = proxy_trust_env
    if proxy_config:
        session.proxies.update(proxy_config)
    session.headers.update(DEFAULT_HEADERS)
    if args.fav_url:
        session.headers["Referer"] = args.fav_url
    if cookies:
        session.cookies.update(cookies)

    candidates = build_api_candidates(fav_id, fav_type, args.items_api)
    api_url, first_data = pick_items_api(session, candidates, args.page_size)
    if not api_url:
        raise SystemExit(
            "Failed to detect items API endpoint. Use --items-api to specify one."
        )

    types_raw = [t.strip().lower() for t in args.types.split(",") if t.strip()]
    types_filter = set(types_raw)
    include_all = "all" in types_filter or not types_filter

    out_dir = Path(args.out_dir)
    seen_urls = set()
    saved = 0
    max_workers = max(1, args.workers)
    futures = []
    failures = 0

    def submit_download(url: str, title: str) -> None:
        def task() -> Path:
            download_session = make_session(
                session.headers,
                session.cookies.get_dict(),
                proxy_trust_env,
                proxy_config,
            )
            return download_and_save(download_session, url, title, out_dir)

        futures.append(executor.submit(task))

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for item in iter_items(
            session,
            api_url,
            args.page_size,
            first_data,
            args.delay,
            args.max_items,
        ):
            content_type, url, title = item_info(item)
            if not url:
                continue
            if not include_all and content_type not in types_filter:
                continue
            if url in seen_urls:
                continue
            seen_urls.add(url)

            submit_download(url, title or "")

            if len(futures) >= max_workers * 4:
                done, pending = wait(futures, return_when=FIRST_COMPLETED)
                futures = list(pending)
                for fut in done:
                    try:
                        path = fut.result()
                    except Exception as exc:
                        failures += 1
                        print(f"Failed: {exc}")
                        continue
                    saved += 1
                    print(f"Saved: {path}")

        if futures:
            done, _ = wait(futures)
            for fut in done:
                try:
                    path = fut.result()
                except Exception as exc:
                    failures += 1
                    print(f"Failed: {exc}")
                    continue
                saved += 1
                print(f"Saved: {path}")

    if failures:
        print(f"Done. Saved {saved} files to {out_dir}. Failed: {failures}.")
    else:
        print(f"Done. Saved {saved} files to {out_dir}.")


if __name__ == "__main__":
    main()
