"""HTTP server for the Model Gateway (D34).

Run from ai/:  uv run --env-file ../.env uvicorn gateway.server:app
"""

from collections.abc import Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .core import Gateway
from .registry import load_registry


def create_app(make_gateway: Callable[[], Gateway]) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        gateway = make_gateway()
        await gateway.start()  # loads the embedder once, before serving
        app.state.gateway = gateway
        try:
            yield
        finally:
            await gateway.aclose()

    app = FastAPI(title="IntervIQ Model Gateway", lifespan=lifespan)

    @app.get("/health")
    async def health(request: Request) -> JSONResponse:
        report = request.app.state.gateway.health()
        return JSONResponse(
            report, status_code=200 if report["status"] == "ok" else 503
        )

    return app


app = create_app(lambda: Gateway(load_registry()))
