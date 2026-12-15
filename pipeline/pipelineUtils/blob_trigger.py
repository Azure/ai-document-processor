"""Validate blob ingestion settings at startup, outside orchestration replay."""


def blob_trigger_source(settings):
    source = settings.get('BLOB_TRIGGER_SOURCE', 'EventGrid')
    plan = settings.get('FUNCTION_APP_HOST_PLAN', '')
    isolated = str(settings.get('AZURE_NETWORK_ISOLATION', 'false')).lower() == 'true'
    if str(settings.get('PRESERVE_FLEX_INTEGRATION', 'false')).lower() == 'true':
        if (plan != 'Dedicated' or not settings.get('HOSTING_PLAN_NAME_OVERRIDE')
                or not settings.get('PROCESSING_FUNCTION_APP_NAME_OVERRIDE')):
            raise ValueError('PRESERVE_FLEX_INTEGRATION requires Dedicated and separate app/plan name overrides')
    if plan == 'Dedicated' and str(settings.get('FUNCTION_APP_SKU', '')).strip().upper() == 'FC1':
        raise ValueError('FUNCTION_APP_SKU FC1 is the Flex Consumption plan; choose a Dedicated SKU such as S2, or leave it empty')
    if source not in ('EventGrid', 'LogsAndContainerScan', 'PrivateTimerScan'):
        raise ValueError('BLOB_TRIGGER_SOURCE must be EventGrid, LogsAndContainerScan or PrivateTimerScan')
    if source == 'LogsAndContainerScan' and plan == 'FlexConsumption':
        raise ValueError('FlexConsumption does not support polling blob triggers; use Dedicated for private ingestion')
    if source == 'PrivateTimerScan' and (plan != 'FlexConsumption' or not isolated):
        raise ValueError('PrivateTimerScan requires private FlexConsumption hosting')
    if isolated and (plan, source) not in (('Dedicated', 'LogsAndContainerScan'),
                                          ('FlexConsumption', 'PrivateTimerScan')):
        raise ValueError('Private automatic blob ingestion requires Dedicated with LogsAndContainerScan '
                         'or FlexConsumption with PrivateTimerScan')
    return source
