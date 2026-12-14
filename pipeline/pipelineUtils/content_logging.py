"""Document content logging requires explicit opt-in."""
import logging
from configuration import Configuration


_config = None


def content_logging_enabled():
    # Each Configuration() authenticates and loads App Configuration; reuse one.
    global _config
    if _config is None:
        _config = Configuration()
    return _config.read_env_boolean('LOG_CONTENT', False)


def log_content(label, value):
    if content_logging_enabled():
        logging.info('%s: %s', label, value)
