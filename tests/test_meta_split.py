"""Facebook and Instagram are published and retried separately."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from core import drafts
from core import social as social_core


# --- publisher ----------------------------------------------------------------

@pytest.fixture
def publisher(monkeypatch, tmp_path):
    from agents.social_agent import publisher_agent

    monkeypatch.setattr(publisher_agent, "FB_PAGE_ID", "page")
    monkeypatch.setattr(publisher_agent, "IG_USER_ID", "ig")
    monkeypatch.setattr(publisher_agent, "META_PAGE_ACCESS_TOKEN", "token")
    image = tmp_path / "post.png"
    image.write_bytes(b"png")
    pub = publisher_agent.PublisherAgent()
    pub.calls = []

    def graph(method, path, timeout=30.0, **kw):
        pub.calls.append((method, path, kw.get("data")))
        if path == "page/photos":
            return {"id": "photo1"}
        if path == "photo1":
            return {"images": [{"source": "https://fb.example/photo1.jpg"}]}
        if path == "ig/media":
            return {"id": "container1"}
        if path == "ig/media_publish":
            return {"id": "igpost1"}
        return {}

    monkeypatch.setattr(pub, "_graph", graph)
    monkeypatch.setattr(pub, "_wait_for_ig_container", lambda *a, **k: True)
    return pub, str(image)


def test_image_to_both_networks(publisher):
    pub, image = publisher
    assert pub.post_to_meta("caption", image) == {"facebook": True, "instagram": True}
    photo = next(c for c in pub.calls if c[1] == "page/photos")
    assert photo[2]["published"] == "true"


def test_instagram_only_never_publishes_on_facebook(publisher):
    pub, image = publisher
    assert pub.post_to_meta("caption", image, targets=("instagram",)) == {"instagram": True}
    photo = next(c for c in pub.calls if c[1] == "page/photos")
    assert photo[2]["published"] == "false"  # uploaded only to get a public URL for Instagram
    assert any(c[1] == "ig/media_publish" for c in pub.calls)


def test_facebook_only_skips_instagram(publisher):
    pub, image = publisher
    assert pub.post_to_meta("caption", image, targets=("facebook",)) == {"facebook": True}
    assert not any(c[1].startswith("ig/") for c in pub.calls)


def test_instagram_failure_is_reported_on_its_own(publisher, monkeypatch):
    pub, image = publisher
    monkeypatch.setattr(pub, "_publish_ig_image", lambda photo_id, caption: False)
    assert pub.post_to_meta("caption", image) == {"facebook": True, "instagram": False}


def test_missing_instagram_id_fails_only_requested_targets(publisher, monkeypatch):
    from agents.social_agent import publisher_agent

    pub, image = publisher
    monkeypatch.setattr(publisher_agent, "IG_USER_ID", None)
    assert pub.post_to_meta("caption", image) == {"facebook": False, "instagram": False}
    assert pub.calls == []


def test_reel_targets_are_independent(publisher, monkeypatch, tmp_path):
    pub, _ = publisher
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"mp4")
    monkeypatch.setattr(pub, "_publish_fb_reel", MagicMock(return_value=True))
    monkeypatch.setattr(pub, "_publish_ig_reel", MagicMock(return_value=False))
    assert pub.post_reel_to_meta("c", str(video)) == {"facebook": True, "instagram": False}
    assert pub.post_reel_to_meta("c", str(video), targets=("instagram",)) == {"instagram": False}
    assert pub._publish_fb_reel.call_count == 1


# --- stored results -------------------------------------------------------------

def test_older_single_meta_result_means_both():
    assert social_core.normalize_networks({"x": True, "meta": False}) == {"x": True, "facebook": False, "instagram": False}
    assert social_core.normalize_networks(None) == {"x": True, "facebook": True, "instagram": True}


def test_publish_records_each_network():
    d = social_core.save({"type": "persona", "quote": "a"})
    social_core.record_publish(d, {"networks": {"x": True, "facebook": True, "instagram": False}, "image_path": "/tmp/a.png"})
    stored = drafts.get(d[social_core.DRAFT_ID])
    assert stored.status == "partially_published"
    assert social_core.failed_networks(stored) == ["instagram"]


# --- Retry from the Social menu -------------------------------------------------

async def _retry(monkeypatch, networks, media="/tmp/a.png"):
    from orchestrator import telegram_orchestrator as bot

    d = social_core.save({"type": "persona", "quote": "a"})
    social_core.record_publish(d, {"networks": networks, "image_path": media, "meta_caption": "c", "x_post_text": "x"})
    publisher = MagicMock()
    publisher.post_to_x_stealth = AsyncMock(return_value=True)
    publisher.post_video_to_x = AsyncMock(return_value=True)
    publisher.post_to_meta = MagicMock(side_effect=lambda caption, path, targets: {t: True for t in targets})
    publisher.post_reel_to_meta = MagicMock(side_effect=lambda caption, path, targets: {t: True for t in targets})
    monkeypatch.setattr(bot.agents, "social", lambda: MagicMock(publisher=publisher))
    update = MagicMock()
    update.message.text = "8. 🔁 Retry Failed Network Uploads"
    update.message.reply_text = AsyncMock()
    await bot.social_menu_handler(update, MagicMock())
    return publisher, drafts.get(d[social_core.DRAFT_ID]), update


async def test_retry_after_instagram_failure_does_not_repost_facebook(monkeypatch):
    publisher, stored, update = await _retry(monkeypatch, {"x": True, "facebook": True, "instagram": False})
    publisher.post_to_x_stealth.assert_not_called()
    assert publisher.post_to_meta.call_args.kwargs["targets"] == ("instagram",)
    assert stored.status == "published"
    assert "Instagram ✅" in update.message.reply_text.call_args_list[-2].args[0]


async def test_retry_reel_uses_reel_upload(monkeypatch):
    publisher, stored, _ = await _retry(monkeypatch, {"x": False, "facebook": False, "instagram": True}, media="/tmp/r.mp4")
    publisher.post_video_to_x.assert_awaited_once()
    assert publisher.post_reel_to_meta.call_args.kwargs["targets"] == ("facebook",)
    assert stored.status == "published"


def test_network_lines():
    from orchestrator.telegram_orchestrator import _network_lines

    assert _network_lines({"x": True, "facebook": True, "instagram": False}) == "X ✅ · Facebook ✅ · Instagram ❌ FAILED"
