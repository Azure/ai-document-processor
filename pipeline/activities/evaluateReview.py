import azure.durable_functions as df
from pipelineUtils.review_rules import evaluate

bp = df.Blueprint()


@bp.function_name(name='evaluateReview')
@bp.activity_trigger(input_name='payload')
def run(payload: dict):
    return evaluate(payload['output'], payload['rules'], payload.get('case_id', ''))
