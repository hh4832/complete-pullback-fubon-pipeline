"""Manual readiness gate: broker login, uncached stock reads, no trading or persistence."""

import os
import hashlib
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from fubon_neo.sdk import FubonSDK


class ReadinessError(RuntimeError):
    """The message is intentionally safe for CI logs."""


def read_rows(response, stage):
    if getattr(response, "is_success", None) is not True:
        raise ReadinessError(f"{stage}: broker did not return success")
    rows = getattr(response, "data", None)
    if not isinstance(rows, (list, tuple)):
        raise ReadinessError(f"{stage}: no confirmed row list")
    return rows


def pick_production_account(accounts, expected):
    # Production uses accounts[0]. Verify that account rather than silently
    # trying another one. An ambiguous login is a failure, not a pass.
    if not accounts:
        raise ReadinessError("login: no accounts")
    if not expected and len(accounts) != 1:
        raise ReadinessError("login: multiple accounts; configure FUBON_EXPECTED_ACCOUNT")
    first = accounts[0]
    number = getattr(first, "account", None) or getattr(first, "account_no", None)
    if not number or (expected and str(number) != expected):
        raise ReadinessError("login: first account does not match the intended account")
    return first


def validate_reads(sdk, account, end):
    start = end - timedelta(days=27)
    inventory = read_rows(sdk.accounting.inventories(account), "inventory")
    odd_count = 0
    for record in inventory:
        if not getattr(record, "stock_no", None) or not isinstance(getattr(record, "today_qty", None), int):
            raise ReadinessError("inventory: missing stock code or whole-lot quantity")
        odd = getattr(record, "odd", None)
        if odd is not None:
            odd_qty = getattr(odd, "today_qty", None)
            if not isinstance(odd_qty, int):
                raise ReadinessError("inventory: missing odd-lot quantity")
            odd_count += odd_qty > 0
    fills = read_rows(sdk.stock.filled_history(account, start.strftime("%Y%m%d"), end.strftime("%Y%m%d")), "fills")
    for record in fills:
        if not getattr(record, "stock_no", None) or not isinstance(getattr(record, "filled_qty", None), int):
            raise ReadinessError("fills: missing stock code or filled quantity")
    return len(inventory), odd_count, len(fills)


def validate_fixed_date_fills(sdk, account, target):
    """One-day uncached, exact historical fill check. No raw rows leave this process."""
    day = target.strftime("%Y%m%d")
    rows = read_rows(sdk.stock.filled_history(account, day, day), "fills")
    keys = []
    for record in rows:
        # Stable fields also available in the archived integrated report.
        try:
            trade_date = str(record.date).replace("/", "-")[:10]
            side = str(record.buy_sell).split(".")[-1].lower()
            qty = record.filled_qty
            price = Decimal(str(record.filled_price))
            if (trade_date != target.isoformat() or side not in ("buy", "sell")
                    or not isinstance(qty, int) or qty <= 0
                    or not price.is_finite() or price <= 0
                    or not record.stock_no or not record.order_no or not record.filled_no):
                raise ValueError("invalid fill")
            fields = [trade_date, str(record.stock_no), side, str(qty),
                      format(price.normalize(), "f"), str(record.order_no), str(record.filled_no)]
            if any("|" in field or "\\n" in field for field in fields):
                raise ValueError("invalid field")
            keys.append("|".join(fields))
        except Exception:
            raise ReadinessError("fills: invalid date, side, quantity, price, or identifier") from None
    if len(keys) != len(set(keys)):
        raise ReadinessError("fills: duplicate canonical rows")
    return len(keys), hashlib.sha256("\\n".join(sorted(keys)).encode("utf-8")).hexdigest()


def run(sdk_factory, env, end, *, fixed_date=None):
    keys = ("FUBON_USER_ID", "FUBON_PASSWORD", "FUBON_CERT_PATH")
    if any(not env.get(k) for k in keys):
        raise ReadinessError("configuration: missing required login settings")
    sdk = None
    account = None
    logged_in = False
    stage = "SDK initialization"
    try:
        sdk = sdk_factory()
        args = [env[k] for k in keys]
        if env.get("FUBON_CERT_PASSWORD"):
            args.append(env["FUBON_CERT_PASSWORD"])
        stage = "login"
        response = sdk.login(*args)
        logged_in = getattr(response, "is_success", None) is True
        accounts = read_rows(response, stage)
        account = pick_production_account(accounts, env.get("FUBON_EXPECTED_ACCOUNT", "").strip())
        stage = "uncached stock reads"
        if fixed_date is not None:
            return validate_fixed_date_fills(sdk, account, fixed_date)
        return validate_reads(sdk, account, end)
    except ReadinessError:
        raise
    except Exception:
        raise ReadinessError(f"{stage}: SDK call failed") from None
    finally:
        if sdk is not None and logged_in:
            try:
                try:
                    sdk.logout()
                except TypeError:
                    if account is None:
                        raise
                    sdk.logout(account)
            except Exception:
                print("WARN: SDK logout did not complete; runner session will end")


def main():
    # Dedicated test branch only. This is not a release candidate or production entry.
    target = date(2026, 11, 20)
    try:
        count, digest = run(FubonSDK, os.environ, target, fixed_date=target)
    except ReadinessError as exc:
        raise SystemExit(f"FAIL: {exc}") from None
    print(f"PASS: fixed_date={target.isoformat()} fills_rows={count} canonical_sha256={digest}")
    if not count:
        print("NOTE: No fills returned; nonempty historical payload not verified.")


if __name__ == "__main__":
    main()
