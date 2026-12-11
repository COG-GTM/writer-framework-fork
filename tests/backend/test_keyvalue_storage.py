import pytest
from writer.keyvalue_storage import KeyValueStorage


class _RecordingClient:
    def __init__(self):
        self.urls = []

    def _record(self, url, headers, timeout, **kwargs):
        import httpx
        self.urls.append(url)
        return httpx.Response(200, json={}, request=httpx.Request("GET", url))

    get = put = delete = post = _record


@pytest.fixture
def storage(monkeypatch):
    monkeypatch.setenv("WRITER_BASE_URL", "https://api.example")
    monkeypatch.setenv("WRITER_API_KEY", "test")
    monkeypatch.setenv("WRITER_APP_ID", "app")
    monkeypatch.setenv("WRITER_ORG_ID", "org")
    client = _RecordingClient()
    return KeyValueStorage(client=client), client


def test_keys_are_encoded_into_a_single_path_segment(storage):
    kv, client = storage
    kv.delete("../agent_secret/NAME")
    kv.get("a/b?c#d", "data")
    assert client.urls == [
        "https://api.example/v1/agent_data/..%2Fagent_secret%2FNAME",
        "https://api.example/v1/agent_data/a%2Fb%3Fc%23d",
    ]


@pytest.mark.parametrize("key", ["", ".", ".."])
def test_dot_segment_keys_are_rejected(storage, key):
    kv, client = storage
    with pytest.raises(ValueError):
        kv.delete(key)
    assert client.urls == []
