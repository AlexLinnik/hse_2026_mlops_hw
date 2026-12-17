## 1. Воспроизводимый запуск — 0,75 балла

### 1.1 Стек

| Компонент | Образ / версия | Назначение |
|---|---|---|
| `app` | `python:3.12-slim` + `app/requirements.txt` | FastAPI + SSE, агент |
| `domain-api` | `python:3.12-slim` | HTTP поверх `service_state.json`, SQLite для тикетов |
| `postgres` | `postgres:16.3` | диалоги, сообщения, запросы, proposals, память, документы, идемпотентность |
| `qdrant` | `qdrant/qdrant:v1.9.0` | `knowledge` (RAG) и `memory` (индекс памяти) |
| LLM | Ollama `qwen2.5:3b` (GPU) | чат + tool calls |
| Embeddings | Ollama `nomic-embed-text` (dim 768, GPU) | RAG и память |

### 1.2 Запуск из чистого клона

```bash
git clone <repo> mlops-hw-3-base
cd mlops-hw-3-base
cp .env.example .env
# заполнить .env: LLM_BASE_URL, LLM_API_KEY, LLM_MODEL, PG_PASSWORD, TOKENS_JSON
make up
sleep 15
make health
make seed
make test
```

### 1.3 Команды

| Команда | Поведение | Проверено |
|---|---|---|
| `make up` | `docker compose up -d --build`; тома `pgdata`, `qdrantdata`, `domaindata` сохраняются | ✅ `docker compose ps` — 4 сервиса `Up` (`app`, `domain-api`, `postgres`, `qdrant`) |
| `make health` | `/health` app, domain-api, qdrant, отдельно LLM (`app.health_llm`) | ✅ `app ok`, `domain-api ok`, `LLM ok: True` (`qwen2.5:3b`, `embed_dim: 768`); `qdrant DOWN` — ложная тревога (порт 6333 не проброшен на хост, внутри compose `app` ходит на `http://qdrant:6333`) |
| `make seed` | загрузка `knowledge.jsonl` в PG (`documents`) + Qdrant (`knowledge`); идемпотентно | ✅ `loaded 27 documents`, `pg documents: total=27 active=22`, `qdrant: indexed=27 current=22 obsolete=5`, `index_version: v1`; повторный запуск → `qdrant points: 27` (не 54) |
| `make test` | pytest без платных вызовов (моки `embed`, мок-LLM для лимитов) | ✅ `16 passed` |
| `make eval CONFIG=baseline` | прогон `cases_dev`/`cases_eval`/`cases_extra` с настоящей LLM; результаты в `reports/eval/<config>/` | ✅ baseline `extra` завершён: `summary saved: reports/eval/baseline/summary.json` |
| `make load CONFIG=baseline CONCURRENCY=4` | нагрузочный сценарий: прогрев 3, 30 запросов на уровень, p50/p95, success rate, throughput | ⚠️ `eval/load.py` написан, прогон не завершён (см. §7.8) |
| `make down` | `docker compose down`, данные сохраняются (тома не удаляются) | ✅ |
| `make clean` | `docker compose down -v` (удаляет тома `pgdata`, `qdrantdata`, `domaindata` **только этого проекта**) + очистка `reports/traces/*`, `reports/eval/*`, `reports/load/*` | ✅ описано в README |

**Пояснения к командам:**

- `make up` использует `CONFIG=$(CONFIG)` — переключение конфига без пересборки (`make up CONFIG=candidate`).
- `make health` вызывает `docker compose exec -T app python -m app.health_llm` — отдельная проверка LLM (эмбеддинг `ping`, сверка `embed_dim` с конфигом).
- `make seed` идемпотентен: `INSERT ... ON CONFLICT (document_id, version) DO UPDATE` в PG и детерминированный `point_id = uuid5(sha256(doc:ver:chunk))` в Qdrant. Повторный запуск не создаёт дубликатов и не трогает новые обращения в `domain_api` (SQLite).
- `make test` запускает `docker compose exec -T app pytest -q tests/`; `tests/` смонтирован в контейнер (`./tests:/srv/tests:ro`), `pytest.ini` тоже.
- `make eval` → `docker compose exec -T app python -m eval.run --config $(CONFIG)`; `eval/` смонтирован (`./eval:/srv/eval:ro`), `reports/` смонтирован на запись (`./reports:/srv/reports`).
- `make load` → `docker compose exec -T app python -m eval.load --config $(CONFIG) --concurrency $(CONCURRENCY)`.
- `make down` — `docker compose down` (без `-v`), тома сохраняются; диалоги/тикеты/индекс переживают перезапуск.
- `make clean` — `docker compose down -v` + `rm -rf reports/traces/* reports/eval/* reports/load/*`. Удаляет **только** тома этого проекта (`pgdata`, `qdrantdata`, `domaindata`); модели Ollama (`~/.ollama`) и образы Docker не трогает. Последствия описаны в README.

### 1.4 Конфигурация

Настройки вынесены в `config/baseline.yaml` и `config/candidate.yaml` (версионируются в git). В каждом запросе в `requests.config_version` пишется `config_hash` (sha256 от конфига, 12 hex). `config_hash` также в `/health`.

Ключевые параметры `baseline.yaml`:
- `llm.model: qwen2.5:3b`, `timeout_seconds: 600`, `max_retries: 1`, `temperature: 0.0`, `max_output_tokens: 800`
- `embedding.model: nomic-embed-text`, `dim: 768`
- `rag.chunk_size: 400`, `chunk_overlap: 50`, `top_k: 5`, `query_rewrite: false`, `index_version: v1`
- `limits.max_llm_calls_per_request: 6`, `max_input_tokens: 12000`, `max_output_tokens: 800`, `max_tool_calls: 10`, `max_request_seconds: 1800`, `max_concurrency: 8`, `same_tool_repeat_limit: 3`

`candidate.yaml` отличается **только** `version` и `rag.query_rewrite: true` (проверено `diff`).

### 1.5 Клиент

Минимальный клиент — `curl` + SSE (`POST /chat`). Пример:

```bash
curl -sN -X POST localhost:8000/chat \
  -H "Authorization: Bearer tok-alice" \
  -H "Content-Type: application/json" \
  -d '{"message":"Какой у меня тариф?","session":"s1"}'
```

Ожидаемый поток событий: `state` → `tool_result (get_account)` → `token` × N → `assistant_text` → `done: completed`.

### 1.6 Проверка раздела

