import json
import logging
from fastapi import APIRouter, Depends, HTTPException, Query
from app.core.security import verify_api_key
from app.db.redis_client import redis_client
from app.db.supabase import supabase
from app.schemas.deals import (
    DealRequest,
    FullAnalyzeResponse,
)
from app.services.ai_service import generate_deal_verdict

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["Deals"])

CACHE_TTL_SECONDS = 86400  # 24 hours


@router.post(
    "/analyze-deal",
    response_model=FullAnalyzeResponse,
    dependencies=[Depends(verify_api_key)],
)
async def analyze_deal(payload: DealRequest):
    # 1. Deterministic Guardrail: filter in-stock offers in Python (0ms, no AI cost)
    in_stock_offers = [o for o in payload.offers if o.in_stock]
    if not in_stock_offers:
        raise HTTPException(
            status_code=400,
            detail="No in-stock offers available for this product.",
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
            return json.loads(cached_deal)
    except Exception as exc:
        logger.warning("Redis L1 GET failed, falling back to Supabase: %s", exc)

    # 4. L2 Cache Check: Supabase PostgreSQL (persistent)
    existing = (
        supabase.table("analyzed_deals")
        .select("*")
        .eq("product_name", payload.product_name)
        .eq("cheapest_store", best_offer.store_name)
        .eq("lowest_price_inr", best_offer.price_inr)
        .limit(1)
        .execute()
    )

    if existing.data:
        record = existing.data[0]
        # Warm L1 Redis cache so the next request is served from RAM
        try:
            await redis_client.set(
                cache_key, json.dumps(record), ex=CACHE_TTL_SECONDS
            )
        except Exception as exc:
            logger.warning("Redis L1 SET (warm) failed: %s", exc)
        return record

    # 5. Cache MISS: Call Gemini AI service
    verdict = await generate_deal_verdict(
        product_name=payload.product_name,
        best_offer=best_offer,
        in_stock_offers=in_stock_offers,
    )

    # 6. Persist to Supabase (L2) and cache in Redis (L1)
    row_to_insert = {
        "product_name": payload.product_name,
        "cheapest_store": best_offer.store_name,
        "lowest_price_inr": best_offer.price_inr,
        "verdict": verdict.model_dump(),
    }

    inserted = supabase.table("analyzed_deals").insert(row_to_insert).execute()
    saved_record = inserted.data[0] if inserted.data else row_to_insert

    try:
        await redis_client.set(
            cache_key, json.dumps(saved_record), ex=CACHE_TTL_SECONDS
        )
    except Exception as exc:
        logger.warning("Redis L1 SET failed: %s", exc)

    return saved_record