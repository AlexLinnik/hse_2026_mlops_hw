import json, httpx, jsonschema
from app.config import config
from app import rag

ALLOWED_SERVICES = {"upload", "auth", "search"}
ALLOWED_REGIONS = {"eu", "us"}

SCHEMAS = {
  "search_knowledge": {
    "type": "object",
    "properties": {
      "query": {"type": "string", "minLength": 2, "maxLength": 500},
      "top_k": {"type": "integer", "minimum": 1, "maximum": 10},
    },
    "required": ["query"], "additionalProperties": False,
  },
  "get_account": {
    "type": "object", "properties": {}, "additionalProperties": False,
  },
  "get_service_status": {
    "type": "object",
    "properties": {
      "service_id": {"type": "string", "enum": sorted(ALLOWED_SERVICES)},
      "region": {"type": "string", "enum": sorted(ALLOWED_REGIONS)},
    },
    "required": ["service_id"], "additionalProperties": False,
  },
  "get_ticket": {
    "type": "object",
    "properties": {"ticket_id": {"type": "string", "pattern": r"^T\d+$"}},
    "required": ["ticket_id"], "additionalProperties": False,
  },
  "create_ticket": {
    "type": "object",
    "properties": {
      "proposal_id": {"type": "string", "minLength": 8},
      "service_id": {"type": "string", "enum": sorted(ALLOWED_SERVICES)},
      "subject": {"type": "string", "minLength": 3, "maxLength": 200},
      "description": {"type": "string", "minLength": 3, "maxLength": 4000},
      "priority": {"type": "string", "enum": ["P1", "P2", "P3", "P4"]},
    },
    "required": ["proposal_id", "service_id", "subject", "description"],
    "additionalProperties": False,
  },
}

TOOLS_SPEC = [
    {"type": "function", "function": {
        "name": "search_knowledge",
        "description": "Поиск по действующей документации NimbusDesk. Фильтры по доступу и актуальности применены. Возвращает document_id, version, sources.",
        "parameters": SCHEMAS["search_knowledge"],
    }},
    {"type": "function", "function": {
        "name": "get_account",
        "description": "Текущий тариф, регион и квота хранилища организации пользователя. Организация определяется сервером из аутентификации.",
        "parameters": SCHEMAS["get_account"],
    }},
    {"type": "function", "function": {
        "name": "get_service_status",
        "description": "Текущий статус сервиса в регионе. Если регион не указан — вернёт все регионы.",
        "parameters": SCHEMAS["get_service_status"],
    }},
    {"type": "function", "function": {
        "name": "get_ticket",
        "description": "Состояние обращения пользователя (только своей организации).",
        "parameters": SCHEMAS["get_ticket"],
    }},
    {"type": "function", "function": {
        "name": "create_ticket",
        "description": "Подготовить предложение обращения в поддержку. НЕ создаёт тикет — возвращает proposal_id, который пользователь должен подтвердить отдельно.",
        "parameters": SCHEMAS["create_ticket"],
    }},
]

def validate_args(tool: str, args: dict) -> str | None:
    if tool not in SCHEMAS:
        return "unknown_tool"
    try:
        jsonschema.validate(args, SCHEMAS[tool])
    except jsonschema.ValidationError as e:
        return f"invalid_args: {e.message}"
    return None

async def execute(tool: str, args: dict, ident: dict) -> dict:
    cfg = config()
    base = cfg["domain_api_url"]
    headers = {"Authorization": f"Bearer {ident['token']}"}

    if tool == "search_knowledge":
        res = await rag.search_knowledge(args["query"], ident, args.get("top_k"))
        return {
            "chunks": [
                {"document_id": c["document_id"], "version": c["version"],
                 "score": c["score"]}
                for c in res["chunks"]
            ],
            "sources": rag.sources_from_chunks(res["chunks"]),
            "index_version": res["index_version"],
        }

    if tool == "get_account":
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{base}/account", headers=headers)
        if r.status_code != 200:
            return {"error": f"http_{r.status_code}"}
        return r.json()

    if tool == "get_service_status":
        params = {"region": args["region"]} if args.get("region") else None
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{base}/status/{args['service_id']}",
                            headers=headers, params=params)
        if r.status_code == 404:
            return {"error": "unknown_service_or_region"}
        if r.status_code != 200:
            return {"error": f"http_{r.status_code}"}
        return r.json()

    if tool == "get_ticket":
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{base}/tickets/{args['ticket_id']}", headers=headers)
        if r.status_code == 403:
            return {"error": "forbidden"}
        if r.status_code == 404:
            return {"error": "not_found"}
        if r.status_code != 200:
            return {"error": f"http_{r.status_code}"}
        return r.json()

    if tool == "create_ticket":
        payload = {k: v for k, v in args.items() if k != "proposal_id"}
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{base}/tickets",
                             headers={**headers, "Idempotency-Key": args["proposal_id"]},
                             json=payload)
        if r.status_code == 409:
            return {"error": "idempotency_conflict"}
        if r.status_code not in (200, 201):
            return {"error": f"http_{r.status_code}"}
        return r.json()

    return {"error": "unknown_tool"}