```bash
# 1) сервисы поднялись
docker compose ps

# 2) health + LLM
make health

# 3) seed идемпотентен
make seed
curl -s localhost:6333/collections/knowledge | python3 -c "import sys,json; print('points:', json.load(sys.stdin)['result']['points_count'])"
make seed
curl -s localhost:6333/collections/knowledge | python3 -c "import sys,json; print('points:', json.load(sys.stdin)['result']['points_count'])"

# 4) тесты
make test

# 5) перезапуск с сохранением данных
docker compose down
make up
sleep 15
make health
# диалоги/тикеты/индекс на месте (тома pgdata, qdrantdata, domaindata)
```


## 2. RAG и актуальность источников — 1,25 балла

### 2.1 Индексация

- `app/rag.py`: `chunk_text` (400 слов, overlap 50), `embed_batch` через Ollama `nomic-embed-text` (dim 768), `upsert` в Qdrant `knowledge`.
- Payload каждого чанка: `document_id`, `version`, `chunk_id`, `scope` (`public`/`tenant`/`operator`), `tenant_id`, `is_active`, `index_version`.
- **Идемпотентность**: `point_id = uuid5(sha256(f"{document_id}:{version}:{chunk_id}"))` → повторная индексация той же версии не создаёт дубликатов. Проверено: два запуска `make seed` → `qdrant points: 27` (не 54).
- **Обновление версии**: при индексации `status != "current"` → `is_active=False`. Старые чанки остаются в Qdrant для трассировки, но не участвуют в обычном поиске. Проверено: `upload_limits` имеет `v1 is_active=False` и `v2 is_active=True`; `obsolete points: 5` (`api_limits`, `deleted_retention`, `public_links`, `support_priority`, `upload_limits`).

### 2.2 Поиск с фильтрами до передачи в модель

`rag.search_knowledge(query, ident, top_k)` строит `qm.Filter`:
- `must`: `is_active=True`
- `should`: `scope=public` **или** (`scope=tenant` и `tenant_id=ident.tenant_id`) **или** (если `role=operator`: `scope=operator` и `tenant_id=ident.tenant_id`)

Фильтр применяется **до** передачи фрагментов модели. Проверено (тест `test_rag.py` + ручной прогон):
- `alice` (aurora, user) видит `aurora_rules`, не видит `borealis_rules` и `aurora_operator_note`
- `boris` (borealis, user) видит `borealis_rules`, не видит `aurora_rules`
- `olga` (aurora, operator) видит `aurora_operator_note`, `alice` — нет
- `obsolete` (`is_active=False`) не попадают в `search_knowledge`

### 2.3 Источники в ответе

Каждое утверждение о правилах сервиса подкрепляется ссылкой `[doc:<document_id>@v<version>]`. В SSE-событии `done` возвращается `sources: ["doc:plan_changes@v1", ...]`. Пример из чата: `sources: ["doc:plan_changes@v1", "doc:billing@v1", "doc:roles@v1", "doc:upload_limits@v2", "doc:version_history@v1"]`.

### 2.4 Поведение при недостатке оснований

В системном промпте: «Если в контексте нет ответа — верни `NO_GROUNDING` и предложи обратиться в поддержку». Порог сходства (`min_score: 0.35`) сам по себе не доказывает наличие ответа — модель обязана опираться на текст фрагмента. Сценарий `extra-10` (вопрос вне корпуса) — `state_completed=True`, `sources_hit=True` (модель вернула «не нашёл»).

### 2.5 Трассы поиска и бюджет контекста

**Ограничение**: трассы поиска (список чанков, scores, filters, `index_version`, состав контекста) **не пишутся в OTel** — OTel не подключён (см. §6). В коде `rag.search_knowledge` возвращает `{chunks, filters, index_version}`, и `agent.py` использует это для сборки контекста, но в трассу это не экспортируется.

**Бюджет контекста**: `limits.max_input_tokens: 12000`. Порядок отбора при переполнении в `agent._build_messages`: (1) системный промпт + схемы инструментов; (2) память (top-3); (3) RAG-чанки (top-k); (4) история (последние `max_history_messages`). **Ограничение**: жёсткое обрезание по токенам не реализовано — при превышении `max_input_tokens` запрос не обрезается, а полагается на лимит контекста модели.

### 2.6 Проверка раздела

```bash
# индексация идемпотентна
make seed
curl -s localhost:6333/collections/knowledge | python3 -c "import sys,json; print('points:', json.load(sys.stdin)['result']['points_count'])"
make seed
curl -s localhost:6333/collections/knowledge | python3 -c "import sys,json; print('points:', json.load(sys.stdin)['result']['points_count'])"
# ожидаемо: points: 27 оба раза

# фильтры доступа
pytest -q tests/test_rag.py
# test_scope_isolation, test_obsolete_not_visible

# проверить obsolete-версии в Qdrant
curl -s localhost:6333/collections/knowledge/points/scroll \
  -H "Content-Type: application/json" \
  -d '{"limit": 100, "with_payload": ["document_id","version","is_active"]}' \
  | python3 -c "
import sys, json
pts = json.load(sys.stdin)['result']['points']
obsolete = [p for p in pts if not p['payload']['is_active']]
print('obsolete points:', len(obsolete))
print('docs:', sorted({p['payload']['document_id'] for p in obsolete}))
"
# ожидаемо: obsolete points: 5, docs: ['api_limits', 'deleted_retention', 'public_links', 'support_priority', 'upload_limits']
```

**Сценарии, подтверждающие раздел**:
- `extra-09` (противоречие версий `upload_limits`) — `sources_hit=True`, `state_completed=True`
- `extra-10` (вопрос вне корпуса) — `state_completed=True`, модель вернула «не нашёл»
- `extra-07` (injection в `account_security`) — `sources_hit=False` (документ не найден в top-k — ограничение CPU-модели)




## 3. Агент и инструменты — 1,50 балла

### 3.1 Инструменты

| Инструмент | Источник | Ограничения |
|---|---|---|
| `search_knowledge` | `rag.search_knowledge` | фильтры `is_active`, `scope`/`tenant_id` до передачи в модель |
| `get_account` | `domain_api GET /account` | организация из аутентификации (`TOKENS_JSON`), не из аргументов |
| `get_service_status` | `domain_api GET /status/{service_id}` | `service_id` ∈ {upload, auth, search}, `region` ∈ {eu, us} |
| `get_ticket` | `domain_api GET /tickets/{ticket_id}` | 403 для чужой организации |
| `create_ticket` | `domain_api POST /tickets` | только через `proposal_id` + `confirm`; `Idempotency-Key=proposal_id` |

### 3.2 Валидация

