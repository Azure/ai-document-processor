"""Explicit Azure CLI transport for evaluation on hosts with CLI-only connectivity."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import uuid

import yaml
from evalGolden import delete_eval_input, live_build, make_credential, save_report, score_documents


def output_candidates(run_id, name):
    unique = run_id + '-' + name
    return [f'_eval/{run_id}/{unique}-output.json', Path(unique).stem + '-output.json']


def cleanup_patterns(run_id):
    # Generated IDs only; callers cannot select arbitrary deletion patterns.
    if not __import__('re').fullmatch(r'\d{8}T\d{6}-[0-9a-f]{8}', run_id):
        raise ValueError('Invalid evaluation run ID')
    prefix = '_eval/' + run_id + '/'
    return [('bronze', prefix, prefix + '*'), ('silver', prefix, prefix + '*'),
            ('silver', run_id + '-', run_id + '-*'), ('prompts', prefix, prefix + '*')]


def run_eval(args):
    live = live_build(args)
    make_credential(args)  # Validate the active CLI tenant/subscription; never switch it.
    config = yaml.safe_load((args.golden/'eval.yaml').read_text(encoding='utf-8'))['eval']
    run_id = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8]
    prefix = '_eval/' + run_id + '/'
    report = {'run_id': run_id, 'utc': dt.datetime.now(dt.timezone.utc).isoformat(),
              'build_commit': live['BUILD_COMMIT'], 'model': live['OPENAI_MODEL'],
              'resource_group': args.resource_group, 'function_app': args.app, 'storage': args.storage,
              'transport': 'azure-cli', 'status': 'running', 'outputs': {}, 'skipped': [],
              'cleanup': [], 'commands': [], 'inputs': [], 'exit_code': 2,
              'golden_sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                for p in sorted(args.golden.iterdir()) if p.is_file()}}
    inventory = args.golden/'hard-cases.json'
    report['hard_cases'] = json.loads(inventory.read_text()) if inventory.exists() else []

    def command(*words):
        cmd = [shutil.which('az') or 'az', 'storage', 'blob', *words,
               '--auth-mode', 'login', '--account-name', args.storage, '--subscription', args.subscription,
               '--only-show-errors', '-o', 'json']
        entry = {'utc': dt.datetime.now(dt.timezone.utc).isoformat(), 'command': cmd, 'state': 'reserved'}
        report['commands'].append(entry)
        save_report(args.report, report)
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
        entry.update(state='finished', exit_code=result.returncode, stdout=result.stdout, stderr=result.stderr)
        save_report(args.report, report)
        print(json.dumps(entry), flush=True)
        if result.returncode:
            raise RuntimeError('Azure CLI storage command failed: ' + result.stderr)
        return json.loads(result.stdout) if result.stdout.strip() else None

    expected, actual = {}, {}
    save_report(args.report, report)
    with tempfile.TemporaryDirectory(prefix='golden-eval-') as directory:
        temporary = Path(directory)
        upload, downloaded = temporary/'upload', temporary/'download'
        upload.mkdir()
        downloaded.mkdir()
        for doc in sorted(args.golden.iterdir()):
            if doc.suffix.lower() not in ('.pdf', '.png', '.jpg', '.jpeg', '.docx'):
                continue
            answer = doc.with_suffix('.expected.json')
            if not answer.exists():
                report['skipped'].append(str(doc))
                continue
            expected[doc.name] = json.loads(answer.read_text(encoding='utf-8'))
            unique = run_id + '-' + doc.name
            shutil.copyfile(doc, upload/unique)
            report['inputs'].append({'document': doc.name, 'blob': prefix+unique})
        if not expected:
            raise ValueError('No golden documents with expected answers')
        submitted = False
        try:
            command('download', '-c', 'prompts', '-n', 'prompts.yaml', '--file', str(temporary/'live.yaml'), '--no-progress')
            report['prompt_sha256'] = hashlib.sha256((temporary/'live.yaml').read_bytes()).hexdigest()
            if args.prompt:
                submitted = True
                command('upload', '-c', 'prompts', '-n', prefix+'prompts.yaml', '--file', str(args.prompt),
                        '--overwrite', 'false', '--no-progress')
                report['prompt_sha256'] = hashlib.sha256(args.prompt.read_bytes()).hexdigest()
            timeout = args.timeout_seconds if args.timeout_seconds is not None else config.get('timeout_minutes', 15)*60
            deadline = time.monotonic() + timeout
            submitted = True
            command('upload-batch', '-d', 'bronze', '-s', str(upload), '--destination-path', prefix,
                    '--overwrite', 'false', '--no-progress')
            pending = set(expected)
            while pending and time.monotonic() < deadline:
                for pattern in (prefix+'*', run_id+'-*'):
                    command('download-batch', '-s', 'silver', '-d', str(downloaded), '--pattern', pattern,
                            '--overwrite', 'true', '--no-progress')
                for name in list(pending):
                    for candidate in output_candidates(run_id, name):
                        local = downloaded/candidate
                        if not local.exists():
                            continue
                        raw = local.read_text(encoding='utf-8', errors='replace')
                        report['outputs'][name] = {'blob': candidate, 'raw': raw}
                        try:
                            actual[name] = json.loads(raw)
                        except ValueError:
                            report['outputs'][name]['invalid_json'] = True
                        pending.remove(name)
                        break
                save_report(args.report, report)
                if pending:
                    time.sleep(min(3, max(0, deadline-time.monotonic())))
            if pending:
                report.update(status='incomplete', pending=sorted(pending), exit_code=2)
                print('INCOMPLETE: ' + ', '.join(sorted(pending)), flush=True)
            else:
                scores = score_documents(expected, actual, config)
                report.update(scores, status='complete', exit_code=0 if scores['passed'] else 1)
                for field, values in scores['per_field'].items():
                    print(f"{field}: {values['right']}/{values['total']} ({values['score']:.4f})", flush=True)
                for name, value in scores['documents'].items():
                    wrong = [f['field'] for f in value['fields'] if not f['right']]
                    if wrong:
                        print(name + ': wrong fields: ' + ', '.join(wrong), flush=True)
                if args.compare:
                    prior = json.loads(args.compare.read_text())
                    report['comparison'] = {field: {
                        'score_delta': v['score']-prior['per_field'].get(field, {}).get('score', 0),
                        'extra_wrong': v['total']-v['right']-(prior['per_field'].get(field, {}).get('total', 0)
                                                           -prior['per_field'].get(field, {}).get('right', 0))}
                        for field, v in scores['per_field'].items()}
                    print(json.dumps(report['comparison'], indent=2), flush=True)
                print(f"Overall: {scores['score']:.4f}; passed={scores['passed']}", flush=True)
                if not scores['passed']:
                    print('Accuracy check failed after deployment; this is not a rollback. Set review mode to always until investigated.')
        except Exception as error:
            report.update(status='error', exit_code=2, error=f'{type(error).__name__}: {error}')
            raise
        finally:
            if submitted:
                for container, scope, pattern in cleanup_patterns(run_id):
                    try:
                        before = command('list', '-c', container, '--prefix', scope, '--query', '[].name')
                        try:
                            command('delete-batch', '-s', container, '--pattern', pattern)
                        except RuntimeError as error:
                            if container != 'bronze' or 'LeaseIdMissing' not in str(error):
                                raise
                        after = command('list', '-c', container, '--prefix', scope, '--query', '[].name')
                        if container == 'bronze' and after:
                            owned = {entry['blob'] for entry in report['inputs']}
                            for name in after:
                                if name in owned:
                                    delete_eval_input(lambda: command('delete', '-c', container, '-n', name))
                            after = command('list', '-c', container, '--prefix', scope, '--query', '[].name')
                        report['cleanup'].append({'container': container, 'prefix': scope, 'before': before, 'after': after})
                    except Exception as error:
                        report['cleanup'].append({'container': container, 'prefix': scope, 'error': str(error)})
                if report['exit_code'] == 0 and any(item.get('error') or item.get('after') for item in report['cleanup']):
                    report.update(status='error', exit_code=2, error='Evaluation cleanup failed')
            report['finished_utc'] = dt.datetime.now(dt.timezone.utc).isoformat()
            save_report(args.report, report)
    return report['exit_code']
