"""HTTP layer: FastAPI routes, status codes and error bodies.

Status codes:
  201 new assignment            200 retry of an order that is already assigned
  409 valid order but no pair passes the rules (body says which rules blocked it)
  409 order_id already used with different details, or an illegal state change
  404 unknown order             422 invalid input (body lists each bad field)
Every error body has the same shape: {"error": code, "message": text, ...details}.
"""
import logging
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.config import Settings, load_settings
from app.domain import DEPOTS
from app.schemas import BatchRequest, Order, describe_validation_errors
from app.service import RoutingService, ServiceError, bootstrap

log = logging.getLogger("order_routing")

DepotCode = Literal["DEL", "BOM", "BLR", "HYD"]
assert set(DepotCode.__args__) == set(DEPOTS)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not logging.getLogger().handlers:
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
        bootstrap(settings)
        app.state.service = RoutingService(settings)
        yield

    app = FastAPI(
        title="Order Routing API",
        version="1.0.0",
        description="Picks the best valid driver and truck for a delivery order, or explains why it cannot.",
        lifespan=lifespan,
    )

    def service(request: Request) -> RoutingService:
        return request.app.state.service

    @app.exception_handler(RequestValidationError)
    async def on_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={
            "error": "validation_error",
            "message": "The request is not valid. See details for each field.",
            "details": describe_validation_errors(exc.errors()),
        })

    @app.exception_handler(ServiceError)
    async def on_service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.exception_handler(Exception)
    async def on_unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error")
        return JSONResponse(status_code=500, content={
            "error": "internal_error", "message": "Something went wrong on our side. Nothing was changed.",
        })

    @app.get("/health", tags=["service"])
    def health(request: Request) -> dict:
        return service(request).health()

    @app.get("/data-quality", tags=["service"], summary="Rows rejected or flagged when the CSV files were loaded")
    def data_quality(request: Request) -> dict:
        return service(request).data_quality()

    @app.get("/drivers", tags=["fleet"])
    def list_drivers(
        request: Request,
        available: bool = Query(False, description="Only drivers who can take an order now"),
        depot: DepotCode | None = None,
    ) -> list[dict]:
        return service(request).list_drivers(available, depot)

    @app.get("/trucks", tags=["fleet"])
    def list_trucks(
        request: Request,
        available: bool = Query(False, description="Only trucks that can take an order now"),
        depot: DepotCode | None = None,
    ) -> list[dict]:
        return service(request).list_trucks(available, depot)

    @app.post("/orders/route", tags=["orders"], status_code=201)
    def route_order(request: Request, order: Order) -> JSONResponse:
        outcome = service(request).route(order)
        headers = {"Idempotent-Replayed": "true"} if outcome.status == "replayed" else None
        return JSONResponse(status_code=outcome.http_status, content=outcome.body, headers=headers)

    @app.post("/orders/route-batch", tags=["orders"])
    def route_batch(request: Request, batch: BatchRequest) -> JSONResponse:
        limit = settings.max_batch_size
        if len(batch.orders) > limit:
            return JSONResponse(status_code=422, content={
                "error": "batch_too_large",
                "message": f"A batch can hold at most {limit} orders; got {len(batch.orders)}.",
            })
        return JSONResponse(status_code=200, content=service(request).route_batch(batch.orders))

    @app.get("/assignments", tags=["assignments"])
    def list_assignments(
        request: Request, status: Literal["assigned", "completed", "cancelled"] | None = None,
    ) -> list[dict]:
        return service(request).list_assignments(status)

    @app.get("/assignments/{order_id}", tags=["assignments"])
    def get_assignment(request: Request, order_id: str) -> dict:
        return service(request).get_assignment(order_id)

    @app.delete("/assignments/{order_id}", tags=["assignments"])
    def cancel_assignment(request: Request, order_id: str) -> dict:
        return service(request).cancel(order_id)

    @app.post("/assignments/{order_id}/complete", tags=["assignments"])
    def complete_assignment(request: Request, order_id: str) -> dict:
        return service(request).complete(order_id)

    return app


app = create_app()
