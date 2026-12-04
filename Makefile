COMPOSE ?= docker compose

.PHONY: help up down reset psql loader logs adminer bi

help:
	@echo "make up       - поднять PostgreSQL + Adminer и загрузить данные"
	@echo "make loader   - перезапустить загрузчик Hugging Face"
	@echo "make psql     - открыть psql внутри контейнера"
	@echo "make logs     - логи db + loader"
	@echo "make reset    - удалить volume и загрузить всё заново"
	@echo "make bi       - поднять Metabase (http://localhost:3000)"
	@echo "make down     - остановить контейнеры"

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

reset:
	$(COMPOSE) down -v
	$(COMPOSE) up -d --build

psql:
	$(COMPOSE) exec db psql -U $${POSTGRES_USER:-mlhub} -d $${POSTGRES_DB:-mlhub}

loader:
	$(COMPOSE) run --rm loader

logs:
	$(COMPOSE) logs -f --tail=100 db loader

adminer:
	@echo "Adminer: http://localhost:$${ADMINER_PORT:-8080}"

bi:
	$(COMPOSE) --profile bi up -d metabase
