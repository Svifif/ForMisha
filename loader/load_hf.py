#!/usr/bin/env python3
"""
ML Hub ETL: загружает публичные модели, датасеты и Spaces с Hugging Face
в PostgreSQL-схему из PDF «База данных Репозиториев».

Запуск в Docker:
    docker compose run --rm loader

Запуск локально:
    pip install -r requirements.txt
    DATABASE_URL=postgresql://mlhub:mlhub@localhost:5432/mlhub python load_hf.py
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import psycopg
import requests

HF = "https://huggingface.co"
API = HF + "/api"
MIN_DATASET_BYTES = 1024 * 1024          # 1 МиБ
MAX_DATASET_BYTES = 1024 * 1024 * 1024 * 1024  # 1 ТиБ

log = logging.getLogger("mlhub")

session = requests.Session()
session.headers.update(
    {
        "User-Agent": "mlhub-loader/1.0 (educational project; PostgreSQL course work)",
        "Accept": "application/json",
    }
)

db: psycopg.Connection | None = None

# Кэши, чтобы не дёргать API и БД повторно.
owner_cache: dict[str, tuple[str, int]] = {}
user_cache: dict[str, int] = {}
space_url_cache: dict[str, int | None] = {}


# ---------------------------------------------------------------------------
# Утилиты
# ---------------------------------------------------------------------------
def clip(value, length: int):
    if value is None:
        return None
    value = str(value).strip()
    return value[:length] if value else None


def parse_dt(value) -> datetime | None:
    """ISO-строку Hugging Face -> naive UTC datetime для TIMESTAMP."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def one(sql: str, params: tuple = ()):
    with db.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def execute(sql: str, params: tuple = ()):
    with db.cursor() as cur:
        cur.execute(sql, params)


def executemany(sql: str, rows):
    if not rows:
        return
    with db.cursor() as cur:
        cur.executemany(sql, rows)


def get_json(path: str, params: dict | None = None, timeout: int = 30):
    """GET с ретраями. 404 -> None. Остальные ошибки -> None + warning."""
    url = path if path.startswith("http") else API + path
    delay = 1.0
    for attempt in range(1, 7):
        try:
            r = session.get(url, params=params, timeout=timeout)
        except requests.RequestException as e:
            log.warning("Сеть: %s (%s), попытка %s/6", url, e, attempt)
            time.sleep(delay)
            delay = min(delay * 2, 30)
            continue

        if r.status_code == 200:
            try:
                return r.json()
            except ValueError:
                log.warning("Не JSON: %s", url)
                return None
        if r.status_code == 404:
            return None
        if r.status_code in (429, 500, 502, 503, 504):
            retry_after = r.headers.get("Retry-After")
            wait = float(retry_after) if retry_after and retry_after.isdigit() else delay
            log.warning("HTTP %s: %s, ждём %.1f c", r.status_code, url, wait)
            time.sleep(wait)
            delay = min(delay * 2, 30)
            continue
        if r.status_code in (401, 403):
            log.warning("HTTP %s (нет доступа): %s", r.status_code, url)
            return None
        log.warning("HTTP %s: %s", r.status_code, url)
        return None
    log.error("Не удалось получить: %s", url)
    return None


# ---------------------------------------------------------------------------
# Пользователи и организации
# ---------------------------------------------------------------------------
def ensure_user(name: str, full_name: str | None = None) -> int:
    name = (name or "_unknown").strip()
    if name in user_cache:
        return user_cache[name]

    row = one('SELECT user_id FROM "user" WHERE name = %s', (name,))
    if row:
        user_cache[name] = row[0]
        return row[0]

    if full_name is None:
        info = get_json(f"/users/{quote(name, safe='')}/overview")
        if info:
            full_name = info.get("fullname") or name

    full_name = clip(full_name or name, 255)
    safe_login = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-") or "user"
    email = clip(f"{safe_login}@users.noreply.huggingface.co", 320)

    try:
        row = one(
            """
            INSERT INTO "user" (name, email, full_name, status)
            VALUES (%s, %s, %s, 'active')
            ON CONFLICT (name) DO UPDATE SET full_name = EXCLUDED.full_name
            RETURNING user_id
            """,
            (name, email, full_name),
        )
    except psycopg.errors.UniqueViolation:
        # Крайне редкий случай: e-mail уже занят другим логином.
        digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:10]
        row = one(
            """
            INSERT INTO "user" (name, email, full_name, status)
            VALUES (%s, %s, %s, 'active')
            ON CONFLICT (name) DO UPDATE SET full_name = EXCLUDED.full_name
            RETURNING user_id
            """,
            (name, f"{safe_login}+{digest}@users.noreply.huggingface.co", full_name),
        )

    user_cache[name] = row[0]
    return row[0]


