-- ============================================================
--  ML Hub — представления для просмотра и проверки данных
-- ============================================================

BEGIN;

-- Единый каталог репозиториев: владелец, тип, ключевые атрибуты.
CREATE OR REPLACE VIEW v_repository_catalog AS
SELECT
    r.repo_id,
    r.url,
    r.visibility,
    r.created_at,
    COALESCE(u.name, o.name) AS owner_name,
    CASE WHEN o.org_id IS NOT NULL THEN 'organization' ELSE 'user' END AS owner_type,
    CASE
        WHEN m.model_id   IS NOT NULL THEN 'model'
        WHEN d.dataset_id IS NOT NULL THEN 'dataset'
        WHEN s.space_id   IS NOT NULL THEN 'space'
        ELSE 'unknown'
    END AS repo_type,
    m.task_type,
    m.license,
    m.library,
    d.language        AS dataset_language,
    d.size_bytes      AS dataset_size_bytes,
    pg_size_pretty(d.size_bytes) AS dataset_size_human,
    d.format          AS dataset_format,
    s.sdk,
    s.hardware,
    s.state           AS space_state
FROM repository r
LEFT JOIN "user" u       ON u.user_id   = r.owner_user_id
LEFT JOIN organization o ON o.org_id    = r.owner_org_id
LEFT JOIN LATERAL (
    SELECT * FROM model x WHERE x.repo_id = r.repo_id ORDER BY x.model_id LIMIT 1
) m ON TRUE
LEFT JOIN LATERAL (
    SELECT * FROM dataset x WHERE x.repo_id = r.repo_id ORDER BY x.dataset_id LIMIT 1
) d ON TRUE
LEFT JOIN LATERAL (
    SELECT * FROM space x WHERE x.repo_id = r.repo_id ORDER BY x.space_id LIMIT 1
) s ON TRUE;

-- Каталог моделей с агрегатами по файлам и коммитам.
CREATE OR REPLACE VIEW v_model_catalog AS
SELECT
    m.model_id,
    r.repo_id,
    r.url,
    COALESCE(u.name, o.name) AS owner_name,
    m.task_type,
    m.license,
    m.library,
    r.created_at,
    (SELECT count(*) FROM file f WHERE f.model_id = m.model_id) AS file_count,
    (SELECT COALESCE(sum(f.size_bytes), 0) FROM file f WHERE f.model_id = m.model_id) AS files_bytes,
    pg_size_pretty((SELECT COALESCE(sum(f.size_bytes), 0) FROM file f WHERE f.model_id = m.model_id)) AS files_size_human,
    (SELECT count(*) FROM commit c WHERE c.repo_id = r.repo_id) AS commit_count,
    (SELECT count(*) FROM paper_model pm WHERE pm.model_id = m.model_id) AS paper_count
FROM model m
JOIN repository r        ON r.repo_id = m.repo_id
LEFT JOIN "user" u       ON u.user_id = r.owner_user_id
LEFT JOIN organization o ON o.org_id  = r.owner_org_id;

-- Каталог датасетов.
CREATE OR REPLACE VIEW v_dataset_catalog AS
SELECT
    d.dataset_id,
    r.repo_id,
    r.url,
    COALESCE(u.name, o.name) AS owner_name,
    d.language,
    d.size_bytes,
    pg_size_pretty(d.size_bytes) AS size_human,
    d.format,
    r.created_at
FROM dataset d
JOIN repository r        ON r.repo_id = d.repo_id
LEFT JOIN "user" u       ON u.user_id = r.owner_user_id
LEFT JOIN organization o ON o.org_id  = r.owner_org_id;

-- Каталог пространств и их коллекций.
CREATE OR REPLACE VIEW v_space_catalog AS
SELECT
    s.space_id,
    r.repo_id,
    r.url,
    COALESCE(u.name, o.name) AS owner_name,
    s.sdk,
    s.hardware,
    s.state,
    r.created_at,
    (SELECT count(*) FROM space_collection sc WHERE sc.space_id = s.space_id) AS collection_count,
    (SELECT string_agg(c.name, ', ' ORDER BY c.name)
       FROM space_collection sc
       JOIN collection c ON c.collection_id = sc.collection_id
      WHERE sc.space_id = s.space_id) AS collections