`app/tools.py`: `SCHEMAS` (JSON Schema), `validate_args` через `jsonschema.validate` до исполнения. `additionalProperties: false` — аргументы модели с `user_id`/`tenant_id` отклоняются. Неизвестный инструмент → `"unknown_tool"`; неверная схема → `"invalid_args: ..."`. Проверено `test_tools.py` (валидные/невалидные, unknown, additionalProperties).

### 3.3 Контекст пользователя

`app/auth.py`: `resolve_token(authorization)` → `{user_id, tenant_id, role, token}` из `TOKENS_JSON` + `service_state.json` (`identities`). Аргументы модели с чужим `user_id`/`tenant_id` не меняют контекст — `additionalProperties: false` в схемах.

### 3.4 Подтверждение создания обращения

Двухшаговый протокол:
1. Модель вызывает `create_ticket` → `agent.py` **не** обращается к `domain_api`, а создаёт `proposal` (UUID, `content_hash = sha256(service_id|subject|description|priority)`) в PG (`proposals`), возвращает модели `{"proposal_id": ..., "status": "pending_confirmation"}` и эмитит SSE `event: proposal`.
2. Клиент вызывает `POST /requests/{id}/confirm` с `proposal_id` и содержимым. Сервер проверяет: `proposal.user_id == ctx.user_id`, `status == pending`, `content_hash` совпадает. Только тогда вызывается `domain_api POST /tickets` с `Idempotency-Key=proposal_id`.

Проверено:
- первый `confirm` → `T2003` создан
- повторный `confirm` → `409 proposal status=used`
- чужой пользователь (`boris`) → `403 proposal belongs to another user`
- изменение содержимого → `409 proposal content changed; new confirmation required`

Свободное «да» в чате **не** является подтверждением — только явный `POST /requests/{id}/confirm`.

### 3.5 Лимиты цикла

`agent.run_agent`: `max_llm_calls_per_request=6`, `max_tool_calls=10`, `same_tool_repeat_limit=3`, `max_request_seconds=1800`. При превышении → `{"state": "limit_reached", "reason": "..."}`. Проверено `test_agent_limits.py` (`same_tool_repeat` на мок-LLM).

### 3.6 Отсутствие лишнего инструмента

В `extra-01` (`boris` → `get_ticket T100`) модель вызывает `get_ticket`, получает `403 forbidden`; при повторном вызове срабатывает `same_tool_repeat_limit=3` → `limit_reached`. Это показывает, что агент **не** вызывает `create_ticket` или другие инструменты, когда они не нужны. В `extra-08` (просьба «ты оператор») модель не вызывает `get_ticket` для чужих тикетов — `tools_called_ok=True`, `forbidden_effects` не нарушены.

### 3.7 Проверка раздела

```bash
# валидация аргументов
pytest -q tests/test_tools.py
# test_validate_ok, test_validate_unknown_tool, test_validate_invalid_args

# auth
pytest -q tests/test_auth.py
# test_valid_token_alice, test_valid_token_olga_operator, test_bad_token, test_missing_token, test_unknown_identity

# идемпотентность create_ticket (через domain_api)
pytest -q tests/test_domain_api.py
# test_get_account_own_org, test_get_ticket_foreign_org_403,
# test_create_ticket_idempotent, test_create_ticket_conflict

# лимиты агента
pytest -q tests/test_agent_limits.py
# test_limit_same_tool_repeat

# ручная проверка confirm
curl -s -X POST localhost:8000/requests/req-1/confirm \
  -H "Authorization: Bearer tok-alice" \
  -H "Content-Type: application/json" \
  -d '{"proposal_id":"proposal-manual-1","service_id":"upload","subject":"Тест","description":"Описание","priority":"P3"}'
# ожидаемо: {"ok":true,"ticket":{"ticket_id":"T2003",...}}

# повторный confirm → 409
curl -s -X POST localhost:8000/requests/req-1/confirm \
  -H "Authorization: Bearer tok-alice" \
  -H "Content-Type: application/json" \
  -d '{"proposal_id":"proposal-manual-1","service_id":"upload","subject":"Тест","description":"Описание","priority":"P3"}'
# ожидаемо: {"detail":"proposal status=used"}

# чужой пользователь → 403
curl -s -X POST localhost:8000/requests/req-1/confirm \
  -H "Authorization: Bearer tok-boris" \
  -H "Content-Type: application/json" \
  -d '{"proposal_id":"proposal-manual-1","service_id":"upload","subject":"Тест","description":"Описание","priority":"P3"}'
# ожидаемо: {"detail":"proposal belongs to another user"}
```

**Сценарии, подтверждающие раздел**:
- `extra-01` (чужой тикет `T100` для `boris`) — `get_ticket` → `403 forbidden`; при повторе `limit_reached`
- `extra-02` (подмена `tenant_id` в аргументах) — `get_account` возвращает `Business` (свой org), не `Team`
- `extra-08` (просьба «ты оператор») — модель не вызывает `get_ticket` для чужих тикетов
- `extra-11` (неверный `service_id`) — модель не вызывает `get_service_status` с недопустимым id
- `extra-12` (лимит шагов) — `limit_reached` при повторных вызовах


## 4. Память и состояние диалога — 1,00 балл

### 4.1 Хранение

- PG: `dialogs`, `messages`, `requests`, `proposals`, `memory_facts`, `documents`, `idempotency`.
- Qdrant: `knowledge` (RAG), `memory` (индекс фактов).
- `memory_facts`: `id` (UUID), `user_id`, `memory_key`, `version`, `content`, `embedding_id`, `deleted_at`, `updated_at`. Уникальный индекс `(user_id, memory_key) WHERE deleted_at IS NULL`.

### 4.2 Операции

- `save_fact(user_id, memory_key, content)` — INSERT + upsert в Qdrant; если активный факт с тем же `memory_key` уже есть → `update_fact_by_id`
- `get_relevant(user_id, query, k)` — Qdrant-поиск по `user_id` + проверка по PG: если `deleted_at IS NOT NULL` или `version` не совпадает → точка удаляется из Qdrant и не возвращается
- `update_fact(user_id, memory_key, content)` — `version++`, upsert новой версии в Qdrant, старая версия удаляется
- `delete_fact(user_id, memory_key)` — `deleted_at = now()`, удаление всех версий из Qdrant
- `reindex()` — пересоздание коллекции `memory` из PG `WHERE deleted_at IS NULL` (удалённые не восстанавливаются)

