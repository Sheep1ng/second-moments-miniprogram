from fastapi import FastAPI
from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: str


app = FastAPI(
    title="Community API",
    description="Backend service for the community mini program.",
    version="0.1.0",
)


@app.get(
    "/api/health",
    response_model=HealthResponse,
    tags=["system"],
    summary="Check service health",
)
async def health_check() -> HealthResponse:
    return HealthResponse(status="ok")
