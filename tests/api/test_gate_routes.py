"""Which requests the upload gate counts: it asks the router, and these tests pin its answers."""

import pytest
from fastapi import APIRouter, Body, FastAPI, File, Form, Request, UploadFile
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Route

from tests.api.test_gate import _FILE_PART, _FORM, _as_a_server_would
from twoface import api, gate

BUILT_IN_PAGES = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}


@pytest.fixture()
def routes():
    """The app's routes, put back as they were after the test has added its own."""
    before = list(api.app.router.routes)
    yield api.app.router.routes
    api.app.router.routes[:] = before


def _scope(method: str, path: str, root_path: str = "", **more) -> dict:
    return {"type": "http", "method": method, "path": root_path + path, "root_path": root_path, **more}


def _counted(method: str, path: str, root_path: str = "", **more) -> bool:
    return gate._takes_a_body(_scope(method, path, root_path, **more), api.app.router.routes)


def test_the_gate_counts_what_the_router_gives_to_an_upload_route():
    assert _counted("POST", "/api/verify") and _counted("POST", "/api/agent")
    for method, path in [("GET", "/api/verify"), ("PUT", "/api/verify"), ("HEAD", "/api/agent"), ("POST", "/api/verify/"),
                         ("POST", "/api/verifyx"), ("POST", "/API/verify"), ("POST", "//api/verify"), ("POST", "/x/api/verify"),
                         ("POST", "/api/health"), ("GET", "/api/health"), ("POST", "/api/scenarios/poisoned-invoice/verify"),
                         ("POST", "/api/scenarios/poisoned-invoice/agent"), ("POST", "/api/benchmark"), ("POST", "/"),
                         ("GET", "/docs"), ("GET", "/openapi.json"), ("POST", "/docs")]:
        assert not _counted(method, path), (method, path)


def test_the_gate_goes_by_the_path_the_router_uses_not_by_the_bytes_on_the_wire():
    """The server decodes "/api/%76erify" to "/api/verify" before the router sees it, and keeps
    the bytes as they came in raw_path. The router matches the decoded path, so the gate must."""
    assert _counted("POST", "/api/verify", raw_path=b"/api/%76erify")
    assert not _counted("POST", "/api/health", raw_path=b"/api/verify")


def test_asking_the_gate_changes_nothing_about_the_request():
    scope = _scope("POST", "/api/verify", raw_path=b"/api/verify", headers=[])
    before = dict(scope)
    assert gate._takes_a_body(scope, api.app.router.routes) and scope == before


def test_the_built_in_pages_still_open():
    """They are plain Starlette routes with no body_field at all: the gate must cope."""
    with TestClient(api.app) as client:
        assert [client.get(path).status_code for path in ("/docs", "/openapi.json", "/redoc")] == [200, 200, 200]


@pytest.mark.parametrize("content_type,body", [
    ("application/x-www-form-urlencoded", b"file=abc"),
    ("application/json", b'{"file": "abc"}'),
    ("text/plain", b"abc"),
    (None, b"abc"),
])
def test_an_upload_route_is_counted_whatever_the_body_claims_to_be(monkeypatch, content_type, body):
    """The form parser reads url-encoded bodies too, and a body with the wrong type is still
    read before it is refused. So the type of the body is never asked: the route decides."""
    monkeypatch.setattr(api._uploads, "in_flight", api._uploads.limit)
    headers = {"transfer-encoding": "chunked", **({"content-type": content_type} if content_type else {})}
    status, _, answer, taken = _as_a_server_would("POST", "/api/verify", headers, [body])
    assert (status, answer, taken) == (503, {"detail": gate.BUSY_MESSAGE}, [])