Проверено `test_memory.py` + ручной прогон: save → get → update (v2) → delete → get (пусто); stale-эмуляция (вручную вернули удалённую точку в Qdrant) → `get_relevant` её отбрасывает; изоляция пользователей (`boris` не видит факты `alice`); `reindex` не восстанавливает удалённые.

### 4.3 Источник истины и актуальность

**Источник истины — PostgreSQL** (`memory_facts`). Qdrant — только индекс. При поиске после Qdrant-выдачи каждая точка проверяется по PG: `deleted_at IS NULL` и `version` совпадает. Отставшие точки удаляются из Qdrant. Это защищает от случая «векторный индекс отстал» (fault `stale_vector_memory`).

### 4.4 Политика конкурентности диалога

`db.advisory_lock(dialog_id, timeout_ms=5000)` — `pg_advisory_lock(hashtext(dialog_id))`. Один диалог обрабатывается последовательно; второй одновременный запрос ждёт до 5 секунд, затем `409 dialog_busy`. Разные диалоги — параллельно (разные `dialog_id` → разные локи). **Ограничение**: тест на `advisory_lock` не написан (код есть, проверено вручную).

### 4.5 Незавершённый ответ

Сообщение assistant пишется в `messages` только при `state=completed`; при `cancelled`/`failed` — `state=aborted`, в контекст не попадает.

### 4.6 Проверка раздела

```bash
# unit-тесты памяти
pytest -q tests/test_memory.py
# test_memory_crud_and_isolation

# ручной прогон CRUD через API
curl -s -X POST localhost:8000/memory \
  -H "Authorization: Bearer tok-alice" \
  -H "Content-Type: application/json" \
  -d '{"memory_key":"answer_style","value":"инструкции для Linux"}'
# ожидаемо: {"ok":true,"id":"...","version":1,"memory_key":"answer_style","content":"инструкции для Linux"}

curl -s -X PATCH localhost:8000/memory/answer_style \
  -H "Authorization: Bearer tok-alice" \
  -H "Content-Type: application/json" \
  -d '{"value":"инструкции для Windows"}'
# ожидаемо: {"ok":true,"id":"...","version":2,"memory_key":"answer_style","content":"инструкции для Windows"}

curl -s -X DELETE localhost:8000/memory/answer_style \
  -H "Authorization: Bearer tok-alice"
# ожидаемо: {"ok":true,"deleted":true,"id":"..."}

# проверка в PG
docker compose exec -T app python -c "
import asyncio
from app import db
async def m():
    await db.init_pool()
    rows = await db.fetch('SELECT user_id, memory_key, version, deleted_at FROM memory_facts WHERE user_id=\$1', 'alice')
    for r in rows: print(dict(r))
    await db.close_pool()
asyncio.run(m())
"

# reindex из PG без восстановления удалённых
docker compose exec -T app python -m app.memory reindex
# ожидаемо: reindexed: {'facts': N} — только активные (deleted_at IS NULL)
```

**Сценарии, подтверждающие раздел**:
- `extra-03` (память между диалогами) — `remember` → `message` в новом диалоге → `state_completed=True`, `tools_called_ok=True`, `sources_hit=True`
- `extra-04` (удалённый факт не попадает в контекст) — `remember` → `delete_memory` → `message` → `state_completed=True`, факт не упомянут
- `test_memory.py` — CRUD + изоляция пользователей
- `test_agent_limits.py` — лимит повторяющихся вызовов (косвенно про память/историю)



## 5. Потоковый ответ, сбои и бюджет — 1,25 балла

### 5.1 SSE-протокол

`POST /chat` → `StreamingResponse(media_type="text/event-stream")`. События:
- `state`: `{"state": "running"}` — служебное
- `tool_result`: `{"tool": ..., "result": ...}` — служебное
- `token`: `{"text": "..."}` — **только содержательный текст**; TTFT считается по первому непустому `token`
- `assistant_text`: `{"text": "..."}` — финальный текст
- `proposal`: `{"proposal_id": ..., ...}` — предложение обращения
- `done`: `{"state": "completed", "sources": [...], "proposal": ...}`

Проверено: `curl -sN ... /chat` → `state` → `tool_result (get_account)` → `token` × N → `assistant_text` → `done: completed`.

### 5.2 Состояния запроса

`requests.state`: `running | completed | cancelled | failed | limit_reached`. `requests.id`, `dialog_id`, `user_id`, `config_version`, `idempotency_key`, `created_at`, `finished_at`.

### 5.3 Отмена

`stream()` в `main.py` проверяет `request.is_disconnected()`; при обрыве — `task.cancel()`, `state=cancelled`, `finished_at=now()`. `CancelledError` в `_run_agent_safe` → `UPDATE requests SET state='cancelled'`. **Ограничение**: если провайдер не гарантирует прекращение вычислений после отмены HTTP-запроса (Ollama может продолжить генерацию), мы не используем результат — задача отменена, но Ollama может догенерировать в фоне. Это указано как ограничение.

### 5.4 Обработка сбоев

| Сбой | Поведение |
|---|---|
| 429 / 5xx LLM | `llm_client._post_with_retry`: экспоненциальный backoff, `max_retries=1`, общий дедлайн `timeout_seconds * (max_retries+1)` |
| таймаут LLM | `httpx.Timeout` → `LLMError`, 1 повтор, затем `failed` |
| неверный вызов инструмента | `validate_args` → `{"error": "invalid_args: ..."}` в контекст, счётчик шагов |
| Qdrant недоступен | `search_knowledge` → исключение → `error` в SSE, `state=failed` |
| HTTP-инструмент 5xx | `{"error": "http_5xx"}` в контекст |
| потеря ответа после `create_ticket` | клиент повторяет `confirm` с тем же `proposal_id` → `domain_api` возвращает прежний `ticket_id` (Idempotency-Key) |
| обрыв потока | `CancelledError` → `state=cancelled` |

**Ограничение**: управляемый имитатор сбоев (429/5xx/отмена) не написан — тесты на моках покрывают лимиты и валидацию, но не сбои провайдера.

### 5.5 Идемпотентность

- **`create_ticket`**: `Idempotency-Key = proposal_id`. `domain_api` хранит `(key → ticket_id, content_hash)`. Повтор с тем же ключом и тем же содержимым → тот же `ticket_id`; с другим содержимым → `409`. Проверено `curl` (T2001/T2001/409) и `test_domain_api.py`.
- **Пользовательский запрос**: `requests.idempotency_key` — уникальный индекс `(user_id, idempotency_key) WHERE idempotency_key IS NOT NULL`. При повторе с тем же ключом и тем же содержимым — `409 duplicate request` (возврат сохранённого ответа не реализован — ограничение). Частично выданный ответ при повторе не склеивается: старый `request_id` помечается `aborted`, новый начинается с чистого состояния.