def ensure_org(name: str) -> int | None:
    row = one("SELECT org_id FROM organization WHERE name = %s", (name,))
    if row:
        return row[0]

    info = get_json(f"/organizations/{quote(name, safe='')}/overview")
    if not info:
        return None

    row = one(
        """
        INSERT INTO organization (name, verified)
        VALUES (%s, %s)
        ON CONFLICT (name) DO UPDATE SET verified = EXCLUDED.verified
        RETURNING org_id
        """,
        (clip(name, 255), bool(info.get("isVerified"))),
    )
    return row[0] if row else None


def ensure_owner(author: str) -> tuple[str, int]:
    """Возвращает ('user'|'org', id). Hugging Face не отдаёт тип владельца
    в списке, поэтому проверяем organization endpoint, затем user."""
    author = (author or "_unknown").strip()
    if author in owner_cache:
        return owner_cache[author]

    row = one("SELECT org_id FROM organization WHERE name = %s", (author,))
    if row:
        owner_cache[author] = ("org", row[0])
        return owner_cache[author]

    row = one('SELECT user_id FROM "user" WHERE name = %s', (author,))
    if row:
        owner_cache[author] = ("user", row[0])
        return owner_cache[author]

    org_id = ensure_org(author)
    if org_id:
        owner_cache[author] = ("org", org_id)
    else:
        owner_cache[author] = ("user", ensure_user(author))
    return owner_cache[author]


# ---------------------------------------------------------------------------
# Репозитории и подтипы
# ---------------------------------------------------------------------------
def upsert_repository(
    owner_kind: str,
    owner_id: int,
    url: str,
    visibility: str,
    created_at: datetime | None,
) -> int:
    owner_user_id = owner_id if owner_kind == "user" else None
    owner_org_id = owner_id if owner_kind == "org" else None
    row = one(
        """
        INSERT INTO repository (owner_user_id, owner_org_id, url, visibility, created_at)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (url) DO UPDATE SET
            owner_user_id = EXCLUDED.owner_user_id,
            owner_org_id  = EXCLUDED.owner_org_id,
            visibility    = EXCLUDED.visibility,
            created_at    = EXCLUDED.created_at
        RETURNING repo_id
        """,
        (owner_user_id, owner_org_id, url, visibility, created_at or utcnow()),
    )
    return row[0]


def upsert_model(repo_id: int, task_type: str, license_: str, library: str | None) -> int:
    row = one(
        "SELECT model_id FROM model WHERE repo_id = %s ORDER BY model_id LIMIT 1",
        (repo_id,),
    )
    if row:
        execute(
            "UPDATE model SET task_type = %s, license = %s, library = %s WHERE model_id = %s",
            (clip(task_type, 100), clip(license_, 100), clip(library, 100), row[0]),
        )
        return row[0]
    row = one(
        """
        INSERT INTO model (repo_id, task_type, license, library)
        VALUES (%s, %s, %s, %s)
        RETURNING model_id
        """,
        (repo_id, clip(task_type, 100), clip(license_, 100), clip(library, 100)),
    )
    return row[0]


def upsert_dataset(
    repo_id: int,
    language: str | None,
    size_bytes: int,
    format_: str | None,
) -> int:
    row = one(
        "SELECT dataset_id FROM dataset WHERE repo_id = %s ORDER BY dataset_id LIMIT 1",
        (repo_id,),
    )
    if row:
        execute(
            "UPDATE dataset SET language = %s, size_bytes = %s, format = %s WHERE dataset_id = %s",
            (clip(language, 255), size_bytes, clip(format_, 50), row[0]),
        )
        return row[0]
    row = one(
        """
        INSERT INTO dataset (repo_id, language, size_bytes, format)
        VALUES (%s, %s, %s, %s)
        RETURNING dataset_id
        """,
        (repo_id, clip(language, 255), size_bytes, clip(format_, 50)),
    )
    return row[0]


