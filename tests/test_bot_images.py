import base64

import httpx

from ancilla_bot import slack_bot
from ancilla_bot.channels import common


def test_oversized_images_are_skipped(monkeypatch):
    monkeypatch.setattr(common, "MAX_IMAGE_BYTES", 16)
    bodies = {"/a": b"ok", "/b": b"never", "/c": b"x" * 17}
    real = httpx.Client
    monkeypatch.setattr(slack_bot.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=bodies[r.url.path]))))
    files = [
        {"mimetype": "image/png", "size": 2, "url_private": "http://x/a"},
        {"mimetype": "image/png", "size": 17, "url_private": "http://x/b"},  # 申告が大きい: 取りに行かない
        {"mimetype": "image/png", "url_private": "http://x/c"},  # 取ってみたら大きい
    ]
    assert slack_bot._download_images(files, "t") == [base64.b64encode(b"ok").decode()]
