-- ============================================================
--  Примеры запросов к ML Hub
--  Запуск:
--    docker compose exec -T db psql -U mlhub -d mlhub < db/queries.sql
--  или вставить в Adminer / DataGrip / DBeaver.
-- ============================================================

-- 1. Сколько чего загрузилось
SELECT * FROM v_data_quality ORDER BY entity;

-- 2. Проверка ограничений: все значения должны быть 0
SELECT * FROM v_constraint_violations ORDER BY violation;

-- 3. Общий каталог репозиториев
SELECT repo_type, owner_type, count(*) AS repositories
FROM v_repository_catalog
GROUP BY repo_type, owner_type
ORDER BY repositories DESC;

-- 4. Топ-20 моделей по суммарному размеру файлов
SELECT owner_name, url, task_type, license, file_count, files_size_human, commit_count
FROM v_model_catalog
ORDER BY files_bytes DESC
LIMIT 20;

-- 5. Распределение моделей по задачам
SELECT task_type, count(*) AS models
FROM model
GROUP BY task_type
ORDER BY models DESC, task_type;

-- 6. Лицензии моделей
SELECT license, count(*) AS models
FROM model
GROUP BY license
ORDER BY models DESC;

-- 7. Датасеты: самые крупные
SELECT owner_name, url, language, size_human, format
FROM v_dataset_catalog
ORDER BY size_bytes DESC
LIMIT 20;

-- 8. Датасеты по форматам
SELECT format, count(*) AS datasets, pg_size_pretty(sum(size_bytes)) AS total_size
FROM dataset
GROUP BY format
ORDER BY datasets DESC;

-- 9. Spaces по SDK и состоянию
SELECT sdk, state, count(*) AS spaces
FROM v_space_catalog
GROUP BY sdk, state
ORDER BY spaces DESC;

-- 10. Коллекции и входящие в них пространства
SELECT c.name AS collection, c.description, count(sc.space_id) AS spaces
FROM collection c
LEFT JOIN space_collection sc ON sc.collection_id = c.collection_id
GROUP BY c.collection_id, c.name, c.description
ORDER BY spaces DESC, c.name;

-- 11. Пространства с коллекциями
SELECT url, sdk, state, collection_count, collections
FROM v_space_catalog
WHERE collection_count > 0
ORDER BY collection_count DESC, url
LIMIT 20;

-- 12. Статьи и связанные модели
SELECT year, arxiv_id, title, authors, models
FROM v_paper_catalog
ORDER BY year DESC NULLS LAST
LIMIT 20;

-- 13. Свежие коммиты
SELECT committed_at, author_name, repository_url, left(message, 100) AS message
FROM v_commit_feed
LIMIT 30;

-- 14. Владельцы с наибольшим числом репозиториев
SELECT owner_name, owner_type, count(*) AS repositories
FROM v_repository_catalog
GROUP BY owner_name, owner_type
ORDER BY repositories DESC
LIMIT 20;

-- 15. Полнотекстовый поиск по названию/URL модели
SELECT url, task_type, license
FROM v_model_catalog
WHERE url ILIKE '%bert%' OR task_type ILIKE '%text-generation%'
ORDER BY file_count DESC
LIMIT 20;

-- 16. Файлы конкретной модели (пример)
SELECT f.path, pg_size_pretty(f.size_bytes) AS size, f.hash
FROM file f
JOIN model m     ON m.model_id = f.model_id
JOIN repository r ON r.repo_id = m.repo_id
WHERE r.url = 'https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2'
ORDER BY f.size_bytes DESC;
