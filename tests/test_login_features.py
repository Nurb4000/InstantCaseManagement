"""The feature list on the public landing/login page is opt-in."""
FEATURES_HEADING = '<h3 class="mb-4">Features</h3>'


def test_login_page_hides_features_by_default(client, monkeypatch):
    monkeypatch.delenv('MARKETING_ENABLED', raising=False)
    html = client.get('/').get_data(as_text=True)
    assert FEATURES_HEADING not in html


def test_login_page_hides_features_when_disabled(client, monkeypatch):
    monkeypatch.setenv('MARKETING_ENABLED', 'false')
    html = client.get('/').get_data(as_text=True)
    assert FEATURES_HEADING not in html


def test_login_page_shows_features_when_enabled(client, monkeypatch):
    monkeypatch.setenv('MARKETING_ENABLED', 'true')
    html = client.get('/').get_data(as_text=True)
    assert FEATURES_HEADING in html
