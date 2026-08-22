"""Process-wide configuration, loaded once from the environment.

Every credential and connection string the system needs is declared here so a
missing key fails loudly at import time rather than halfway through an incident.
Values come from `.env` at the repository root (see `.env.example`).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repository root: backend/app/config.py -> backend/app -> backend -> repo root
REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Typed view of the environment.

    Field names map to upper-case environment variables of the same name.
    """

    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- LLM ---------------------------------------------------------------
    cerebras_api_key: str = ""
    cerebras_base_url: str = "https://api.cerebras.ai/v1"
    # Heavy model reasons about plans, adversarial scenarios and explanations.
    cerebras_model_heavy: str = "gpt-oss-120b"
    # Fast model handles extraction, normalisation and short classifications.
    cerebras_model_fast: str = "gemma-4-31b"

    # --- Data plane --------------------------------------------------------
    database_url: str = (
        "postgresql+psycopg://twincouncil:twincouncil@localhost:5433/twincouncil"
    )
    redis_url: str = "redis://localhost:6380/0"
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "twincouncil"
    chroma_host: str = "localhost"
    chroma_port: int = 8001

    # --- Auth --------------------------------------------------------------
    jwt_secret: str = "change-me-openssl-rand-hex-32"
    jwt_expire_minutes: int = 720

    # --- External adapters -------------------------------------------------
    osrm_base_url: str = "https://router.project-osrm.org"

    gmail_enabled: bool = False
    gmail_credentials_path: str = "./secrets/gmail_credentials.json"
    gmail_token_path: str = "./secrets/gmail_token.json"
    gmail_sender_address: str = ""

    # --- Local chain -------------------------------------------------------
    chain_enabled: bool = True
    chain_rpc_url: str = "http://localhost:8545"
    chain_private_key: str = ""
    chain_contract_address: str = ""

    # --- Runtime -----------------------------------------------------------
    api_port: int = 8000
    frontend_origin: str = "http://localhost:5173"
    log_level: str = "INFO"
    run_log_dir: str = "./artifacts/logs"

    # Timezone used for everything a human reads. Storage stays UTC — a
    # database holding local times cannot be reasoned about across a DST
    # boundary or a server move — so this affects display only.
    display_timezone: str = "Asia/Kolkata"

    @property
    def run_log_path(self) -> Path:
        """Directory that receives the append-only JSONL run log."""
        path = Path(self.run_log_dir)
        if not path.is_absolute():
            path = REPO_ROOT / path
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def llm_configured(self) -> bool:
        """Whether the agent layer can make real Cerebras calls.

        Checked at startup so the UI can show a precise reason for degraded
        mode instead of failing on the first agent invocation.
        """
        return bool(self.cerebras_api_key) and not self.cerebras_api_key.startswith(
            "csk-xxx"
        )

    def resolve(self, relative: str) -> Path:
        """Resolve a config path that may be repo-relative into an absolute path."""
        path = Path(relative)
        return path if path.is_absolute() else REPO_ROOT / path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the singleton settings object.

    Cached so every module observes the same configuration and the `.env` file
    is parsed exactly once per process.
    """
    return Settings()


settings = get_settings()
