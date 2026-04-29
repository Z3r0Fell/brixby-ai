import httpx
import asyncio
from typing import List, Dict, Any, Optional
from core.config import settings
import json

class OllamaClient:
    def __init__(self):
        # Read from memory first (set via /admin/setup), fall back to env/settings
        from core.memory import load as _load
        mem = _load()
        self.base = (mem.get("ollama_url") or settings.ollama_host).rstrip("/")
        self.model = mem.get("ollama_model") or settings.ollama_model
        self.client = httpx.AsyncClient(timeout=120.0)

    async def is_healthy(self) -> bool:
        try:
            r = await self.client.get(f"{self.base}/api/tags", timeout=5.0)
            return r.status_code == 200
        except:
            return False

    async def list_models(self) -> List[str]:
        try:
            r = await self.client.get(f"{self.base}/api/tags")
            if r.status_code == 200:
                return [m["name"] for m in r.json().get("models", [])]
        except:
            pass
        return []

    async def pull_model(self, model: str = None) -> bool:
        model = model or self.model
        try:
            print(f"Pulling {model} ... (this can take 5-30 min first time)")
            async with httpx.AsyncClient(timeout=None) as c:
                async with c.stream("POST", f"{self.base}/api/pull", json={"name": model, "stream": True}) as resp:
                    async for line in resp.aiter_lines():
                        if line:
                            data = json.loads(line)
                            if "status" in data:
                                print(f"  {data['status']}")
            return True
        except Exception as e:
            print(f"Pull failed: {e}")
            return False

    async def chat(self, messages: List[Dict[str, str]], system: str = None) -> str:
        if system:
            messages = [{"role": "system", "content": system}] + messages
        
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": 0.7, "num_predict": 512}
        }
        try:
            r = await self.client.post(f"{self.base}/api/chat", json=payload)
            if r.status_code == 200:
                return r.json()["message"]["content"]
            return f"Error: {r.text}"
        except Exception as e:
            return f"Ollama error: {str(e)}"

    async def generate(self, prompt: str) -> str:
        payload = {"model": self.model, "prompt": prompt, "stream": False}
        try:
            r = await self.client.post(f"{self.base}/api/generate", json=payload)
            return r.json().get("response", "No response")
        except Exception as e:
            return f"Error: {e}"

_ollama: Optional[OllamaClient] = None

def get_ollama() -> OllamaClient:
    global _ollama
    if _ollama is None:
        _ollama = OllamaClient()
    return _ollama

def reset_ollama():
    """Invalidate the singleton so next get_ollama() re-reads config from memory."""
    global _ollama
    _ollama = None
