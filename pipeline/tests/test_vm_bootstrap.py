import json
from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize('scenario,attempts,sleeps,error', [
    ('recover', 2, 1, None),
    ('zero-exit-503', 2, 1, None),
    ('unavailable', 3, 2, 'three attempts'),
    ('other-error', 1, 0, 'exit 1'),
    ('timeout', 1, 0, 'timed out'),
    ('deadline', 0, 0, 'deadline elapsed'),
])
def test_bootstrap_retries_only_bounded_feed_failures(tmp_path, scenario, attempts, sleeps, error):
    powershell = shutil.which('pwsh')
    if not powershell:
        pytest.skip('PowerShell is required to execute the installer helper')
    # Load only the function AST, never the VM-only installer body. All process,
    # log and sleep operations are replaced; no packages or network are touched.
    probe = tmp_path / 'probe.ps1'
    probe.write_text(r'''
$ErrorActionPreference = 'Stop'
$source = [IO.File]::ReadAllText($args[0])
$scenario = $args[1]
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
if ($errors) { throw 'Installer syntax error' }
$definition = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Invoke-BoundedNative' }, $true)
Invoke-Expression $definition.Extent.Text
$installDeadline = [DateTime]::UtcNow.AddMinutes(2)
if ($scenario -eq 'deadline') { $installDeadline = [DateTime]::UtcNow.AddSeconds(-1) }
$script:attempts = 0; $script:sleeps = 0
function Get-Command { [pscustomobject]@{ Source = 'synthetic' } }
function Start-Sleep { param($Seconds) $script:sleeps++; if ($Seconds -ne 10) { throw 'Unexpected delay' } }
function taskkill.exe { }
function Start-Process {
  $script:attempts++
  $exitCode = if ($scenario -eq 'other-error' -or ($scenario -eq 'recover' -and $script:attempts -eq 1)) { 1 } else { 0 }
  $process = [pscustomobject]@{ Handle = 1; Id = 1; ExitCode = $exitCode }
  $process | Add-Member ScriptMethod WaitForExit { if ($args.Count) { return $scenario -ne 'timeout' } }
  $process | Add-Member ScriptMethod Refresh { }
  return $process
}
function Get-Content {
  param($LiteralPath, [switch]$Raw)
  if ($LiteralPath.EndsWith('.err')) { return '' }
  if ($scenario -eq 'unavailable' -or ($scenario -in @('recover', 'zero-exit-503') -and $script:attempts -eq 1)) {
    return 'Response status code does not indicate success: 503 (Service Unavailable).'
  }
  return 'ready'
}
$failure = $null; $result = $null
try { $result = Invoke-BoundedNative choco @('install', 'synthetic', '-y') }
catch { $failure = $_.Exception.Message }
@{ attempts = $script:attempts; sleeps = $script:sleeps; error = $failure; result = $result } | ConvertTo-Json -Compress
''')
    installer = Path(__file__).resolve().parents[2] / 'infra/install.ps1'
    completed = subprocess.run([powershell, '-NoProfile', '-NonInteractive', '-File', str(probe), str(installer), scenario],
                               check=True, capture_output=True, text=True, timeout=30)
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result['attempts'] == attempts
    assert result['sleeps'] == sleeps
    if error:
        assert error in result['error']
    else:
        assert result['error'] is None
        assert result['result'] == 'ready'