def test_an_upload_is_counted_when_the_app_runs_under_a_path_prefix(monkeypatch):
    """Behind a proxy that mounts the app at /x, uvicorn hands over the path /x/api/verify and
    the router strips the prefix before it matches. A gate with its own list of paths let
    every such upload through, uncounted and uncapped."""
    assert _counted("POST", "/api/verify", root_path="/x") and not _counted("POST", "/api/health", root_path="/x")
    megabyte = b"0" * (1024 * 1024)
    status, _, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "transfer-encoding": "chunked"},
                                                [_FILE_PART] + [megabyte] * 40, root_path="/x")
    assert (status, body) == (413, {"detail": gate.TOO_LARGE_MESSAGE})
    assert sum(taken) <= gate.MAX_BODY_BYTES + len(megabyte)  # cut off at the cap, not read to the end
    monkeypatch.setattr(api._uploads, "in_flight", api._uploads.limit)
    status, headers, body, taken = _as_a_server_would("POST", "/api/verify", {**_FORM, "transfer-encoding": "chunked"},
                                                      [megabyte], root_path="/x")
    assert (status, headers.get("retry-after"), taken) == (503, str(gate.RETRY_AFTER_SECONDS), [])


def _takes_a_file(name: str, file: UploadFile = File(...)) -> dict:
    return {"name": name}


def _takes_a_form_field(name: str, note: str = Form(...)) -> dict:
    return {"name": name}


def _takes_json(name: str, note: dict = Body(...)) -> dict:
    return {"name": name}


@pytest.mark.parametrize("endpoint", [_takes_a_file, _takes_a_form_field, _takes_json])
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH"])
def test_a_new_route_that_takes_a_body_is_counted_without_being_listed(monkeypatch, routes, endpoint, method):
    """Nobody has to remember to tell the gate about a new upload route, whatever its path,
    its method, or the kind of body it declares."""
    api.app.add_api_route("/api/extra/{name}", endpoint, methods=[method])
    assert _counted(method, "/api/extra/abc") and not _counted("GET", "/api/extra/abc")
    monkeypatch.setattr(api._uploads, "in_flight", api._uploads.limit)
    status, _, body, taken = _as_a_server_would(method, "/api/extra/abc", {**_FORM, "transfer-encoding": "chunked"},
                                                [b"0" * 1024] * 5)
    assert (status, body, taken) == (503, {"detail": gate.BUSY_MESSAGE}, [])
    routes[:] = [r for r in routes if getattr(r, "path", "") != "/api/extra/{name}"]
    assert not _counted(method, "/api/extra/abc")


def test_the_first_route_that_matches_decides(routes):
    """The router gives a request to the first route that matches in full, so that route says
    whether a body will be read: not a later one on the same path."""
    def no_body(name: str) -> dict:
        return {"name": name}

    api.app.add_api_route("/api/first/{name}", _takes_a_file, methods=["POST"])
    api.app.add_api_route("/api/first/{name}", no_body, methods=["POST"])
    api.app.add_api_route("/api/second/{name}", no_body, methods=["POST"])
    api.app.add_api_route("/api/second/{name}", _takes_a_file, methods=["POST"])
    assert _counted("POST", "/api/first/abc") and not _counted("POST", "/api/second/abc")


def test_routes_the_gate_cannot_see_into_are_counted(monkeypatch, routes):
    """An included router and a mounted app keep their routes to themselves. Their uploads
    used to pass uncounted. Now everything they take is counted: too careful, never too lax."""
    included = APIRouter()
    included.add_api_route("/verify", _takes_a_file, methods=["POST"])
    api.app.include_router(included, prefix="/api/v2")
    inner = FastAPI()
    inner.add_api_route("/verify", _takes_a_file, methods=["POST"])
    api.app.mount("/api/sub", inner)
    megabyte = b"0" * (1024 * 1024)
    for path in ("/api/v2/verify", "/api/sub/verify"):
        assert _counted("POST", path), path
        status, _, body, taken = _as_a_server_would("POST", path, {**_FORM, "transfer-encoding": "chunked"},
                                                    [_FILE_PART] + [megabyte] * 40)
        assert (status, body) == (413, {"detail": gate.TOO_LARGE_MESSAGE}), path
        assert sum(taken) <= gate.MAX_BODY_BYTES + len(megabyte), path
    assert not _counted("POST", "/api/health")  # the app's own routes are judged as before


