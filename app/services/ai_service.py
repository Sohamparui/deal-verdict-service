from typing import List
from fastapi import HTTPException
from google import genai
from google.genai import types
from app.core.config import settings
from app.schemas.deal import AIDealVerdict

ai_client = genai.Client(api_key=settings.GEMINI_API_KEY)
FALLBACK_MODELS: List[str] = ["gemini-3.5-flash"]


async def generate_deal_verdict(
    product_name: str,
    best_store: str,
    best_price: float,
    in_stock_offers: list,
) -> AIDealVerdict:
    prompt = (
        f"Analyze this deal for an Indian buyer.\n"
        f"Product: {product_name}\n"
        f"Best Available Store: {best_store} at ₹{best_price}\n"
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
        raise HTTPException(
            status_code=502,
            detail=f"All AI models unavailable: {str(last_error)}",
        )

    return AIDealVerdict.model_validate_json(response.text)