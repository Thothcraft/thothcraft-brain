"""
Application startup utilities.

Handles initialization of background services like database health monitoring.
"""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from server.db_health_monitor import start_database_health_monitor, stop_database_health_monitor
from server.utils.logging_utils import logger
from server.init_db import initialize_database
from server.optimize_db import optimize_database

async def async_db_init():
    """Async wrapper for database initialization."""
    try:
        # initialize_database uses synchronous psycopg2. Running it directly in
        # this coroutine blocks Uvicorn's event loop and prevents Railway's
        # health check from responding when the database is slow or reconnecting.
        initialized = await asyncio.to_thread(initialize_database)
        if initialized:
            logger.info("Database initialization completed successfully")
            # Run optimization after initialization
            try:
                if await asyncio.to_thread(optimize_database):
                    logger.info("Database optimization completed successfully")
                else:
                    logger.warning("Database optimization completed with warnings")
            except Exception as e:
                logger.warning(f"Database optimization error: {e}")
        else:
            logger.error("Database initialization failed")
    except Exception as e:
        logger.error(f"Async database initialization error: {e}")

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Application lifespan manager.
    
    Handles startup and shutdown events for the FastAPI application.
    """
    # Startup
    logger.info("Starting application...")
    
    # Initialize database tables
    try:
        logger.info("Initializing database tables...")
        # Run database initialization in background to avoid blocking startup
        asyncio.create_task(async_db_init())
        logger.info("Database initialization scheduled")
    except Exception as e:
        logger.error(f"Database initialization error: {e}")
        # Continue without DB init - don't crash the app
    
    # Start database health monitoring
    try:
        await start_database_health_monitor()
        logger.info("Database health monitor started successfully")
    except Exception as e:
        logger.error(f"Failed to start database health monitor: {e}")
        # Continue without health monitor - don't crash the app

    builder_task = None
    try:
        from server.db import SessionLocal
        from server.v1.context_builder import context_builder_loop
        builder_task = asyncio.create_task(context_builder_loop(SessionLocal))
    except Exception as e:
        logger.error(f"Failed to start context builder: {e}")

    # Edge services (BR-F4/F6): outbound cloud tunnel + MQTT ingest. Each is
    # gated on its own env config and fails independently — the app still
    # serves without them.
    edge_stops = []
    tunnel_task = None
    try:
        from server import profiles as _profiles
        profile = getattr(app.state, "profile", None) or _profiles.current()
        if profile in ("edge", "full"):
            from server.db import SessionLocal
            from server.edge import mqtt_ingest, tunnel_client
            ing = mqtt_ingest.start(SessionLocal)
            if ing is not None:
                edge_stops.append(ing.stop)
            tun = tunnel_client.start(app)
            if tun is not None:
                tunnel_client_obj, tunnel_task = tun
                edge_stops.append(tunnel_client_obj.stop)
            from server.edge import mdns
            adv = mdns.start()
            if adv is not None:
                edge_stops.append(adv.stop)
    except Exception as e:
        logger.error(f"Edge service startup failed: {e}")

    logger.info("Application startup complete")

    yield

    if tunnel_task is not None:
        tunnel_task.cancel()
    for stop in edge_stops:
        try:
            stop()
        except Exception:
            pass
    
    # Shutdown
    logger.info("Shutting down application...")

    if builder_task is not None:
        builder_task.cancel()
    
    # Stop database health monitoring
    try:
        await stop_database_health_monitor()
        logger.info("Database health monitor stopped successfully")
    except Exception as e:
        logger.error(f"Error stopping database health monitor: {e}")
    
    logger.info("Application shutdown complete")

def create_app_with_lifespan() -> FastAPI:
    """
    Create FastAPI app with lifespan management.
    
    Returns:
        FastAPI: Application instance with lifespan events configured
    """
    from fastapi import FastAPI
    
    app = FastAPI(
        title="AI-Powered Backend API",
        description="Backend API for AI-powered research platform",
        version="1.0.0",
        lifespan=lifespan
    )
    
    return app
