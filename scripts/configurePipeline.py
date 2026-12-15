"""Deploy pipeline flags while preserving an existing app's settings privately."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.epilog = ('Options not given are set to false. The next azd provision resets them to the azd '
                'environment values.')
    p.add_argument('--subscription', required=True, help='Expected Azure CLI subscription ID')
    p.add_argument('--tenant', required=True, help='Expected Azure CLI tenant ID')
    p.add_argument('--resource-group', required=True, help='Resource group of the function app')
    p.add_argument('--app', required=True, help='Function app name')
    p.add_argument('--build-commit', required=True,
                   help="Value for BUILD_COMMIT; pass the app's current value to keep it")
    p.add_argument('--deployment-name', default='pipeline-options', help='ARM deployment name (default pipeline-options)')
    p.add_argument('--multi-modal', action='store_true', help='Set AOAI_MULTI_MODAL=true')
    p.add_argument('--ai-vision', action='store_true', help='Set AI_VISION_ENABLED=true (unsupported)')
    p.add_argument('--log-content', action='store_true', help='Set LOG_CONTENT=true')
    p.add_argument('--keep-folders', action='store_true', help='Set OUTPUT_KEEP_FOLDERS=true')
    args = p.parse_args()

    def az(*words):
        result = subprocess.run([shutil.which('az') or 'az', *words,
                                 '--subscription', args.subscription, '--only-show-errors', '-o', 'json'],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
        if result.returncode:
            raise RuntimeError('Azure CLI failed: ' + result.stderr.strip())
        return json.loads(result.stdout)

    account = az('account', 'show', '--query', '{id:id,tenant:tenantId}')
    if account != {'id': args.subscription, 'tenant': args.tenant}:
        raise ValueError('Azure CLI identity does not match the requested tenant and subscription')
    settings = az('functionapp', 'config', 'appsettings', 'list', '--resource-group', args.resource_group,
                  '--name', args.app)
    values = {'functionAppName': args.app, 'buildCommit': args.build_commit,
              'multiModal': args.multi_modal, 'aiVisionEnabled': args.ai_vision,
              'logContent': args.log_content, 'outputKeepFolders': args.keep_folders,
              'currentSettings': {item['name']: item['value'] for item in settings}}
    if values['currentSettings'].get('OPENAI_API_VERSION'):
        # Keep an existing API version; the template default applies only when unset.
        values['openaiApiVersion'] = values['currentSettings']['OPENAI_API_VERSION']
    # Values may contain secrets. Never print this file or pass the values on a command line.
    with tempfile.TemporaryDirectory(prefix='pipeline-options-') as folder:
        parameters = Path(folder) / 'parameters.json'
        parameters.write_text(json.dumps({'parameters': {k: {'value': v} for k, v in values.items()}}))
        result = az('deployment', 'group', 'create', '--resource-group', args.resource_group,
                    '--name', args.deployment_name, '--template-file',
                    str(Path(__file__).resolve().parents[1] / 'infra/pipeline-settings.bicep'),
                    '--parameters', '@' + str(parameters), '--query',
                    '{state:properties.provisioningState,outputs:properties.outputs}')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
