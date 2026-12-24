from pydantic_settings import BaseSettings, SettingsConfigDict

# Deliberately hard-coded: NEVER enable live trading via environment variables.
LIVE_TRADING_ENABLED: bool = False


class Settings(BaseSettings):
    app_env: str = "development"
    database_url: str = "sqlite:///./trading_terminal.db"

    # AI provider: "none" (always NO_TRADE), "mock" (deterministic paper evaluator),
    # or "http" (OpenAI-compatible JSON endpoint with strict timeout & fallback).
    ai_provider: str = "mock"
    ai_api_key: str | None = None
    ai_model: str | None = None
    ai_base_url: str | None = None
    ai_timeout_seconds: float = 8.0

    # Broker provider: "none" or "paper_sim" (live broker remains hard-locked).
    broker_provider: str = "paper_sim"

    # Paper trading simulation parameters.
    default_paper_capital: float = 300000.0
    stale_data_seconds: int = 360
    ignore_market_hours_in_paper: bool = True

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
