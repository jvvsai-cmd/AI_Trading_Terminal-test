from datetime import datetime, timezone
from enum import Enum
from sqlalchemy.orm import Session
from app.models import PaperOrder, SystemEvent


class OrderStatus(str, Enum):
    PENDING = "PENDING"
    OPEN = "OPEN"
    PARTIAL = "PARTIAL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


ALLOWED_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PENDING: frozenset({OrderStatus.OPEN, OrderStatus.FILLED, OrderStatus.REJECTED, OrderStatus.CANCELLED}),
    OrderStatus.OPEN: frozenset({OrderStatus.PARTIAL, OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED}),
    OrderStatus.PARTIAL: frozenset({OrderStatus.PARTIAL, OrderStatus.FILLED, OrderStatus.CANCELLED}),
    OrderStatus.FILLED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
    OrderStatus.REJECTED: frozenset(),
}

TERMINAL_STATUSES = frozenset({OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED})


class OrderTransitionError(ValueError):
    """Raised when an invalid order state transition is attempted."""


def can_transition(current: str | OrderStatus, target: str | OrderStatus) -> bool:
    cur = OrderStatus(current)
    tgt = OrderStatus(target)
    return tgt in ALLOWED_TRANSITIONS[cur]


def transition_order(
    db: Session,
    order: PaperOrder,
    target: OrderStatus,
    reason: str = "",
    record_event: bool = True,
) -> PaperOrder:
    """Validate and apply an order status transition, appending an audit event."""
    cur_raw = order.status
    # Map legacy SIMULATED rows transparently if encountered
    if cur_raw == "SIMULATED":
        cur = OrderStatus.FILLED
    else:
        cur = OrderStatus(cur_raw)

    if cur == target:
        return order

    if target not in ALLOWED_TRANSITIONS[cur]:
        raise OrderTransitionError(
            f"Invalid order transition for {order.client_order_id}: {cur.value} -> {target.value}"
        )

    order.status = target.value
    order.updated_at = datetime.now(timezone.utc)
    if record_event:
        db.add(
            SystemEvent(
                severity="WARNING" if target == OrderStatus.REJECTED else "INFO",
                component="order_state_machine",
                event_type=f"ORDER_{target.value}",
                message=(
                    f"Order {order.client_order_id} ({order.symbol} {order.side} {order.quantity}): "
                    f"{cur.value} -> {target.value}"
                    + (f" | {reason}" if reason else "")
                ),
                metadata_json={
                    "client_order_id": order.client_order_id,
                    "from_status": cur.value,
                    "to_status": target.value,
                    "reason": reason,
                },
            )
        )
    return order
