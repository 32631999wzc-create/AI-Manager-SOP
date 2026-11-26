"""Persist reservations before work; ambiguous calls consume their reservation."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from .store import ExecutionError


@dataclass(frozen=True)
class Budget:
    task_total_tokens: int = 48000
    node_context_tokens: int = 12000
    max_output_tokens: int = 6000
    max_llm_calls: int = 3
    max_steps: int = 20
    max_tool_calls: int = 16
    task_timeout_seconds: int = 300
    tool_timeout_seconds: int = 15
    memory_top_k: int = 8
    max_cost_usd: str | None = None
    price: dict | None = None

    def __post_init__(self):
        if any(type(value) is not int or value < 1 for key, value in vars(self).items() if key not in {"max_cost_usd", "price"}):
            raise ValueError("Budget values must be positive integers")
        try:
            if self.max_cost_usd is not None and (not Decimal(str(self.max_cost_usd)).is_finite() or Decimal(str(self.max_cost_usd)) <= 0):
                raise ValueError("Cost ceiling must be positive and finite")
            if self.price is not None:
                if not isinstance(self.price, dict) or not self.price.get("version") or any(
                        not Decimal(str(self.price[k])).is_finite() or Decimal(str(self.price[k])) < 0
                        for k in ("input_per_million", "output_per_million")):
                    raise ValueError("Versioned nonnegative finite pricing required")
        except (InvalidOperation, KeyError, TypeError) as exc:
            raise ValueError("Invalid cost ceiling or price configuration") from exc


def reserve(store, run_id, expected_revision, budget, input_tokens=0, output_tokens=0, llm=False, tool=False):
    if any(type(v) is not int or v < 0 for v in (input_tokens, output_tokens)):
        raise ValueError("Token counts must be nonnegative integers")
    state, _ = store.load(run_id)
    usage = state["budget_usage"]
    tokens = input_tokens + output_tokens
    if input_tokens > budget.node_context_tokens or output_tokens > budget.max_output_tokens:
        raise ExecutionError("BUDGET_BLOCKED", "Node token budget exceeded")
    next_usage = {**usage, "reserved_tokens": usage["reserved_tokens"] + tokens,
                  "llm_calls": usage["llm_calls"] + int(llm), "tool_calls": usage["tool_calls"] + int(tool),
                  "steps": usage["steps"] + 1}
    if budget.max_cost_usd is not None:
        if budget.price is None:
            raise ExecutionError("BUDGET_BLOCKED", "Cost ceiling requires configured versioned pricing")
        worst_rate = max(Decimal(str(budget.price[k])) for k in ("input_per_million", "output_per_million"))
        maximum = Decimal(next_usage["total_tokens"] + next_usage["reserved_tokens"]) * worst_rate / Decimal(1000000)
        if maximum > Decimal(budget.max_cost_usd):
            raise ExecutionError("BUDGET_BLOCKED", "Conservative cost ceiling exceeded")
    if (next_usage["total_tokens"] + next_usage["reserved_tokens"] > budget.task_total_tokens
            or next_usage["llm_calls"] > budget.max_llm_calls or next_usage["tool_calls"] > budget.max_tool_calls
            or next_usage["steps"] > budget.max_steps):
        raise ExecutionError("BUDGET_BLOCKED", "Task budget exhausted")
    return store.save(run_id, expected_revision, state["phase"], next_usage)


def settle(store, run_id, expected_revision, reserved, actual):
    state, _ = store.load(run_id)
    usage = state["budget_usage"]
    if type(actual) is not int or actual < 0 or not 0 <= reserved <= usage["reserved_tokens"]:
        raise ValueError("Invalid usage settlement")
    if actual > reserved:
        # Keep the overrun visible rather than silently claiming a hard guarantee.
        usage["total_tokens"] += actual
        usage["reserved_tokens"] -= reserved
        return store.save(run_id, expected_revision, "BUDGET_BLOCKED", usage)
    usage["total_tokens"] += actual
    usage["reserved_tokens"] -= reserved
    return store.save(run_id, expected_revision, state["phase"], usage)


def estimated_cost(input_tokens, output_tokens, price=None):
    if price is None:
        return {"status": "UNKNOWN", "amount": None}
    amount = (Decimal(input_tokens) * Decimal(str(price["input_per_million"]))
              + Decimal(output_tokens) * Decimal(str(price["output_per_million"]))) / Decimal(1000000)
    if amount < 0:
        raise ValueError("Prices must be nonnegative")
    return {"status": "ESTIMATED", "amount": str(amount), "currency": "USD", "price_version": price["version"]}
