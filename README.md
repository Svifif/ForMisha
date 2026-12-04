# ML Hub — физическая реализация базы данных репозиториев

Проект реализует концептуальную, логическую и физическую модель из PDF
«База данных Репозиториев» (Кокотов А., Грязнов М., Б24-527) на PostgreSQL 16
и наполняет её реальными публичными данными с Hugging Face: моделями,
датасетами, Spaces, файлами, коммитами, статьями и коллекциями.

Всё запускается одной командой в Docker, поэтому проект легко передать
товарищу: ему нужны только Docker и интернет.

---

## 1. Что понадобится

- Windows + WSL2 (Ubuntu 24.04) — у вас уже есть.
- Docker Engine внутри WSL **или** Docker Desktop с интеграцией WSL.
- Свободные порты `5432` (PostgreSQL) и `8080` (Adminer).
- Интернет: загрузчик обращается к `huggingface.co`.

Проверка:

```bash
docker --version
docker compose version
```

---

## 2. Быстрый старт

Все команды выполняются **в терминале WSL Ubuntu**, не в PowerShell.

```bash
cd /root/DB/mlhub
cp .env.example .env          # необязательно, значения уже есть по умолчанию
docker compose up -d --build
docker compose logs -f loader
```

Что произойдёт:

1. Поднимется PostgreSQL 16 и применит `db/01_schema.sql` + `db/02_views.sql`.
2. Запустится контейнер `loader`, скачает данные с Hugging Face и загрузит их.
3. Поднимется Adminer — веб-клиент для просмотра таблиц.
4. Загрузчик завершится (это нормально), база и Adminer останутся работать.

Проверить, что всё поднялось:

```bash
docker compose ps -a
```

Ожидаемо: `mlhub-db` — healthy, `mlhub-adminer` — running,
`mlhub-loader` — exited (0). Флаг `-a` нужен, чтобы увидеть завершившийся
загрузчик: без него `docker compose ps` показывает только работающие сервисы.

---

## 3. Как увидеть базу

### Вариант A. Adminer (рекомендую, ничего ставить не нужно)

Откройте в браузере Windows:

```
http://localhost:8080
```

Вход:

| Поле | Значение |
|---|---|
| System | PostgreSQL |
| Server | `db` |
| Username | `mlhub` |
| Password | `mlhub` |
| Database | `mlhub` |

Дальше слева выбираете таблицу или вкладку **SQL command** и выполняете запросы.
Например:

```sql
SELECT * FROM v_data_quality;
SELECT * FROM v_repository_catalog LIMIT 20;
```

Это и есть «data grid»: табличный просмотр, фильтры, сортировка, экспорт.
Отдельный DataGrip для работы с базой **не обязателен**.

### Вариант B. psql внутри контейнера

```bash
docker compose exec db psql -U mlhub -d mlhub
```

Полезные команды:

```sql
\dt                       -- список таблиц
\d "user"                 -- структура таблицы (user в кавычках!)
\d+ model
SELECT * FROM v_data_quality;
SELECT * FROM v_constraint_violations;
\q
```

### Вариант C. DataGrip / DBeaver / pgAdmin (если уже есть)

Подключение с Windows:

| Параметр | Значение |
|---|---|
| Host | `localhost` |
| Port | `5432` |
| Database | `mlhub` |
| User | `mlhub` |
| Password | `mlhub` |
| JDBC URL | `jdbc:postgresql://localhost:5432/mlhub` |

DataGrip **не нужен** для проекта — это просто удобный клиент.
Если он у вас уже установлен, он отлично подойдёт.

### Вариант D. Metabase (дашборды, необязательно)

```bash
docker compose --profile bi up -d metabase
```

Откройте `http://localhost:3000`, пройдите первичную настройку и подключите
PostgreSQL. Важно: Metabase работает **внутри Docker-сети**, поэтому в поле
host нужно указать `db`, а не `localhost`.

| Параметр | Значение |
|---|---|
| Host | `db` |
| Port | `5432` |
| Database | `mlhub` |
| User | `mlhub` |
| Password | `mlhub` |

---

## 4. Откуда берутся данные

Загрузчик `loader/load_hf.py` использует публичный API Hugging Face:

