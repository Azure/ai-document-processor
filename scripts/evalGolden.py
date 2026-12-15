"""Score a deployed pipeline using synthetic or privately maintained golden files."""
import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import time
import uuid

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pipeline'))
from pipelineUtils.field_diff import score_tiers  # noqa: E402

DOCUMENT_TYPES = ('.pdf', '.png', '.jpg', '.jpeg', '.docx')


def cli_json(arguments):
    result = subprocess.run([shutil.which('az') or 'az', *arguments, '--only-show-errors', '-o', 'json'],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f'Azure CLI failed ({result.returncode}): {result.stderr.strip()}')
    return json.loads(result.stdout)


def live_build(args):
    values = cli_json(['functionapp', 'config', 'appsettings', 'list', '--name', args.app,
                      '--resource-group', args.resource_group, '--subscription', args.subscription,
                      '--query', "[?name=='BUILD_COMMIT' || name=='OPENAI_MODEL' || name=='APP_CONFIGURATION_URI'].{name:name,value:value}"])
    settings = {item['name']: item['value'] for item in values}
    if not settings.get('BUILD_COMMIT'):
        raise ValueError('The live app has no BUILD_COMMIT; set it when deploying')
    if not settings.get('OPENAI_MODEL') and settings.get('APP_CONFIGURATION_URI'):
        settings['OPENAI_MODEL'] = cli_json(['appconfig', 'kv', 'show', '--endpoint', settings['APP_CONFIGURATION_URI'],
            '--auth-mode', 'login', '--subscription', args.subscription, '--key', 'OPENAI_MODEL', '--query', 'value'])
    if not settings.get('OPENAI_MODEL'):
        raise ValueError('The live app/configuration has no OPENAI_MODEL; record the deployment name explicitly')
    return settings


def make_credential(args):
    from azure.identity import AzureCliCredential
    account = cli_json(['account', 'show', '--query', '{id:id,tenantId:tenantId}'])
    if account['id'] != args.subscription or account['tenantId'] != args.tenant:
        raise ValueError('Active Azure CLI tenant/subscription differs from the requested environment')
    # Bind every token request to the checked subscription. Managed-identity CLI
    # sessions do not support get-access-token --tenant; this SDK pin supports --subscription.
    return AzureCliCredential(subscription=args.subscription, process_timeout=90)


def save_report(path, report):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    temporary.replace(path)


def delete_eval_input(delete):
    # A duplicate trigger may briefly lease this exact run-owned Bronze input.
    # Wait for release or expiry. Authorization and unrelated errors are immediate.
    deadline = time.monotonic() + 65
    while True:
        try:
            return delete()
        except Exception as error:
            code = getattr(error, 'error_code', None)
            if code != 'LeaseIdMissing' and not (isinstance(error, RuntimeError) and 'LeaseIdMissing' in str(error)):
                raise
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)


def select_tiers(config, requested=None):
    """Return the tiers to run, in configuration order. The default is every tier."""
    available = ['core', *config.get('tiers', {})]
    if not requested:
        return available
    names = [name.strip() for name in requested.split(',') if name.strip()]
    unknown = sorted(set(names) - set(available))
    if unknown or not names:
        raise ValueError(f"Unknown evaluation tiers {unknown or requested!r}; available: {', '.join(available)}")
    return [name for name in available if name in names]


def tier_folder(golden, config, tier):
    return golden if tier == 'core' else golden / config['tiers'][tier]['folder']


def golden_documents(golden, config, tiers):
    """Return {tier: {document name: (path, expected answer)}} and documents without answers."""
    found, skipped, names = {}, [], set()
    for tier in tiers:
        documents = {}
        for document in sorted(tier_folder(golden, config, tier).iterdir()):
            if not document.is_file() or document.suffix.lower() not in DOCUMENT_TYPES:
                continue
            answer = document.with_suffix('.expected.json')
            if not answer.exists():
                skipped.append(str(document))
                continue
            if document.name in names:
                raise ValueError(f'Golden document name {document.name} is used by more than one tier')
            names.add(document.name)
            documents[document.name] = (document, json.loads(answer.read_text(encoding='utf-8')))
        found[tier] = documents
    if not names:
        raise ValueError('No golden documents with expected answers')
    return found, skipped