def upsert_space(
    repo_id: int,
    sdk: str | None,
    hardware: str | None,
    state: str,
) -> int:
    row = one(
        "SELECT space_id FROM space WHERE repo_id = %s ORDER BY space_id LIMIT 1",
        (repo_id,),
    )
    if row:
        execute(
            "UPDATE space SET sdk = %s, hardware = %s, state = %s WHERE space_id = %s",
            (clip(sdk, 50), clip(hardware, 100), state, row[0]),
        )
        return row[0]
    row = one(
        """
        INSERT INTO space (repo_id, sdk, hardware, state)
        VALUES (%s, %s, %s, %s)
        RETURNING space_id
        """,
        (repo_id, clip(sdk, 50), clip(hardware, 100), state),
    )
    return row[0]


# ---------------------------------------------------------------------------
# Разбор ответов Hugging Face
# ---------------------------------------------------------------------------
def parse_license(item: dict) -> str:
    for tag in item.get("tags") or []:
        if isinstance(tag, str) and tag.startswith("license:"):
            value = tag.split(":", 1)[1].strip()
            if value:
                return value
    card = item.get("cardData") or {}
    lic = card.get("license")
    if isinstance(lic, list):
        lic = lic[0] if lic else None
    return str(lic) if lic else "unknown"


def parse_languages(item: dict) -> str | None:
    values: list[str] = []
    for tag in item.get("tags") or []:
        if not isinstance(tag, str):
            continue
        for prefix in ("language:", "languages:"):
            if tag.startswith(prefix):
                values.append(tag.split(":", 1)[1])
    card = item.get("cardData") or {}
    lang = card.get("language")
    if isinstance(lang, str):
        values.append(lang)
    elif isinstance(lang, list):
        values.extend(str(x) for x in lang)
    clean = sorted({v.strip() for v in values if v and v.strip()})
    return clip(", ".join(clean), 255)


EXT_FORMAT = {
    ".parquet": "parquet",
    ".csv": "csv",
    ".tsv": "tsv",
    ".json": "json",
    ".jsonl": "jsonl",
    ".arrow": "arrow",
    ".txt": "text",
    ".xml": "xml",
    ".sql": "sql",
    ".wav": "audio",
    ".mp3": "audio",
    ".flac": "audio",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".webp": "image",
    ".zip": "archive",
    ".tar": "archive",
    ".gz": "archive",
    ".tgz": "archive",
    ".pkl": "pickle",
    ".npy": "numpy",
    ".npz": "numpy",
}


def infer_dataset_format(tree: list[dict], item: dict) -> str:
    counts: Counter[str] = Counter()
    for f in tree:
        if f.get("type") != "file":
            continue
        suffix = Path(str(f.get("path", ""))).suffix.lower()
        fmt = EXT_FORMAT.get(suffix)
        if fmt:
            counts[fmt] += 1
    if counts:
        return counts.most_common(1)[0][0]

    known = {
        "parquet", "csv", "json", "jsonl", "arrow", "imagefolder",
        "audiofolder", "webdataset", "text", "sql", "pandas",
    }
    for tag in item.get("tags") or []:
        if isinstance(tag, str):
            for part in re.split(r"[:/]", tag.lower()):
                if part in known:
                    return part
    return "unknown"


def parse_arxiv_ids(item: dict) -> list[str]:
    ids: list[str] = []
    for tag in item.get("tags") or []:
        if not isinstance(tag, str):
            continue
        m = re.fullmatch(r"arxiv:(\d{4}\.\d{4,5})(?:v\d+)?", tag.strip())
        if m:
            ids.append(m.group(1))
    card = item.get("cardData") or {}
    arxiv = card.get("arxiv")
    if isinstance(arxiv, str):
        ids.append(arxiv.strip())
    return list(dict.fromkeys(ids))


