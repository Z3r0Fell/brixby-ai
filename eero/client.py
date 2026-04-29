import httpx
from core.memory import load

class Eero:
    def __init__(self):
        cfg = load()
        self.base = cfg.get("eero_base", "http://localhost:9000")

    async def block(self, device):
        async with httpx.AsyncClient() as c:
            await c.post(f"{self.base}/block", json={"device": device})

    async def allow(self, device):
        async with httpx.AsyncClient() as c:
            await c.post(f"{self.base}/allow", json={"device": device})