def test_a_route_that_cannot_be_matched_is_an_error_not_a_free_pass(monkeypatch, routes):
    """If matching ever fails, the request must not slip through as "no body"."""
    class Broken(Route):
        def matches(self, scope):
            raise RuntimeError("cannot match")

    routes.insert(0, Broken("/api/broken", endpoint=lambda request: None))
    with pytest.raises(RuntimeError, match="cannot match"):
        _counted("POST", "/api/verify")


def test_every_route_is_one_the_gate_can_judge():
    """The gate counts a request when its route declares a body (a File, Form or Body parameter).
    Three kinds of route would read a body that nothing counts or caps: one that takes the raw
    Request, one with a route class of its own (its handler can read the body by hand), and a
    plain Starlette route. And a mounted app or an included router is counted whole, body or
    not, which is rarely what its author wants. If you need any of these, extend _takes_a_body
    first, then this test."""
    def takes_the_request(dependant) -> bool:
        return bool(dependant.request_param_name or dependant.http_connection_param_name
                    or any(takes_the_request(d) for d in dependant.dependencies))

    for route in api.app.routes:
        if type(route) is APIRoute:
            assert not takes_the_request(route.dependant), f"{route.path} takes the raw Request"
        else:
            # Only FastAPI's own pages may be anything else, and they only answer GET.
            assert type(route) is Route, f"{route!r} is a mounted app, an included router or a route class of its own"
            assert route.path in BUILT_IN_PAGES and route.methods <= {"GET", "HEAD"}, f"{route.path} {route.methods}"


@pytest.mark.parametrize("kind", ["raw request", "own route class", "starlette route", "included router", "mounted app",
                                  "post on a built-in page"])
def test_that_check_notices_each_kind_of_route_it_warns_about(routes, kind):
    async def by_hand(request: Request) -> dict:
        return {"size": len(await request.body())}

    class ReadsByHand(APIRoute):
        pass

    if kind == "raw request":
        api.app.add_api_route("/api/raw", by_hand, methods=["POST"])
    elif kind == "own route class":
        routes.append(ReadsByHand("/api/own", lambda: {}, methods=["POST"]))
    elif kind == "starlette route":
        routes.append(Route("/api/plain", endpoint=by_hand, methods=["POST"]))
    elif kind == "included router":
        extra = APIRouter()
        extra.add_api_route("/verify", _takes_a_file, methods=["POST"])
        api.app.include_router(extra, prefix="/api/v2")
    elif kind == "mounted app":
        api.app.mount("/api/sub", FastAPI())
    else:
        routes.append(Route("/docs", endpoint=by_hand, methods=["POST"]))
    with pytest.raises(AssertionError):
        test_every_route_is_one_the_gate_can_judge()


# --- the built web app's files -----------------------------------------------------------

@pytest.fixture()
def web_dist(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>app</html>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("not for the web")
    monkeypatch.setattr(api, "WEB_DIST", dist)
    return dist


def test_the_web_app_sends_its_own_files_and_index_html_for_everything_else(web_dist):
    assert api._web_file("assets/app.js") == (web_dist / "assets" / "app.js").resolve()
    for path in ("", "benchmark", "assets", "assets/missing.js", "../secret.txt", "assets/../../secret.txt"):
        assert api._web_file(path) == web_dist / "index.html", path


@pytest.mark.parametrize("path", ["\x00", "a\x00b", "a" * 300, "assets/" + "b" * 5000, "a/" * 3000])
def test_a_path_the_file_system_refuses_gets_index_html_not_an_error(web_dist, path):
    """A null byte in the path, or a name too long for the file system, used to be an HTTP 500."""
    assert api._web_file(path) == web_dist / "index.html"