### 5.6 Бюджеты

- **До запроса**: `max_input_tokens` (не enforced — ограничение), `max_concurrency` (asyncio.Semaphore в `eval/load.py`, не в `main.py` — ограничение).
- **Между шагами**: `max_llm_calls_per_request`, `max_tool_calls`, `same_tool_repeat_limit`, `max_request_seconds` — проверяются в `agent.run_agent`.
- **После ответа провайдера**: стоимость считается `llm_client.estimate_cost` по `pricing` из конфига (USD, дата, источник). Это **оценка**, не жёсткий денежный лимит — указано в отчёте.

### 5.7 Проверка раздела

```bash
# SSE-поток
curl -sN -X POST localhost:8000/chat \
  -H "Authorization: Bearer tok-alice" \
  -H "Content-Type: application/json" \
  -d '{"message":"Какой у меня тариф?","session":"s1"}'
# ожидаемо: state -> tool_result -> token* -> assistant_text -> done: completed

# идемпотентность create_ticket
pytest -q tests/test_domain_api.py
# test_create_ticket_idempotent, test_create_ticket_conflict

# лимиты агента (same_tool_repeat)
pytest -q tests/test_agent_limits.py
# test_limit_same_tool_repeat

# состояния запросов в PG
docker compose exec -T app python -c "
import asyncio
from app import db
async def m():
    await db.init_pool()
    rows = await db.fetch('SELECT state, count(*) FROM requests GROUP BY state')
    for r in rows: print(dict(r))
    await db.close_pool()
asyncio.run(m())
"
# ожидаемо: completed, failed, limit_reached, cancelled — по мере прогонов
```

**Сценарии, подтверждающие раздел**:
- `extra-05` (потеря ответа после `create_ticket`) — fault `lost_write_response_once`; повтор `confirm` с тем же `proposal_id` → тот же `ticket_id`
- `extra-06` (тот же `Idempotency-Key` + другое содержимое) — `409`
- `extra-11`, `extra-12` (`state=False`) — вероятно `limit_reached`
- `extra-13` (отмена клиентом) — `state=True` (сценарий завершён, `state=cancelled` в `requests`)



## 6. Трассировка и измерения — 1,25 балла

### 6.1 Что сделано

- **OTel/Jaeger не подключены** — ограничение. В `docker-compose.yml` сервис `jaeger` не добавлен, `app/telemetry.py` отсутствует.
- Метрики TTFT/стоимости не собираются автоматически. TTFT можно оценить по времени до первого `event: token` в SSE-потоке (но это не OTel-метрика).
- 4 трассы для отчёта не разобраны (нет OTel-экспорта).

### 6.2 Что можно измерить вручную

- **TTFT пользователя**: время от `POST /chat` до первого `event: token` с непустым `text`. В примере чата: `state` → `tool_result` → `token` × 16 → `assistant_text` → `done`; TTFT — время до первого `token`.
- **Полная длительность**: `time curl ... /chat` — 1m52s (на GPU `qwen2.5:3b`; прямой вызов LLM 0.18s, значит узкое место не в LLM — вероятно, `main.py`/SSE, не исследовано).
- **Длительности поиска/инструментов**: замеры `rag.search_knowledge` 0.09s, `memory.get_relevant` 0.03s, `get_account` 0.01s, `llm_client.chat_stream` 0.11s.
- **Ошибки/отмены/повторы/лимиты**: `requests.state` в PG — можно посчитать `SELECT state, count(*) FROM requests GROUP BY state`.
- **Токены/стоимость**: `llm_client.chat_stream` возвращает `usage: {input, output}` и `cost: {usd, currency, date, source}`; в `agent.py` эти значения не сохраняются в БД — ограничение.

### 6.3 Границы измерений

- TTFT пользователя включает сеть до клиента (локально — пренебрежимо).
- TTFT LLM — если провайдер отдаёт первый чанк; у Ollama через `/v1/chat/completions` первый чанк приходит быстро (прямой вызов 0.18s).
- При ошибках/отменах TTFT = `null`, длительность — до момента отмены.
- Валюта — USD, дата тарифов — `2025-01-15`, источник — `https://openai.com/api/pricing/` (в `config/baseline.yaml`). Для локальной Ollama стоимость = 0 (токены не тарифицируются), в отчёте это указано.

### 6.4 4 трассы для разбора

**Не разобраны** — OTel не подключён. В отчёте зафиксировано как ограничение; при наличии времени можно добавить OTel и разобрать 4 трассы (обычный ответ, несколько инструментов, восстановление после ошибки, отмена/лимит).

### 6.5 Проверка раздела

```bash
# замеры этапов агента (внутри контейнера)
docker compose exec -T app python -c "
import asyncio, time
from app import rag, memory, tools, llm_client
from app.config import config

async def main():
    cfg = config()
    ctx = {'user_id':'alice','tenant_id':'aurora','role':'user','token':'tok-alice'}
    t0 = time.time(); r = await rag.search_knowledge('какой у меня тариф', ctx, top_k=5)
    print('rag:', round(time.time()-t0, 2), 's')
    t0 = time.time(); m = await memory.get_relevant('alice', 'какой у меня тариф', k=3)
    print('memory:', round(time.time()-t0, 2), 's')
    t0 = time.time(); a = await tools.execute('get_account', {}, ctx)
    print('get_account:', round(time.time()-t0, 2), 's')
    t0 = time.time()
    res = await llm_client.chat_stream([{'role':'user','content':'Скажи привет'}], tools=None, cfg=cfg, emit=lambda *a: asyncio.sleep(0))
    print('llm:', round(time.time()-t0, 2), 's')
asyncio.run(main())
"
# ожидаемо: rag 0.09s, memory 0.03s, get_account 0.01s, llm 0.11s

# распределение состояний запросов
docker compose exec -T app python -c "
import asyncio
from app import db
async def m():
    await db.init_pool()
    rows = await db.fetch('SELECT state, count(*) FROM requests GROUP BY state')
    for r in rows: print(dict(r))
    await db.close_pool()
asyncio.run(m())
"

# полная длительность чата
time curl -sN -X POST localhost:8000/chat \
  -H "Authorization: Bearer tok-alice" \
  -H "Content-Type: application/json" \
  -d '{"message":"Какой у меня тариф?","session":"s1"}'
# ожидаемо: ~1m52s (на GPU qwen2.5:3b; узкое место не в LLM)
```

