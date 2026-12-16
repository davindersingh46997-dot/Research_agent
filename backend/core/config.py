import os
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from dotenv import dotenv_values
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openrouter_api_key: SecretStr | None = Field(
        default=None, validation_alias="OPENROUTER_API_KEY"
    )
    openrouter_model: str | None = Field(
        default=None, validation_alias="OPENROUTER_MODEL"
    )
    tavily_api_key: SecretStr | None = Field(
        default=None, validation_alias="TAVILY_API_KEY"
    )
    langfuse_public_key: SecretStr | None = Field(
        default=None, validation_alias="LANGFUSE_PUBLIC_KEY"
    )
    langfuse_secret_key: SecretStr | None = Field(
        default=None, validation_alias="LANGFUSE_SECRET_KEY"
    )
    langfuse_base_url: str | None = Field(
        default=None, validation_alias="LANGFUSE_BASE_URL"
    )
    langfuse_capture_content: bool = Field(
        default=True, validation_alias="LANGFUSE_CAPTURE_CONTENT"
    )
    database_url: SecretStr | None = Field(
        default=None, validation_alias="DATABASE_URL"
    )
    rag_storage_root: str = Field(
        default=".cache/rag",
        validation_alias="RAG_STORAGE_ROOT",
    )
    rag_text_batch_size: int = Field(
        default=16,
        ge=1,
        le=128,
        validation_alias="RAG_TEXT_BATCH_SIZE",
    )
    rag_image_batch_size: int = Field(
        default=4,
        ge=1,
        le=32,
        validation_alias="RAG_IMAGE_BATCH_SIZE",
    )
    rag_text_target_words: int = Field(
        default=400,
        ge=100,
        le=1000,
        validation_alias="RAG_TEXT_TARGET_WORDS",
    )
    rag_text_overlap_words: int = Field(
        default=60,
        ge=0,
        le=200,
        validation_alias="RAG_TEXT_OVERLAP_WORDS",
    )
    rag_tesseract_cmd: str | None = Field(
        default=None,
        validation_alias="RAG_TESSERACT_CMD",
    )

    @field_validator("database_url", mode="before")
    @classmethod
    def resolve_database_url(cls, value: object) -> object:
        if value is None:
            return None

        raw_url = (
            value.get_secret_value() if isinstance(value, SecretStr) else str(value)
        )
        placeholders = re.findall(r"\{([A-Z][A-Z0-9_]*)\}", raw_url)
        if not placeholders:
            return value

        variables = dotenv_values(_ENV_FILE)
        variables.update(os.environ)
        missing = sorted(
            name for name in set(placeholders) if not variables.get(name)
        )
        if missing:
            raise ValueError(
                "DATABASE_URL contains unresolved placeholders: "
                + ", ".join(missing)
            )

        def substitute(match: re.Match[str]) -> str:
            name = match.group(1)
            replacement = str(variables[name])
            if name.endswith(("_USER", "_PASSWORD", "_NAME")):
                return quote(replacement, safe="")
            if name.endswith("_PORT") and not replacement.isdigit():
                raise ValueError(f"{name} must contain a numeric port.")
            return replacement

        return re.sub(r"\{([A-Z][A-Z0-9_]*)\}", substitute, raw_url)


@lru_cache
def get_settings() -> Settings:
    return Settings()