| Что | Endpoint |
|---|---|
| Модели | `/api/models?sort=downloads&full=true` |
| Датасеты | `/api/datasets?sort=downloads&full=true` |
| Spaces | `/api/spaces?sort=likes&full=true` |
| Владельцы | `/api/organizations/{name}/overview`, `/api/users/{name}/overview` |
| Файлы модели | `/api/models/{id}/tree/main?recursive=true` |
| Коммиты | `/api/models/{id}/commits/main?limit=N` |
| Статьи | `/api/papers/{arxiv_id}` (arXiv ID берётся из тегов `arxiv:...`) |
| Коллекции | `/api/collections?limit=N` |

Соответствие сущностей:

| Hugging Face | Таблицы |
|---|---|
| Владелец-пользователь | `"user"` |
| Владелец-организация | `organization` |
| Репозиторий модели | `repository` + `model` + `file` + `commit` |
| Репозиторий датасета | `repository` + `dataset` |
| Репозиторий Space | `repository` + `space` |
| Тег `arxiv:...` | `paper` + `author` + `paper_author` + `paper_model` |
| Публичная коллекция HF | `collection` + `space_collection` |

По умолчанию загружается:

- 60 моделей (с файлами и последними 5 коммитами),
- 30 датасетов,
- 20 Spaces,
- статьи по arXiv-тегам,
- публичные коллекции Hugging Face + автоматические подборки по SDK
  (чтобы связь Space–Collection была содержательной).

Модели без объявленной лицензии намеренно пропускаются: из топ-60 таких
оказалось 3, поэтому в базе 57 моделей. Размер датасета считается как сумма
размеров файлов из tree-API; если Hugging Face не отдал размеры, ставится
минимум 1 МиБ, а сумма больше 1 ТиБ ограничивается 1 ТиБ (требование
ограничения №2).

---

## 5. Настройки загрузки

Параметры лежат в `.env` (см. `.env.example`):

```dotenv
HF_MODELS=60
HF_DATASETS=30
HF_SPACES=20
HF_FILES_PER_MODEL=40
HF_COMMITS_PER_MODEL=5
HF_COLLECTIONS=50
```

Можно переопределить и аргументами:

```bash
docker compose run --rm loader \
  python load_hf.py --models 100 --datasets 50 --spaces 30
```

Другие полезные флаги:

```bash
--reset              # очистить таблицы перед загрузкой
--skip-files         # не тянуть файлы моделей
--skip-commits       # не тянуть коммиты
--skip-papers        # не тянуть статьи
--skip-collections   # не тянуть коллекции
--verbose            # подробный лог
```

Загрузчик идемпотентен: повторный запуск обновляет существующие записи,
а не создаёт дубликаты.

Перезапустить загрузку без пересоздания базы:

```bash
docker compose run --rm loader
```

Полностью сбросить базу (удалить volume) и загрузить заново:

```bash
docker compose down -v
docker compose up -d --build
```

или:

```bash
make reset
```

---

## 6. Схема и ограничения

### Таблицы

- `"user"` — пользователь (логин, почта, ФИО, статус).
- `organization` — организация (название, флаг верификации).
- `repository` — репозиторий (владелец, URL, видимость, дата создания).
- `model` — подтип репозитория (задача, лицензия, библиотека).
- `dataset` — подтип репозитория (язык, размер, формат).
- `space` — подтип репозитория (SDK, железо, состояние).
- `file` — файл модели (путь, размер, хэш).
- `commit` — коммит (SHA, сообщение, автор, дата).
- `collection` — коллекция (название, описание).
- `author` — автор статьи (ФИО, почта, степень, индекс Хирша).
- `paper` — статья (arXiv ID, заголовок, год).
- `paper_author`, `paper_model`, `space_collection` — связи N:M.

### Ограничения из PDF и как они реализованы

| № | Ограничение | Реализация |
|---|---|---|
| 1 | Почта пользователя не повторяется | `UNIQUE (email)` |
| 2 | Размер датасета от 1 МБ до 1 ТБ | `CHECK (size_bytes BETWEEN 1048576 AND 1099511627776)` |
| 3 | Неверифицированная организация не владеет приватным репо | триггеры `trg_repository_org_verified` и `trg_org_verified_update` |
| 4 | Коммит не может быть без автора и сообщения | `author_user_id NOT NULL`, `message NOT NULL` |
| 5 | Модель не публикуется без лицензии | `license NOT NULL` + `CHECK (license <> 'unknown')` |

