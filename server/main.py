import logging
import re
import sys
import traceback
from time import perf_counter
from fastapi import FastAPI, Request, Response, status, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.openapi.docs import get_swagger_ui_html, get_redoc_html
from fastapi.openapi.utils import get_openapi
from typing import Dict, Any, Optional, Callable
from pathlib import Path
import os
import json
from server.services import start_scheduler
from server.logging_config import setup_logging, get_logger, log_performance, log_request_details
from server.utils.logging_utils import (
    log_request_start, 
    log_response,
    log_error,
    log_request_payload
)
from server.startup import lifespan

# Setup enhanced logging with fallback
try:
    setup_logging()
    logger = get_logger(__name__)
    logger.info("Enhanced logging configured successfully")
except Exception as e:
    # Fallback to basic logging if enhanced setup fails
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=[
            logging.StreamHandler(sys.stderr),
            logging.FileHandler('logs/basic.log')
        ]
    )
    logger = logging.getLogger(__name__)
    logger.warning(f"Enhanced logging failed, using basic logging: {str(e)}")

# Create logs directory if it doesn't exist
log_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'logs')
os.makedirs(log_dir, exist_ok=True)

# Configure root logger
root_logger = logging.getLogger()
root_logger.setLevel(logging.DEBUG)

# Clear any existing handlers
for handler in root_logger.handlers[:]:
    root_logger.removeHandler(handler)
    handler.close()

# Custom formatter that handles missing request_id
class RequestIdFormatter(logging.Formatter):
    def format(self, record):
        if not hasattr(record, 'request_id'):
            record.request_id = 'NO_REQUEST_ID'
        return super().format(record)

