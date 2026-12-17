import os, yaml, hashlib, json
from functools import lru_cache
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("CONFIG_DIR", "/config"))
REQUIRED_SECTIONS = ("llm", "embedding", "rag", "limits", "prompts")

def _load_yaml(name: str) -> dict:
    path = CONFIG_DIR / f"{name}.yaml"
    if not path.exists():
        raise FileNotFoundError(
            f"config not found: {path} (set CONFIG_DIR or CONFIG_NAME)"
        )
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    if not isinstance(cfg, dict):
        raise ValueError(f"config {path} is not a mapping (got {type(cfg).__name__})")
    for sec in REQUIRED_SECTIONS:
        if not isinstance(cfg.get(sec), dict):
            raise ValueError(f"config {path}: section '{sec}' missing or empty")
    return cfg

@lru_cache(maxsize=4)
def get_config(name: str = "baseline") -> dict:
    cfg = _load_yaml(name)
    cfg["llm"]["base_url"] = os.environ["LLM_BASE_URL"]
    cfg["llm"]["model"] = os.environ.get("LLM_MODEL", cfg["llm"]["model"])
    cfg["llm"]["api_key"]  = os.environ["LLM_API_KEY"]
    cfg["qdrant_url"]      = os.environ.get("QDRANT_URL", "http://qdrant:6333")
    cfg["domain_api_url"]  = os.environ.get("DOMAIN_API_URL", "http://domain-api:8001")
    cfg["pg_url"]          = os.environ["PG_URL"]
    cfg["config_name"]     = name
    cfg["config_hash"]     = hashlib.sha256(
        json.dumps(cfg, sort_keys=True, default=str).encode()
    ).hexdigest()[:12]
    return cfg

# ленивый синглтон: не падаем при импорте, если env ещё не выставлены
_CONFIG = None
def config() -> dict:
    global _CONFIG
    if _CONFIG is None:
        _CONFIG = get_config(os.environ.get("CONFIG_NAME", "baseline"))
    return _CONFIG

