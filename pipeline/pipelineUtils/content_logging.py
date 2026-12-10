"""Document content logging requires explicit opt-in."""
import logging
from configuration import Configuration


def content_logging_enabled():
    return Configuration().read_env_boolean('LOG_CONTENT', False)


def log_content(label, value):
    if content_logging_enabled():
        logging.info('%s: %s', label, value)
