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
from specify_cli.integrations.opencode import OpencodeIntegration
from specify_cli.integrations.pi import PiIntegration
from tests.specify_cli.integrations._helpers import _init_project, _run_in_project, _symlink_or_skip, _tree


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
    assert "env: { ...process.env, PYTHONIOENCODING: 'utf-8' }" in content
    assert 'timeout: (timeoutSec + 5) * 1000' in content
    assert 'JSON.stringify(' in content
    assert json.dumps('first";$(no)') in content
    assert content.index(json.dumps('first";$(no)')) < content.index('"second"')
    assert ', 13)' in content and ', 60)' in content
    assert 'unsupported' not in content
    assert "does not support 'post_tool_use'" in capsys.readouterr().err
    assert str(path.relative_to(tmp_path)) in manifest.files
    assert manifest.ownership_modes.get('.pi/extensions/speckit-events.ts') != 'partial'


def test_opencode_disabled_events_keep_plugin_from_prior_manifest(tmp_path):
    """The Pi integration must not alter the framework's OpenCode lifecycle."""
    integration = OpencodeIntegration()
    manifest = IntegrationManifest(integration.key, tmp_path)
    rel = '.opencode/plugin/speckit-events.ts'
    plugin = manifest.record_file(rel, '// existing OpenCode plugin')
    manifest.save()

    install_integration_events(integration, tmp_path, IntegrationManifest(integration.key, tmp_path), {})

    assert plugin.read_text(encoding='utf-8') == '// existing OpenCode plugin'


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


@pytest.mark.parametrize('damage', [
    'command', 'removed-handler', 'edited-file', 'missing-file', 'stale-dispatcher',
    'malformed-header', 'wrong-event', 'regenerated-without-handler',
])
def test_pi_context_delivery_rejects_outdated_install(tmp_path, damage):
    from specify_cli.integrations.pi._events import build_pi_ts_extension

    project = _init_project(tmp_path, 'pi')
    integration = PiIntegration()
    extension = project / '.pi/extensions/speckit-events.ts'
    assert context_delivery_error(integration, project) is None
    content = extension.read_text(encoding='utf-8')
    # Windows-generated CRLF is as valid as the LF template.
    extension.write_bytes(content.replace('\n', '\r\n').encode('utf-8'))
    assert context_delivery_error(integration, project) is None
    if damage == 'command':
        content = content.replace('runEvent("__speckit_additional_context__"', 'runEvent("other"')
    elif damage == 'removed-handler':
        content = '\n'.join(line for line in content.split('\n') if 'try { const text = runEvent(' not in line)
    elif damage == 'edited-file':
        content += '// edited\n'
    elif damage == 'missing-file':
        extension.unlink()
    elif damage == 'stale-dispatcher':
        (project / '.specify/events.py').write_text('# stale\n', encoding='utf-8')
    elif damage == 'malformed-header':
        content = content.replace(content.splitlines()[0], '// speckit-events: {')
    elif damage == 'wrong-event':
        content = content.replace('"session_start"', '"session_end"', 1)
    else:
        content = build_pi_ts_extension({'session_start': [{'command': 'other'}]})
    if damage not in ('missing-file', 'stale-dispatcher'):
        extension.write_text(content, encoding='utf-8')
    error = context_delivery_error(integration, project)
    assert 'missing or outdated' in error
    assert 'specify integration upgrade pi' in error


@pytest.mark.parametrize('link_kind', ['file', 'parent'])
def test_pi_context_delivery_rejects_symlinked_extension(tmp_path, link_kind):
    project = _init_project(tmp_path, 'pi')
    integration = PiIntegration()
    path = project / integration.events_config_file
    assert context_delivery_error(integration, project) is None
    outside = tmp_path / 'outside'
    outside.mkdir()
    if link_kind == 'file':
        target = outside / path.name
        shutil.move(path, target)
        _symlink_or_skip(path, target)
    else:
        target = outside / path.parent.name
        shutil.move(path.parent, target)
        _symlink_or_skip(path.parent, target, directory=True)
        target = target / path.name
    original = target.read_bytes()

    assert integration.installed_event_handlers(project) is None
    error = context_delivery_error(integration, project)
    assert "native events config '.pi/extensions/speckit-events.ts' could not be read" in error
    assert "Fix '.pi/extensions/speckit-events.ts' or move it aside" in error
    assert target.read_bytes() == original


@pytest.mark.parametrize('header', [
    '[]', '{}', '{"session_start": {}}',
    '{"session_start": [{"command": "x", "timeout": true}]}',
    '{"session_start": [{"command": null, "timeout": 60}]}',
    '{"session_start": [{"command": "x"}]}',
])
def test_pi_context_delivery_rejects_invalid_header(tmp_path, header):
    project = _init_project(tmp_path, 'pi')
    extension = project / '.pi/extensions/speckit-events.ts'
    content = extension.read_text(encoding='utf-8')
    extension.write_text('// speckit-events: ' + header + '\n' + content.split('\n', 1)[1], encoding='utf-8')
    error = context_delivery_error(PiIntegration(), project)
    assert 'missing or outdated' in error
    assert 'specify integration upgrade pi' in error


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


