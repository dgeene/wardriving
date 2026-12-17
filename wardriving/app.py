"""Application factory. Database/storage work happens only during lifespan."""
from contextlib import asynccontextmanager
from datetime import timezone

from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.templating import Jinja2Templates

from .cli import migration_config
from .config import PACKAGE, STATIC, Settings
from .db import create_db_engine, sqlite_url
from .services.imports import ImportService
from .services.storage import ImportProblem
from .web import routes_api, routes_pages
from .web.security import LocalSecurityMiddleware
from .web.schemas import ErrorResponse


def _startup(settings):
    if not settings.database_path.is_file():
        raise RuntimeError('Initialize the database with wardriving.cli init-db before starting the app')
    engine = create_db_engine(sqlite_url(settings.database_path))
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
            head = ScriptDirectory.from_config(migration_config()).get_current_head()
            if current != head:
                raise RuntimeError('Database schema needs initialization/upgrade; run wardriving.cli init-db')
        service = ImportService(engine, settings.storage_root)
        try:
            service.recover_interrupted()
        except ImportProblem as exc:
            if exc.code != 'busy':
                raise
            # A CLI importer is active: allow readers, never mark that import stale.
        return engine, service
    except Exception:
        engine.dispose()
        raise


def _utc(value):
    return value.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC') if value else 'Unknown'


def create_app(settings: Settings | None = None):
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app):
        engine, service = await run_in_threadpool(_startup, settings)
        app.state.engine, app.state.imports = engine, service
        try:
            yield
        finally:
            await run_in_threadpool(engine.dispose)

    app = FastAPI(title='Wardriving archive', lifespan=lifespan,
                  docs_url=None, redoc_url=None,
                  responses={code: {'model': ErrorResponse} for code in (400, 403, 404, 409, 413, 415, 422, 500, 503)})
    app.state.settings = settings
    app.state.templates = Jinja2Templates(directory=str(PACKAGE / 'templates'))
    app.state.templates.env.filters['utc'] = _utc
    app.add_middleware(LocalSecurityMiddleware, max_body_bytes=settings.max_body_bytes,
                       tile_origin=settings.tile_origin)
    app.mount('/static', StaticFiles(directory=str(STATIC)), name='static')
    app.include_router(routes_api.router)
    app.include_router(routes_pages.router)

    def error_response(request, status, code, message, session_id=None):
        if request.url.path.startswith('/api/') or request.url.path == '/health':
            return JSONResponse(dict(error=code, message=message, session_id=session_id), status_code=status)
        return routes_pages.render(request, 'error.html', status_code=status,
                                   title='Request failed', message=message, session_id=session_id)

    @app.exception_handler(ImportProblem)
    async def import_error(request: Request, exc: ImportProblem):
        status = {'not_found': 404, 'busy': 409, 'retry_required': 409, 'too_large': 413,
                  'unsupported_format': 415, 'database_busy': 503}.get(exc.code, 500)
        message = str(exc) if status != 500 else 'Archive operation failed'
        return error_response(request, status, exc.code, message, exc.session_id)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return error_response(request, exc.status_code, 'request', str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Do not reflect raw request values or exception internals in errors.
        return error_response(request, 422, 'validation', 'Invalid query or path parameters')

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError):
        return error_response(request, 503, 'database', 'Database operation unavailable')

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):
        return error_response(request, 500, 'internal', 'Unexpected archive error')

    @app.get('/health')
    def health() -> dict[str, str]:
        return {'status': 'ok'}

    return app