# Create formatters
file_formatter = RequestIdFormatter(
    '%(asctime)s - %(name)s - %(levelname)s - [%(request_id)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
console_formatter = logging.Formatter(
    '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    datefmt='%H:%M:%S'
)

# File handler for all logs
file_handler = logging.FileHandler(os.path.join(log_dir, 'server.log'))
file_handler.setLevel(logging.DEBUG)
file_handler.setFormatter(file_formatter)

# Console handler for WARNING and above
console_handler = logging.StreamHandler(sys.stderr)
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(console_formatter)

# Add handlers to root logger
root_logger.addHandler(file_handler)
root_logger.addHandler(console_handler)

# Create app logger
app_logger = logging.getLogger('thoth')
app_logger.setLevel(logging.DEBUG)

# Add custom filter to ensure request_id is set
class RequestIdFilter(logging.Filter):
    def __init__(self, request_id='NO_REQUEST_ID'):
        super().__init__()
        self.request_id = request_id
        
    def filter(self, record):
        if not hasattr(record, 'request_id'):
            record.request_id = self.request_id
        return True

# Configure app logger with custom formatter
formatter = RequestIdFormatter(
    '%(asctime)s - %(name)s - %(levelname)s - [%(request_id)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)

# Create a default request ID filter
default_filter = RequestIdFilter()

# Configure file handler for the app logger
file_handler = logging.FileHandler(os.path.join(log_dir, 'thoth.log'))
file_handler.setLevel(logging.DEBUG)
file_handler.setFormatter(formatter)
file_handler.addFilter(default_filter)

# Configure console handler for the app logger
console_handler = logging.StreamHandler(sys.stderr)
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(console_formatter)
console_handler.addFilter(default_filter)

# Clear existing handlers and add the new ones
app_logger.handlers = [file_handler, console_handler]

# Set propagate to False to prevent duplicate logs
app_logger.propagate = False

# Log startup information
app_logger.info("=" * 80)
app_logger.info("Starting Thoth Backend Server")
app_logger.info(f"Python version: {sys.version}")
app_logger.info(f"Working directory: {os.getcwd()}")
app_logger.info(f"Log directory: {log_dir}")
app_logger.info("=" * 80)

# Application metadata
APP_TITLE = "AI-Powered Backend API"
APP_DESCRIPTION = """
A FastAPI-based backend service
"""
APP_VERSION = "1.0.0"
API_PREFIX = "/api"

# Initialize FastAPI with custom OpenAPI configuration and lifespan
def create_app(profile: Optional[str] = None) -> FastAPI:
    """Build the brain for BRAIN_PROFILE cloud|edge|full (BR-N7)."""
    from server import capabilities, profiles
    profile = profiles.current(profile)
    app = FastAPI(
        title=APP_TITLE,
        description=APP_DESCRIPTION,
        version=APP_VERSION,
        docs_url=None,  # Disable default docs
        redoc_url=None,  # Disable default redoc
        openapi_url=f"{API_PREFIX}/openapi.json",
        lifespan=lifespan,  # Add lifespan management for database health monitor
        contact={
            "name": "Gad Gad",
            "email": "ggad@uwo.ca"
        },
        license_info={
            "name": "MIT",
            "url": "https://opensource.org/licenses/MIT"
        },
        openapi_tags=[
            {
                "name": "auth",
                "description": "Authentication and user management endpoints"
            },
            {
                "name": "files",
                "description": "File upload and management endpoints"
            },
            {
                "name": "ai",
                "description": "AI-powered query endpoints"
            },
            {
                "name": "devices",
                "description": "Device management and tracking"
            },
            {
                "name": "twilio",
                "description": "Twilio webhook endpoints"
            }
        ]
    )

    # Custom OpenAPI schema
    def custom_openapi():
        if app.openapi_schema:
            return app.openapi_schema
    
        openapi_schema = get_openapi(
            title=APP_TITLE,
            version=APP_VERSION,
            description=APP_DESCRIPTION,
            routes=app.routes,
        )
    
        # Add error responses to all endpoints
        for path in openapi_schema["paths"].values():
            for method in path.values():
                if "responses" not in method:
                    method["responses"] = {}
                if "400" not in method["responses"]:
                    method["responses"]["400"] = {
                        "description": "Bad Request",
                        "content": {"application/json": {"example": {"detail": "Invalid request data"}}}
                    }
                if "401" not in method["responses"]:
                    method["responses"]["401"] = {
                        "description": "Unauthorized",
                        "content": {"application/json": {"example": {"detail": "Not authenticated"}}}
                    }
                if "403" not in method["responses"]:
                    method["responses"]["403"] = {
                        "description": "Forbidden",
                        "content": {"application/json": {"example": {"detail": "Not enough permissions"}}}
                    }
                if "404" not in method["responses"]:
                    method["responses"]["404"] = {
                        "description": "Not Found",
                        "content": {"application/json": {"example": {"detail": "Item not found"}}}
                    }
                if "422" not in method["responses"]:
                    method["responses"]["422"] = {
                        "description": "Validation Error",
                        "content": {"application/json": {"example": {"detail": [{"loc": ["string", 0], "msg": "string", "type": "string"}]}}}
                    }
    
        app.openapi_schema = openapi_schema
        return app.openapi_schema

    app.openapi = custom_openapi

    # Custom docs endpoints
    @app.get("/api-docs", include_in_schema=False)
    async def custom_swagger_ui_html():
        return get_swagger_ui_html(
            openapi_url=app.openapi_url,
            title=f"{app.title} - Swagger UI",
            oauth2_redirect_url=app.swagger_ui_oauth2_redirect_url,
            swagger_js_url="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js",
            swagger_css_url="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css",
        )

    @app.get("/api-redoc", include_in_schema=False)
    async def redoc_html():
        return get_redoc_html(
            openapi_url=app.openapi_url,
            title=f"{app.title} - ReDoc",
            redoc_js_url="https://cdn.jsdelivr.net/npm/redoc@next/bundles/redoc.standalone.js",
        )

    # List of allowed origins for CORS with credentials
    ALLOWED_ORIGINS = [
        "http://localhost:3000",  # thothHUB local
        "http://localhost:3001",  # Education Portal
        "http://localhost:3002",  # Website
        "http://localhost:5000",  # Edge node local dashboard
        "http://127.0.0.1:5000",
        "https://thothcraft.com",
        "https://www.thothcraft.com",
        "https://thothcraft.org",
        "https://www.thothcraft.org",
        "https://api.thothcraft.com",
        "https://hub.thothcraft.com",
        "https://portal.thothcraft.com",
        "https://research.thothcraft.com",
        "https://thoth-frontend-sable.vercel.app",
        "https://portal-three-rho.vercel.app",  # thothHUB on Vercel
        "https://web-production-d7d37.up.railway.app",  # Backend domain
    ]

    # Extra origins can be injected at deploy time without a code change, e.g.
    # CORS_EXTRA_ORIGINS="https://staging.thothcraft.com,https://preview.vercel.app"
    ALLOWED_ORIGINS += [
        origin.strip().rstrip("/")
        for origin in os.getenv("CORS_EXTRA_ORIGINS", "").split(",")
        if origin.strip()
    ]

    # Origin patterns trusted in addition to the explicit list:
    #   - any *.thothcraft.com / *.thothcraft.org host (api, hub, portal, research)
    #   - any *.vercel.app preview deployment
    #   - any *.local mDNS edge node (thoth-<name>.local dashboards)
    #   - localhost / 127.0.0.1 on any port (local dev + edge dashboard)
    ALLOWED_ORIGIN_REGEX = (
        r"^https?:\/\/"
        r"(([a-zA-Z0-9-]+\.)*(thothcraft\.com|thothcraft\.org|vercel\.app|local)"
        r"|localhost|127\.0\.0\.1)"
        r"(:\d+)?$"
    )

    _ORIGIN_REGEX = re.compile(ALLOWED_ORIGIN_REGEX)


    def _origin_allowed(origin: Optional[str]) -> bool:
        """Single source of truth for CORS origin checks (middleware + OPTIONS)."""
        if not origin:
            return False
        normalized = origin.rstrip("/")
        return normalized in ALLOWED_ORIGINS or bool(_ORIGIN_REGEX.match(normalized))


    # --------------------------------------------------
    # Enhanced CORS middleware - MUST BE ADDED FIRST
    # --------------------------------------------------
    app.add_middleware(
        CORSMiddleware,
        allow_origins=ALLOWED_ORIGINS,  # Specific origins
        allow_origin_regex=ALLOWED_ORIGIN_REGEX,
        allow_credentials=True,  # Allow credentials for specific origins
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],  # Explicitly list methods
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Accept",
            "Origin",
            "X-Requested-With",
            "X-CSRF-Token",
            "X-Request-ID",
            "X-Api-Version",
        ],
        expose_headers=[
            "Content-Range",
            "X-Total-Count",
            "Link",
            "X-Request-Id",
            "X-Response-Time",
        ],
        max_age=3600,  # 1 hour
    )

    # --------------------------------------------------
    # Global logging middleware
    # --------------------------------------------------
    from time import perf_counter

    @app.middleware("http")
    async def global_logging_middleware(request: Request, call_next):
        """Middleware that logs every request and response with latency."""
        import uuid
        request_id = str(uuid.uuid4())
        start = perf_counter()
        endpoint = request.url.path

        # Add request ID to logger context
        logger = logging.LoggerAdapter(app_logger, {'request_id': request_id})

        # Skip logging for health checks to reduce noise
        if endpoint == "/health":
            return await call_next(request)

        # Request bodies can contain credentials, precise location, and raw sensor
        # data. Keep logs useful for traffic diagnosis without recording payloads.
        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit():
            body_summary = f"<{content_length} bytes>"
        elif request.headers.get("transfer-encoding"):
            body_summary = "<streamed body>"
        else:
            body_summary = "<no body>"

        # Log the request with additional context
        client_ip = request.client.host if request.client else "unknown"
        user_agent = request.headers.get('user-agent', 'unknown')

        logger.info(
            "[REQ] %s %s from %s | UA: %s | Body: %s",
            request.method,
            endpoint,
            client_ip,
            user_agent,
            body_summary
        )

        try:
            response = await call_next(request)
            duration_ms = (perf_counter() - start) * 1000

            # Log response summary
            status_code = getattr(response, "status_code", "<no response>")
            logger.info(
                "[RESP] %s %s -> %d | %.2f ms",
                request.method,
                endpoint,
                status_code,
                duration_ms
            )

            # Warn if response time is too slow (> 5 seconds)
            if duration_ms > 5000:
                logger.warning(
                    "[SLOW] %s %s took %.2f ms - consider optimization",
                    request.method,
                    endpoint,
                    duration_ms
                )

            # Add request ID to response headers
            response.headers["X-Request-ID"] = request_id

            # Never allow shared/browser caches to store authenticated API
            # responses — device data and predictions are private per-account.
            if request.headers.get("Authorization") or request.cookies.get("thoth_session"):
                response.headers["Cache-Control"] = "no-store"
                response.headers["Pragma"] = "no-cache"

            return response

        except Exception as exc:
            duration_ms = (perf_counter() - start) * 1000
            logger.error(
                "[ERROR] %s %s failed after %.2f ms: %s\n%s",
                request.method,
                endpoint,
                duration_ms,
                str(exc),
                traceback.format_exc()
            )
            raise

    # Root endpoint
    @app.get("/")
    async def root():
        return {
            "message": "Welcome to the AI-Powered Backend API",
            "status": "operational",
            "documentation": {
                "swagger": "/docs",
                "redoc": "/redoc",
                "openapi_schema": "/openapi.json"
            }
        }

    # Health check endpoint (outside /api prefix for deployment health checks)
    @app.get("/health")
    async def health():
        return {
            "ok": True,
            "profile": profile,
            "status": "healthy",
            "timestamp": str(perf_counter()),
            "version": APP_VERSION
        }

    # Global OPTIONS handler for CORS preflight requests.
    # Uses the same origin policy as CORSMiddleware so regex-matched origins
    # (*.thothcraft.com, *.thothcraft.org, *.local, localhost:any-port) are not
    # rejected here after passing the middleware.
    @app.options("/{path:path}")
    async def options_handler(path: str, request: Request):
        """Handle CORS preflight requests for all paths."""
        origin = request.headers.get("Origin")
        if _origin_allowed(origin):
            return Response(
                status_code=200,
                headers={
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS, PATCH",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type, Accept, Origin, X-Requested-With, X-CSRF-Token, X-Request-ID, X-Api-Version",
                    "Access-Control-Allow-Credentials": "true",
                    "Access-Control-Max-Age": "600",
                }
            )
        return Response(status_code=400)

    # Include API router with /api prefix
    # Versioned public API (Architecture v3.0, section 9.2) - the contract
    # Whispy, Thoth, thothHUB, and mobile converge on.

    # Start the scheduler when the application starts
    profiles.mount(app, profile, API_PREFIX)
    app.state.profile = profile
    capabilities.install(app, profile)
    return app


app = create_app()
start_scheduler()

if __name__ == "__main__":
    """Entry point for running the backend with optional CLI arguments.

    Examples
    --------
    Local development on a different port:
        python -m server.main --port 7051

    Explicit host & disable reload (e.g. in production):
        python -m server.main --host 0.0.0.0 --port 8000 --no-reload
    """
    import uvicorn
    import os
    import argparse

    parser = argparse.ArgumentParser(description="Run Thoth backend server")
    parser.add_argument("--host", default="0.0.0.0", help="Interface to bind (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, help="Port to listen on (default: env PORT or 7050)")
    parser.add_argument("--server", choices=["LOCAL", "PRODUCTION"], default="LOCAL", help="Environment label (reserved, currently informational)")
    parser.add_argument("--no-reload", action="store_true", help="Disable auto-reload (useful for prod)")
    args = parser.parse_args()

    # Determine port precedence: CLI > env PORT > default
    port = args.port if args.port is not None else int(os.getenv("PORT", 7050))

    uvicorn.run(
        "server.main:app",
        host=args.host,
        port=port,
        reload=not args.no_reload,
        timeout_keep_alive=300,
        proxy_headers=True,
    )
