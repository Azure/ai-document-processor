"""Read review settings at the trigger boundary, outside orchestration replay."""
import hashlib
import math
import yaml
from configuration import Configuration
from pipelineUtils.blob_functions import get_blob_content


def source_name(name, container='bronze'):
    return name.removeprefix(container + '/')


def is_evaluation(name, container='bronze'):
    return source_name(name, container).startswith('_eval/')


def read_review_settings(name, container='bronze'):
    config = Configuration()
    evaluation = is_evaluation(name, container)
    settings = {'enabled': config.read_env_boolean('HUMAN_REVIEW_ENABLED') and not evaluation,
                'evaluation': evaluation, 'release_container': config.get_value('RELEASE_CONTAINER', 'gold')}
    if not settings['enabled']:
        return settings
    settings['notify_enabled'] = bool(config.get_value('REVIEW_NOTIFY_URL', ''))
    try:
        raw = get_blob_content('prompts', config.get_value('REVIEW_CONFIG_FILE', 'review.yaml'))
        value = yaml.safe_load(raw)
        rules = value['review']
        if not isinstance(rules, dict) or not isinstance(rules.get('when_any', []), list):
            raise ValueError('Invalid review configuration')
        for key, default in [('timeout_hours', 72), ('operator_wait_hours', 168), ('remind_every_hours', 24)]:
            hours = float(rules.get(key, default))
            if not math.isfinite(hours) or hours <= 0:
                raise ValueError('Review waits must be positive finite hours')
            rules[key] = hours
        if rules.get('approvals_required', 1) not in (1, 2):
            raise ValueError('One or two approvals are supported')
        rules['sample_percent'] = float(rules.get('sample_percent', 0))
        if not math.isfinite(rules['sample_percent']) or not 0 <= rules['sample_percent'] <= 100:
            raise ValueError('sample_percent must be between 0 and 100')
        if rules.get('on_new_version', 'supersede') not in ('supersede', 'keep_both'):
            raise ValueError('on_new_version must be supersede or keep_both')
        retention = float(config.get_value('REVIEW_RECORD_RETENTION_DAYS', '0'))
        if not math.isfinite(retention) or retention < 0:
            raise ValueError('Review record retention must be nonnegative')
        settings['record_retention_seconds'] = math.ceil(retention * 86400)
        settings.update(rules=rules, rules_version=hashlib.sha256(raw).hexdigest())
    except Exception as error:
        # An unavailable or invalid rules file must never silently release a document.
        settings.update(rules={'mode': 'always', 'configuration_error': 'rules_unavailable_or_invalid',
                               'timeout_hours': 72, 'operator_wait_hours': 168},
                        rules_version='unavailable', configuration_error=type(error).__name__)
    return settings
