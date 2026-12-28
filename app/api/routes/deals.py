import time
from typing import Optional
from fastapi import APIRouter, HTTPException,Depends, Query
from app.db.supabase import supabase
from app.schemas.deal import AIDealVerdict, FullAnalyzeResponse, ProductCompareRequest
from app.services.ai_service import generate_deal_verdict
from app.core.security import verify_api_key


router = APIRouter(prefix="/api/v1", tags=["Deals"])


@router.post("/analyze-deal", response_model=FullAnalyzeResponse, dependencies=[Depends(verify_api_key)])
async def analyze_deal(payload: ProductCompareRequest) -> FullAnalyzeResponse:
    start_time = time.perf_counter()

    # 1. Deterministic Python guardrail before DB/LLM calls
    in_stock_offers = [o for o in payload.offers if o.in_stock]
    if not in_stock_offers:
        raise HTTPException(status_code=400, detail="All stores are out of stock!")

    best_offer = min(in_stock_offers, key=lambda x: x.price_inr)

    # 2. Cache-Aside Lookup: Check Supabase PostgreSQL first
    try:
        cached = (
            supabase.table("analyzed_deals")
            .select("*")
            .eq("product_name", payload.product_name)
            .eq("cheapest_store", best_offer.store_name)
            .eq("lowest_price_inr", best_offer.price_inr)
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )
        if cached.data:
            row = cached.data[0]
            elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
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
    except Exception as cache_err:
        print(f"Cache lookup warning: {cache_err}")

    # 3. Cache MISS: Call Gemini AI service layer
    verdict = await generate_deal_verdict(
        product_name=payload.product_name,
        best_store=best_offer.store_name,
        best_price=best_offer.price_inr,
        in_stock_offers=in_stock_offers,
    )

    elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)

    # 4. Persist new result to Supabase PostgreSQL
    try:
        supabase.table("analyzed_deals").insert({
            "product_name": payload.product_name,
            "cheapest_store": best_offer.store_name,
            "lowest_price_inr": best_offer.price_inr,
            "buy_score": verdict.buy_score,
            "headline": verdict.headline,
            "pros": verdict.pros,
            "cons": verdict.cons,
            "latency_ms": elapsed_ms,
        }).execute()
    except Exception as db_err:
        print(f"Database insert warning: {db_err}")

    return FullAnalyzeResponse(
        product=payload.product_name,
        cheapest_store=best_offer.store_name,
        lowest_price_inr=best_offer.price_inr,
        ai_verdict=verdict,
        latency_ms=elapsed_ms,
    )


@router.get("/deals/history")
async def get_deal_history(
    product_name: Optional[str] = Query(default=None, description="Filter by exact product name"),
    limit: int = Query(default=10, ge=1, le=50),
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