"""TypeScript extension generation and the pi event lifecycle."""

import json
import os
import shutil
import subprocess

import pytest

from specify_cli.events import (
    ADDITIONAL_CONTEXT_HANDLER,
    context_delivery_error,
    install_integration_events,
    remove_integration_events,
    resolve_events,
)
from specify_cli.integrations.base import supports_context_delivery
from specify_cli.integrations.manifest import IntegrationManifest
from specify_cli.integrations.pi import PiIntegration
from tests.specify_cli.integrations._helpers import _init_project, _run_in_project


def test_pi_extension_generation_and_context_declaration(tmp_path, capsys):
    integration = PiIntegration()
    manifest = IntegrationManifest("pi", tmp_path)
    assert supports_context_delivery(integration, "session_start")
    events = {"session_start": [
        {"command": 'first";$(no)', "timeout": 13},
        {"command": "second", "timeout": "invalid"},
    ], "post_tool_use": [{"command": "unsupported"}]}
    install_integration_events(integration, tmp_path, manifest, events)
    path = tmp_path / ".pi/extensions/speckit-events.ts"
    content = path.read_text(encoding="utf-8")
    assert 'export default function' in content
    assert 'ctx.sessionManager.getSessionId()' in content
    assert 'pi.on("session_start"' in content
    assert 'pi.on("session_shutdown"' in content
    assert content.count('sessionStartCache.delete(') == 2
    assert 'pi.on("before_agent_start"' in content
    assert 'sessionStartCache.get(' in content and 'sessionStartCache.set(' in content
    assert 'if (cached)' in content
    assert 'event.systemPrompt + "\\n\\n" + cached' in content
    assert "path.join(directory, '.specify', 'events.py')" in content
    assert 'execFileSync(INTERPRETER, [DISPATCHER, command, eventName, String(timeoutSec)]' in content
    assert 'cwd: ctx.cwd' in content
    assert 'timeout: (timeoutSec + 5) * 1000' in content
    assert 'JSON.stringify(' in content
    assert json.dumps('first";$(no)') in content
    assert content.index(json.dumps('first";$(no)')) < content.index('"second"')
    assert ', 13)' in content and ', 60)' in content
    assert 'unsupported' not in content
    assert "does not support 'post_tool_use'" in capsys.readouterr().err
    assert str(path.relative_to(tmp_path)) in manifest.files
    assert manifest.ownership_modes.get('.pi/extensions/speckit-events.ts') != 'partial'


@pytest.mark.parametrize('operation', ['remove', 'disabled', 'fresh-disabled'])
@pytest.mark.parametrize('user_file', [False, True])
def test_pi_removal_prunes_and_preserves_user_files(tmp_path, operation, user_file):
    integration = PiIntegration()
    manifest = IntegrationManifest('pi', tmp_path)
    events = resolve_events('pi', integration.config, tmp_path, None)
    install_integration_events(integration, tmp_path, manifest, events)
    manifest.save()
    path = tmp_path / '.pi/extensions/speckit-events.ts'
    user = path.parent / 'user.ts'
    if user_file:
        user.write_text('// user')
    if operation == 'remove':
        remove_integration_events(integration, tmp_path, manifest)
    else:
        current = IntegrationManifest('pi', tmp_path) if operation == 'fresh-disabled' else manifest
        install_integration_events(integration, tmp_path, current, {})
    assert not path.exists()
    assert path.parent.exists() is user_file
    assert (tmp_path / '.pi').exists() is user_file
    assert not (tmp_path / '.specify/events.py').exists()
    if user_file:
        assert user.read_text() == '// user'


def test_pi_unowned_extension_is_not_removed(tmp_path):
    integration = PiIntegration()
    manifest = IntegrationManifest('pi', tmp_path)
    path = tmp_path / '.pi/extensions/speckit-events.ts'
    path.parent.mkdir(parents=True)
    path.write_text('// unowned')
    remove_integration_events(integration, tmp_path, manifest, force=True)
    assert path.read_text() == '// unowned'


@pytest.mark.parametrize('operation', ['disable', 'uninstall', 'switch'])
def test_pi_cli_lifecycle(tmp_path, operation):
    project = _init_project(tmp_path, 'pi')
    extension = project / '.pi/extensions/speckit-events.ts'
    user = extension.parent / 'user.ts'
    user.write_text('// user')
    assert context_delivery_error(PiIntegration(), project) is None
    assert ADDITIONAL_CONTEXT_HANDLER in extension.read_text()
    if operation == 'disable':
        args = ['integration', 'upgrade', 'pi', '--integration-options', '--events false']
    elif operation == 'uninstall':
        args = ['integration', 'uninstall', 'pi']
    else:
        args = ['integration', 'switch', 'claude', '--integration-options', '--events false']
    result = _run_in_project(project, args)
    assert result.exit_code == 0, result.output
    assert not extension.exists()
    assert user.read_text() == '// user'
    assert not (project / '.specify/events.py').exists()


