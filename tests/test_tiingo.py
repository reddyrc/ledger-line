"""Tests for Tiingo price ingest and fallback order."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from finance_app.ingest.prices_tiingo import (
    fetch_tiingo_meta,
    fetch_tiingo_news,
    fetch_tiingo_ohlcv,
)


SAMPLE_PRICES = [
    {
        "date": "2024-01-02T00:00:00.000Z",
        "open": 100.0,
        "high": 105.0,
        "low": 99.0,
        "close": 104.0,
        "adjClose": 104.0,
        "volume": 1_000_000,
    },
    {
        "date": "2024-01-03T00:00:00.000Z",
        "open": 104.0,
        "high": 106.0,
        "low": 103.0,
        "close": 105.5,
        "adjClose": 105.5,
        "volume": 900_000,
    },
]


def test_fetch_tiingo_ohlcv_empty_without_key():
    df = fetch_tiingo_ohlcv("AAPL", api_key="")
    assert df.empty
    assert list(df.columns) == [
        "date",
        "open",
        "high",
        "low",
        "close",
        "adj_close",
        "volume",
    ]


def test_fetch_tiingo_ohlcv_maps_rows():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = SAMPLE_PRICES

    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.get.return_value = mock_resp

    with patch("finance_app.ingest.prices_tiingo.httpx.Client", return_value=mock_client):
        df = fetch_tiingo_ohlcv("aapl", api_key="test-key")

    assert len(df) == 2
    assert df.iloc[0]["close"] == pytest.approx(104.0)
    assert df.iloc[1]["adj_close"] == pytest.approx(105.5)
    assert str(df.iloc[0]["date"].date()) == "2024-01-02"
    mock_client.get.assert_called_once()
    args, kwargs = mock_client.get.call_args
    assert "AAPL" in args[0]
    assert kwargs["headers"]["Authorization"] == "Token test-key"
    assert kwargs["params"]["startDate"] == "1970-01-01"


def test_fetch_tiingo_meta_parses():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "ticker": "MSFT",
        "name": "Microsoft Corporation",
        "exchangeCode": "NASDAQ",
        "description": "Software company",
        "startDate": "1986-03-13",
        "endDate": "2024-01-03",
    }
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.get.return_value = mock_resp

    with patch("finance_app.ingest.prices_tiingo.httpx.Client", return_value=mock_client):
        meta = fetch_tiingo_meta("msft", api_key="k")

    assert meta["name"] == "Microsoft Corporation"
    assert meta["exchange"] == "NASDAQ"
    assert meta["start_date"] == "1986-03-13"


def test_fetch_tiingo_news_parses():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = [
        {
            "title": "Earnings beat",
            "url": "https://example.com/a",
            "publishedDate": "2024-01-02T12:00:00Z",
            "source": "example.com",
        }
    ]
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.get.return_value = mock_resp

    with patch("finance_app.ingest.prices_tiingo.httpx.Client", return_value=mock_client):
        news = fetch_tiingo_news("AAPL", limit=5, api_key="k")

    assert len(news) == 1
    assert news[0]["title"] == "Earnings beat"
    assert news[0]["url"] == "https://example.com/a"


def test_fallback_prefers_tiingo_when_configured(tmp_path, monkeypatch):
    import finance_app.config as cfg
    import finance_app.ingest as ingest
    from finance_app.config import Settings

    monkeypatch.setenv("TIINGO_API_KEY", "unit-test-key")
    cfg.get_settings.cache_clear()
    monkeypatch.setattr(
        cfg,
        "get_settings",
        lambda: Settings(
            database_path=str(tmp_path / "t.db"),
            tiingo_api_key="unit-test-key",
            price_primary="tiingo",
        ),
    )

    tiingo_df = pd.DataFrame(
        {
            "date": pd.to_datetime(["2024-01-02"]),
            "open": [1.0],
            "high": [1.0],
            "low": [1.0],
            "close": [1.0],
            "adj_close": [1.0],
            "volume": [100],
        }
    )

    with patch(
        "finance_app.ingest.fetch_tiingo_ohlcv", return_value=tiingo_df
    ) as mock_t, patch(
        "finance_app.ingest.fetch_stooq_ohlcv"
    ) as mock_s, patch(
        "finance_app.ingest.fetch_yfinance_ohlcv"
    ) as mock_y:
        df, source = ingest._fetch_with_fallback("AAPL", primary="tiingo")
        assert source == "tiingo"
        assert len(df) == 1
        mock_t.assert_called_once()
        mock_s.assert_not_called()
        mock_y.assert_not_called()


def test_fallback_prefers_yfinance_when_primary(tmp_path, monkeypatch):
    import finance_app.config as cfg
    import finance_app.ingest as ingest
    from finance_app.config import Settings

    monkeypatch.setenv("TIINGO_API_KEY", "unit-test-key")
    cfg.get_settings.cache_clear()
    monkeypatch.setattr(
        cfg,
        "get_settings",
        lambda: Settings(
            database_path=str(tmp_path / "ty.db"),
            tiingo_api_key="unit-test-key",
            price_primary="yfinance",
        ),
    )

    yf_df = pd.DataFrame(
        {
            "date": pd.to_datetime(["2024-01-02"]),
            "open": [3.0],
            "high": [3.0],
            "low": [3.0],
            "close": [3.0],
            "adj_close": [3.0],
            "volume": [300],
        }
    )

    with patch(
        "finance_app.ingest.fetch_yfinance_ohlcv", return_value=yf_df
    ) as mock_y, patch(
        "finance_app.ingest.fetch_stooq_ohlcv"
    ) as mock_s, patch(
        "finance_app.ingest.fetch_tiingo_ohlcv"
    ) as mock_t:
        df, source = ingest._fetch_with_fallback("AAPL", primary="yfinance")
        assert source == "yfinance"
        assert df.iloc[0]["close"] == pytest.approx(3.0)
        mock_y.assert_called_once()
        mock_s.assert_not_called()
        mock_t.assert_not_called()


def test_fallback_skips_tiingo_without_key(tmp_path, monkeypatch):
    import finance_app.config as cfg
    import finance_app.ingest as ingest
    from finance_app.config import Settings

    monkeypatch.delenv("TIINGO_API_KEY", raising=False)
    cfg.get_settings.cache_clear()
    monkeypatch.setattr(
        cfg,
        "get_settings",
        lambda: Settings(database_path=str(tmp_path / "t2.db"), tiingo_api_key=""),
    )

    stooq_df = pd.DataFrame(
        {
            "date": pd.to_datetime(["2024-01-02"]),
            "open": [2.0],
            "high": [2.0],
            "low": [2.0],
            "close": [2.0],
            "adj_close": [2.0],
            "volume": [200],
        }
    )

    with patch(
        "finance_app.ingest.tiingo_available", return_value=False
    ), patch(
        "finance_app.ingest.fetch_stooq_ohlcv", return_value=stooq_df
    ) as mock_s, patch(
        "finance_app.ingest.fetch_yfinance_ohlcv"
    ) as mock_y:
        df, source = ingest._fetch_with_fallback("AAPL", primary="tiingo")
        assert source == "stooq"
        assert df.iloc[0]["close"] == pytest.approx(2.0)
        mock_s.assert_called_once()
        mock_y.assert_not_called()


def test_normalize_price_primary():
    from finance_app.config import normalize_price_primary

    assert normalize_price_primary("YFINANCE") == "yfinance"
    assert normalize_price_primary("tiingo") == "tiingo"
    assert normalize_price_primary("nope") == "tiingo"
    assert normalize_price_primary(None) == "tiingo"


# --- request limit: stop asking Tiingo for a while instead of making pages wait ---


@pytest.fixture()
def no_cooldown():
    from finance_app.ingest import prices_tiingo

    prices_tiingo.reset_tiingo_cooldown()
    yield prices_tiingo
    prices_tiingo.reset_tiingo_cooldown()


def _client_returning(*responses):
    client = MagicMock()
    client.__enter__.return_value = client
    client.get.side_effect = list(responses)
    return client


def _resp(status, body=None, text=""):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body
    r.text = text
    r.headers = {}
    return r


def test_limit_response_is_not_retried_and_starts_cooldown(no_cooldown):
    client = _client_returning(_resp(429, text='{"detail":"over your hourly request allocation"}'))
    with patch("finance_app.ingest.prices_tiingo.httpx.Client", return_value=client):
        df = fetch_tiingo_ohlcv("AAPL", api_key="k")
        assert df.empty
        assert client.get.call_count == 1  # no back-off retries on an hourly limit
        assert no_cooldown.tiingo_limited()
        # While cooling down, nothing is sent at all.
        assert fetch_tiingo_ohlcv("MSFT", api_key="k").empty
        assert fetch_tiingo_meta("MSFT", api_key="k")["name"] is None
        assert client.get.call_count == 1


def test_limit_message_with_status_200_counts_too(no_cooldown):
    msg = "Error: You have run over your hourly request allocation. Please upgrade."
    client = _client_returning(_resp(200, text=msg))
    with patch("finance_app.ingest.prices_tiingo.httpx.Client", return_value=client):
        assert fetch_tiingo_ohlcv("AAPL", api_key="k").empty
    assert no_cooldown.tiingo_limited()


def test_ordinary_errors_do_not_start_cooldown(no_cooldown):
    client = _client_returning(_resp(404, text='{"detail":"Not found"}'))
    with patch("finance_app.ingest.prices_tiingo.httpx.Client", return_value=client):
        assert fetch_tiingo_ohlcv("ZZZZ", api_key="k").empty
    assert not no_cooldown.tiingo_limited()


def test_fallback_skips_tiingo_while_limited(no_cooldown, monkeypatch):
    import finance_app.ingest as ingest

    calls = []
    monkeypatch.setattr(ingest, "fetch_tiingo_ohlcv", lambda *a, **k: calls.append("tiingo") or pd.DataFrame())
    monkeypatch.setattr(ingest, "fetch_stooq_ohlcv", lambda *a, **k: calls.append("stooq") or pd.DataFrame())
    yahoo = pd.DataFrame({"date": [pd.Timestamp("2026-12-15")], "open": [1.0], "high": [1.0],
                          "low": [1.0], "close": [1.0], "adj_close": [1.0], "volume": [1.0]})
    monkeypatch.setattr(ingest, "fetch_yfinance_ohlcv", lambda *a, **k: calls.append("yfinance") or yahoo)
    monkeypatch.setattr(no_cooldown, "_api_key", lambda: "k")

    no_cooldown._start_cooldown()
    df, source = ingest._fetch_with_fallback("AAPL", primary="tiingo")
    assert source == "yfinance" and not df.empty
    assert calls == ["stooq", "yfinance"]


def test_a_stalled_request_starts_cooldown_without_retrying(no_cooldown):
    import httpx

    client = MagicMock()
    client.__enter__.return_value = client
    client.get.side_effect = httpx.ReadTimeout("stalled")
    with patch("finance_app.ingest.prices_tiingo.httpx.Client", return_value=client):
        assert fetch_tiingo_ohlcv("AAPL", api_key="k").empty
    assert client.get.call_count == 1
    assert no_cooldown.tiingo_limited()
