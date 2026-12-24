"""Pluggable broker adapter registry (paper & read-only data adapters only).

Live trading adapters remain hard-locked until Milestone 7 compliance sign-off.
"""

from sqlalchemy.orm import Session
from app.brokers.kotak_neo_data import KotakNeoMarketDataAdapter
from app.brokers.motilal_oswal_data import MotilalOswalMarketDataAdapter
from app.brokers.paper_broker import PaperBrokerAdapter
from app.config import settings

SUPPORTED_BROKER_PROVIDERS = (
    "paper_sim",
    "kotak_neo_readonly",
    "motilal_oswal_readonly",
    "none",
)


def get_broker_adapter(db: Session | None = None, provider_override: str | None = None):
    provider = (provider_override or settings.broker_provider or "paper_sim").strip().lower()
    if provider == "kotak_neo_readonly":
        return KotakNeoMarketDataAdapter(
            consumer_key=settings.neo_consumer_key,
            environment=settings.neo_environment,
        )
    if provider == "motilal_oswal_readonly":
        return MotilalOswalMarketDataAdapter(
            api_key=settings.mofsl_api_key,
            access_token=settings.mofsl_access_token,
            client_code=settings.mofsl_client_code,
            base_url=settings.mofsl_base_url,
        )
    if provider == "none":
        return None
    if db is None:
        raise ValueError("Database session is required for PaperBrokerAdapter.")
    return PaperBrokerAdapter(db)
