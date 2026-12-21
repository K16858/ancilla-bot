import logging

from ancilla_bot.utils.logging_config import init_logging


def test_httpx_request_urls_are_not_logged_at_info():
    root = logging.getLogger()
    saved = root.level
    root.setLevel(logging.INFO)  # 常駐では uvicorn などが root を INFO にする
    try:
        init_logging(level="INFO")
        assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
    finally:
        root.setLevel(saved)
        logging.getLogger("httpx").setLevel(logging.NOTSET)