def get_tree(kind: str, repo_id: str) -> list[dict]:
    data = get_json(
        f"/{kind}s/{quote(repo_id, safe='/')}/tree/main",
        params={"recursive": "true"},
    )
    if not isinstance(data, list):
        return []
    return [x for x in data if isinstance(x, dict)]


def get_commits(repo_id: str, limit: int) -> list[dict]:
    data = get_json(
        f"/models/{quote(repo_id, safe='/')}/commits/main",
        params={"limit": limit},
    )
    return data if isinstance(data, list) else []


# ---------------------------------------------------------------------------
# Загрузка сущностей
# ---------------------------------------------------------------------------
def load_model(item: dict, args, model_papers: list[tuple[int, str]]) -> None:
    repo_name = item.get("id") or item.get("modelId")
    if not repo_name:
        return
    author = item.get("author") or repo_name.split("/")[0]

    # Ограничение 5: не публикуем модель, у которой не объявлена лицензия.
    license_ = parse_license(item)
    if license_ == "unknown":
        log.warning("Модель без объявленной лицензии пропущена: %s", repo_name)
        return

    owner_kind, owner_id = ensure_owner(author)

    created_at = parse_dt(item.get("createdAt")) or parse_dt(item.get("lastModified"))
    visibility = "private" if item.get("private") else "public"
    repo_id = upsert_repository(
        owner_kind, owner_id, f"{HF}/{repo_name}", visibility, created_at
    )

    card = item.get("cardData") or {}
    task_type = item.get("pipeline_tag") or card.get("pipeline_tag") or "unknown"
    library = item.get("library_name")
    model_id = upsert_model(repo_id, task_type, license_, library)

    if not args.skip_files:
        tree = get_tree("model", repo_name)
        files = [f for f in tree if f.get("type") == "file"]
        files.sort(key=lambda f: f.get("size") or 0, reverse=True)
        rows = []
        for f in files[: args.files_per_model]:
            lfs = f.get("lfs") or {}
            oid = lfs.get("oid") or f.get("oid")
            if not oid:
                continue
            rows.append(
                (
                    model_id,
                    str(f.get("path") or ""),
                    int(lfs.get("size") or f.get("size") or 0),
                    str(oid)[:64],
                )
            )
        executemany(
            """
            INSERT INTO file (model_id, path, size_bytes, hash)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (model_id, path) DO UPDATE SET
                size_bytes = EXCLUDED.size_bytes,
                hash       = EXCLUDED.hash
            """,
            rows,
        )

    if not args.skip_commits:
        commits = get_commits(repo_name, args.commits_per_model)
        rows = []
        for c in commits[: args.commits_per_model]:
            sha = c.get("id")
            if not sha:
                continue
            authors = c.get("authors") or []
            commit_author = None
            if authors and isinstance(authors[0], dict):
                commit_author = authors[0].get("user")
            try:
                author_id = ensure_user(commit_author or author)
            except Exception:
                log.warning("Не удалось определить автора коммита %s", sha)
                continue
            message = (c.get("message") or c.get("title") or "").strip()
            if not message:
                message = "(без сообщения)"
            rows.append(
                (
                    repo_id,
                    str(sha)[:40],
                    message,
                    author_id,
                    parse_dt(c.get("date")) or utcnow(),
                )
            )
        executemany(
            """
            INSERT INTO commit (repo_id, sha_hash, message, author_user_id, committed_at)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (repo_id, sha_hash) DO UPDATE SET
                message        = EXCLUDED.message,
                author_user_id = EXCLUDED.author_user_id,
                committed_at   = EXCLUDED.committed_at
            """,
            rows,
        )

    if not args.skip_papers:
        for arxiv_id in parse_arxiv_ids(item):
            model_papers.append((model_id, arxiv_id))


