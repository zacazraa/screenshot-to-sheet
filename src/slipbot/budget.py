from __future__ import annotations

import uuid
from dataclasses import dataclass

from .database import Database


@dataclass(frozen=True)
class ModelRate:
    input_per_million_usd: float
    output_per_million_usd: float


MODEL_RATES: dict[str, ModelRate] = {
    "gpt-5.4-nano": ModelRate(0.20, 1.25),
    "gpt-5.6-luna": ModelRate(0.20, 1.20),
    "gpt-5.6-sol": ModelRate(5.00, 30.00),
}


class BudgetExceeded(RuntimeError):
    pass


class BudgetManager:
    def __init__(self, database: Database, monthly_limit_cents: int) -> None:
        self.database = database
        self.limit_micros = monthly_limit_cents * 10_000

    def estimate_micros(self, model: str, image_count: int, max_output_tokens: int) -> int:
        rate = MODEL_RATES.get(model, ModelRate(1.00, 6.00))
        estimated_input = 3_000 * image_count + 8_000
        return self.calculate_micros(model, estimated_input, max_output_tokens, rate=rate)

    def assert_available(self, estimated_micros: int) -> None:
        if self.database.monthly_cost_micros() + estimated_micros > self.limit_micros:
            raise BudgetExceeded("Monthly AI budget would be exceeded; batch remains queued.")

    def reserve(self, batch_id: str, estimated_micros: int) -> str:
        reservation_id = f"AI-{uuid.uuid4().hex}"
        if not self.database.reserve_ai_budget(
            reservation_id, batch_id, estimated_micros, self.limit_micros
        ):
            raise BudgetExceeded("Monthly AI budget would be exceeded; batch remains queued.")
        return reservation_id

    def cancel(self, reservation_id: str) -> None:
        self.database.release_ai_reservation(reservation_id)

    def abandon(self, reservation_id: str, batch_id: str, model: str, estimated: int) -> None:
        """Conservatively charge an unknown dispatched request, atomically."""
        self.database.settle_ai_reservation(reservation_id, batch_id, model, 0, 0, estimated)

    def record(
        self,
        batch_id: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        reservation_id: str | None = None,
    ) -> int:
        cost = self.calculate_micros(model, input_tokens, output_tokens)
        if reservation_id:
            self.database.settle_ai_reservation(
                reservation_id, batch_id, model, input_tokens, output_tokens, cost
            )
        else:
            self.database.record_usage(batch_id, model, input_tokens, output_tokens, cost)
        return cost

    @staticmethod
    def calculate_micros(
        model: str,
        input_tokens: int,
        output_tokens: int,
        *,
        rate: ModelRate | None = None,
    ) -> int:
        selected = rate or MODEL_RATES.get(model, ModelRate(1.00, 6.00))
        usd = (
            input_tokens / 1_000_000 * selected.input_per_million_usd
            + output_tokens / 1_000_000 * selected.output_per_million_usd
        )
        return round(usd * 1_000_000)