@pytest.mark.parametrize('operation', ['uninstall', 'disable'])
@pytest.mark.parametrize('file_state', ['absent', 'dangling', 'present'])
def test_pi_ts_cli_cleanup_with_symlinked_parent(tmp_path, operation, file_state):
    integration = PiIntegration()
    project = _init_project(tmp_path, integration.key)
    manifest = IntegrationManifest.load(integration.key, project)
    install_integration_events(
        integration, project, manifest, {'session_start': [{'command': 'speckit.boot'}]}
    )
    manifest.save()
    rel = '.pi/extensions/speckit-events.ts'
    path = project / rel
    path.unlink()
    path.parent.rmdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    try:
        path.parent.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('directory symlinks are unavailable')
    external = outside / path.name
    if file_state == 'present':
        external.write_text('// external', encoding='utf-8')
    elif file_state == 'dangling':
        try:
            external.symlink_to(outside / 'missing.ts')
        except (OSError, NotImplementedError):
            pytest.skip('file symlinks are unavailable')
    if operation == 'uninstall':
        args = ['integration', 'uninstall', integration.key]
    else:
        args = ['integration', 'upgrade', integration.key, '--integration-options', '--events false']
        if file_state != 'absent':
            # Upgrade's existing modified-file preflight rejects a replaced leaf.
            args.append('--force')
    before, before_outside = _tree(project), _tree(outside)
    result = _run_in_project(project, args)
    if file_state == 'present':
        assert result.exit_code != 0, result.output
        if operation == 'disable':
            from tests.conftest import strip_ansi

            output = " ".join(strip_ansi(result.output).split())
            assert rel in output
            assert "No files were changed." in output
            assert _tree(project) == before
        assert _tree(outside) == before_outside
        assert external.read_text(encoding='utf-8') == '// external'
    else:
        assert result.exit_code == 0, result.output
        assert not external.exists()
        assert external.is_symlink() is (file_state == 'dangling')
    assert path.parent.is_symlink()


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
    from specify_cli.integrations.pi._events import build_pi_ts_extension

    # The generated TypeScript is also valid JavaScript; load it without pi or
    # a TS compiler and drive the registered callbacks like the host would.
    (tmp_path / 'extension.mjs').write_text(build_pi_ts_extension({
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
    f.write(json.dumps({"args": sys.argv[1:], "input": json.load(sys.stdin), "cwd": os.getcwd(), "encoding": os.environ.get("PYTHONIOENCODING")}) + "\\n")
if sys.argv[1] == "fails":
    sys.exit(7)
if not os.environ.get("EMPTY"):
    print(sys.argv[1] + "-α", end="")
''')
    harness = tmp_path / 'harness.mjs'
    harness.write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
let id = 'a';
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => id } };
const event = { systemPrompt: 'base' + 'x'.repeat(1024 * 1024), secret: 'do not forward' };
const expected = event.systemPrompt + '\\n\\nfirst-α\\n\\nlast-α';
const run = () => handlers.before_agent_start(event, ctx);
assert.equal(run().systemPrompt, expected);
assert.equal(run().systemPrompt, expected);
id = 'b';
process.env.EMPTY = '1';
assert.equal(run(), undefined);
delete process.env.EMPTY;
assert.equal(run(), undefined);
handlers.session_start({}, ctx);
assert.equal(run().systemPrompt, expected);
handlers.session_shutdown({}, ctx);
assert.equal(run().systemPrompt, expected);
id = 'a';
assert.equal(run().systemPrompt, expected);
''')
    result = subprocess.run(
        ['node', str(harness)], cwd=tmp_path, env={**os.environ, 'PYTHONIOENCODING': 'ascii'},
        text=True, capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in (tmp_path / 'calls.jsonl').read_text().splitlines()]
    assert [entry['args'] for entry in calls] == [
        [command, 'session_start', '1']
        for _ in range(4) for command in ('first', 'fails', 'last')
    ]
    assert all(entry['cwd'] == str(tmp_path) for entry in calls)
    assert [entry['input'] for entry in calls] == [
        {'input': {'session_id': session_id, 'cwd': str(tmp_path), 'hook_event_name': 'session_start'}, 'output': {}}
        for session_id in ('a', 'b', 'b', 'b') for _ in range(3)
    ]
    assert all(entry['encoding'] == 'utf-8' for entry in calls)
    assert 'failed' in result.stderr.lower()


@pytest.mark.skipif(shutil.which('node') is None, reason='node not available')
def test_pi_extension_dispatches_large_prompt_with_actual_dispatcher(tmp_path):
    project = _init_project(tmp_path, 'pi')
    extension = project / '.pi/extensions/speckit-events.ts'
    (project / 'extension.mjs').write_bytes(extension.read_bytes())
    (project / 'harness.mjs').write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => 'session-a' } };
