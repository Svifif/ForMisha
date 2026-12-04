\echo '=== СЧЁТЧИКИ ==='
SELECT * FROM v_data_quality ORDER BY entity;

\echo '=== НАРУШЕНИЯ ОГРАНИЧЕНИЙ (должно быть 0) ==='
SELECT * FROM v_constraint_violations ORDER BY violation;

\echo '=== РЕПОЗИТОРИИ ПО ТИПАМ ==='
SELECT repo_type, owner_type, count(*) AS repositories
FROM v_repository_catalog
GROUP BY repo_type, owner_type
ORDER BY repositories DESC;

\echo '=== ТОП МОДЕЛЕЙ ПО РАЗМЕРУ ФАЙЛОВ ==='
SELECT owner_name, url, task_type, license, file_count, files_size_human
FROM v_model_catalog
ORDER BY files_bytes DESC
LIMIT 8;

\echo '=== ДАТАСЕТЫ ==='
SELECT owner_name, url, language, size_human, format
FROM v_dataset_catalog
ORDER BY size_bytes DESC
LIMIT 8;

\echo '=== SPACES ==='
SELECT url, sdk, hardware, state, collection_count
FROM v_space_catalog
ORDER BY collection_count DESC, url
LIMIT 10;

\echo '=== КОЛЛЕКЦИИ ==='
SELECT c.name, count(sc.space_id) AS spaces
FROM collection c
LEFT JOIN space_collection sc ON sc.collection_id = c.collection_id
GROUP BY c.collection_id, c.name
ORDER BY spaces DESC, c.name;

\echo '=== ФАЙЛЫ ПРИМЕРА МОДЕЛИ ==='
SELECT f.path, pg_size_pretty(f.size_bytes) AS size, left(f.hash, 12) AS hash_prefix
FROM file f
JOIN model m ON m.model_id = f.model_id
JOIN repository r ON r.repo_id = m.repo_id
WHERE r.url = 'https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2'
ORDER BY f.size_bytes DESC
LIMIT 8;

\echo '=== СТАТЬИ И МОДЕЛИ ==='
SELECT year, arxiv_id, left(title, 70) AS title, left(authors, 50) AS authors
FROM v_paper_catalog
ORDER BY year DESC NULLS LAST
LIMIT 5;
