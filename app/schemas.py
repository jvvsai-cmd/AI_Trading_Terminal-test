from datetime import datetime
from enum import Enum
from pydantic import BaseModel, ConfigDict, Field, field_validator


class Segment(str, Enum):
    CASH = "NSE_CASH"
    INDEX_OPTION = "NSE_INDEX_OPTION"


class SignalAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"
    NO_TRADE = "NO_TRADE"


FORBIDDEN_AI_FIELDS = frozenset({
    "quantity",
    "qty",
    "lot_count",
    "lots",
    "leverage",
    "stop_distance",
    "stop_price",
    "target_price",
    "order_type",
    "broker_params",
    "broker_order_id",
    "margin",
    "capital_allocation",
})


class ProposedSignal(BaseModel):
    symbol: str
    segment: Segment
    action: SignalAction
    strategy: str = Field(min_length=1, max_length=64)
    timeframe: str = "5m"
    rationale: str = Field(max_length=1000)
    source_timestamp: datetime
    confidence: float | None = Field(default=None, ge=0, le=1)
    invalidation_condition: str | None = Field(default=None, max_length=500)
    expiry: datetime | None = None
    underlying: str | None = None
    strike: float | None = Field(default=None, gt=0)
    option_type: str | None = None  # CE / PE
    idempotency_key: str | None = Field(default=None, max_length=64)

    @field_validator("symbol")
    @classmethod
    def normalize_symbol(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("option_type")
    @classmethod
    def normalize_option_type(cls, value: str | None) -> str | None:
        if value is None:
            return None
        val = value.strip().upper()
        if val not in ("CE", "PE"):
            raise ValueError("option_type must be CE or PE")
        return val


class AIProposalPayload(BaseModel):
    """Strict schema enforced on AI outputs. Forbids any sizing or execution fields."""

    model_config = ConfigDict(extra="forbid")

    action: SignalAction
    symbol: str = Field(min_length=1, max_length=64)
    segment: Segment
    strategy: str = Field(min_length=1, max_length=64)
    rationale: str = Field(min_length=1, max_length=1000)
    invalidation_condition: str = Field(min_length=1, max_length=500)
    source_timestamp: datetime
    expiry: datetime | None = None
    underlying: str | None = None
    strike: float | None = Field(default=None, gt=0)
    option_type: str | None = None
    timeframe: str = "5m"
    confidence: float | None = Field(default=None, ge=0, le=1)

    @field_validator("symbol")
    @classmethod
    def normalize_symbol(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("option_type")
    @classmethod
    def normalize_option_type(cls, value: str | None) -> str | None:
        if value is None:
            return None
        val = value.strip().upper()
        if val not in ("CE", "PE"):
            raise ValueError("option_type must be CE or PE")
        return val


class RiskCheckItem(BaseModel):
    rule: str
    passed: bool
    detail: str


class RiskRequest(BaseModel):
    signal: ProposedSignal
    reference_price: float = Field(gt=0)
    stop_price: float = Field(gt=0)
    available_capital: float = Field(gt=0)
    instrument_lot_size: int = Field(default=1, ge=1)
    tick_size: float = Field(default=0.05, gt=0)
    is_allowlisted: bool = False
    data_is_fresh: bool = False
    market_is_open: bool = False
    kill_switch_active: bool = False
    is_closing_position: bool = False
    option_type: str | None = None
    expiry: datetime | None = None
    signal_id: int | None = None
    idempotency_key: str | None = Field(default=None, max_length=64)


class RiskDecision(BaseModel):
    approved: bool
    reason: str
    quantity: int = 0
    estimated_risk: float = 0.0
    risk_budget: float = 0.0
    exposure_after: float = 0.0
    adjusted_stop_price: float | None = None
    checks: list[RiskCheckItem] = Field(default_factory=list)


class AIEvaluateRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=64)
    timeframe: str = "5m"
    provider_override: str | None = None  # optional: "none" | "mock"


class KillSwitchRequest(BaseModel):
    active: bool
    reason: str = Field(min_length=1, max_length=500)


class ClosePositionRequest(BaseModel):
    reason: str = Field(default="MANUAL_PAPER_SQUARE_OFF", max_length=256)
    exit_price: float | None = Field(default=None, gt=0)


class PaperOrderRequest(BaseModel):
    """Convenient request body to place a paper order directly from market context or full RiskRequest."""

    symbol: str
    side: SignalAction | None = None
    strategy: str = "VWAP_BREAKOUT"
    rationale: str = "Manual paper simulation order"
    reference_price: float | None = Field(default=None, gt=0)
    stop_price: float | None = Field(default=None, gt=0)
    signal_id: int | None = None
    idempotency_key: str | None = Field(default=None, max_length=64)
