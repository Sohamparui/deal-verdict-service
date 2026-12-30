import json
import logging
import time
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from app.core.security import verify_api_key
from app.db.redis_client import redis_client
from app.db.supabase import supabase
from app.schemas.deal import (
    AIDealVerdict,
    FullAnalyzeResponse,
    ProductCompareRequest,
)
from app.services.ai_service import generate_deal_verdict

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["Deals"])

CACHE_TTL_SECONDS = 86400  # 24 hours


def _row_to_response(row: dict, elapsed_ms: float) -> FullAnalyzeResponse:
    """Map an analyzed_deals row (from Supabase or Redis) to FullAnalyzeResponse."""
    return FullAnalyzeResponse(
        product=row["product_name"],
        cheapest_store=row["cheapest_store"],
        lowest_price_inr=row["lowest_price_inr"],
        ai_verdict=AIDealVerdict(
            buy_score=row["buy_score"],
            headline=row["headline"],
            pros=row.get("pros") or [],
            cons=row.get("cons") or [],
        ),
        latency_ms=elapsed_ms,
    )


def _elapsed_ms(start_time: float) -> float:
    return round((time.perf_counter() - start_time) * 1000, 2)


@router.post(
    "/analyze-deal",
    response_model=FullAnalyzeResponse,
    dependencies=[Depends(verify_api_key)],
)
async def analyze_deal(payload: ProductCompareRequest) -> FullAnalyzeResponse:
    start_time = time.perf_counter()

    # 1. Deterministic Guardrail: filter in-stock offers in Python (0ms, no AI cost)
    in_stock_offers = [o for o in payload.offers if o.in_stock]
    if not in_stock_offers:
        raise HTTPException(
            status_code=400,
            detail="All stores are out of stock!",
        )

    # 2. Deterministic Math: find cheapest offer accurately before calling AI
    best_offer = min(in_stock_offers, key=lambda x: x.price_inr)

    # Normalize key so case/whitespace differences still hit cache
    cache_key = (
        f"deal:{payload.product_name.strip().lower()}:"
        f"{best_offer.store_name.strip().lower()}:{best_offer.price_inr}"
    )

    # 3. L1 Cache Check: Redis (in-memory, ~5-20ms) with graceful fallback
    try:
        cached_deal = await redis_client.get(cache_key)
        if cached_deal:
            cached_row = json.loads(cached_deal)
            return _row_to_response(cached_row, _elapsed_ms(start_time))
    except Exception as exc:
        logger.warning("Redis L1 GET failed, falling back to Supabase: %s", exc)

    # 4. L2 Cache Check: Supabase PostgreSQL (persistent)
    try:
        existing = (
            supabase.table("analyzed_deals")
            .select("*")
            .eq("product_name", payload.product_name)
            .eq("cheapest_store", best_offer.store_name)
            .eq("lowest_price_inr", best_offer.price_inr)
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )
        if existing.data:
            row = existing.data[0]
            cache_payload = {
                "product_name": row["product_name"],
                "cheapest_store": row["cheapest_store"],
                "lowest_price_inr": row["lowest_price_inr"],
                "buy_score": row["buy_score"],
                "headline": row["headline"],
                "pros": row.get("pros") or [],
                "cons": row.get("cons") or [],
            }
            # Warm L1 Redis cache so the next request is served from RAM
            try:
                await redis_client.set(
                    cache_key, json.dumps(cache_payload), ex=CACHE_TTL_SECONDS
                )
            except Exception as exc:
                logger.warning("Redis L1 SET (warm) failed: %s", exc)
            return _row_to_response(cache_payload, _elapsed_ms(start_time))
    except Exception as exc:
        logger.warning("Supabase L2 lookup failed, proceeding to Gemini: %s", exc)

    # 5. Cache MISS: Call Gemini AI service
    verdict = await generate_deal_verdict(
        product_name=payload.product_name,
        best_store=best_offer.store_name,
        best_price=best_offer.price_inr,
        in_stock_offers=in_stock_offers,
    )

    elapsed_ms = _elapsed_ms(start_time)

    # 6. Persist to Supabase (L2) and cache in Redis (L1) using flat table columns
    cache_payload = {
        "product_name": payload.product_name,
        "cheapest_store": best_offer.store_name,
        "lowest_price_inr": best_offer.price_inr,
        "buy_score": verdict.buy_score,
        "headline": verdict.headline,
        "pros": verdict.pros,
        "cons": verdict.cons,
    }
    row_to_insert = {
        **cache_payload,
        "latency_ms": elapsed_ms,
    }

    try:
        supabase.table("analyzed_deals").insert(row_to_insert).execute()
    except Exception as exc:
        logger.warning("Supabase L2 insert failed: %s", exc)

    try:
        await redis_client.set(
            cache_key, json.dumps(cache_payload), ex=CACHE_TTL_SECONDS
        )
    except Exception as exc:
        logger.warning("Redis L1 SET failed: %s", exc)

    return _row_to_response(cache_payload, elapsed_ms)


@router.get("/deals/history", dependencies=[Depends(verify_api_key)])
async def get_deal_history(
    product_name: Optional[str] = Query(
        default=None, description="Filter by exact product name"
    ),
    limit: int = Query(default=10, ge=1, le=100),
):
    """Fetch recent analyzed deals (uses composite B-Tree index idx_deals_product_created)."""
    query = (
        supabase.table("analyzed_deals")
        .select("*")
        .order("created_at", desc=True)
        .limit(limit)
    )
    if product_name:
        query = query.eq("product_name", product_name)

    res = query.execute()
    return {"count": len(res.data), "deals": res.data}