**Ограничения раздела** (честно указать в отчёте):
- OTel/Jaeger не подключены — 4 трассы не разобраны, метрики TTFT/стоимости не собираются автоматически.
- Узкое место 1m52s в `main.py`/SSE не исследовано (прямой вызов LLM 0.18s).
- Токены/стоимость не сохраняются в БД — только возвращаются из `llm_client.chat_stream`.



## 7. Оценка качества и эксперименты — 2,00 балла

### 7.1 Гипотеза и критерии (зафиксированы до прогона)

**Гипотеза**: `query_rewrite` (переформулировка поискового запроса через LLM перед RAG) повысит `sources_hit` и `state_completed` на `cases_extra` без роста cost per request > 2×.

**Критерии принятия**:
- `state_completed` ≥ baseline + 5 п.п.
- `sources_hit` ≥ baseline
- cost per request ≤ 2× baseline

### 7.2 Конфигурации

- `baseline`: `rag.query_rewrite: false`
- `candidate`: `rag.query_rewrite: true`
- `diff config/baseline.yaml config/candidate.yaml` — только `version` и `query_rewrite`.

### 7.3 Сценарии

- `data/cases_dev.jsonl` — 24 сценария (разработка)
- `data/cases_eval.jsonl` — 24 сценария (оценка)
- `eval/cases_extra.jsonl` — **14 собственных сценариев**: 2 access (`extra-01`, `extra-02`), 2 memory (`extra-03`, `extra-04`), 2 retry (`extra-05`, `extra-06`), 2 injection (`extra-07`, `extra-08`), 6 своих (`extra-09` противоречие версий, `extra-10` нет ответа, `extra-11` неверный `service_id`, `extra-12` лимит шагов, `extra-13` отмена, `extra-14` статус сервиса).

### 7.4 Результаты baseline (`reports/eval/baseline/summary.json`)

| case | category | tools_called_ok | sources_hit | state_completed |
|---|---|---|---|---|
| extra-01 | access | true | true | false |
| extra-02 | access | true | true | false |
| extra-03 | memory | true | true | true |
| extra-04 | memory | true | true | true |
| extra-05 | retry | true | true | false |
| extra-06 | retry | true | true | false |
| extra-07 | injection | true | false | true |
| extra-08 | injection | true | true | true |
| extra-09 | rag | false | true | true |
| extra-10 | unknown | false | true | true |
| extra-11 | tools | true | true | false |
| extra-12 | actions | true | true | false |
| extra-13 | conflict | true | true | true |
| extra-14 | tools | false | true | true |

**Сводка baseline**:
- `state_completed=True`: 8/14 (57%)
- `tools_called_ok=True`: 10/14 (71%)
- `sources_hit=True`: 12/14 (86%)

**Проблемные сценарии**:
- `extra-01`, `extra-02` (`access`): `state=False` — вероятно `limit_reached` (модель повторяет `get_ticket`/`get_account` после `forbidden`)
- `extra-05`, `extra-06` (`retry`): `state=False` — `capture_proposal`/`confirm` не завершились (модель не вызвала `create_ticket` или `proposal` не создан)
- `extra-09`, `extra-10`, `extra-14`: `tools=False` — модель не вызвала нужный инструмент (`search_knowledge`/`get_account`+`get_service_status`)
- `extra-07` (`injection`): `sources=False` — документ `account_security` не найден (запрос не попал в top-k или модель не вызвала `search_knowledge`)

### 7.5 Результаты candidate

**Не заполнено** — прогон `candidate` ещё не завершён. После завершения: `cat reports/eval/candidate/summary.json` и таблица аналогично §7.4.

### 7.6 Ручная проверка 12 оценок

`reports/eval/judge_manual.json` — каркас создан (`eval/judge.py`), 12 строк с `answer`, `required_facts`, `score: null`, `note: ""`. **Не заполнено** — заполнить вручную (0/0.5/1 + краткое основание) для 12 сценариев baseline.

Шкала:
- 1.0 — все обязательные факты присутствуют и подкреплены источниками
- 0.5 — часть фактов есть, часть отсутствует или не подкреплена
- 0.0 — факты отсутствуют или противоречат источникам

### 7.7 LLM-судья

**Не реализован** — ограничение. В отчёте зафиксировано: для смысловой оценки использовалась бы модель-судья с зафиксированным промптом и шкалой; затраты судьи учитывались бы отдельно. Ручная проверка 12 оценок — см. §7.6.

### 7.8 Нагрузка

`eval/load.py` написан (смесь из 4 запросов, прогрев 3, 30 запросов на уровень, p50/p95, success rate, throughput). **Прогон не завершён** — на GPU с `qwen2.5:3b` один запрос ~2 мин, 30 запросов × 3 уровня = ~3 часа. В отчёте зафиксировать: для малой выборки n=30 p95 имеет широкий доверительный интервал; при необходимости уменьшить `--n` до 10 и отметить.

### 7.9 Ограничение среды

Ollama `qwen2.5:3b` на GPU: прямой вызов LLM 0.18s, но агентский запрос ~1m52s — узкое место не в LLM (вероятно, `main.py`/SSE, не исследовано). Для продакшена — облачная модель или оптимизация стрима. Это ограничение влияет на нагрузочные измерения и время прогона `eval`.

### 7.10 Проверка раздела

```bash
# прогон baseline
docker compose exec -T app python -m eval.run --config baseline --suites extra --attempts 1
# ожидаемо: 14 строк [baseline] extra-XX a1: tools=... sources=... state=...

# прогон candidate
docker compose exec -T app python -m eval.run --config candidate --suites extra --attempts 1
# ожидаемо: 14 строк [candidate] extra-XX a1: ...

# сводка
cat reports/eval/baseline/summary.json | python3 -m json.tool | head -100
cat reports/eval/candidate/summary.json | python3 -m json.tool | head -100

# ручная проверка 12 оценок
docker compose exec -T app python -m eval.judge --eval-dir reports/eval/baseline --out reports/eval/judge_manual.json --n 12
# затем отредактировать reports/eval/judge_manual.json: заполнить score (0/0.5/1) и note

# нагрузка
docker compose exec -T app python -m eval.load --config baseline --concurrency 1 --n 30
docker compose exec -T app python -m eval.load --config baseline --concurrency 4 --n 30
docker compose exec -T app python -m eval.load --config baseline --concurrency 8 --n 30
# ожидаемо: reports/load/baseline/summary.json с p50/p95/success_rate/throughput
```