def test_pi_extension_rejects_symlinked_destination(tmp_path):
    integration = PiIntegration()
    manifest = IntegrationManifest('pi', tmp_path)
    install_integration_events(
        integration, tmp_path, manifest, resolve_events('pi', integration.config, tmp_path, None)
    )
    path = tmp_path / '.pi/extensions/speckit-events.ts'
    outside = tmp_path / 'outside.ts'
    outside.write_text('// outside')
    path.unlink()
    try:
        path.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip('file symlinks are unavailable')
    with pytest.raises(ValueError, match='(?i)symlink|escapes|outside'):
        remove_integration_events(integration, tmp_path, manifest)
    assert outside.read_text() == '// outside'


@pytest.mark.skipif(shutil.which('node') is None, reason='node not available')
def test_pi_extension_runtime_caches_each_session_and_continues_after_failure(tmp_path):
    from specify_cli.events import _build_ts_extension

    # The generated TypeScript is also valid JavaScript; load it without pi or
    # a TS compiler and drive the registered callbacks like the host would.
    (tmp_path / 'extension.mjs').write_text(_build_ts_extension({
        'session_start': [
            {'command': 'first', 'timeout': 1},
            {'command': 'fails', 'timeout': 1},
            {'command': 'last', 'timeout': 1},
        ],
    }))
    dispatcher = tmp_path / '.specify/events.py'
    dispatcher.parent.mkdir()
    dispatcher.write_text('''import json, os, sys
with open("calls.jsonl", "a") as f:
    f.write(json.dumps({"args": sys.argv[1:], "input": json.load(sys.stdin), "cwd": os.getcwd()}) + "\\n")
if sys.argv[1] == "fails":
    sys.exit(7)
if not os.environ.get("EMPTY"):
    print(sys.argv[1], end="")
''')
    harness = tmp_path / 'harness.mjs'
    harness.write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
let id = 'a';
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => id } };
const event = { systemPrompt: 'base' };
const run = () => handlers.before_agent_start(event, ctx);
assert.equal(run().systemPrompt, 'base\\n\\nfirst\\n\\nlast');
assert.equal(run().systemPrompt, 'base\\n\\nfirst\\n\\nlast');
id = 'b';
process.env.EMPTY = '1';
assert.equal(run(), undefined);
delete process.env.EMPTY;
assert.equal(run(), undefined);
handlers.session_start({}, ctx);
assert.equal(run().systemPrompt, 'base\\n\\nfirst\\n\\nlast');
handlers.session_shutdown({}, ctx);
assert.equal(run().systemPrompt, 'base\\n\\nfirst\\n\\nlast');
id = 'a';
assert.equal(run().systemPrompt, 'base\\n\\nfirst\\n\\nlast');
''')
    result = subprocess.run(
        ['node', str(harness)], cwd=tmp_path, env=os.environ.copy(),
        text=True, capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in (tmp_path / 'calls.jsonl').read_text().splitlines()]
    assert [entry['args'] for entry in calls] == [
        [command, 'session_start', '1']
        for _ in range(4) for command in ('first', 'fails', 'last')
    ]
    assert all(entry['cwd'] == str(tmp_path) for entry in calls)
    assert all(entry['input']['input']['systemPrompt'] == 'base' for entry in calls)
    assert 'failed' in result.stderr.lower()


def test_pi_disable_keeps_shared_dispatcher_for_other_integration(tmp_path):
    project = _init_project(tmp_path, 'pi')
    result = _run_in_project(project, ['integration', 'install', 'copilot', '--script', 'sh', '--force'])
    assert result.exit_code == 0, result.output
    result = _run_in_project(
        project, ['integration', 'upgrade', 'pi', '--integration-options', '--events false']
    )
    assert result.exit_code == 0, result.output
    assert not (project / '.pi/extensions/speckit-events.ts').exists()
    assert (project / '.specify/events.py').is_file()
    assert (project / '.github/hooks/speckit.json').is_file()


def test_pi_empty_override_refresh_removes_extension(tmp_path):
    from specify_cli.events import refresh_integration_events

    project = _init_project(tmp_path, 'pi')
    path = project / '.pi/extensions/speckit-events.ts'
    user = path.parent / 'user.ts'
    user.write_text('// user')
    (project / '.specify/integration-events.yml').write_text(
        'integrations:\n  pi:\n    events: {}\n'
    )
    refresh_integration_events(project)
    assert not path.exists()
    assert user.read_text() == '// user'
    assert not (project / '.specify/events.py').exists()
    assert 'override' in context_delivery_error(PiIntegration(), project)
