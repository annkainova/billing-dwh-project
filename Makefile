.PHONY: up down clean ps logs backfill metabase excel dbt-run dbt-test demo-bad-batch demo-clean test

AF = docker compose exec -T airflow
DBT = $(AF) bash -c "cd /opt/project/dbt_billing && dbt

# 1. Поднять всё: InfluxDB, Postgres, Airflow, Metabase
up:
	docker compose up -d --build

down:
	docker compose down

# Снести всё вместе с данными (чтобы проверить запуск с нуля)
clean:
	docker compose down -v

ps:
	docker compose ps

logs:
	docker compose logs -f --tail=100

# 2. Запустить в Airflow перенос истории (сентябрь–ноябрь) и дождаться конца
backfill:
	$(AF) airflow dags unpause backfill_influx_to_pg
	$(AF) airflow dags trigger backfill_influx_to_pg
	@echo "Жду окончания DAG backfill_influx_to_pg (смотреть: http://localhost:18080)..."
	@while true; do \
		state=$$($(AF) airflow dags list-runs -d backfill_influx_to_pg -o plain 2>/dev/null | awk 'NR==2{print $$3}'); \
		echo "  статус: $$state"; \
		if [ "$$state" = "success" ]; then break; fi; \
		if [ "$$state" = "failed" ]; then echo "DAG упал — смотри логи в Airflow"; exit 1; fi; \
		sleep 10; \
	done

# 3. Собрать дашборд в Metabase
metabase:
	python3 scripts/setup_metabase.py

# Пересчитать вручную, без Airflow
dbt-run:
	$(DBT) seed --full-refresh && dbt run"

dbt-test:
	$(DBT) test"

# Демо на защите: подложить 5 платных запросов к новой ручке без продукта → dbt test падает
demo-bad-batch:
	$(AF) python3 /opt/project/scripts/generate_influx_data.py --inject-bad-batch 2026-11-30 --seed 99
	$(AF) python3 /opt/project/scripts/extract_influx_day.py --date 2026-11-30
	-$(DBT) run && dbt test"

# Убрать подложенные запросы и вернуть стенд в чистое состояние
demo-clean:
	$(AF) python3 /opt/project/scripts/clean_bad_batch.py
	$(DBT) run && dbt test"

# Офлайн-тесты скриптов и справочников (без Docker)
test:
	python3 -m unittest discover -s tests -v
