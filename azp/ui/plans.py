from __future__ import annotations

import secrets
import threading

_LOCK = threading.Lock()
_PLANS: dict[str, dict] = {}


def put(data: dict) -> str:
    plan_id = secrets.token_urlsafe(18)
    with _LOCK:
        _PLANS.clear()
        _PLANS[plan_id] = data
    return plan_id


def take(plan_id: str) -> dict:
    if not plan_id:
        raise ValueError("请先计算并确认计划")
    with _LOCK:
        data = _PLANS.pop(plan_id, None)
    if data is None:
        raise ValueError("计划已失效或已执行，请重新计算")
    return data


def clear() -> None:
    with _LOCK:
        _PLANS.clear()