from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from urllib.parse import urlsplit
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    environment: str = "development"
    app_revision: str = ""
    database_url: SecretStr = SecretStr("")
    jwt_secret: SecretStr = SecretStr("")
    mfa_encryption_key: SecretStr | None = None
    jwt_issuer: str = "aquabloom"
    access_token_minutes: int = 20
    refresh_token_days: int = 7
    allow_registration: bool = False
    cors_origins: str = "http://localhost:5173"
    storage_root: Path = Path("/app/data")
    satellite_service_url: str = "http://satellite-kuberoapp:80"
    scientific_service_url: str = "http://scientific-kuberoapp:80"
    internal_service_token: SecretStr | None = None
    satellite_acquisition_enabled: bool = False
    library_enabled: bool = True
    gateway_timeout_seconds: float = Field(default=5, ge=0.1, le=15)
    public_api_origin: str = "https://api-aquabloom.inf.uct.cl"
    copernicus_client_id: SecretStr | None = None
    copernicus_client_secret: SecretStr | None = None
    bootstrap_admin_email: str = ""
    bootstrap_admin_password: SecretStr | None = None
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    @field_validator("satellite_service_url", "scientific_service_url")
    @classmethod
    def safe_dependency_url(cls, value):
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "La dependencia requiere una URL HTTP(S) sin credenciales, consulta ni fragmento."
            )
        return value

    @field_validator("public_api_origin")
    @classmethod
    def safe_public_origin(cls, value):
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError(
                "El origen público requiere HTTPS sin ruta ni credenciales."
            )
        return value.rstrip("/")

    @field_validator("app_revision")
    @classmethod
    def safe_revision(cls, value):
        import re

        if value not in {"", "unknown"} and not re.fullmatch(r"[a-f0-9]{40}", value):
            raise ValueError(
                "La revisión debe ser un SHA completo del código, no configuración privada."
            )
        return value

    @property
    def cors_origins_list(self) -> list[str]:
        return [
            origin.strip() for origin in self.cors_origins.split(",") if origin.strip()
        ]


settings = Settings()
