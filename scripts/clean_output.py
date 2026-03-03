#!/usr/bin/env python3
import argparse
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple


URL_RE = re.compile(r"https?://\S+")
DATE_RE = re.compile(r"(发布于|编辑于)\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})")
VIEW_ALL_RE = re.compile(r"^查看全部\s+\d+\s+个回答$")
COUNT_RE = re.compile(r"^[\d,]+$")

DROP_EXACT = {
    "关注他",
    "已关注",
    "关注问题",
    "写回答",
    "邀请回答",
    "好问题",
    "添加评论",
    "分享",
    "收起",
    "展开",
    "显示全部",
    "查看全部",
    "申请转载",
    "关于作者",
    "发私信",
    "最佳阅读体验请查看原文：",
    "收录于",
    "举报",
    "责任编辑",
    "来源",
    "声明",
    "回答",
    "文章",
}

DROP_REGEX = [
    re.compile(r"^查看全部\s+\d+\s+个回答$"),
    re.compile(r"^好问题\s+\d+$"),
    re.compile(r"^\d+\s*条评论$"),
    re.compile(r"^\d+\s*个回答$"),
    re.compile(r"^(赞同|喜欢|收藏|分享)\s*\d+.*$"),
    re.compile(r"^收录于.*$"),
    re.compile(r"^最佳阅读体验.*$"),
]

COUNT_LABELS = {
    "关注者",
    "被浏览",
    "赞同",
    "喜欢",
    "收藏",
    "评论",
    "分享",
}

FOOTER_MARKERS = {
    "赞同",
    "喜欢",
    "收藏",
    "分享",
    "申请转载",
    "关于作者",
}


