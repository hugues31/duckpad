"""Whole JSON bodies are compressed; streams and downloads keep their framing."""

import asyncio
import gzip
import json

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from duckpad.api import http
from duckpad.api.http import COMPRESSED_IN_THREAD, COMPRESSED_MINIMUM, JSONCompression, accepts_gzip


def columns(count=333):
    """The column list a status repeats for each output of a wide result."""
    return [{"name": f"temperature_{i:04d}_c", "type": "DOUBLE"} for i in range(count)]


COLUMNS = columns()
CSV = b"id,value\n" + b"".join(b"%d,%d\n" % (i, i * 7) for i in range(5000))


async def wide(request):
    return JSONResponse({"columns": columns(int(request.query_params.get("count", 333)))})


async def small(request):
    return JSONResponse({"ok": True})


async def chunked(request):
    async def parts():
        for line in range(3):
            yield json.dumps({"line": line, "columns": COLUMNS}) + "\n"

    return StreamingResponse(parts(), media_type=request.query_params["type"])


async def download(request):
    return Response(CSV, media_type="text/csv")


async def precompressed(request):
    return Response(
        gzip.compress(json.dumps(COLUMNS).encode()),
        media_type="application/json",
        headers={"Content-Encoding": "gzip"},
    )


@pytest.fixture
def client():
    routes = [
        Route("/wide", wide),
        Route("/small", small),
        Route("/chunked", chunked),
        Route("/download", download),
        Route("/precompressed", precompressed),
    ]
    with TestClient(JSONCompression(Starlette(routes=routes))) as client:
        yield client


def raw(client, path, encoding="gzip", **params):
    with client.stream("GET", path, params=params, headers={"Accept-Encoding": encoding}) as response:
        return response, b"".join(response.iter_raw())


def test_whole_json_bodies_are_compressed_for_clients_that_accept_gzip(client):
    response, body = raw(client, "/wide")
    assert response.headers["content-encoding"] == "gzip"
    assert response.headers["vary"] == "Accept-Encoding"
    assert int(response.headers["content-length"]) == len(body)
    plain = json.dumps({"columns": COLUMNS}, separators=(",", ":")).encode()
    assert gzip.decompress(body) == plain
    assert len(body) * 10 < len(plain)
    for refused in ("identity", "deflate", "gzip;q=0"):
        response, body = raw(client, "/wide", refused)
        assert "content-encoding" not in response.headers
        assert json.loads(body) == {"columns": COLUMNS}


def test_small_bodies_streams_downloads_and_encoded_bodies_pass_through(client):
    response, body = raw(client, "/small")
    assert "content-encoding" not in response.headers and len(body) < COMPRESSED_MINIMUM
    assert json.loads(body) == {"ok": True}
    # Streams reach the client as they are produced, whatever their type.
    for media_type in ("application/x-ndjson", "application/json"):
        response, body = raw(client, "/chunked", type=media_type)
        assert "content-encoding" not in response.headers
        assert [json.loads(line)["line"] for line in body.splitlines()] == [0, 1, 2]
    # A download keeps its length, which the browser's progress reads.
    response, body = raw(client, "/download")
    assert "content-encoding" not in response.headers
    assert int(response.headers["content-length"]) == len(CSV) and body == CSV
    response, body = raw(client, "/precompressed")
    assert response.headers["content-encoding"] == "gzip"
    assert json.loads(gzip.decompress(body)) == COLUMNS


def test_large_bodies_are_compressed_outside_the_event_loop(client, monkeypatch):
    threads = []
    compress = http.compress_body

    def recorded(body):
        try:
            asyncio.get_running_loop()
            threads.append("event loop")
        except RuntimeError:
            threads.append("worker")
        return compress(body)

    monkeypatch.setattr(http, "compress_body", recorded)
    assert COMPRESSED_MINIMUM <= len(json.dumps({"columns": columns(40)})) < COMPRESSED_IN_THREAD
    assert len(json.dumps({"columns": columns(1000)})) >= COMPRESSED_IN_THREAD
    for count in (40, 1000):
        assert raw(client, "/wide", count=count)[0].headers["content-encoding"] == "gzip"
    # Compressing a few kilobytes costs less than handing them to a thread.
    assert threads == ["event loop", "worker"]


@pytest.mark.parametrize(
    ("header", "accepted"),
    [
        ("gzip", True),
        ("gzip, deflate, br, zstd", True),
        ("GZIP", True),
        ("deflate, gzip;q=0.5", True),
        ("gzip; q=1.0", True),
        ("", False),
        ("identity", False),
        ("x-gzip", False),
        ("gzip;q=0", False),
        ("br;q=1, gzip;q=0.000", False),
        ("gzip;q=high", False),
    ],
)
def test_gzip_negotiation(header, accepted):
    assert accepts_gzip(header) is accepted
