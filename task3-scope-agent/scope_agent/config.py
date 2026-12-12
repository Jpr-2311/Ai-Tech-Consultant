"""Settings from environment variables (and the shared .env one folder up)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ[k.strip()] = v.strip().strip('"').strip("'")   # values in .env win, like Tasks 1 and 2


ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT.parent / ".env")


def parse_models(spec: str) -> dict[str, str]:
    """'analyst=claude:claude-haiku-5-5,estimator=gemini:gemini-3.5-flash-lite' -> dict"""
    out: dict[str, str] = {}
    for part in filter(None, (p.strip() for p in spec.split(","))):
        agent, _, model = part.partition("=")
        out[agent.strip()] = model.strip()
    return out


@dataclass
class Settings:
    kb_url: str = field(default_factory=lambda: os.environ.get("KB_URL", "http://localhost:8000"))
    kb_api_key: str | None = field(default_factory=lambda: os.environ.get("KB_API_KEY"))
    provider: str = field(default_factory=lambda: os.environ.get("LLM_PROVIDER", "gemini"))
    gemini_model: str = field(default_factory=lambda: os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"))
    claude_model: str = field(default_factory=lambda: os.environ.get("CLAUDE_MODEL", "claude-haiku-5-5"))
    nvidia_model: str = field(default_factory=lambda: os.environ.get("NVIDIA_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b"))
    agent_models: dict[str, str] = field(default_factory=lambda: parse_models(os.environ.get("SCOPE_MODELS", "")))
    rate_usd: int = field(default_factory=lambda: int(os.environ.get("HOURLY_RATE_USD", "75")))
    contingency_pct: int = field(default_factory=lambda: int(os.environ.get("CONTINGENCY_PCT", "15")))
    pm_pct: int = field(default_factory=lambda: int(os.environ.get("PM_PCT", "10")))
    chunk_chars: int = field(default_factory=lambda: int(os.environ.get("CHUNK_CHARS", "6000")))
    db_path: str = field(default_factory=lambda: os.environ.get("SCOPE_DB", str(ROOT / "data" / "scope.sqlite3")))

    def model_for(self, agent: str) -> tuple[str, str]:
        spec = self.agent_models.get(agent) or self.agent_models.get("default")
        if spec:
            provider, _, model = spec.partition(":")
            return provider, model
        return self.provider, {"gemini": self.gemini_model, "nvidia": self.nvidia_model}.get(self.provider, self.claude_model)
