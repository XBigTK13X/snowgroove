import asyncio
from contextlib import asynccontextmanager
import faulthandler
import os
import signal
import socket
import threading
import time

import anyio
from fastapi import APIRouter, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
import soco.config

import auth
from log import log
import routes
from settings import config

faulthandler.register(signal.SIGUSR1)
socket.setdefaulttimeout(10.0)
soco.config.REQUEST_TIMEOUT = 5.0

config.validate(log)


def _start_event_loop_watchdog(loop):
    def watchdog_loop():
        while True:
            time.sleep(30.0)
            heartbeat = threading.Event()
            try:
                loop.call_soon_threadsafe(heartbeat.set)
            except RuntimeError:
                return
            if not heartbeat.wait(timeout=10.0):
                log.critical(
                    'Event loop unresponsive for 10s. Dumping stack traces and exiting.'
                )
                faulthandler.dump_traceback()
                os._exit(1)

    watchdog_thread = threading.Thread(target=watchdog_loop, daemon=True)
    watchdog_thread.start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    limiter = anyio.to_thread.current_default_thread_limiter()
    limiter.total_tokens = 200
    running_loop = asyncio.get_running_loop()
    _start_event_loop_watchdog(running_loop)
    yield


app = FastAPI(
    title='snowgroove',
    version=f'{config.server_version}',
    lifespan=lifespan,
    swagger_ui_parameters={
        'syntaxHighlight': False,
        'operationsSorter': 'alpha',
        'apisSorter': 'alpha',
        'tryItOutEnabled': True,
    },
    openapi_url='/api/docs/openapi.json',
    docs_url='/api/docs/swagger',
    redoc_url='/api/docs/redoc',
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=['*'],
    allow_credentials=True,
    allow_methods=['*'],
    allow_headers=['*'],
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    exc_str = f'{exc}'.replace('\n', ' ').replace('   ', ' ')
    log.error(f'{request}: {exc_str}')
    content = {'status_code': 10422, 'message': exc_str, 'data': None}
    return JSONResponse(
        content=content, status_code=status.HTTP_422_UNPROCESSABLE_ENTITY
    )


api_router = APIRouter(prefix='/api')

if not os.environ.get('SNOWGROOVE_WEB_API_URL'):

    @app.get('/', response_class=RedirectResponse, include_in_schema=False)
    def serve_web_app():
        return config.frontend_url


auth.register(router=api_router)
routes.register(router=api_router)

app.include_router(api_router)

log.info(
    f'snowgroove server v{config.server_version} [{config.server_build_dev_number}] built {config.server_build_date} now running.'
)