@pytest.mark.parametrize('resume', [False, True])
def test_scoped_package_resume_skips_present_and_optional_tools(tmp_path, resume):
    powershell = shutil.which('pwsh')
    if not powershell:
        pytest.skip('PowerShell is required to execute installer conditions')
    probe = tmp_path / 'resume.ps1'
    probe.write_text(r'''
$ErrorActionPreference = 'Stop'
$source = [IO.File]::ReadAllText($args[0])
$ResumeAfterPackageFailure = $args[1] -eq 'true'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
if ($errors) { throw 'Installer syntax error' }
$script:commands = @()
function Get-Command { param($Name) if ($Name -in @('az', 'node')) { return 'present' } }
function Invoke-BoundedNative { param($Executable, $Arguments) $script:commands += ($Executable + ' ' + ($Arguments -join ' ')) }
foreach ($statement in $ast.EndBlock.Statements) {
  if ($statement -is [System.Management.Automation.Language.IfStatementAst] -and $statement.Extent.Text.Contains('$ResumeAfterPackageFailure')) {
    Invoke-Expression $statement.Extent.Text
  }
}
ConvertTo-Json -InputObject $script:commands -Compress
''')
    installer = Path(__file__).resolve().parents[2] / 'infra/install.ps1'
    completed = subprocess.run([powershell, '-NoProfile', '-NonInteractive', '-File', str(probe), str(installer), str(resume).lower()],
                               check=True, capture_output=True, text=True, timeout=30)
    commands = json.loads(completed.stdout.strip().splitlines()[-1])
    packages = [command.split()[2] for command in commands]
    if resume:
        assert packages == ['git', 'python311', 'azd', 'powershell-core']
    else:
        assert packages == ['vscode', 'azure-cli', 'git', 'nodejs', 'python311', 'azd', 'powershell-core', 'notepadplusplus', '-g', '-g']
    assert 'choco install azd -y --ignoredetectedreboot --version 1.14.100' in commands


@pytest.mark.parametrize('scenario,action,error', [
    ('existing', 'env select synthetic --no-prompt', None),
    ('missing', 'init --environment synthetic --no-prompt', None),
    ('list-failed', None, 'list failed'),
    ('select-failed', 'env select synthetic --no-prompt', 'select failed'),
    ('init-failed', 'init --environment synthetic --no-prompt', 'init failed'),
    ('mismatch', 'env select synthetic --no-prompt', 'environment differs'),
    ('duplicate', None, 'Duplicate'),
])
def test_bootstrap_selects_exact_environment_without_ignoring_failures(tmp_path, scenario, action, error):
    powershell = shutil.which('pwsh')
    if not powershell:
        pytest.skip('PowerShell is required to execute environment selection')
    probe = tmp_path / 'environment.ps1'
    probe.write_text(r'''
$ErrorActionPreference = 'Stop'
$source = [IO.File]::ReadAllText($args[0]); $scenario = $args[1]
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
if ($errors) { throw 'Installer syntax error' }
$definition = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Select-BootstrapEnvironment' }, $true)
Invoke-Expression $definition.Extent.Text
$script:commands = @()
function Invoke-BoundedNative {
  param($Executable, $Arguments)
  $script:commands += ($Arguments -join ' ')
  if ($Arguments[1] -eq 'list') {
    if ($scenario -eq 'list-failed') { throw 'list failed' }
    if ($scenario -in @('missing', 'init-failed')) { return '[{"Name":"other"}]' }
    if ($scenario -eq 'duplicate') { return '[{"Name":"synthetic"},{"Name":"synthetic"}]' }
    return '[{"Name":"synthetic"},{"Name":"other"}]'
  }
  if ($Arguments[1] -eq 'select' -and $scenario -eq 'select-failed') { throw 'select failed' }
  if ($Arguments[0] -eq 'init' -and $scenario -eq 'init-failed') { throw 'init failed' }
  if ($Arguments[1] -eq 'get-value') {
    if ($scenario -eq 'mismatch') { return 'other' }
    return 'synthetic'
  }
}
$failure = $null
try { Select-BootstrapEnvironment 'synthetic' } catch { $failure = $_.Exception.Message }
@{ commands = $script:commands; error = $failure } | ConvertTo-Json -Compress
''')
    installer = Path(__file__).resolve().parents[2] / 'infra/install.ps1'
    completed = subprocess.run([powershell, '-NoProfile', '-NonInteractive', '-File', str(probe), str(installer), scenario],
                               check=True, capture_output=True, text=True, timeout=30)
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result['commands'][0] == 'env list --output json --no-prompt'
    if action:
        assert result['commands'][1] == action
    else:
        assert len(result['commands']) == 1
    if error:
        assert error in result['error']
    else:
        assert result['error'] is None
        assert result['commands'][-1] == 'env get-value AZURE_ENV_NAME --environment synthetic --no-prompt'
