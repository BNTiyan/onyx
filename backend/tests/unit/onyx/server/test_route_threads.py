import threading

import pytest
from fastapi import APIRouter, Depends, FastAPI, Response
from fastapi.exceptions import ResponseValidationError
from fastapi.testclient import TestClient
from pydantic import BaseModel, field_validator

from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import (
    OnyxError,
    register_onyx_exception_handlers,
)
from onyx.server.route_threads import validate_responses_in_handler_thread


class _Item(BaseModel):
    name: str
    note: str | None = None


def _client(router: APIRouter) -> TestClient:
    app = FastAPI()
    register_onyx_exception_handlers(app)
    app.include_router(validate_responses_in_handler_thread(router))
    return TestClient(app)


def test_response_is_validated_in_the_thread_of_the_handler() -> None:
    threads: list[int] = []

    class Recorded(BaseModel):
        name: str

        @field_validator("name")
        @classmethod
        def record(cls, value: str) -> str:
            threads.append(threading.get_ident())
            return value

    router = APIRouter()

    @router.get("/item", response_model=Recorded)
    def read_item() -> dict[str, str]:
        threads.append(threading.get_ident())
        return {"name": "a"}

    assert _client(router).get("/item").json() == {"name": "a"}
    handler_thread, *validation_threads = threads
    assert validation_threads == [handler_thread]


def test_sync_route_keeps_its_response_options() -> None:
    router = APIRouter()

    def tag() -> str:
        return "tag"

    @router.post("/item", status_code=201, response_model_exclude_unset=True)
    def create_item(item: _Item, response: Response, tag: str = Depends(tag)) -> _Item:
        response.headers["X-Tag"] = tag
        response.set_cookie("seen", "1")
        return item

    created = _client(router).post("/item", json={"name": "a"})
    assert (created.status_code, created.json()) == (201, {"name": "a"})
    assert created.headers["X-Tag"] == "tag"
    assert created.cookies["seen"] == "1"


def test_response_object_and_empty_response_pass_through() -> None:
    router = APIRouter()

    @router.get("/text")
    def read_text() -> Response:
        return Response("plain", media_type="text/plain")

    @router.delete("/item", status_code=204)
    def delete_item() -> None:
        return None

    client = _client(router)
    assert client.get("/text").text == "plain"
    deleted = client.delete("/item")
    assert (deleted.status_code, deleted.content) == (204, b"")


def test_errors_of_the_handler_and_of_the_validation_reach_the_client() -> None:
    router = APIRouter()

    @router.get("/missing")
    def read_missing() -> _Item:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "No item")

    @router.get("/invalid", response_model=_Item)
    def read_invalid() -> dict[str, int]:
        return {"other": 1}

    client = _client(router)
    assert client.get("/missing").status_code == 404
    with pytest.raises(ResponseValidationError):
        client.get("/invalid")


def test_the_original_router_does_not_change() -> None:
    router = APIRouter()

    @router.get("/item")
    def read_item() -> _Item:
        return _Item(name="a")

    first = validate_responses_in_handler_thread(router)
    second = validate_responses_in_handler_thread(router)
    assert [route.endpoint for route in router.routes] == [read_item]  # ty: ignore[unresolved-attribute]
    assert len(first.routes) == len(second.routes) == 1
