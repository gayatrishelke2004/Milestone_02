"""Loads versioned prompt templates from the prompts/ folder (YAML)."""
import os
from functools import lru_cache
from pathlib import Path

import yaml


def _default_dir() -> Path:
    """prompts/ next to the code (container: /app/prompts) or at the repo root (local runs)."""
    here = Path(__file__).resolve().parent
    candidates = [here / "prompts"] + [parent / "prompts" for parent in here.parents]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return here / "prompts"


PROMPTS_DIR = Path(os.getenv("PROMPTS_DIR") or _default_dir())


class PromptTemplate:
    def __init__(self, data: dict, path: Path):
        for key in ("name", "version", "system", "user"):
            if key not in data:
                raise ValueError(f"{path}: missing '{key}'")
        self.name = data["name"]
        self.version = int(data["version"])
        self.output_format = data.get("output_format", "text")
        self.system = data["system"].strip()
        self.user = data["user"]
        self.few_shot = data.get("few_shot", []) or []
        self.tools = data.get("tools")
        self.path = path

    @property
    def id(self) -> str:
        return f"{self.name}/v{self.version}"

    def messages(self, **values) -> list[dict]:
        msgs = [{"role": "system", "content": self.system}]
        for ex in self.few_shot:
            msgs.append({"role": "user", "content": ex["user"].strip()})
            msgs.append({"role": "assistant", "content": ex["assistant"].strip()})
        user = self.user
        for k, v in values.items():
            user = user.replace("{{" + k + "}}", str(v))
        msgs.append({"role": "user", "content": user.strip()})
        return msgs


@lru_cache(maxsize=32)
def load(name: str, version: int) -> PromptTemplate:
    path = PROMPTS_DIR / name / f"v{int(version)}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"Prompt template not found: {path}")
    with open(path, encoding="utf-8") as f:
        return PromptTemplate(yaml.safe_load(f), path)


def available() -> dict:
    out = {}
    if PROMPTS_DIR.is_dir():
        for d in sorted(p for p in PROMPTS_DIR.iterdir() if p.is_dir()):
            out[d.name] = sorted(int(f.stem[1:]) for f in d.glob("v*.yaml"))
    return out