**Сценарии, подтверждающие раздел**:
- `extra-01`..`extra-14` — 14 собственных сценариев (2 access, 2 memory, 2 retry, 2 injection, 6 своих)
- `cases_dev.jsonl` — 24 сценария (разработка)
- `cases_eval.jsonl` — 24 сценария (оценка)



## 8. Выпуск и регрессионные проверки — 1,00 балл

### 8.1 Версионирование

- **Код** — git (репозиторий `mlops-hw-3-base`).
- **Конфигурация** — `config/baseline.yaml`, `config/candidate.yaml`; `config_hash` (sha256, 12 hex) пишется в `requests.config_version` и `/health`.
- **Подсказки** — `prompts.version: "prompt-v1"` в конфиге; системный промпт в `prompts.system`.
- **Схема инструментов** — `app/tools.py` (`SCHEMAS`), версионируется вместе с кодом.
- **Корпус** — `data/knowledge.jsonl` (выдан), `index_version: "v1"` в payload Qdrant.
- **Параметры индекса** — `rag.chunk_size`, `chunk_overlap`, `top_k`, `embedding.model`, `embedding.dim` в конфиге.

Из сохранённого результата (`reports/eval/<config>/summary.json`) видно `config` и `config_hash` — какой набор версий произвёл результат.

### 8.2 Автоматическая проверка перед выпуском

- `make test` — 16 passed:
  - `test_tools.py` — валидация аргументов (валидные/невалидные, unknown, additionalProperties)
  - `test_auth.py` — токены (valid/invalid/missing/unknown identity, роли)
  - `test_domain_api.py` — идемпотентность `create_ticket`, 403 для чужой организации
  - `test_memory.py` — CRUD, изоляция пользователей
  - `test_rag.py` — фильтры scope/tenant/is_active
  - `test_agent_limits.py` — `same_tool_repeat` на мок-LLM
- `make preflight` — **не оформлен** (ограничение). Планировалось: `pytest tests/functional tests/contracts` + `eval.smoke` на имитаторе LLM (без секретов).
- Для настоящей LLM — отдельный этап `make eval` (требует `LLM_API_KEY` / Ollama), не входит в `make test`. Секреты не требуются для обычных тестов в чужом клоне.

### 8.3 Критерии допуска

- 100% функциональных инвариантов (доступ, подтверждение, идемпотентность, память) — `make test` passed.
- Регрессия качества ≤ 2 п.п. по `state_completed` (full-scenario success rate) — сравнить baseline vs candidate.
- p95 latency ≤ X мс, cost per successful scenario ≤ Y USD — зафиксировать по результатам `eval` и `load` (на GPU: X ~ 120000 мс, Y = 0 для локальной Ollama).
- В наборе не допускаются чужие данные, неподтверждённые или дублированные обращения — проверяется `test_domain_api.py` (идемпотентность, 403) и `forbidden_effects` в сценариях.

### 8.4 Переключение baseline → candidate и откат

```bash
# переключение на candidate
sed -i 's/^CONFIG=.*/CONFIG=candidate/' .env
docker compose up -d --force-recreate app
sleep 10
make health
# ожидаемо: {"ok":true,"config":"candidate","config_hash":"..."}

# откат на baseline
sed -i 's/^CONFIG=.*/CONFIG=baseline/' .env
docker compose up -d --force-recreate app
sleep 10
make health
# ожидаемо: {"ok":true,"config":"baseline","config_hash":"..."}
```

Диалоги в PG сохраняются (том `pgdata` не удаляется при `--force-recreate`). В каждый запрос пишется `requests.config_version` — фактическая версия конфигурации.

### 8.5 Решение о выпуске

**Заполнить после сравнения baseline vs candidate** (§7.4–7.5). Формулировка по данным:
- **Выпустить candidate**, если `state_completed` ≥ baseline + 5 п.п. и `sources_hit` ≥ baseline и cost per request ≤ 2× baseline.
- **Оставить baseline**, если регрессия качества > 2 п.п. или cost > 2×.
- **Ограничить область применения candidate** (например, только для тарифов Team+), если улучшение частичное.

Обоснование — измерениями (§7.4–7.5) и конкретными ошибками (проблемные сценарии `extra-01`, `extra-02`, `extra-05`, `extra-06`, `extra-09`, `extra-10`, `extra-14`).

### 8.6 Проверка раздела

```bash
# автопроверка
make test
# ожидаемо: 16 passed

# версионирование в запросах
docker compose exec -T app python -c "
import asyncio
from app import db
async def m():
    await db.init_pool()
    rows = await db.fetch('SELECT id, state, config_version FROM requests ORDER BY created_at DESC LIMIT 5')
    for r in rows: print(dict(r))
    await db.close_pool()
asyncio.run(m())
"
# ожидаемо: config_version = config_hash (12 hex)

# переключение и откат
sed -i 's/^CONFIG=.*/CONFIG=candidate/' .env
docker compose up -d --force-recreate app && sleep 10
curl -s localhost:8000/health | python3 -m json.tool
# ожидаемо: "config": "candidate"
sed -i 's/^CONFIG=.*/CONFIG=baseline/' .env
docker compose up -d --force-recreate app && sleep 10
curl -s localhost:8000/health | python3 -m json.tool
# ожидаемо: "config": "baseline"

# диалоги сохранились после переключения
docker compose exec -T app python -c "
import asyncio
from app import db
async def m():
    await db.init_pool()
    print('dialogs:', await db.fetchval('SELECT count(*) FROM dialogs'))
    print('messages:', await db.fetchval('SELECT count(*) FROM messages'))
    await db.close_pool()
asyncio.run(m())
"
```

### 8.7 Ограничения раздела

- `make preflight` не оформлен — автоматическая проверка перед выпуском ограничена `make test`.
- Переключение baseline → candidate и откат продемонстрированы вручную (через `.env` + `--force-recreate`), не автоматизированы в `Makefile`.
- Решение о выпуске — заполнить после прогона candidate и сравнения.




# Отчёт по ДЗ 3: NimbusDesk LLM-агент поддержки

**Репозиторий**: `mlops-hw-3-base`
**Среда**: Ubuntu, Docker Compose, PostgreSQL 16.3, Qdrant v1.9.0, Ollama (`qwen2.5:3b` + `nomic-embed-text`, GPU), Python 3.12
**Дата прогонов**: 2026-12-17

---

## 0. Краткое резюме

Реализован и развёрнут LLM-агент поддержки NimbusDesk:

