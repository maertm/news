import httpx
import pytest

from notify.discord_webhook import DiscordError, check_webhook

URL = "https://discord.com/api/webhooks/123456789/abcDEF-ghi_jkl"


def transport(status, json=None):
    seen = []

    def handler(request: httpx.Request):
        seen.append(request)
        return httpx.Response(status, json=json or {})

    return httpx.MockTransport(handler), seen


def test_valid_webhook_is_checked_with_get_only():
    mock, seen = transport(200, {"name": "Research", "channel_id": "42"})
    info = check_webhook(URL, transport=mock)
    assert info.name == "Research" and info.channel_id == "42"
    assert [r.method for r in seen] == ["GET"]


@pytest.mark.parametrize("bad", ["", "https://example.com/api/webhooks/1/x", "http://discord.com/api/webhooks/1/x"])
def test_non_discord_urls_are_refused_without_a_request(bad):
    mock, seen = transport(200)
    with pytest.raises(DiscordError):
        check_webhook(bad, transport=mock)
    assert seen == []


def test_deleted_webhook_error_does_not_leak_url():
    mock, _ = transport(404, {"message": "Unknown Webhook"})
    with pytest.raises(DiscordError) as exc:
        check_webhook(URL, transport=mock)
    assert "404" in str(exc.value)
    assert "abcDEF" not in str(exc.value)
