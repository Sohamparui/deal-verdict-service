import json
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi.testclient import TestClient
from app.main import app
from app.schemas.deal import AIDealVerdict

TEST_API_KEY = "test-secret-api-key"
AUTH_HEADERS = {"X-API-Key": TEST_API_KEY}

client = TestClient(app)


@pytest.fixture(autouse=True)
def mock_api_key_setting():
    """Ensure tests run deterministically without depending on local .env APP_API_KEY."""
    with patch("app.core.security.settings.APP_API_KEY", TEST_API_KEY):
        yield


def _build_supabase_mock(select_data=None, insert_data=None):
    mock_supabase = MagicMock()
    table_mock = mock_supabase.table.return_value

    select_chain = table_mock.select.return_value
    select_chain.eq.return_value = select_chain
    select_chain.order.return_value = select_chain
    select_chain.limit.return_value = select_chain
    select_chain.execute.return_value = MagicMock(data=select_data or [])

    insert_chain = table_mock.insert.return_value
    insert_chain.execute.return_value = MagicMock(data=insert_data or [])

    return mock_supabase


def _sample_payload():
    return {
        "product_name": "Sony WH-1000XM5",
        "offers": [
            {"store_name": "Amazon India", "price_inr": 29990.0, "in_stock": True},
            {"store_name": "Flipkart", "price_inr": 26990.0, "in_stock": True},
            {"store_name": "Reliance Digital", "price_inr": 25990.0, "in_stock": False},
        ],
    }


def _sample_row():
    return {
        "product_name": "Sony WH-1000XM5",
        "cheapest_store": "Flipkart",
        "lowest_price_inr": 26990.0,
        "buy_score": 9,
        "headline": "Terrific price for flagship headphones",
        "pros": ["Lowest recorded price", "Great ANC"],
        "cons": ["No aptX", "Non-folding design"],
    }