const prompt = 'x'.repeat(1024 * 1024 + 1);
assert.equal(handlers.before_agent_start({ systemPrompt: prompt }, ctx).systemPrompt, prompt + '\\n\\ncontext-α');
''', encoding='utf-8')
    result = subprocess.run(
        ['node', 'harness.mjs'], cwd=project,
        env={**os.environ, 'PYTHONIOENCODING': 'ascii', 'SPECKIT_ADDITIONAL_CONTEXT': 'context-α'},
        text=True, capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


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


def test_pi_ts_preflight_is_read_only_then_upgrade_cleans(tmp_path):
    from specify_cli.events import preflight_integration_events

    integration = PiIntegration()
    project = _init_project(tmp_path, integration.key)
    manifest = IntegrationManifest.load(integration.key, project)
    install_integration_events(integration, project, manifest, {'session_start': [{'command': 'speckit.boot'}]})
    manifest.save()
    rel = '.pi/extensions/speckit-events.ts'
    path = project / rel
    manifest_path = project / '.specify/integrations' / f'{integration.key}.manifest.json'
    manifest_bytes = manifest_path.read_bytes()
    before = _tree(project)
    assert preflight_integration_events(integration, project, {'events': 'false'}) == {}
    assert _tree(project) == before
    assert manifest_path.read_bytes() == manifest_bytes
    assert path.is_file()
    result = _run_in_project(project, [
        'integration', 'upgrade', integration.key, '--force', '--integration-options=--events false'
    ])
    assert result.exit_code == 0, result.output
    assert not path.exists()
    assert rel not in IntegrationManifest.load(integration.key, project).files


@pytest.mark.parametrize('action', ['install', 'switch', 'upgrade'])
def test_pi_extension_symlink_preflight_before_writes(tmp_path, action):
    from tests.conftest import strip_ansi

    integration = PiIntegration()
    project = _init_project(tmp_path, 'pi' if action == 'upgrade' else 'claude')
    if action != 'upgrade':
        manifest = IntegrationManifest('pi', project)
        install_integration_events(integration, project, manifest, resolve_events('pi', integration.config, project, None))
        manifest.save()
    path = project / '.pi/extensions/speckit-events.ts'
    path.unlink()
    outside = tmp_path / 'outside'
    outside.mkdir()
    target = outside / 'events.ts'
    target.write_text('// original', encoding='utf-8')
    _symlink_or_skip(path, target)
    before, before_outside = _tree(project), _tree(outside)
    args = ['integration', action, 'pi', '--script', 'sh']
    if action in ('install', 'upgrade'):
        args.append('--force')
    result = _run_in_project(project, args)
    output = ' '.join(strip_ansi(result.output).split())
    assert result.exit_code == 1, output
    assert '.pi/extensions/speckit-events.ts' in output
    assert 'No files were changed.' in output
    assert _tree(project) == before
    assert _tree(outside) == before_outside


@pytest.mark.parametrize('disable', [False, True])
def test_pi_dispatcher_symlink_upgrade_preflight(tmp_path, disable):
    from tests.conftest import strip_ansi

    project = _init_project(tmp_path, 'pi')
    dispatcher = project / '.specify/events.py'
    dispatcher.unlink()
    outside = tmp_path / 'outside'
    outside.mkdir()
    target = outside / 'events.py'
    target.write_text('# original', encoding='utf-8')
    _symlink_or_skip(dispatcher, target)
    before, before_outside = _tree(project), _tree(outside)
    args = ['integration', 'upgrade', 'pi', '--force']
    if disable:
        args.append('--integration-options=--events false')
    result = _run_in_project(project, args)
    output = ' '.join(strip_ansi(result.output).split())
    assert result.exit_code == 1, output
    assert '.specify/events.py' in output
    assert 'No files were changed.' in output
    assert _tree(project) == before
    assert _tree(outside) == before_outside


def test_pi_disabled_preflight_preserves_unowned_extension(tmp_path):
    from specify_cli.events import preflight_integration_events

    project = _init_project(tmp_path, 'claude')
    extension = project / '.pi/extensions/speckit-events.ts'
    extension.parent.mkdir(parents=True)
    extension.write_text('// user', encoding='utf-8')
    before = _tree(project)
    assert preflight_integration_events(PiIntegration(), project, {'events': 'false'}) == {}
    assert _tree(project) == before
    result = _run_in_project(project, [
        'integration', 'install', 'pi', '--force', '--integration-options=--events false'
    ])
    assert result.exit_code == 0, result.output
    assert extension.read_text(encoding='utf-8') == '// user'