def normalize_lines(text: str) -> List[str]:
    text = text.replace("\u200b", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return [line.strip() for line in text.split("\n")]


def first_non_empty(lines: List[str]) -> Optional[Tuple[int, str]]:
    for i, line in enumerate(lines):
        if line:
            return i, line
    return None


def find_url(lines: List[str]) -> Optional[Tuple[int, str]]:
    for i, line in enumerate(lines):
        match = URL_RE.search(line)
        if match:
            return i, match.group(0)
    return None


def detect_type(url: str) -> str:
    if "zhuanlan.zhihu.com/p/" in url:
        return "article"
    if "/question/" in url and "/answer/" in url:
        return "answer"
    return "other"


def is_drop_line(line: str) -> bool:
    if not line:
        return False
    if line in DROP_EXACT:
        return True
    if line in {"·", "・", "•"}:
        return True
    for pattern in DROP_REGEX:
        if pattern.match(line):
            return True
    return False


def is_count_line(line: str) -> bool:
    if not line:
        return False
    return bool(COUNT_RE.match(line))


def is_topic_line(line: str) -> bool:
    if not line:
        return False
    if len(line) > 30:
        return False
    if "（" in line and "）" in line:
        return True
    if re.fullmatch(r"[A-Za-z0-9+._-]{2,}", line):
        return True
    return False


def extract_topics(lines: List[str], title: str, content_type: str) -> List[str]:
    if content_type != "answer":
        return []
    topics: List[str] = []
    for line in lines[:25]:
        if not line:
            continue
        if line == title:
            break
        if line in COUNT_LABELS or is_drop_line(line):
            continue
        if is_topic_line(line):
            topics.append(line)
    # de-dup preserving order
    seen = set()
    deduped = []
    for t in topics:
        if t not in seen:
            deduped.append(t)
            seen.add(t)
    return deduped


def extract_dates(lines: List[str]) -> Tuple[Optional[str], Optional[str], Optional[int]]:
    published_at = None
    edited_at = None
    date_idx = None
    for i, line in enumerate(lines):
        match = DATE_RE.search(line)
        if not match:
            continue
        label, date_str = match.group(1), match.group(2)
        if label == "发布于":
            published_at = date_str
        else:
            edited_at = date_str
        if date_idx is None:
            date_idx = i
    return published_at, edited_at, date_idx


def find_tail_start(lines: List[str], date_idx: Optional[int]) -> int:
    if date_idx is not None:
        return date_idx
    n = len(lines)
    marker_indices = [i for i, line in enumerate(lines) if line in FOOTER_MARKERS]
    if not marker_indices:
        return n
    threshold = max(int(n * 0.6), n - 80)
    candidates = [i for i in marker_indices if i >= threshold]
    if candidates:
        return min(candidates)
    return max(marker_indices)


def extract_location(lines: List[str]) -> Tuple[Optional[str], Optional[int]]:
    for i, line in enumerate(lines):
        bullet_match = re.match(r"^[·・•]\\s*(\\S+)$", line)
        if bullet_match:
            return bullet_match.group(1), i
        if line in {"·", "・", "•"}:
            # next non-empty line
            for j in range(i + 1, len(lines)):
                if lines[j]:
                    return lines[j], j
    return None, None


def extract_tags(lines: List[str], start_idx: int = 0) -> List[str]:
    tags: List[str] = []
    for line in lines[start_idx:]:
        if not line:
            continue
        if line in FOOTER_MARKERS:
            break
        if is_drop_line(line):
            continue
        if is_count_line(line):
            continue
        if len(line) > 20:
            continue
        if line in {"·", "・", "•"}:
            continue
        tags.append(line)
    seen = set()
    deduped = []
    for t in tags:
        if t not in seen:
            deduped.append(t)
            seen.add(t)
    return deduped


def is_candidate_author(line: str) -> bool:
    if not line:
        return False
    if is_drop_line(line):
        return False
    if URL_RE.search(line):
        return False
    if is_count_line(line):
        return False
    if len(line) < 2 or len(line) > 40:
        return False
    if any(x in line for x in ["问题", "回答", "关注者", "被浏览", "赞同"]):
        return False
    if "：" in line:
        return False
    return True


def find_author(
    lines: List[str], content_type: str, title: str
) -> Tuple[Optional[str], Optional[str], Optional[int]]:
    top_author = None
    top_desc = None
    top_idx = None

    start = 0
    if content_type == "answer":
        for i, line in enumerate(lines):
            if VIEW_ALL_RE.match(line):
                start = i + 1
                break

    for i in range(start, min(len(lines), start + 30)):
        line = lines[i]
        if line == title:
            continue
        if is_candidate_author(line):
            desc = None
            for j in range(i + 1, min(i + 8, len(lines))):
                if not lines[j]:
                    continue
                if not is_drop_line(lines[j]) and not is_count_line(lines[j]):
                    desc = lines[j]
                    break
            top_author, top_desc, top_idx = line, desc, i
            break

    about_author = None
    about_desc = None
    for i, line in enumerate(lines):
        if line == "关于作者":
            for j in range(i + 1, len(lines)):
                if lines[j]:
                    about_author = lines[j]
                    for k in range(j + 1, min(j + 8, len(lines))):
                        if not lines[k]:
                            continue
                        if not is_drop_line(lines[k]) and not is_count_line(lines[k]):
                            about_desc = lines[k]
                            break
                    break
            break

    author = about_author or top_author
    author_desc = about_desc or top_desc
    return author, author_desc, top_idx


def clean_body(
    lines: List[str],
    title: str,
    url: str,
    content_type: str,
    author_idx: Optional[int],
    author_desc: Optional[str],
    tail_start: int,
) -> str:
    start = 0
    if content_type == "answer":
        for i, line in enumerate(lines):
            if VIEW_ALL_RE.match(line):
                start = i + 1
                break
    if content_type == "article":
        for i in range(min(15, len(lines))):
            if lines[i] == "关注他" or lines[i].startswith("收录于"):
                start = max(start, i + 1)

    if author_idx is not None and author_idx >= start and author_idx - start <= 6:
        start = author_idx + 1
        while start < len(lines) and not lines[start]:
            start += 1
        if author_desc:
            for j in range(author_idx + 1, min(author_idx + 8, len(lines))):
                if lines[j] == author_desc:
                    start = j + 1
                    break
        while start < len(lines) and not lines[start]:
            start += 1

    end = max(start, tail_start)
    body_lines = lines[start:end]
    cleaned: List[str] = []
    for i, line in enumerate(body_lines):
        if not line:
            cleaned.append("")
            continue
        if line == title or line == url:
            continue
        if is_drop_line(line):
            continue
        if is_count_line(line):
            prev_line = body_lines[i - 1] if i > 0 else ""
            next_line = body_lines[i + 1] if i + 1 < len(body_lines) else ""
            if prev_line in COUNT_LABELS or next_line in COUNT_LABELS:
                continue
        cleaned.append(line)

    # collapse multiple empty lines
    normalized: List[str] = []
    blank = False
    for line in cleaned:
        if not line:
            if not blank:
                normalized.append("")
            blank = True
            continue
        normalized.append(line)
        blank = False
    return "\n".join(normalized).strip()


def process_file(path: Path, out_dir: Path) -> Optional[Dict]:
    text = path.read_text(encoding="utf-8", errors="ignore")
    lines = normalize_lines(text)

    title_info = first_non_empty(lines)
    url_info = find_url(lines)
    if not title_info or not url_info:
        return None

    _, title = title_info
    url_idx, url = url_info
    content_lines = lines[url_idx + 1 :]

    # remove duplicate title lines in the content region
    content_lines = [line for line in content_lines if line != title]

    content_type = detect_type(url)
    topics = extract_topics(content_lines, title, content_type)

    published_at, edited_at, date_idx = extract_dates(content_lines)
    tail_start = find_tail_start(content_lines, date_idx)
    tail_lines = content_lines[tail_start:]

    location, location_idx = extract_location(tail_lines)
    tags_start = 0
    if location_idx is not None:
        tags_start = location_idx + 1
    tags = extract_tags(tail_lines, start_idx=tags_start)

    author, author_desc, author_idx = find_author(content_lines, content_type, title)

    body = clean_body(
        content_lines,
        title=title,
        url=url,
        content_type=content_type,
        author_idx=author_idx,
        author_desc=author_desc,
        tail_start=tail_start,
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    clean_path = out_dir / path.name
    with clean_path.open("w", encoding="utf-8") as f:
        f.write(title)
        f.write("\n")
        f.write(url)
        f.write("\n\n")
        f.write(body)

    record = {
        "title": title,
        "url": url,
        "type": content_type,
        "author": author,
        "author_desc": author_desc,
        "published_at": published_at,
        "edited_at": edited_at,
        "location": location,
        "tags": tags,
        "topics": topics,
        "source_path": str(path),
        "clean_path": str(clean_path),
        "body": body,
    }
    return record


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Clean Zhihu scraped txt files.")
    parser.add_argument("--in-dir", default="output", help="Input directory (default: output)")
    parser.add_argument(
        "--out-dir", default="output_clean", help="Output directory for cleaned txt files"
    )
    parser.add_argument(
        "--jsonl",
        default="output_clean/metadata.jsonl",
        help="Output JSONL path (default: output_clean/metadata.jsonl)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    in_dir = Path(args.in_dir)
    out_dir = Path(args.out_dir)
    jsonl_path = Path(args.jsonl)
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)

    records: List[Dict] = []
    for path in sorted(in_dir.glob("*.txt")):
        record = process_file(path, out_dir)
        if record:
            records.append(record)

    with jsonl_path.open("w", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(record, ensure_ascii=False))
            f.write("\n")

    print(f"Cleaned {len(records)} files into {out_dir}")
    print(f"JSONL written to {jsonl_path}")


if __name__ == "__main__":
    main()
