from fastapi import FastAPI
from app.core.config import settings
from app.api.routes.deals import router as deals_router

app = FastAPI(title=settings.PROJECT_NAME)
app.include_router(deals_router)


@app.get("/health", tags=["Health"])
async def health_check():
    return {"status": "ok"}