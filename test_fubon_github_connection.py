"""Manual readiness gate: broker login, uncached stock reads, no trading or persistence."""

import os
from datetime import datetime, timedelta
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


def run(sdk_factory, env, end):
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
    try:
        counts = run(FubonSDK, os.environ, datetime.now(ZoneInfo("Asia/Taipei")).date())
    except ReadinessError as exc:
        raise SystemExit(f"FAIL: {exc}") from None
    print(f"PASS: broker login and uncached stock reads; inventory_rows={counts[0]} odd_lot_rows={counts[1]} fills_28d={counts[2]}")
    if not all(counts):
        print("NOTE: No rows in one or more categories. Response succeeded but nonempty payload coverage is incomplete.")


if __name__ == "__main__":
    main()