def load_dataset(item: dict, args) -> None:
    repo_name = item.get("id")
    if not repo_name:
        return
    author = item.get("author") or repo_name.split("/")[0]
    owner_kind, owner_id = ensure_owner(author)

    created_at = parse_dt(item.get("createdAt")) or parse_dt(item.get("lastModified"))
    visibility = "private" if item.get("private") else "public"
    repo_id = upsert_repository(
        owner_kind, owner_id, f"{HF}/datasets/{repo_name}", visibility, created_at
    )

    tree = get_tree("dataset", repo_name)
    total = sum(int(f.get("size") or 0) for f in tree if f.get("type") == "file")
    # Ограничение 2: 1 МиБ .. 1 ТиБ. Если HF не отдал размеры — ставим минимум.
    size_bytes = max(MIN_DATASET_BYTES, min(MAX_DATASET_BYTES, total or MIN_DATASET_BYTES))

    upsert_dataset(
        repo_id,
        parse_languages(item),
        size_bytes,
        infer_dataset_format(tree, item),
    )


def load_space(item: dict, args) -> None:
    repo_name = item.get("id")
    if not repo_name:
        return
    author = item.get("author") or repo_name.split("/")[0]
    owner_kind, owner_id = ensure_owner(author)

    created_at = parse_dt(item.get("createdAt")) or parse_dt(item.get("lastModified"))
    visibility = "private" if item.get("private") else "public"
    repo_id = upsert_repository(
        owner_kind, owner_id, f"{HF}/spaces/{repo_name}", visibility, created_at
    )

    runtime = item.get("runtime") or {}
    stage = str(runtime.get("stage") or "").upper()
    if stage:
        if "RUNNING" in stage:
            state = "running"
        elif "BUILD" in stage:
            state = "building"
        else:
            state = "stopped"
    else:
        state = "stopped" if item.get("disabled") else "running"

    hardware = (runtime.get("hardware") or {}).get("current")
    if not hardware:
        hardware = (item.get("cardData") or {}).get("hardware") or "cpu-basic"
    sdk = item.get("sdk") or (item.get("cardData") or {}).get("sdk") or "unknown"

    space_id = upsert_space(repo_id, sdk, hardware, state)
    space_url_cache[f"{HF}/spaces/{repo_name}"] = space_id


def find_space_by_url(url: str) -> int | None:
    if url in space_url_cache:
        return space_url_cache[url]
    row = one(
        """
        SELECT s.space_id
        FROM space s
        JOIN repository r ON r.repo_id = s.repo_id
        WHERE r.url = %s
        ORDER BY s.space_id
        LIMIT 1
        """,
        (url,),
    )
    space_url_cache[url] = row[0] if row else None
    return space_url_cache[url]


def get_or_create_collection(name: str, description: str | None) -> int:
    name = clip(name, 255) or "Без названия"
    row = one(
        "SELECT collection_id FROM collection WHERE name = %s ORDER BY collection_id LIMIT 1",
        (name,),
    )
    if row:
        return row[0]
    row = one(
        "INSERT INTO collection (name, description) VALUES (%s, %s) RETURNING collection_id",
        (name, clip(description, 2000)),
    )
    return row[0]


def load_collections(args) -> int:
    collections = get_json("/collections", params={"limit": args.collections})
    if not isinstance(collections, list):
        collections = []

    links: list[tuple[int, int]] = []
    for c in collections:
        if not isinstance(c, dict):
            continue
        items = c.get("items") or []
        space_items = [i for i in items if isinstance(i, dict) and i.get("type") == "space"]
        if not space_items:
            continue

        found: list[tuple[int]] = []
        for item in space_items:
            space_name = item.get("id")
            if not space_name:
                continue
            space_id = find_space_by_url(f"{HF}/spaces/{space_name}")
            if space_id:
                found.append((space_id,))
        if not found:
            continue

        collection_id = get_or_create_collection(
            c.get("title") or c.get("slug") or "Без названия",
            c.get("description"),
        )
        links.extend((space_id, collection_id) for (space_id,) in found)

    if links:
        executemany(
            """
            INSERT INTO space_collection (space_id, collection_id)
            VALUES (%s, %s)
            ON CONFLICT DO NOTHING
            """,
            links,
        )

    # Дополняем реальные коллекции HF тематическими подборками по SDK,
    # чтобы связь N:M была содержательной, даже если публичные коллекции
    # почти не пересекаются с загруженной выборкой Spaces.
    rows = []
    with db.cursor() as cur:
        cur.execute(
            """
            SELECT s.space_id, COALESCE(s.sdk, 'unknown')
            FROM space s
            ORDER BY s.space_id
            """
        )
        by_sdk: dict[str, list[int]] = {}
        for space_id, sdk in cur.fetchall():
            by_sdk.setdefault(sdk, []).append(space_id)

    for sdk, ids in by_sdk.items():
        if len(ids) < 2:
            continue
        collection_id = get_or_create_collection(
            f"Spaces: {sdk}",
            f"Автоматическая подборка пространств с SDK {sdk}",
        )
        rows.extend((space_id, collection_id) for space_id in ids)

    executemany(
        """
        INSERT INTO space_collection (space_id, collection_id)
        VALUES (%s, %s)
        ON CONFLICT DO NOTHING
        """,
        rows,
    )
    return len(links) + len(rows)


