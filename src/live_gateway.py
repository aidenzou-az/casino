from __future__ import annotations

import os
from typing import Any

from .execution import OrderGateway


class PyClobGateway(OrderGateway):
    """Thin adapter around py-clob-client for order placement/cancel/open checks."""

    def __init__(self, client: Any) -> None:
        self.client = client

    def place_order(self, token_id: str, price: float, size: float, post_only: bool = True) -> str:
        from py_clob_client.clob_types import OrderArgs, OrderType

        order_args = OrderArgs(
            token_id=token_id,
            price=price,
            size=size,
            side="BUY",
        )
        signed_order = self.client.create_order(order_args)
        order_type = OrderType.GTC if post_only else OrderType.FOK
        resp = self.client.post_order(signed_order, order_type)
        order_id = (
            resp.get("orderID")
            or resp.get("orderId")
            or resp.get("id")
            or (resp.get("order", {}) if isinstance(resp.get("order"), dict) else {}).get("id")
        )
        if not order_id:
            raise RuntimeError(f"Unable to parse order id from response: {resp}")
        return str(order_id)

    def cancel_order(self, order_id: str) -> bool:
        resp = self.client.cancel(order_id=order_id)
        if isinstance(resp, dict):
            ok = resp.get("success")
            if ok is not None:
                return bool(ok)
        return True

    def is_order_open(self, order_id: str) -> bool:
        # Try direct order lookup first.
        if hasattr(self.client, "get_order"):
            resp = self.client.get_order(order_id=order_id)
            status = _extract_status(resp)
            if status:
                return status in {"open", "live", "partially_filled"}

        # Fallback to open-orders list scan.
        if hasattr(self.client, "get_orders"):
            resp = self.client.get_orders()
            if isinstance(resp, list):
                for item in resp:
                    oid = str(item.get("id") or item.get("orderID") or item.get("orderId") or "")
                    if oid == order_id:
                        status = str(item.get("status", "")).lower()
                        return status in {"open", "live", "partially_filled"}
            if isinstance(resp, dict):
                orders = resp.get("data") or resp.get("orders") or []
                for item in orders:
                    oid = str(item.get("id") or item.get("orderID") or item.get("orderId") or "")
                    if oid == order_id:
                        status = str(item.get("status", "")).lower()
                        return status in {"open", "live", "partially_filled"}

        return False


def build_gateway_from_env() -> PyClobGateway:
    from py_clob_client.client import ClobClient

    host = os.getenv("CLOB_HOST", "https://clob.polymarket.com")
    key = os.getenv("CLOB_PRIVATE_KEY")
    chain_id = int(os.getenv("CLOB_CHAIN_ID", "137"))
    signature_type = int(os.getenv("CLOB_SIGNATURE_TYPE", "1"))
    funder = os.getenv("CLOB_FUNDER")

    if not key:
        raise RuntimeError("CLOB_PRIVATE_KEY is required for phase3 live mode")

    client = ClobClient(
        host,
        key=key,
        chain_id=chain_id,
        signature_type=signature_type,
        funder=funder,
    )

    if hasattr(client, "set_api_creds") and hasattr(client, "create_or_derive_api_creds"):
        creds = client.create_or_derive_api_creds()
        client.set_api_creds(creds)

    return PyClobGateway(client)


def _extract_status(resp: Any) -> str:
    if isinstance(resp, dict):
        status = resp.get("status")
        if isinstance(status, str):
            return status.lower()
        order = resp.get("order")
        if isinstance(order, dict):
            nested = order.get("status")
            if isinstance(nested, str):
                return nested.lower()
    return ""
