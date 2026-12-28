import logging

from LightAgent.logger import LoggerManager


def test_log_file_preserves_unicode(tmp_path):
    path = tmp_path / "agent.log"
    manager = LoggerManager(
        "test_log_file_preserves_unicode", debug=True, log_level="INFO", log_file=str(path)
    )
    try:
        manager.log("INFO", "status", "准备就绪 🚀")
        file_handler = next(
            handler for handler in manager.logger.handlers if isinstance(handler, logging.FileHandler)
        )
        assert file_handler.encoding == "utf-8"
        assert "status: 准备就绪 🚀" in path.read_text(encoding="utf-8")
    finally:
        for handler in manager.logger.handlers[:]:
            manager.logger.removeHandler(handler)
            handler.close()