def get_or_create_author(full_name: str) -> int:
    full_name = clip(full_name, 255) or "Неизвестный автор"
    row = one(
        "SELECT author_id FROM author WHERE full_name = %s ORDER BY author_id LIMIT 1",
        (full_name,),
    )
    if row:
        return row[0]
    row = one(
        "INSERT INTO author (full_name) VALUES (%s) RETURNING author_id",
        (full_name,),
    )
    return row[0]


def load_papers(model_papers: list[tuple[int, str]], args) -> None:
    if not model_papers:
        return

    by_arxiv: dict[str, list[int]] = {}
    for model_id, arxiv_id in model_papers:
        by_arxiv.setdefault(arxiv_id, [])
        if model_id not in by_arxiv[arxiv_id]:
            by_arxiv[arxiv_id].append(model_id)

    for n, (arxiv_id, model_ids) in enumerate(by_arxiv.items(), start=1):
        data = get_json(f"/papers/{quote(arxiv_id, safe='')}")
        if not isinstance(data, dict):
            continue

        title = data.get("title") or f"arXiv {arxiv_id}"
        published = parse_dt(data.get("publishedAt"))
        year = published.year if published else None

        row = one(
            """
            INSERT INTO paper (arxiv_id, title, year)
            VALUES (%s, %s, %s)
            ON CONFLICT (arxiv_id) DO UPDATE SET
                title = EXCLUDED.title,
                year  = EXCLUDED.year
            RETURNING paper_id
            """,
            (arxiv_id, title, year),
        )
        paper_id = row[0]

        author_rows = []
        for order, a in enumerate(data.get("authors") or [], start=1):
            if not isinstance(a, dict):
                continue
            name = a.get("name")
            if not name:
                continue
            author_id = get_or_create_author(name)
            author_rows.append((paper_id, author_id, order))
        executemany(
            """
            INSERT INTO paper_author (paper_id, author_id, author_order)
            VALUES (%s, %s, %s)
            ON CONFLICT (paper_id, author_id) DO UPDATE SET
                author_order = LEAST(paper_author.author_order, EXCLUDED.author_order)
            """,
            author_rows,
        )

        executemany(
            """
            INSERT INTO paper_model (paper_id, model_id)
            VALUES (%s, %s)
            ON CONFLICT DO NOTHING
            """,
            [(paper_id, model_id) for model_id in model_ids],
        )

        if n % 20 == 0:
            log.info("Статьи: обработано %s/%s", n, len(by_arxiv))
        time.sleep(args.sleep)


# ---------------------------------------------------------------------------
# Основной сценарий
# ---------------------------------------------------------------------------
def hf_list(kind: str, sort: str, limit: int) -> list[dict]:
    if limit <= 0:
        return []
    data = get_json(
        f"/{kind}s",
        params={
            "limit": min(limit, 1000),
            "sort": sort,
            "direction": -1,
            "full": "true",
        },
    )
    if not isinstance(data, list):
        log.error("Не удалось получить список %s", kind)
        return []
    return [x for x in data if isinstance(x, dict)][:limit]


def reset_database() -> None:
    log.warning("Очищаю все таблицы (--reset)")
    execute(
        """
        TRUNCATE TABLE
            space_collection, paper_model, paper_author,
            file, commit, collection, author, paper,
            space, dataset, model, repository, organization, "user"
        RESTART IDENTITY CASCADE
        """
    )


