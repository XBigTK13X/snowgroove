def test_catalog_requires_login(client):
    assert client.get('/api/heartbeat').json() == {'alive': True}
    assert client.get('/api/shelf/list').status_code == 401


def test_shelf_lifecycle(admin):
    shelf = {
        'kind': 'Music',
        'name': 'Collection',
        'local_path': '/music',
        'network_path': '/shared/music',
    }
    created = admin.post('/api/shelf', json=shelf).raise_for_status().json()
    shelf_id = created['id']
    admin.post(
        '/api/shelf', json={**shelf, 'id': shelf_id, 'name': 'Live'}
    ).raise_for_status()
    shelves = admin.get('/api/shelf/list').raise_for_status().json()
    assert [(item['id'], item['name']) for item in shelves] == [(shelf_id, 'Live')]

    admin.delete(f'/api/shelf/{shelf_id}').raise_for_status()
    assert admin.get('/api/shelf/list').json() == []


def test_browse_shelf_to_album(admin, album):
    def browse(**params):
        return admin.get('/api/crate', params=params).raise_for_status().json()

    roots = browse(shelf_id=album.shelf_id)
    assert roots['kind'] == 'crate-list'
    (artist,) = roots['items']
    assert artist['title'] == 'Artist'
    (child,) = browse(crate_id=artist['id'])['item']['children']
    assert child['id'] == album.id
    tracks = browse(crate_id=child['id'])['item']['audio_files']
    assert [track['fingerprint'] for track in tracks] == ['a', 'b', 'c']
    assert all(track['artist_crate_id'] == artist['id'] for track in tracks)


def create_playlist(client, fingerprints):
    response = client.post(
        '/api/playlist', json={'name': 'Mix', 'audio_file_fingerprints': fingerprints}
    )
    return response.raise_for_status().json()


def test_playlist_tracks_follow_fingerprints_after_catalog_changes(
    admin, album, database
):
    playlist = create_playlist(admin, ['b', 'c', 'a'])

    def tracks():
        response = admin.get('/api/playlist', params={'playlist_id': playlist['id']})
        return response.raise_for_status().json()['audio_files']

    original = tracks()
    assert [track['fingerprint'] for track in original] == ['b', 'c', 'a']
    with database.session() as session:
        session.delete(session.get(database.dm.AudioFile, original[0]['id']))
        session.commit()
    assert [track['fingerprint'] for track in tracks()] == ['c', 'a']

    with database.session() as session:
        session.add(
            database.dm.AudioFile(
                crate_id=album.id, fingerprint='b', title='Remastered'
            )
        )
        session.commit()
    restored = tracks()
    assert [track['fingerprint'] for track in restored] == ['b', 'c', 'a']
    assert restored[0]['title'] == 'Remastered'


def test_playlist_add_uses_latest_version_and_skips_duplicates(admin, album):
    playlist = create_playlist(admin, ['a'])
    for fingerprint in ['b', 'c', 'b']:
        admin.post(
            '/api/playlist/song',
            json={'playlist_id': playlist['id'], 'audio_file_fingerprint': fingerprint},
        ).raise_for_status()

    (latest,) = (
        admin.get('/api/playlist/list', params={'flatten': True})
        .raise_for_status()
        .json()
    )
    assert latest['version'] == playlist['version'] + 2
    response = admin.get('/api/playlist', params={'playlist_id': playlist['id']})
    current = response.raise_for_status().json()
    assert current['id'] == latest['id']
    assert [track['fingerprint'] for track in current['audio_files']] == ['a', 'b', 'c']
