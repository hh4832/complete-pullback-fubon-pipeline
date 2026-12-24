"""Offline regression for the manual readiness gate, using a broker stub."""
from datetime import date
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from test_fubon_github_connection import ReadinessError, run

ENV = {"FUBON_USER_ID": "fixture-user", "FUBON_PASSWORD": "fixture-pass", "FUBON_CERT_PATH": "/fixture/cert"}
END = date(2026, 12, 20)
ACCOUNT = NS(account="fixture-account")
SUCCESS_EMPTY = NS(is_success=True, data=[])


def setup(accounts=(ACCOUNT,), inventory=SUCCESS_EMPTY, fills=SUCCESS_EMPTY):
    sdk = NS(login=Mock(return_value=NS(is_success=True, data=list(accounts))), logout=Mock(),
             accounting=NS(inventories=Mock(return_value=inventory)),
             stock=NS(filled_history=Mock(return_value=fills)))
    return sdk


def test_no_credentials_never_constructs_sdk():
    ctor = Mock()
    with pytest.raises(ReadinessError, match="configuration"):
        run(ctor, {}, END)
    ctor.assert_not_called()


def test_one_account_uses_exact_production_read_endpoints():
    inventory = NS(is_success=True, data=[NS(stock_no="0050", today_qty=1000, odd=NS(today_qty=3))])
    fills = NS(is_success=True, data=[NS(stock_no="0050", filled_qty=3)])
    sdk = setup(inventory=inventory, fills=fills)
    assert run(lambda:sdk, ENV, END) == (1, 1, 1)
    sdk.accounting.inventories.assert_called_once_with(ACCOUNT)
    sdk.stock.filled_history.assert_called_once_with(ACCOUNT, "20261123", "20261220")
    sdk.logout.assert_called_once_with()


def test_confirmed_empty_returns_counts_not_error():
    assert run(lambda:setup(), ENV, END) == (0, 0, 0)


@pytest.mark.parametrize("expected", [None, "another-account"])
def test_ambiguity_or_wrong_first_never_reads(expected):
    sdk = setup(accounts=(ACCOUNT, NS(account="another-account")))
    env = ENV | ({"FUBON_EXPECTED_ACCOUNT": expected} if expected else {})
    with pytest.raises(ReadinessError, match="multiple accounts|does not match"):
        run(lambda:sdk, env, END)
    sdk.accounting.inventories.assert_not_called()
    sdk.stock.filled_history.assert_not_called()
    sdk.logout.assert_called_once_with()


def test_matching_explicit_first_account():
    sdk = setup(accounts=(ACCOUNT, NS(account="another-account")))
    assert run(lambda:sdk, ENV | {"FUBON_EXPECTED_ACCOUNT": "fixture-account"}, END) == (0, 0, 0)


@pytest.mark.parametrize("response", [NS(is_success=False, message="private raw fields"), NS(is_success=True, data=None)])
def test_failed_or_unconfirmed_read_is_not_empty_success(response):
    sdk = setup(inventory=response)
    with pytest.raises(ReadinessError, match="inventory") as err:
        run(lambda:sdk, ENV, END)
    assert "private raw fields" not in str(err.value)
    sdk.stock.filled_history.assert_not_called()
    sdk.logout.assert_called_once()


def test_timeout_is_sanitized_and_logs_out():
    sdk = setup()
    sdk.stock.filled_history.side_effect = TimeoutError("private raw fields")
    with pytest.raises(ReadinessError, match="SDK call failed") as err:
        run(lambda:sdk, ENV, END)
    assert "private raw fields" not in str(err.value)
    sdk.logout.assert_called_once()


def test_nonempty_wrong_schema_fails():
    sdk = setup(inventory=NS(is_success=True, data=[NS(stock_no="0050", today_qty="5", odd=None)]))
    with pytest.raises(ReadinessError, match="quantity"):
        run(lambda:sdk, ENV, END)
