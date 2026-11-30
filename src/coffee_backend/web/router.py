from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

WEB_ROOT = Path(__file__).parent
ASSETS = WEB_ROOT / "assets"
router = APIRouter(include_in_schema=False)


@router.get("/")
@router.get("/account")
@router.get("/admin")
@router.get("/join")
def brew_bench() -> FileResponse:
    return FileResponse(
        WEB_ROOT / "index.html",
        headers={
            "Content-Security-Policy": (
                "default-src 'self'; img-src 'self' blob:; base-uri 'none'; "
                "frame-ancestors 'none'; form-action 'self'"
            ),
            "Cache-Control": "no-cache",
        },
    )