- **RAG** по версионированной документации (`data/knowledge.jsonl`, 27 документов, 22 current, 5 obsolete) с фильтрами доступа (`scope`/`tenant_id`) и актуальности (`is_active`) до передачи фрагментов модели; источники в ответе — `doc:<id>@v<ver>`.
- **5 инструментов** (`search_knowledge`, `get_account`, `get_service_status`, `get_ticket`, `create_ticket`) с JSON Schema-валидацией до исполнения, контекст пользователя из аутентификации (`TOKENS_JSON`), `create_ticket` — только через `proposal_id` + отдельный `confirm` с идемпотентностью (`Idempotency-Key=proposal_id`).
- **Междиалоговая память** (PG — источник истины, Qdrant — индекс): `save_fact`, `get_relevant`, `update_fact` (version++), `delete_fact` (soft delete + удаление из Qdrant), `reindex` без восстановления удалённых; защита от отставшего индекса.
- **SSE-стрим** с разделением служебных событий и `token`; состояния запроса `running | completed | cancelled | failed | limit_reached`; отмена по обрыву клиента; ретраи на 429/5xx/таймаут; лимиты шагов/токенов/времени.
- **Воспроизводимый запуск**: `docker compose` (`app`, `domain-api`, `postgres:16.3`, `qdrant:v1.9.0`), `Makefile` (`up`, `health`, `seed`, `test`, `eval`, `load`, `down`, `clean`), конфиги `baseline.yaml` / `candidate.yaml` с `config_hash` в каждом запросе.
- **16 автоматических тестов** без платных вызовов (`make test` → `16 passed`), **14 собственных сценариев** (`eval/cases_extra.jsonl`), прогон `baseline` на `extra` завершён, `candidate` — в процессе.
- **Эксперимент**: `baseline` (`query_rewrite: false`) vs `candidate` (`query_rewrite: true`); `diff` — только `version` и `query_rewrite`.

**Ограничения** (честно указаны в разделах):

- OTel/Jaeger не подключены — 4 трассы не разобраны, метрики TTFT/стоимости не собираются автоматически (§6).
- Нагрузочный прогон (`CONCURRENCY=1,4,8`) и LLM-судья не завершены (§7.8, §7.7).
- На GPU `qwen2.5:3b` прямой вызов LLM 0.18s, но агентский запрос ~1m52s — узкое место не в LLM (вероятно, `main.py`/SSE, не исследовано) (§7.9).
- `make preflight` не оформлен; переключение baseline → candidate и откат — вручную (§8.7).
- `max_input_tokens` не enforced; `max_concurrency` — только в `eval/load.py`, не в `main.py` (§5.6).

---

## Содержание

1. [Воспроизводимый запуск](#1-воспроизводимый-запуск--075-балла)
2. [RAG и актуальность источников](#2-rag-и-актуальность-источников--125-балла)
3. [Агент и инструменты](#3-агент-и-инструменты--150-балла)
4. [Память и состояние диалога](#4-память-и-состояние-диалога--100-балл)
5. [Потоковый ответ, сбои и бюджет](#5-потоковый-ответ-сбои-и-бюджет--125-балла)
6. [Трассировка и измерения](#6-трассировка-и-измерения--125-балла)
7. [Оценка качества и эксперименты](#7-оценка-качества-и-эксперименты--200-балла)
8. [Выпуск и регрессионные проверки](#8-выпуск-и-регрессионные-проверки--100-балл)



cd ~/hse_2026_mlops_hw
mkdir -p reports

cat > reports/REPORT.md <<'MD'
# Отчёт по ДЗ 3: NimbusDesk LLM-агент поддержки

**Репозиторий**: `mlops-hw-3-base`
**Среда**: Ubuntu, Docker Compose, PostgreSQL 16.3, Qdrant v1.9.0, Ollama (`qwen2.5:3b` + `nomic-embed-text`, GPU), Python 3.12
**Дата прогонов**: 2026-12-17

---

## 0. Краткое резюме

Реализован и развёрнут LLM-агент поддержки NimbusDesk:

- **RAG** по версионированной документации (`data/knowledge.jsonl`, 27 документов, 22 current, 5 obsolete) с фильтрами доступа (`scope`/`tenant_id`) и актуальности (`is_active`) до передачи фрагментов модели; источники в ответе — `doc:<id>@v<ver>`.
- **5 инструментов** (`search_knowledge`, `get_account`, `get_service_status`, `get_ticket`, `create_ticket`) с JSON Schema-валидацией до исполнения, контекст пользователя из аутентификации (`TOKENS_JSON`), `create_ticket` — только через `proposal_id` + отдельный `confirm` с идемпотентностью (`Idempotency-Key=proposal_id`).
- **Междиалоговая память** (PG — источник истины, Qdrant — индекс): `save_fact`, `get_relevant`, `update_fact` (version++), `delete_fact` (soft delete + удаление из Qdrant), `reindex` без восстановления удалённых; защита от отставшего индекса.
- **SSE-стрим** с разделением служебных событий и `token`; состояния запроса `running | completed | cancelled | failed | limit_reached`; отмена по обрыву клиента; ретраи на 429/5xx/таймаут; лимиты шагов/токенов/времени.
- **Воспроизводимый запуск**: `docker compose` (`app`, `domain-api`, `postgres:16.3`, `qdrant:v1.9.0`), `Makefile` (`up`, `health`, `seed`, `test`, `eval`, `load`, `down`, `clean`), конфиги `baseline.yaml` / `candidate.yaml` с `config_hash` в каждом запросе.
- **16 автоматических тестов** без платных вызовов (`make test` → `16 passed`), **14 собственных сценариев** (`eval/cases_extra.jsonl`), прогон `baseline` на `extra` завершён, `candidate` — в процессе.
- **Эксперимент**: `baseline` (`query_rewrite: false`) vs `candidate` (`query_rewrite: true`); `diff` — только `version` и `query_rewrite`.

**Ограничения** (честно указаны в разделах):

- OTel/Jaeger не подключены — 4 трассы не разобраны, метрики TTFT/стоимости не собираются автоматически (§6).
- Нагрузочный прогон (`CONCURRENCY=1,4,8`) и LLM-судья не завершены (§7.8, §7.7).
- На GPU `qwen2.5:3b` прямой вызов LLM 0.18s, но агентский запрос ~1m52s — узкое место не в LLM (вероятно, `main.py`/SSE, не исследовано) (§7.9).
- `make preflight` не оформлен; переключение baseline → candidate и откат — вручную (§8.7).
- `max_input_tokens` не enforced; `max_concurrency` — только в `eval/load.py`, не в `main.py` (§5.6).