def test_health_check():
    """Verify service health endpoint returns 200 OK."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_analyze_deal_rejects_missing_or_invalid_api_key():
    """Verify endpoints reject requests without a valid X-API-Key header."""
    resp_missing = client.post("/api/v1/analyze-deal", json=_sample_payload())
    assert resp_missing.status_code == 401

    resp_invalid = client.post(
        "/api/v1/analyze-deal",
        json=_sample_payload(),
        headers={"X-API-Key": "wrong-key"},
    )
    assert resp_invalid.status_code == 401

    resp_history = client.get("/api/v1/deals/history")
    assert resp_history.status_code == 401


@patch("app.api.routes.deals.generate_deal_verdict", new_callable=AsyncMock)
@patch("app.api.routes.deals.supabase")
@patch("app.api.routes.deals.redis_client")
def test_all_offers_out_of_stock(mock_redis, mock_supabase, mock_generate):
    """Verify endpoint rejects requests when all offers are out of stock."""
    payload = {
        "product_name": "Sony WH-1000XM5",
        "offers": [
            {"store_name": "Amazon India", "price_inr": 29990.0, "in_stock": False},
            {"store_name": "Flipkart", "price_inr": 28990.0, "in_stock": False},
        ],
    }
    response = client.post(
        "/api/v1/analyze-deal", json=payload, headers=AUTH_HEADERS
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "All stores are out of stock!"
    mock_redis.get.assert_not_called()
    mock_supabase.table.assert_not_called()
    mock_generate.assert_not_called()


def test_empty_offers_validation_error():
    """Verify Pydantic validation rejects empty offers list."""
    payload = {
        "product_name": "Sony WH-1000XM5",
        "offers": [],
    }
    response = client.post(
        "/api/v1/analyze-deal", json=payload, headers=AUTH_HEADERS
    )
    assert response.status_code == 422


@patch("app.api.routes.deals.generate_deal_verdict", new_callable=AsyncMock)
@patch("app.api.routes.deals.redis_client")
def test_cache_miss_successful_deal_analysis(mock_redis, mock_generate):
    """Verify cache MISS computes cheapest in-stock offer, calls Gemini, and populates L2 + L1."""
    mock_redis.get = AsyncMock(return_value=None)
    mock_redis.set = AsyncMock(return_value=True)
    mock_supabase = _build_supabase_mock(select_data=[])
    mock_verdict = AIDealVerdict(
        buy_score=9,
        headline="Terrific price for flagship headphones",
        pros=["Lowest recorded price", "Great ANC"],
        cons=["No aptX", "Non-folding design"],
    )
    mock_generate.return_value = mock_verdict

    with patch("app.api.routes.deals.supabase", mock_supabase):
        response = client.post(
            "/api/v1/analyze-deal", json=_sample_payload(), headers=AUTH_HEADERS
        )

    assert response.status_code == 200
    data = response.json()

    # Deterministic selection picks Flipkart (ignores out-of-stock Reliance Digital)
    assert set(data.keys()) == {
        "product",
        "cheapest_store",
        "lowest_price_inr",
        "ai_verdict",
        "latency_ms",
    }
    assert data["product"] == "Sony WH-1000XM5"
    assert data["cheapest_store"] == "Flipkart"
    assert data["lowest_price_inr"] == 26990.0
    assert data["ai_verdict"]["buy_score"] == 9
    assert len(data["ai_verdict"]["pros"]) == 2
    assert isinstance(data["latency_ms"], (int, float))

    mock_generate.assert_awaited_once()
    call_kwargs = mock_generate.await_args.kwargs
    assert call_kwargs["product_name"] == "Sony WH-1000XM5"
    assert call_kwargs["best_store"] == "Flipkart"
    assert call_kwargs["best_price"] == 26990.0
    assert len(call_kwargs["in_stock_offers"]) == 2

    inserted_row = mock_supabase.table.return_value.insert.call_args.args[0]
    assert inserted_row["product_name"] == "Sony WH-1000XM5"
    assert inserted_row["cheapest_store"] == "Flipkart"
    assert inserted_row["lowest_price_inr"] == 26990.0
    assert inserted_row["buy_score"] == 9
    assert "latency_ms" in inserted_row

    mock_redis.set.assert_awaited_once()
    assert mock_redis.set.await_args.kwargs["ex"] == 86400
    assert mock_redis.set.await_args.args[0] == "deal:sony wh-1000xm5:flipkart:26990.0"


@patch("app.api.routes.deals.generate_deal_verdict", new_callable=AsyncMock)
@patch("app.api.routes.deals.supabase")
@patch("app.api.routes.deals.redis_client")
def test_l1_redis_cache_hit_bypasses_supabase_and_gemini(
    mock_redis, mock_supabase, mock_generate
):
    """Verify L1 Redis HIT returns FullAnalyzeResponse without touching Supabase or Gemini."""
    mock_redis.get = AsyncMock(return_value=json.dumps(_sample_row()))

    response = client.post(
        "/api/v1/analyze-deal", json=_sample_payload(), headers=AUTH_HEADERS
    )
    assert response.status_code == 200
    data = response.json()

    assert data["product"] == "Sony WH-1000XM5"
    assert data["cheapest_store"] == "Flipkart"
    assert data["lowest_price_inr"] == 26990.0
    assert data["ai_verdict"]["buy_score"] == 9
    assert isinstance(data["latency_ms"], (int, float))

    mock_supabase.table.assert_not_called()
    mock_generate.assert_not_called()


@patch("app.api.routes.deals.generate_deal_verdict", new_callable=AsyncMock)
@patch("app.api.routes.deals.redis_client")
def test_l2_supabase_cache_hit_warms_redis(mock_redis, mock_generate):
    """Verify L2 Supabase HIT warms L1 Redis and skips Gemini."""
    mock_redis.get = AsyncMock(return_value=None)
    mock_redis.set = AsyncMock(return_value=True)
    mock_supabase = _build_supabase_mock(select_data=[_sample_row()])

    with patch("app.api.routes.deals.supabase", mock_supabase):
        response = client.post(
            "/api/v1/analyze-deal", json=_sample_payload(), headers=AUTH_HEADERS
        )

    assert response.status_code == 200
    data = response.json()
    assert data["product"] == "Sony WH-1000XM5"
    assert data["ai_verdict"]["headline"] == "Terrific price for flagship headphones"
    assert isinstance(data["latency_ms"], (int, float))

    mock_generate.assert_not_called()
    mock_redis.set.assert_awaited_once()


@patch("app.api.routes.deals.generate_deal_verdict", new_callable=AsyncMock)
@patch("app.api.routes.deals.redis_client")
def test_redis_error_falls_back_gracefully_to_supabase(mock_redis, mock_generate):
    """Verify Redis outage falls back seamlessly to Supabase L2."""
    mock_redis.get = AsyncMock(side_effect=ConnectionError("Redis unavailable"))
    mock_redis.set = AsyncMock(side_effect=ConnectionError("Redis unavailable"))
    mock_supabase = _build_supabase_mock(select_data=[_sample_row()])

    with patch("app.api.routes.deals.supabase", mock_supabase):
        response = client.post(
            "/api/v1/analyze-deal", json=_sample_payload(), headers=AUTH_HEADERS
        )

    assert response.status_code == 200
    assert response.json()["cheapest_store"] == "Flipkart"
    mock_generate.assert_not_called()


def test_get_deal_history():
    """Verify history endpoint queries Supabase ordered by recency with optional filter."""
    rows = [_sample_row()]
    mock_supabase = _build_supabase_mock(select_data=rows)

    with patch("app.api.routes.deals.supabase", mock_supabase):
        response = client.get(
            "/api/v1/deals/history",
            params={"product_name": "Sony WH-1000XM5", "limit": 5},
            headers=AUTH_HEADERS,
        )

    assert response.status_code == 200
    assert response.json() == {"count": 1, "deals": rows}

    select_chain = mock_supabase.table.return_value.select.return_value
    select_chain.order.assert_called_once_with("created_at", desc=True)
    select_chain.limit.assert_called_once_with(5)
    select_chain.eq.assert_called_once_with("product_name", "Sony WH-1000XM5")
