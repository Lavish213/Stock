"""Broker submission outcomes that callers must tell apart.

A definitive rejection (HTTP 4xx: validation, buying power, rate limit) means
the broker did not accept the order, so releasing its risk reservation is
safe. Anything else - a timeout, a dropped connection, an HTTP 5xx - is
ambiguous: the order may exist at the broker even though no response came
back, and must be reconciled by client_order_id, never assumed rejected.
"""
from __future__ import annotations


class BrokerOrderRejected(RuntimeError):
    """The broker definitively refused the order (HTTP 4xx)."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
