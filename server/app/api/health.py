from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness check. Unauthenticated and reveals nothing about devices."""
    return {"status": "ok"}
