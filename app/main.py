"""One process serves everything: REST API, MCP server, Genie and the web app."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route

from . import api, db, mcp_server
from .errors import TwiggyError
from .genie import routes as genie_routes

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)

mcp_endpoint = mcp_server.asgi_app()


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.start()
    async with mcp_server.server.session_manager.run():
        yield
    db.pool.close()


app = FastAPI(title="Twiggy Commerce API", version="1.0.0", lifespan=lifespan)
# Browser-based MCP clients call /mcp from other origins. Cookies are never allowed cross-origin.
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
                   expose_headers=["Mcp-Session-Id", "WWW-Authenticate"], allow_credentials=False)


@app.exception_handler(TwiggyError)
async def business_error(_: Request, error: TwiggyError):
    return JSONResponse(error.as_dict(), status_code=error.status)


@app.exception_handler(RequestValidationError)
async def bad_input(_: Request, error: RequestValidationError):
    first = error.errors()[0]
    field = ".".join(str(p) for p in first["loc"][1:]) or "body"
    return JSONResponse({"error": "BAD_INPUT", "message": f"{field}: {first['msg']}"}, status_code=422)


@app.api_route("/healthz", methods=["GET", "HEAD"], include_in_schema=False)
def health():
    """For uptime monitors. It leaves the database alone, so a serverless one can go idle between visits."""
    return {"ok": True}


@app.get("/healthz/db")
def database_health():
    return {"ok": True, "dishes": db.one("SELECT count(*) AS n FROM dishes")["n"]}


app.include_router(api.router)
app.include_router(genie_routes.router)
app.router.routes.append(Route("/mcp", endpoint=mcp_endpoint))
app.router.routes.append(Route("/mcp/", endpoint=mcp_endpoint))
app.mount("/", StaticFiles(directory=db.ROOT / "web", html=True), name="web")