def describe_golden(golden, config, tiers):
    """Hashes of every frozen file in the selected tiers, plus each tier's case inventory."""
    hashes, cases = {}, {}
    for tier in tiers:
        folder = tier_folder(golden, config, tier)
        for path in sorted(folder.iterdir()):
            if path.is_file():
                hashes[path.relative_to(golden).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        inventory = folder / ('hard-cases.json' if tier == 'core' else 'cases.json')
        if inventory.exists():
            cases[tier] = json.loads(inventory.read_text(encoding='utf-8'))
    return {'tiers_run': tiers, 'golden_sha256': hashes, 'hard_cases': cases.get('core', []), 'tier_cases': cases}


def score_golden(golden, actual, config):
    return score_tiers({tier: {name: answer for name, (_, answer) in documents.items()}
                        for tier, documents in golden.items()}, actual, config)


def compare_reports(scores, earlier):
    """Field deltas against an earlier report, overall and for each tier both reports ran."""
    def delta(now, before):
        return {field: {'score_delta': values['score'] - before.get(field, {}).get('score', 0),
                        'extra_wrong': (values['total'] - values['right']) - (
                            before.get(field, {}).get('total', 0) - before.get(field, {}).get('right', 0))}
                for field, values in now.items()}
    earlier_tiers = earlier.get('tiers') or {'core': earlier}
    return {'comparison': delta(scores['per_field'], earlier.get('per_field', {})),
            'tier_comparison': {tier: delta(result['per_field'], earlier_tiers[tier].get('per_field', {}))
                                for tier, result in scores['tiers'].items() if tier in earlier_tiers}}


def print_scores(scores):
    """Per tier: field scores, documents with wrong fields, then a verdict naming what failed."""
    for tier, result in scores['tiers'].items():
        for field, values in result['per_field'].items():
            minimum = f", min {values['min']:.2f}" if 'min' in values else ''
            print(f"[{tier}] {field}: {values['right']}/{values['total']} ({values['score']:.4f}{minimum})", flush=True)
        for name, document in scores['documents'].items():
            wrong = [field['field'] for field in document['fields'] if not field['right']]
            if wrong and document.get('tier') == tier:
                print(f'[{tier}] {name}: wrong fields: {", ".join(wrong)}', flush=True)
        verdict = 'passed' if result['passed'] else 'FAILED: ' + '; '.join(result['failures'])
        print(f"[{tier}] {result['right']}/{result['total']} ({result['score']:.4f}), "
              f"pass mark {result['pass_mark']:.2f}: {verdict}", flush=True)
    summary = '; '.join(f"{tier} {result['score']:.4f} {'passed' if result['passed'] else 'FAILED'}"
                        for tier, result in scores['tiers'].items())
    print(f"Overall: {scores['score']:.4f}; {summary}; passed={scores['passed']}", flush=True)
    if not scores['passed']:
        print('Regressed: ' + '; '.join(scores['failures']), flush=True)
        print('Accuracy check failed after deployment; this is not a rollback. Set review mode to always until investigated.')


def run_eval(args):
    # An explicit tenant and CLI credential prevent a local corporate credential fallback.
    from azure.core.exceptions import ResourceNotFoundError
    from azure.storage.blob import BlobServiceClient

    if not all((args.tenant, args.subscription, args.storage, args.resource_group, args.app)):
        raise ValueError('Set tenant, subscription, storage, resource group and app explicitly or through environment')
    if getattr(args, 'transport', 'sdk') == 'cli':
        from eval_cli import run_eval as run_cli_eval
        return run_cli_eval(args)
    config = yaml.safe_load((args.golden / 'eval.yaml').read_text(encoding='utf-8'))['eval']
    live = live_build(args)
    credential = make_credential(args)
    storage = BlobServiceClient(f'https://{args.storage}.blob.core.windows.net', credential=credential,
                                connection_timeout=30, read_timeout=60)
    run_id = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8]
    prefix = f'_eval/{run_id}/'
    report = {'run_id': run_id, 'utc': dt.datetime.now(dt.timezone.utc).isoformat(),
              'build_commit': live['BUILD_COMMIT'], 'model': live['OPENAI_MODEL'],
              'resource_group': args.resource_group, 'function_app': args.app, 'storage': args.storage,
              'status': 'running', 'outputs': {}, 'skipped': [], 'cleanup': []}
    tiers = select_tiers(config, getattr(args, 'tiers', None))
    golden, skipped = golden_documents(args.golden, config, tiers)
    report.update(describe_golden(args.golden, config, tiers), skipped=skipped)
    expected, inputs, candidates, cleanup = {}, {}, {}, []
    for document, answer in (value for documents in golden.values() for value in documents.values()):
        expected[document.name] = answer
        unique_name = f'{run_id}-{document.name}'
        inputs[document.name] = (document, prefix + unique_name)
        candidates[document.name] = [prefix + unique_name + '-output.json',
                                     Path(unique_name).stem + '-output.json']
    prompt = storage.get_blob_client('prompts', 'prompts.yaml').download_blob().readall()
    report['prompt_sha256'] = hashlib.sha256(prompt).hexdigest()
    timeout = args.timeout_seconds if args.timeout_seconds is not None else config.get('timeout_minutes', 15) * 60
    deadline = time.monotonic() + timeout
    save_report(args.report, report)
    actual = {}
    try:
        if args.prompt:
            proposed = args.prompt.read_bytes()
            blob = storage.get_blob_client('prompts', prefix + 'prompts.yaml')
            cleanup.append(('prompts', blob.blob_name))
            blob.upload_blob(proposed, overwrite=False)
            report['prompt_sha256'] = hashlib.sha256(proposed).hexdigest()
        for name, (document, path) in inputs.items():
            if time.monotonic() >= deadline:
                break
            cleanup.append(('bronze', path))
            storage.get_blob_client('bronze', path).upload_blob(document.read_bytes(), overwrite=False)
            print(f'Uploaded {name}: bronze/{path}', flush=True)
        pending = set(inputs)
        while pending and time.monotonic() < deadline:
            for name in list(pending):
                for path in candidates[name]:
                    try:
                        raw = storage.get_blob_client('silver', path).download_blob().readall()
                    except ResourceNotFoundError:
                        continue
                    cleanup.append(('silver', path))
                    report['outputs'][name] = {'blob': path, 'raw': raw.decode('utf-8', errors='replace')}
                    try:
                        actual[name] = json.loads(raw)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        report['outputs'][name]['invalid_json'] = True
                    pending.remove(name)
                    print(f'Output {name}: silver/{path}', flush=True)
                    break
            save_report(args.report, report)
            if pending:
                time.sleep(min(3, max(0, deadline - time.monotonic())))
        if pending:
            report.update(status='incomplete', pending=sorted(pending), exit_code=2)
            # No accuracy score is published for an incomplete run.
            print('INCOMPLETE: outputs not received: ' + ', '.join(sorted(pending)), flush=True)
            return 2
        scores = score_golden(golden, actual, config)
        report.update(scores, status='complete', exit_code=0 if scores['passed'] else 1)
        if args.compare:
            report.update(compare_reports(scores, json.loads(args.compare.read_text(encoding='utf-8'))))
            print(json.dumps(report['tier_comparison'], indent=2), flush=True)
        print_scores(scores)
        return report['exit_code']
    except Exception as error:
        report.update(status='error', error=f'{type(error).__name__}: {error}', exit_code=2)
        raise
    finally:
        # Only this invocation's paths are eligible for cleanup, including late outputs.
        cleanup.extend(('silver', path) for paths in candidates.values() for path in paths)
        for container, path in sorted(set(cleanup)):
            try:
                delete = storage.get_blob_client(container, path).delete_blob
                if container == 'bronze':
                    delete_eval_input(delete)
                else:
                    delete()
                report['cleanup'].append({'container': container, 'path': path, 'deleted': True})
            except ResourceNotFoundError:
                pass
            except Exception as error:
                report['cleanup'].append({'container': container, 'path': path, 'error': type(error).__name__})
        cleanup_failed = any('error' in entry for entry in report['cleanup'])
        if cleanup_failed and report.get('exit_code') == 0:
            report.update(status='error', exit_code=2, error='Evaluation cleanup failed')
        report['finished_utc'] = dt.datetime.now(dt.timezone.utc).isoformat()
        save_report(args.report, report)
        if cleanup_failed and report.get('error') == 'Evaluation cleanup failed':
            raise RuntimeError(report['error'])


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument('--golden', type=Path, default=Path('data/golden'))
    result.add_argument('--report', type=Path, default=Path('eval-reports/latest.json'))
    result.add_argument('--compare', type=Path)
    result.add_argument('--prompt', type=Path, help='Run-specific prompt; never replaces the live prompt')
    result.add_argument('--timeout-seconds', type=float)
    result.add_argument('--tiers', default=os.getenv('EVAL_TIERS'),
                        help='Comma-separated tiers to run, for example core or core,challenge; default all')
    result.add_argument('--transport', choices=['sdk', 'cli'], default='sdk',
                        help='Explicit storage client; both use the checked Azure CLI identity')
    result.add_argument('--tenant', default=os.getenv('AZURE_TENANT_ID'))
    result.add_argument('--subscription', default=os.getenv('AZURE_SUBSCRIPTION_ID'))
    result.add_argument('--storage', default=os.getenv('AZURE_STORAGE_ACCOUNT'))
    result.add_argument('--resource-group', default=os.getenv('AZURE_RESOURCE_GROUP'))
    result.add_argument('--app', default=os.getenv('PROCESSING_FUNCTION_APP_NAME'))
    return result


if __name__ == '__main__':
    try:
        sys.exit(run_eval(parser().parse_args()))
    except Exception as error:
        print(f'Eval could not run: {type(error).__name__}: {error}', file=sys.stderr)
        sys.exit(2)