def print_summary() -> None:
    log.info("Итоговые счётчики:")
    with db.cursor() as cur:
        cur.execute("SELECT entity, row_count FROM v_data_quality ORDER BY entity")
        for entity, row_count in cur.fetchall():
            log.info("  %-20s %s", entity, row_count)
        cur.execute("SELECT count(*) FROM v_constraint_violations WHERE row_count > 0")
        bad = cur.fetchone()[0]
    if bad:
        log.warning("Есть вьюхи с нарушениями ограничений: %s — см. v_constraint_violations", bad)
    else:
        log.info("Проверка ограничений: нарушений нет")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Загрузка Hugging Face -> PostgreSQL (ML Hub)")
    p.add_argument("--database-url", default=os.getenv("DATABASE_URL", "postgresql://mlhub:mlhub@localhost:5432/mlhub"))
    p.add_argument("--models", type=int, default=int(os.getenv("HF_MODELS", "60")))
    p.add_argument("--datasets", type=int, default=int(os.getenv("HF_DATASETS", "30")))
    p.add_argument("--spaces", type=int, default=int(os.getenv("HF_SPACES", "20")))
    p.add_argument("--files-per-model", type=int, default=int(os.getenv("HF_FILES_PER_MODEL", "40")))
    p.add_argument("--commits-per-model", type=int, default=int(os.getenv("HF_COMMITS_PER_MODEL", "5")))
    p.add_argument("--collections", type=int, default=int(os.getenv("HF_COLLECTIONS", "50")))
    p.add_argument("--sleep", type=float, default=float(os.getenv("HF_SLEEP", "0.05")))
    p.add_argument("--reset", action="store_true", help="Очистить таблицы перед загрузкой")
    p.add_argument("--skip-files", action="store_true")
    p.add_argument("--skip-commits", action="store_true")
    p.add_argument("--skip-papers", action="store_true")
    p.add_argument("--skip-collections", action="store_true")
    p.add_argument("--verbose", action="store_true")
    return p


def main() -> int:
    global db

    args = build_parser().parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )

    log.info("Подключаюсь к PostgreSQL")
    try:
        db = psycopg.connect(args.database_url, autocommit=True)
    except Exception as e:
        log.error("Не удалось подключиться к БД: %s", e)
        return 2

    try:
        if args.reset:
            reset_database()

        model_papers: list[tuple[int, str]] = []

        log.info("Загружаю модели (лимит %s)", args.models)
        models = hf_list("model", "downloads", args.models)
        for i, item in enumerate(models, start=1):
            try:
                load_model(item, args, model_papers)
            except Exception:
                log.exception("Модель пропущена: %s", item.get("id"))
            if i % 10 == 0 or i == len(models):
                log.info("  модели: %s/%s", i, len(models))
            time.sleep(args.sleep)

        log.info("Загружаю датасеты (лимит %s)", args.datasets)
        datasets = hf_list("dataset", "downloads", args.datasets)
        for i, item in enumerate(datasets, start=1):
            try:
                load_dataset(item, args)
            except Exception:
                log.exception("Датасет пропущен: %s", item.get("id"))
            if i % 10 == 0 or i == len(datasets):
                log.info("  датасеты: %s/%s", i, len(datasets))
            time.sleep(args.sleep)

        log.info("Загружаю Spaces (лимит %s)", args.spaces)
        spaces = hf_list("space", "likes", args.spaces)
        for i, item in enumerate(spaces, start=1):
            try:
                load_space(item, args)
            except Exception:
                log.exception("Space пропущен: %s", item.get("id"))
            if i % 10 == 0 or i == len(spaces):
                log.info("  spaces: %s/%s", i, len(spaces))
            time.sleep(args.sleep)

        if not args.skip_papers:
            log.info("Загружаю статьи arXiv (по тегам моделей)")
            load_papers(model_papers, args)
        else:
            log.info("Статьи пропущены (--skip-papers)")

        if not args.skip_collections:
            log.info("Загружаю коллекции Hugging Face")
            links = load_collections(args)
            log.info("Связей space_collection: %s", links)
        else:
            log.info("Коллекции пропущены (--skip-collections)")

        execute("ANALYZE")
        print_summary()
        log.info("Готово")
        return 0
    finally:
        if db is not None:
            db.close()


if __name__ == "__main__":
    sys.exit(main())