FROM space s
JOIN repository r        ON r.repo_id = s.repo_id
LEFT JOIN "user" u       ON u.user_id = r.owner_user_id
LEFT JOIN organization o ON o.org_id  = r.owner_org_id;

-- Лента коммитов.
CREATE OR REPLACE VIEW v_commit_feed AS
SELECT
    c.commit_id,
    c.sha_hash,
    c.committed_at,
    c.message,
    au.name  AS author_name,
    r.url    AS repository_url,
    COALESCE(u.name, o.name) AS owner_name
FROM commit c
JOIN repository r        ON r.repo_id = c.repo_id
JOIN "user" au           ON au.user_id = c.author_user_id
LEFT JOIN "user" u       ON u.user_id = r.owner_user_id
LEFT JOIN organization o ON o.org_id  = r.owner_org_id
ORDER BY c.committed_at DESC;

-- Статьи, их авторы и связанные модели.
CREATE OR REPLACE VIEW v_paper_catalog AS
SELECT
    p.paper_id,
    p.arxiv_id,
    p.title,
    p.year,
    (SELECT string_agg(a.full_name, ', ' ORDER BY pa.author_order)
       FROM paper_author pa
       JOIN author a ON a.author_id = pa.author_id
      WHERE pa.paper_id = p.paper_id) AS authors,
    (SELECT string_agg(r.url, ', ' ORDER BY r.url)
       FROM paper_model pm
       JOIN model m     ON m.model_id = pm.model_id
       JOIN repository r ON r.repo_id = m.repo_id
      WHERE pm.paper_id = p.paper_id) AS models
FROM paper p;

-- Счётчики по сущностям — удобно для быстрой проверки загрузки.
CREATE OR REPLACE VIEW v_data_quality AS
SELECT 'users'          AS entity, count(*) AS row_count FROM "user"
UNION ALL SELECT 'organizations',  count(*) FROM organization
UNION ALL SELECT 'repositories',   count(*) FROM repository
UNION ALL SELECT 'models',         count(*) FROM model
UNION ALL SELECT 'datasets',       count(*) FROM dataset
UNION ALL SELECT 'spaces',         count(*) FROM space
UNION ALL SELECT 'files',          count(*) FROM file
UNION ALL SELECT 'commits',        count(*) FROM commit
UNION ALL SELECT 'collections',    count(*) FROM collection
UNION ALL SELECT 'authors',        count(*) FROM author
UNION ALL SELECT 'papers',         count(*) FROM paper
UNION ALL SELECT 'paper_author',   count(*) FROM paper_author
UNION ALL SELECT 'paper_model',    count(*) FROM paper_model
UNION ALL SELECT 'space_collection', count(*) FROM space_collection;

-- Нарушения ограничений предметной области (в норме — 0 строк).
CREATE OR REPLACE VIEW v_constraint_violations AS
SELECT 'duplicate_user_email' AS violation, count(*) AS row_count
FROM (SELECT email FROM "user" GROUP BY email HAVING count(*) > 1) x
UNION ALL
SELECT 'dataset_size_out_of_range', count(*)
FROM dataset
WHERE size_bytes < 1048576 OR size_bytes > 1099511627776
UNION ALL
SELECT 'unverified_org_private_repo', count(*)
FROM repository r
JOIN organization o ON o.org_id = r.owner_org_id
WHERE r.visibility = 'private' AND o.verified = FALSE
UNION ALL
SELECT 'commit_without_author_or_message', count(*)
FROM commit
WHERE author_user_id IS NULL OR message IS NULL OR btrim(message) = ''
UNION ALL
SELECT 'model_without_license', count(*)
FROM model
WHERE license IS NULL OR btrim(license) = '';

COMMIT;
