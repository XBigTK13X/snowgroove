import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


@pytest.fixture(scope='session')
def app(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
        # Import settings with test paths and no deployment-specific overrides.
        for key in list(os.environ):
            if key.startswith('SNOWGROOVE_'):
                patch.delenv(key)
        patch.setenv(
            'SNOWGROOVE_APP_DATA_DIR', str(tmp_path_factory.mktemp('data')) + '/'
        )
        from settings import config

        patch.setattr(config, 'postgres_url', 'sqlite://')
        # Keep server file handlers and player recovery out of the test process.
        patch.setitem(
            sys.modules, 'log', SimpleNamespace(log=logging.getLogger('tests'))
        )
        import auth
        from remote_player.remote_player import RemotePlayers

        patch.setattr(RemotePlayers, 'recover_active_sessions', lambda self: None)
        import routes

        router = APIRouter(prefix='/api')
        auth.register(router)
        routes.register(router)
        app = FastAPI()
        app.include_router(router)
        yield app


@pytest.fixture
def database(app, monkeypatch):
    from database.operation.db_internal import dbi

    # TestClient runs handlers in worker threads. Share one in-memory database
    # across those threads, but never across tests.
    engine = create_engine(
        'sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool
    )
    monkeypatch.setattr(dbi, 'engine', engine)
    monkeypatch.setattr(dbi, 'session', sessionmaker(bind=engine, autoflush=False))
    try:
        dbi.dm.BaseModel.metadata.create_all(engine)
        yield dbi
    finally:
        engine.dispose()


@pytest.fixture
def client(app, database):
    with TestClient(app) as client:
        yield client


@pytest.fixture
def admin(client):
    from api_models import User
    from db import db

    db.op.create_user(User(username='admin', permissions='admin', raw_password='test'))
    response = client.post('/api/login', data={'username': 'admin', 'password': 'test'})
    response.raise_for_status()
    client.headers['Authorization'] = f'Bearer {response.json()["access_token"]}'
    return client


@pytest.fixture
def album(database):
    from db import db

    shelf = db.op.create_shelf(
        kind='Music',
        name='Collection',
        local_path='/music',
        network_path='/shared/music',
    )
    album = db.op.create_crate(shelf.id, '/music/Artist/Album')
    with database.session() as session:
        # Insert out of playback order so a missing sort is visible.
        for disc, track, fingerprint in [(2, 1, 'c'), (1, 2, 'b'), (1, 1, 'a')]:
            session.add(
                database.dm.AudioFile(
                    crate_id=album.id, disc=disc, track=track, fingerprint=fingerprint
                )
            )
        session.commit()
    return album
