import io
import logging

from polymarket_dashboard.diagnostics import configure_runtime_logging


def test_runtime_logging_writes_info_once_and_avoids_duplicate_handlers():
    stream = io.StringIO()
    runtime_logger = logging.getLogger("polymarket_dashboard")
    original_handlers = list(runtime_logger.handlers)
    original_level = runtime_logger.level
    original_propagate = runtime_logger.propagate
    runtime_logger.handlers.clear()
    try:
        configure_runtime_logging(stream=stream)
        configure_runtime_logging(stream=stream)
        logging.getLogger("polymarket_dashboard.api").info("diagnostic-ready")
    finally:
        runtime_logger.handlers.clear()
        runtime_logger.handlers.extend(original_handlers)
        runtime_logger.setLevel(original_level)
        runtime_logger.propagate = original_propagate

    output = stream.getvalue()
    assert output.count("diagnostic-ready") == 1
    assert "INFO" in output
