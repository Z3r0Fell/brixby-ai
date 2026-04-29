from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    brixby_data: str = "~/.local/share/brixby"
    ollama_host: str = "http://localhost:11434"
    ollama_model: str = "llama3.2:3b"
    wake_word: str = "brixby"
    eero_email: str = ""
    telegram_token: str = ""
    telegram_chat_id: str = ""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def data_dir(self) -> Path:
        return Path(self.brixby_data).expanduser()

    @property
    def memory_file(self) -> Path:
        return self.data_dir / "memory.json"


settings = Settings()