Дополнительно:

- у репозитория ровно один владелец — `CHECK repository_one_owner`;
- видимость только `public` / `private`;
- состояние Space только `running` / `stopped` / `building`;
- статус пользователя только `active` / `blocked`;
- внешние ключи с `ON DELETE CASCADE` / `SET NULL`;
- индексы по всем внешним ключам и частым фильтрам.

### Осознанные отличия от рисунка PDF

1. **`"user"` в кавычках.** `USER` — зарезервированное слово PostgreSQL,
   поэтому таблица создана как `"user"`. В запросах её нужно писать в кавычках.
2. **`dataset.size_bytes BIGINT` вместо `string`.** Иначе невозможно проверить
   ограничение «от 1 МБ до 1 ТБ». Человекочитаемый размер — в `v_dataset_catalog.size_human`.
3. **`commit.author_user_id` и `commit.committed_at`.** В PDF у коммита только
   SHA и сообщение, но ограничение №4 требует автора. Поле автора добавлено,
   дата — для хронологии.
4. **`file.size_bytes BIGINT` вместо `string`.** Размер файла — число, так удобнее
   считать и сортировать.
5. **`author.hirsh` оставлен `VARCHAR`**, как на физической схеме PDF, хотя
   логически это число.
6. **Модели без объявленной лицензии пропускаются** загрузчиком, чтобы
   ограничение №5 выполнялось не формально, а по смыслу.

---

## 7. Структура проекта

```
mlhub/
├── docker-compose.yml      # PostgreSQL + Adminer + loader (+ Metabase)
├── .env.example            # настройки
├── Makefile                # короткие команды
├── db/
│   ├── 01_schema.sql       # таблицы, ключи, ограничения, индексы, триггеры
│   ├── 02_views.sql        # вьюхи для просмотра и проверки
│   ├── queries.sql         # 16 готовых запросов
│   └── verify.sql          # быстрая проверка после загрузки
├── loader/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── load_hf.py          # ETL с Hugging Face
└── README.md
```

---

## 8. Как передать проект товарищу

1. Отдайте папку `mlhub` целиком (zip, git, облако). Секретов внутри нет,
   кроме демонстрационного пароля `mlhub`.
2. Товарищу нужны Docker и интернет.
3. Он выполняет:

```bash
cd mlhub
cp .env.example .env
docker compose up -d --build
docker compose logs -f loader
```

4. Открывает `http://localhost:8080` и заходит под `mlhub / mlhub`.

Если у него занят порт `5432` или `8080`, он меняет `POSTGRES_PORT` /
`ADMINER_PORT` в `.env`.

---

## 9. Частые проблемы

**`port is already allocated`**

Порт занят. Измените в `.env`:

```dotenv
POSTGRES_PORT=5433
ADMINER_PORT=8081
```

Затем `docker compose up -d`. Внутри Docker загрузчик всё равно ходит на `db:5432`.

**База пустая, в логах loader ошибка**

```bash
docker compose logs loader
docker compose run --rm loader
```

Чаще всего это лимит Hugging Face (HTTP 429) или временная сеть.
Уменьшите `HF_MODELS` / `HF_DATASETS` и повторите.

**Изменил SQL-схему, но она не применилась**

Init-скрипты выполняются только при создании пустого volume. Нужен сброс:

```bash
docker compose down -v
docker compose up -d --build
```

**`localhost:8080` не открывается из Windows**

Проверьте, что Docker Desktop/WSL пробрасывает порты. Альтернативно узнайте
IP WSL:

```bash
wsl hostname -I
```

и откройте `http://<IP>:8080`.

**`relation "user" does not exist`**

Таблица называется `"user"` и требует кавычек:

```sql
SELECT * FROM "user";
```

---

## 10. Безопасность

Это учебный демонстрационный стенд. Пароль `mlhub` и открытые наружу порты
`5432` / `8080` подходят только для локальной работы. Для реального
использования смените пароль, закройте порты и настройте доступ через
VPN / SSH-туннель.
