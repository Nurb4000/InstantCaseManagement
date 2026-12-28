"""The feature list on the public landing and login pages is opt-in."""
import pytest

FEATURES_HEADING = '<h3 class="mb-4">Features</h3>'


@pytest.mark.parametrize('path', ['/', '/login'])
def test_public_pages_hide_features_by_default(client, monkeypatch, path):
    monkeypatch.delenv('MARKETING_ENABLED', raising=False)
    html = client.get(path).get_data(as_text=True)
    assert FEATURES_HEADING not in html


@pytest.mark.parametrize('path', ['/', '/login'])
def test_public_pages_hide_features_when_disabled(client, monkeypatch, path):
    monkeypatch.setenv('MARKETING_ENABLED', 'false')
    html = client.get(path).get_data(as_text=True)
    assert FEATURES_HEADING not in html


@pytest.mark.parametrize('path', ['/', '/login'])
def test_public_pages_show_features_when_enabled(client, monkeypatch, path):
    monkeypatch.setenv('MARKETING_ENABLED', 'true')
    html = client.get(path).get_data(as_text=True)
    assert FEATURES_HEADING in html
