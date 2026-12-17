import asyncio
from app.config import config
from app import llm_client

async def main():
    cfg = config()
    try:
        vecs = await llm_client.embed(cfg["embedding"]["model"], ["ping"])
        ok = len(vecs) == 1 and len(vecs[0]) == int(cfg["embedding"]["dim"])
        print({"ok": ok, "model": cfg["llm"]["model"],
               "base_url": cfg["llm"]["base_url"],
               "embed_dim": len(vecs[0]) if vecs else 0})
    except Exception as e:
        print({"ok": False, "error": f"{e.__class__.__name__}: {e}"})

if __name__ == "__main__":
    asyncio.run(main())
