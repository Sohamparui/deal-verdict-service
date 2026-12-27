import os
import time
from typing import Optional
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from google import genai
from google.genai import types
from supabase import Client, create_client
from schemas import AIDealVerdict, FullAnalyzeResponse, ProductCompareRequest

load_dotenv()

app = FastAPI(title="Production AI Deal Microservice (with PostgreSQL)")

# Initialize Gemini & Supabase clients
ai_client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
supabase: Client = create_client(
    os.getenv("SUPABASE_URL", ""),
    os.getenv("SUPABASE_KEY", "")
)

FALLBACK_MODELS = ["gemini-3.5-flash"]


@app.post("/api/v1/analyze-deal", response_model=FullAnalyzeResponse)
async def analyze_deal(payload: ProductCompareRequest) -> FullAnalyzeResponse:
    start_time = time.perf_counter()

    # 1. Deterministic Python logic
    in_stock_offers = [o for o in payload.offers if o.in_stock]
    if not in_stock_offers:
        raise HTTPException(status_code=400, detail="All stores are out of stock!")

    best_offer = min(in_stock_offers, key=lambda x: x.price_inr)

    # 2. Prompt Gemini
    prompt = (
        f"Analyze this deal for an Indian buyer.\n"
        f"Product: {payload.product_name}\n"
        f"Best Available Store: {best_offer.store_name} at ₹{best_offer.price_inr}\n"
        f"All In-Stock Offers: {[o.model_dump() for o in in_stock_offers]}\n"
        f"Give a realistic buy_score (1-10), a punchy headline, 2 pros, and 2 cons."
    )

    response = None
    last_error = None

    for model_name in FALLBACK_MODELS:
        try:
            response = await ai_client.aio.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=AIDealVerdict,
                    temperature=0.3,
                ),
            )
            break
        except Exception as e:
            last_error = e
            continue

    if response is None:
        raise HTTPException(status_code=502, detail=f"All AI models unavailable: {str(last_error)}")

    verdict = AIDealVerdict.model_validate_json(response.text)
    elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)

    # 3. Persist result to Supabase PostgreSQL
    try:
        supabase.table("analyzed_deals").insert({
            "product_name": payload.product_name,
            "cheapest_store": best_offer.store_name,
            "lowest_price_inr": best_offer.price_inr,
            "buy_score": verdict.buy_score,
            "headline": verdict.headline,
            "latency_ms": elapsed_ms,
        }).execute()
    except Exception as db_err:
        # Log DB error without crashing user response
        print(f"Database insert warning: {db_err}")

    return FullAnalyzeResponse(
        product=payload.product_name,
        cheapest_store=best_offer.store_name,
        lowest_price_inr=best_offer.price_inr,
        ai_verdict=verdict,
        latency_ms=elapsed_ms,
    )


@app.get("/api/v1/deals/history")
async def get_deal_history(
    product_name: Optional[str] = Query(default=None, description="Filter by exact product name"),
    limit: int = Query(default=10, ge=1, le=50)
):
    """Fetch recent analyzed deals (uses composite B-Tree index idx_deals_product_created)."""
    query = supabase.table("analyzed_deals").select("*").order("created_at", desc=True).limit(limit)
    if product_name:
        query = query.eq("product_name", product_name)

    res = query.execute()
    return {"count": len(res.data), "deals": res.data}
