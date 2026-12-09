"""TypeScript extension generation and the pi event lifecycle."""

import json
import os
import shutil
import stat
import subprocess
import sys

import pytest

from specify_cli.events import (
    ADDITIONAL_CONTEXT_HANDLER,
    EventRefreshError,
    InstalledEventHandler,
    context_delivery_error,
    install_integration_events,
    preflight_integration_events,
    refresh_integration_events,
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
    assert "process.env.SPECKIT_PI_PYTHON" in content
    assert "execFileSync(INTERPRETER, ['-I', '-X', 'utf8', DISPATCHER, command, eventName, String(timeoutSec)]" in content
    assert 'cwd: ctx.cwd' in content
    assert "PYTHONIOENCODING" not in content
    assert 'timeout: (timeoutSec + 5) * 1000' in content
    assert 'JSON.stringify(' in content
    assert json.dumps('first";$(no)') in content
    assert content.index(json.dumps('first";$(no)')) < content.index('"second"')
    assert ', 13)' in content and ', 60)' in content
    assert 'unsupported' not in content
    assert "does not support 'post_tool_use'" in capsys.readouterr().err
    assert path.relative_to(tmp_path).as_posix() in manifest.files
    assert manifest.ownership_modes.get('.pi/extensions/speckit-events.ts') == 'whole'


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
        user.write_text('// user', encoding='utf-8')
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
        assert user.read_text(encoding='utf-8') == '// user'


def test_pi_unowned_extension_is_not_removed(tmp_path):
    integration = PiIntegration()
    manifest = IntegrationManifest('pi', tmp_path)
    path = tmp_path / '.pi/extensions/speckit-events.ts'
    path.parent.mkdir(parents=True)
    path.write_text('// unowned', encoding='utf-8')
    remove_integration_events(integration, tmp_path, manifest, force=True)
    assert path.read_text(encoding='utf-8') == '// unowned'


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
    user.write_text('// user', encoding='utf-8')
    assert context_delivery_error(PiIntegration(), project) is None
    assert ADDITIONAL_CONTEXT_HANDLER in extension.read_text(encoding='utf-8')
    if operation == 'disable':
        args = ['integration', 'upgrade', 'pi', '--integration-options', '--events false']
    elif operation == 'uninstall':
        args = ['integration', 'uninstall', 'pi']
    else:
        args = ['integration', 'switch', 'claude', '--integration-options', '--events false']
    result = _run_in_project(project, args)
    assert result.exit_code == 0, result.output
    assert not extension.exists()
    assert user.read_text(encoding='utf-8') == '// user'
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

            output = " ".join(strip_ansi(result.output).split()).replace("\\", "/")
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
    outside.write_text('// outside', encoding='utf-8')
    path.unlink()
    try:
        path.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip('file symlinks are unavailable')
    with pytest.raises(ValueError, match='(?i)symlink|escapes|outside'):
        remove_integration_events(integration, tmp_path, manifest)
    assert outside.read_text(encoding='utf-8') == '// outside'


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
    }), encoding='utf-8')
    dispatcher = tmp_path / '.specify/events.py'
    dispatcher.parent.mkdir()
    dispatcher.write_text('''import json, os, sys
with open("calls.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps({"args": sys.argv[1:], "input": json.load(sys.stdin), "cwd": os.getcwd(), "encoding": sys.stdout.encoding, "isolated": sys.flags.isolated, "utf8_mode": sys.flags.utf8_mode}) + "\\n")
if sys.argv[1] == "fails":
    sys.exit(7)
if not os.environ.get("EMPTY"):
    print(sys.argv[1] + "-α", end="")
''', encoding='utf-8')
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
''', encoding='utf-8')
    result = subprocess.run(
        ['node', str(harness)], cwd=tmp_path, env={**os.environ, 'PYTHONIOENCODING': 'ascii'},
        text=True, encoding='utf-8', capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in (tmp_path / 'calls.jsonl').read_text(encoding='utf-8').splitlines()]
    assert [entry['args'] for entry in calls] == [
        [command, 'session_start', '1']
        for _ in range(4) for command in ('first', 'fails', 'last')
    ]
    assert all(entry['cwd'] == str(tmp_path) for entry in calls)
    assert [entry['input'] for entry in calls] == [
        {'input': {'session_id': session_id, 'cwd': str(tmp_path), 'hook_event_name': 'session_start'}, 'output': {}}
        for session_id in ('a', 'b', 'b', 'b') for _ in range(3)
    ]
    assert all(entry['encoding'].lower() == 'utf-8' for entry in calls)
    assert all(entry['isolated'] == 1 and entry['utf8_mode'] == 1 for entry in calls)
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
        text=True, encoding='utf-8', capture_output=True, timeout=30,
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
    user.write_text('// user', encoding='utf-8')
    (project / '.specify/integration-events.yml').write_text(
        'integrations:\n  pi:\n    events: {}\n', encoding='utf-8'
    )
    refresh_integration_events(project)
    assert not path.exists()
    assert user.read_text(encoding='utf-8') == '// user'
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
    output = ' '.join(strip_ansi(result.output).split()).replace('\\', '/')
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
    output = ' '.join(strip_ansi(result.output).split()).replace('\\', '/')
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


def test_pi_installed_event_handlers_contract(tmp_path):
    project = _init_project(tmp_path, 'pi')
    integration = PiIntegration()
    assert integration.installed_event_handlers(project) == {
        'session_start': [InstalledEventHandler(ADDITIONAL_CONTEXT_HANDLER, True)]
    }
    assert context_delivery_error(integration, project) is None


def test_pi_install_protects_unowned_extension_until_forced(tmp_path):
    project = _init_project(tmp_path, 'claude')
    rel = '.pi/extensions/speckit-events.ts'
    extension = project / rel
    extension.parent.mkdir(parents=True)
    extension.write_text('// unowned user extension\n', encoding='utf-8')
    before = _tree(project)

    result = _run_in_project(project, ['integration', 'install', 'pi', '--script', 'sh'])
    assert result.exit_code != 0, result.output
    assert _tree(project) == before
    assert extension.read_text(encoding='utf-8') == '// unowned user extension\n'

    forced = _run_in_project(project, ['integration', 'install', 'pi', '--script', 'sh', '--force'])
    assert forced.exit_code == 0, forced.output
    assert ADDITIONAL_CONTEXT_HANDLER in extension.read_text(encoding='utf-8')
    manifest = IntegrationManifest.load('pi', project)
    assert rel in manifest.files
    assert manifest.ownership_modes.get(rel) == 'whole'


def test_pi_refresh_preserves_locally_edited_extension(tmp_path):
    project = _init_project(tmp_path, 'pi')
    rel = '.pi/extensions/speckit-events.ts'
    extension = project / rel
    orig_hash = IntegrationManifest.load('pi', project).files[rel]
    edited = extension.read_text(encoding='utf-8') + '// local edit\n'
    extension.write_text(edited, encoding='utf-8')

    with pytest.raises(EventRefreshError) as exc_info:
        refresh_integration_events(project)

    assert any(key == 'pi' for key, _ in exc_info.value.failures)
    assert extension.read_text(encoding='utf-8') == edited
    assert IntegrationManifest.load('pi', project).files[rel] == orig_hash


@pytest.mark.parametrize('operation', ['uninstall', 'switch'])
def test_pi_locally_edited_extension_protected_on_uninstall_and_switch(tmp_path, operation):
    from tests.conftest import strip_ansi

    preserve_dir = tmp_path / 'preserve'
    preserve_dir.mkdir()
    project = _init_project(preserve_dir, 'pi')
    rel = '.pi/extensions/speckit-events.ts'
    extension = project / rel
    edited = extension.read_text(encoding='utf-8') + '// local edit\n'
    extension.write_text(edited, encoding='utf-8')

    if operation == 'uninstall':
        base_args = ['integration', 'uninstall', 'pi']
    else:
        base_args = ['integration', 'switch', 'claude', '--script', 'sh', '--integration-options', '--events false']

    result = _run_in_project(project, base_args)
    output = ' '.join(strip_ansi(result.output).split()).replace('\\', '/')
    assert result.exit_code == 0, output
    assert extension.read_text(encoding='utf-8') == edited
    assert '1 modified file(s)' in output
    assert 'preserved' in output
    if operation == 'uninstall':
        assert rel in output

    force_dir = tmp_path / 'force'
    force_dir.mkdir()
    forced_project = _init_project(force_dir, 'pi')
    forced_extension = forced_project / rel
    forced_extension.write_text(edited, encoding='utf-8')
    forced = _run_in_project(forced_project, [*base_args, '--force'])
    assert forced.exit_code == 0, forced.output
    assert not forced_extension.exists()


def test_pi_locally_edited_extension_protected_on_disable_upgrade(tmp_path):
    project = _init_project(tmp_path, 'pi')
    rel = '.pi/extensions/speckit-events.ts'
    extension = project / rel
    edited = extension.read_text(encoding='utf-8') + '// local edit\n'
    extension.write_text(edited, encoding='utf-8')

    result = _run_in_project(
        project, ['integration', 'upgrade', 'pi', '--integration-options=--events false']
    )
    assert result.exit_code != 0, result.output
    assert extension.read_text(encoding='utf-8') == edited

    # Direct disabled install without force must also preserve the modified file.
    install_integration_events(PiIntegration(), project, IntegrationManifest('pi', project), {}, force=False)
    assert extension.read_text(encoding='utf-8') == edited

    forced = _run_in_project(
        project, ['integration', 'upgrade', 'pi', '--force', '--integration-options=--events false']
    )
    assert forced.exit_code == 0, forced.output
    assert not extension.exists()


def test_pi_rejects_restrictive_session_start_matcher(tmp_path):
    project = _init_project(tmp_path, 'pi')
    (project / '.specify/integration-events.yml').write_text(
        'integrations:\n  pi:\n    events:\n      session_start:\n        - command: speckit.boot\n          matcher: resume\n',
        encoding='utf-8',
    )
    integration = PiIntegration()
    before = _tree(project)

    with pytest.raises(ValueError, match='matcher'):
        preflight_integration_events(integration, project, None)
    assert _tree(project) == before

    events = resolve_events('pi', integration.config, project, None)
    manifest = IntegrationManifest.load('pi', project)
    with pytest.raises(ValueError, match='matcher'):
        install_integration_events(integration, project, manifest, events)
    assert _tree(project) == before


@pytest.mark.parametrize('action', ['init', 'install', 'switch', 'upgrade'])
@pytest.mark.parametrize('events_enabled', [True, False])
def test_pi_symlinked_extensions_dir_setup(tmp_path, action, events_enabled):
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'keep.ts').write_text('// keep\n', encoding='utf-8')

    if action == 'init':
        project = tmp_path / 'proj'
        project.mkdir()
        args = ['init', '--here', '--integration', 'pi', '--script', 'sh', '--ignore-agent-tools', '--force']
    elif action == 'upgrade':
        project = _init_project(tmp_path, 'pi', integration_options='--events false')
        args = ['integration', 'upgrade', 'pi', '--script', 'sh']
    else:
        project = _init_project(tmp_path, 'claude')
        args = ['integration', action, 'pi', '--script', 'sh']

    if events_enabled:
        if action == 'upgrade':
            args.append('--integration-options=--events true')
    else:
        args.append('--integration-options=--events false')

    pi_dir = project / '.pi'
    pi_dir.mkdir(exist_ok=True)
    _symlink_or_skip(pi_dir / 'extensions', outside, directory=True)

    before, before_outside = _tree(project), _tree(outside)
    result = _run_in_project(project, args)
    if events_enabled:
        assert result.exit_code != 0, result.output
        assert _tree(project) == before
        assert _tree(outside) == before_outside
    else:
        assert result.exit_code == 0, result.output
        assert _tree(outside) == before_outside


@pytest.mark.skipif(shutil.which('node') is None, reason='node not available')
def test_pi_extension_runtime_error_logging_does_not_leak_stdout(tmp_path):
    from specify_cli.integrations.pi._events import build_pi_ts_extension

    (tmp_path / 'extension.mjs').write_text(build_pi_ts_extension({
        'session_start': [
            {'command': 'fails', 'timeout': 5},
            {'command': 'after', 'timeout': 5},
        ],
    }), encoding='utf-8')
    dispatcher = tmp_path / '.specify/events.py'
    dispatcher.parent.mkdir()
    dispatcher.write_text('''import sys
if sys.argv[1] == "fails":
    print("SECRET_CONTEXT_LEAK_CHECK", flush=True)
    sys.exit(7)
print("after-ok", end="")
''', encoding='utf-8')
    harness = tmp_path / 'harness.mjs'
    harness.write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => 's1' } };
const res = handlers.before_agent_start({ systemPrompt: 'base' }, ctx);
assert.equal(res.systemPrompt, 'base\\n\\nafter-ok');
''', encoding='utf-8')
    result = subprocess.run(
        ['node', str(harness)], cwd=tmp_path,
        text=True, encoding='utf-8', capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert 'fails' in result.stderr
    assert 'failed' in result.stderr.lower()
    assert 'SECRET_CONTEXT_LEAK_CHECK' not in result.stderr


@pytest.mark.skipif(shutil.which('node') is None, reason='node not available')
def test_pi_extension_timeout_reports_error_without_stdout_leak_and_caches(tmp_path, monkeypatch):
    from specify_cli.integrations.pi import _events as pi_events

    monkeypatch.setattr(pi_events, 'EVENT_TIMEOUT_BUFFER', 0)
    (tmp_path / 'extension.mjs').write_text(pi_events.build_pi_ts_extension({
        'session_start': [
            {'command': 'hangs', 'timeout': 1},
            {'command': 'after', 'timeout': 5},
        ],
    }), encoding='utf-8')
    dispatcher = tmp_path / '.specify/events.py'
    dispatcher.parent.mkdir()
    dispatcher.write_text('''import json, sys, time
with open("calls.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1]) + "\\n")
if sys.argv[1] == "hangs":
    print("SECRET_CONTEXT_LEAK_CHECK", flush=True)
    time.sleep(5)
print("after-ok", end="")
''', encoding='utf-8')
    harness = tmp_path / 'harness.mjs'
    harness.write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => 's1' } };
const first = handlers.before_agent_start({ systemPrompt: 'base' }, ctx);
assert.equal(first.systemPrompt, 'base\\n\\nafter-ok');
const second = handlers.before_agent_start({ systemPrompt: 'base' }, ctx);
assert.equal(second.systemPrompt, 'base\\n\\nafter-ok');
''', encoding='utf-8')
    result = subprocess.run(
        ['node', str(harness)], cwd=tmp_path,
        text=True, encoding='utf-8', capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in (tmp_path / 'calls.jsonl').read_text(encoding='utf-8').splitlines()]
    assert calls == ['hangs', 'after']
    assert 'hangs' in result.stderr
    assert 'failed' in result.stderr.lower()
    assert 'SECRET_CONTEXT_LEAK_CHECK' not in result.stderr


def _write_posix_python_shim(path, *, importable: bool, marker: str, probe_log=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    log_line = f'printf "%s\\n" "$3" >> "{probe_log}"\n' if probe_log else ''
    import_rc = 0 if importable else 1
    path.write_text(
        '#!/bin/sh\n'
        'if [ "$1" = "-I" ] && [ "$2" = "-c" ]; then\n'
        f'  {log_line}'
        '  if [ "$3" = "import specify_cli" ]; then\n'
        f'    exit {import_rc}\n'
        '  fi\n'
        '  exit 0\n'
        'fi\n'
        f'printf "%s" "{marker}"\n',
        encoding='utf-8',
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.mark.skipif(
    shutil.which('node') is None or sys.platform == 'win32',
    reason='requires node on POSIX for executable shell shims',
)
def test_pi_extension_prefers_importable_venv_over_path_python(tmp_path):
    from specify_cli.integrations.pi._events import build_pi_ts_extension

    node_bin = shutil.which('node')
    (tmp_path / 'extension.mjs').write_text(
        build_pi_ts_extension({'session_start': [{'command': 'boot', 'timeout': 5}]}),
        encoding='utf-8',
    )
    _write_posix_python_shim(tmp_path / '.venv/bin/python', importable=True, marker='venv-importable')
    path_dir = tmp_path / 'fake-path'
    _write_posix_python_shim(path_dir / 'python3', importable=True, marker='path-importable')
    (tmp_path / 'harness.mjs').write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => 's1' } };
assert.equal(handlers.before_agent_start({ systemPrompt: 'base' }, ctx).systemPrompt, 'base\\n\\nvenv-importable');
''', encoding='utf-8')
    result = subprocess.run(
        [node_bin, 'harness.mjs'], cwd=tmp_path,
        env={**os.environ, 'PATH': str(path_dir)},
        text=True, encoding='utf-8', capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(
    shutil.which('node') is None or sys.platform == 'win32',
    reason='requires node on POSIX for executable shell shims',
)
def test_pi_extension_falls_back_to_runnable_venv_when_path_has_no_python(tmp_path):
    from specify_cli.integrations.pi._events import build_pi_ts_extension

    node_bin = shutil.which('node')
    (tmp_path / 'extension.mjs').write_text(
        build_pi_ts_extension({'session_start': [{'command': 'boot', 'timeout': 5}]}),
        encoding='utf-8',
    )
    _write_posix_python_shim(tmp_path / '.venv/bin/python', importable=False, marker='venv-runnable')
    empty_path = tmp_path / 'empty-path'
    empty_path.mkdir()
    (tmp_path / 'harness.mjs').write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => 's1' } };
assert.equal(handlers.before_agent_start({ systemPrompt: 'base' }, ctx).systemPrompt, 'base\\n\\nvenv-runnable');
''', encoding='utf-8')
    result = subprocess.run(
        [node_bin, 'harness.mjs'], cwd=tmp_path,
        env={**os.environ, 'PATH': str(empty_path)},
        text=True, encoding='utf-8', capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(
    shutil.which('node') is None or sys.platform == 'win32',
    reason='requires node on POSIX for executable shell shims',
)
def test_pi_extension_posix_falls_back_to_python_when_python3_absent(tmp_path):
    from specify_cli.integrations.pi._events import build_pi_ts_extension

    node_bin = shutil.which('node')
    (tmp_path / 'extension.mjs').write_text(
        build_pi_ts_extension({'session_start': [{'command': 'boot', 'timeout': 5}]}),
        encoding='utf-8',
    )
    path_dir = tmp_path / 'python-only-path'
    _write_posix_python_shim(path_dir / 'python', importable=False, marker='posix-python-only')
    (tmp_path / 'harness.mjs').write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => 's1' } };
assert.equal(handlers.before_agent_start({ systemPrompt: 'base' }, ctx).systemPrompt, 'base\\n\\nposix-python-only');
''', encoding='utf-8')
    result = subprocess.run(
        [node_bin, 'harness.mjs'], cwd=tmp_path,
        env={**os.environ, 'PATH': str(path_dir)},
        text=True, encoding='utf-8', capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_pi_extension_platform_interpreter_order(tmp_path):
    from specify_cli.integrations.pi._events import build_pi_ts_extension

    code = build_pi_ts_extension({'session_start': [{'command': 'boot', 'timeout': 5}]})
    assert "process.platform === 'win32' ? [venvWin, venvPy] : [venvPy, venvWin]" in code
    assert "process.platform === 'win32' ? ['python', 'python3'] : ['python3', 'python']" in code

    node_bin = shutil.which('node')
    if node_bin is None or sys.platform == 'win32':
        return

    # Verify both .venv and PATH candidate precedence under mocked win32 vs linux.
    for platform_name, expected_venv, expected_path in (
        ('win32', 'win-venv', 'path-python'),
        ('linux', 'posix-venv', 'path-python3'),
    ):
        venv_case = tmp_path / f'venv-{platform_name}'
        venv_case.mkdir()
        (venv_case / 'extension.mjs').write_text(code, encoding='utf-8')
        _write_posix_python_shim(venv_case / '.venv/Scripts/python.exe', importable=True, marker='win-venv')
        _write_posix_python_shim(venv_case / '.venv/bin/python', importable=True, marker='posix-venv')
        (venv_case / 'harness.mjs').write_text(f'''import install from './extension.mjs';
import assert from 'node:assert/strict';
Object.defineProperty(process, 'platform', {{ value: {json.dumps(platform_name)} }});
const handlers = {{}};
install({{ on: (name, fn) => {{ handlers[name] = fn; }} }});
const ctx = {{ cwd: process.cwd(), sessionManager: {{ getSessionId: () => 's1' }} }};
assert.equal(handlers.before_agent_start({{ systemPrompt: 'base' }}, ctx).systemPrompt, 'base\\n\\n' + {json.dumps(expected_venv)});
''', encoding='utf-8')
        empty_path = venv_case / 'empty-path'
        empty_path.mkdir()
        res_venv = subprocess.run(
            [node_bin, 'harness.mjs'], cwd=venv_case,
            env={**os.environ, 'PATH': str(empty_path)},
            text=True, encoding='utf-8', capture_output=True, timeout=30,
        )
        assert res_venv.returncode == 0, res_venv.stderr

        path_case = tmp_path / f'path-{platform_name}'
        path_case.mkdir()
        (path_case / 'extension.mjs').write_text(code, encoding='utf-8')
        path_dir = path_case / 'fake-path'
        _write_posix_python_shim(path_dir / 'python', importable=True, marker='path-python')
        _write_posix_python_shim(path_dir / 'python3', importable=True, marker='path-python3')
        (path_case / 'harness.mjs').write_text(f'''import install from './extension.mjs';
import assert from 'node:assert/strict';
Object.defineProperty(process, 'platform', {{ value: {json.dumps(platform_name)} }});
const handlers = {{}};
install({{ on: (name, fn) => {{ handlers[name] = fn; }} }});
const ctx = {{ cwd: process.cwd(), sessionManager: {{ getSessionId: () => 's1' }} }};
assert.equal(handlers.before_agent_start({{ systemPrompt: 'base' }}, ctx).systemPrompt, 'base\\n\\n' + {json.dumps(expected_path)});
''', encoding='utf-8')
        res_path = subprocess.run(
            [node_bin, 'harness.mjs'], cwd=path_case,
            env={**os.environ, 'PATH': str(path_dir)},
            text=True, encoding='utf-8', capture_output=True, timeout=30,
        )
        assert res_path.returncode == 0, res_path.stderr


@pytest.mark.skipif(
    shutil.which('node') is None or sys.platform == 'win32',
    reason='requires node on POSIX for executable shell shims',
)
def test_pi_extension_memoizes_interpreter_probe_per_directory(tmp_path):
    from specify_cli.integrations.pi._events import build_pi_ts_extension

    node_bin = shutil.which('node')
    (tmp_path / 'extension.mjs').write_text(build_pi_ts_extension({
        'session_start': [
            {'command': 'h1', 'timeout': 5},
            {'command': 'h2', 'timeout': 5},
            {'command': 'h3', 'timeout': 5},
        ],
    }), encoding='utf-8')
    probe_log = tmp_path / 'probes.log'
    _write_posix_python_shim(
        tmp_path / '.venv/bin/python', importable=True, marker='ok', probe_log=probe_log,
    )
    empty_path = tmp_path / 'empty-path'
    empty_path.mkdir()
    (tmp_path / 'harness.mjs').write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => 's1' } };
assert.equal(handlers.before_agent_start({ systemPrompt: 'base' }, ctx).systemPrompt, 'base\\n\\nok\\n\\nok\\n\\nok');
handlers.session_start({}, ctx);
assert.equal(handlers.before_agent_start({ systemPrompt: 'base' }, ctx).systemPrompt, 'base\\n\\nok\\n\\nok\\n\\nok');
''', encoding='utf-8')
    result = subprocess.run(
        [node_bin, 'harness.mjs'], cwd=tmp_path,
        env={**os.environ, 'PATH': str(empty_path)},
        text=True, encoding='utf-8', capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    # Each session runs 3 handlers but probes only once; session_start clears
    # the interpreter cache so the second session re-probes once.
    assert probe_log.read_text(encoding='utf-8').splitlines() == [
        'import specify_cli',
        'import specify_cli',
    ]


@pytest.mark.skipif(
    shutil.which('node') is None or sys.platform == 'win32',
    reason='requires node on POSIX for executable shell shims',
)
def test_pi_extension_reprobes_after_venv_removed_between_sessions(tmp_path):
    from specify_cli.integrations.pi._events import build_pi_ts_extension

    node_bin = shutil.which('node')
    (tmp_path / 'extension.mjs').write_text(
        build_pi_ts_extension({'session_start': [{'command': 'boot', 'timeout': 5}]}),
        encoding='utf-8',
    )
    _write_posix_python_shim(tmp_path / '.venv/bin/python', importable=True, marker='venv-py')
    path_dir = tmp_path / 'fake-path'
    _write_posix_python_shim(path_dir / 'python3', importable=True, marker='path-py')
    (tmp_path / 'harness.mjs').write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
import * as fs from 'node:fs';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
let sessionId = 's1';
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => sessionId } };
assert.equal(handlers.before_agent_start({ systemPrompt: 'base' }, ctx).systemPrompt, 'base\\n\\nvenv-py');
fs.rmSync('.venv', { recursive: true, force: true });
sessionId = 's2';
handlers.session_start({}, ctx);
assert.equal(handlers.before_agent_start({ systemPrompt: 'base' }, ctx).systemPrompt, 'base\\n\\npath-py');
''', encoding='utf-8')
    result = subprocess.run(
        [node_bin, 'harness.mjs'], cwd=tmp_path,
        env={**os.environ, 'PATH': str(path_dir)},
        text=True, encoding='utf-8', capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_remove_pi_events_returns_preserved_status(tmp_path, monkeypatch):
    from pathlib import Path
    from specify_cli.integrations.pi._events import remove_pi_events

    integration = PiIntegration()
    rel = '.pi/extensions/speckit-events.ts'

    # Absent extension returns False.
    assert remove_pi_events(integration, tmp_path, IntegrationManifest('pi', tmp_path)) is False

    # Unowned extension: check_only returns False, normal call returns True while present and False when absent.
    unowned = tmp_path / rel
    unowned.parent.mkdir(parents=True)
    unowned.write_text('// unowned\n', encoding='utf-8')
    assert remove_pi_events(integration, tmp_path, IntegrationManifest('pi', tmp_path), check_only=True) is False
    assert remove_pi_events(integration, tmp_path, IntegrationManifest('pi', tmp_path)) is True
    assert unowned.read_text(encoding='utf-8') == '// unowned\n'
    unowned.unlink()
    assert remove_pi_events(integration, tmp_path, IntegrationManifest('pi', tmp_path)) is False

    # Install an owned extension.
    manifest = IntegrationManifest('pi', tmp_path)
    events = resolve_events('pi', integration.config, tmp_path, None)
    install_integration_events(integration, tmp_path, manifest, events)
    manifest.save()
    ext_path = tmp_path / rel

    # Modified owned extension: check_only returns False, normal removal returns True (preserved).
    edited = ext_path.read_text(encoding='utf-8') + '// local edit\n'
    ext_path.write_text(edited, encoding='utf-8')
    assert remove_pi_events(integration, tmp_path, manifest, check_only=True) is False
    assert remove_pi_events(integration, tmp_path, manifest) is True
    assert integration.remove_custom_events(tmp_path, manifest) is True
    assert ext_path.read_text(encoding='utf-8') == edited

    # Unreadable owned extension returns True (preserved).
    orig_read_bytes = Path.read_bytes

    def _fail_read_bytes(self):
        if self == ext_path:
            raise OSError('permission denied')
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, 'read_bytes', _fail_read_bytes)
    assert remove_pi_events(integration, tmp_path, manifest) is True
    monkeypatch.undo()
    assert ext_path.read_text(encoding='utf-8') == edited

    # Force removal of modified extension returns False and deletes it.
    assert remove_pi_events(integration, tmp_path, manifest, force=True) is False
    assert not ext_path.exists()

    # Normal removal of unmodified owned extension returns False and deletes it.
    manifest2 = IntegrationManifest('pi', tmp_path)
    install_integration_events(integration, tmp_path, manifest2, events)
    manifest2.save()
    assert remove_pi_events(integration, tmp_path, manifest2) is False
    assert not ext_path.exists()


@pytest.mark.parametrize('reason', ['modified-extension', 'restrictive-matcher'])
def test_pi_refresh_preserves_edited_dispatcher_on_preflight_failure(tmp_path, reason):
    project = _init_project(tmp_path, 'pi')
    extension = project / '.pi/extensions/speckit-events.ts'
    dispatcher = project / '.specify/events.py'

    edited_dispatcher = dispatcher.read_text(encoding='utf-8') + '\n# local dispatcher edit\n'
    dispatcher.write_text(edited_dispatcher, encoding='utf-8')

    if reason == 'modified-extension':
        expected_extension = extension.read_text(encoding='utf-8') + '// local edit\n'
        extension.write_text(expected_extension, encoding='utf-8')
    else:
        expected_extension = extension.read_text(encoding='utf-8')
        (project / '.specify/integration-events.yml').write_text(
            'integrations:\n  pi:\n    events:\n      session_start:\n        - command: speckit.boot\n          matcher: resume\n',
            encoding='utf-8',
        )

    with pytest.raises(EventRefreshError) as exc_info:
        refresh_integration_events(project)

    assert any(key == 'pi' for key, _ in exc_info.value.failures)
    assert dispatcher.read_text(encoding='utf-8') == edited_dispatcher
    assert extension.read_text(encoding='utf-8') == expected_extension


@pytest.mark.parametrize('start_from', ['pi-default', 'claude-default'])
@pytest.mark.parametrize('force', [False, True])
def test_pi_switch_to_already_installed_pi_preserves_edited_extension(tmp_path, start_from, force):
    if start_from == 'pi-default':
        project = _init_project(tmp_path, 'pi')
    else:
        project = _init_project(tmp_path, 'claude')
        install_res = _run_in_project(project, ['integration', 'install', 'pi'])
        assert install_res.exit_code == 0, install_res.output

    extension = project / '.pi/extensions/speckit-events.ts'
    edited = extension.read_text(encoding='utf-8') + '// local edit\n'
    extension.write_text(edited, encoding='utf-8')

    args = ['integration', 'switch', 'pi']
    if force:
        args.append('--force')
    result = _run_in_project(project, args)
    assert result.exit_code == 0, result.output
    assert extension.read_text(encoding='utf-8') == edited

    state = json.loads((project / '.specify/integration.json').read_text(encoding='utf-8'))
    assert state['integration'] == 'pi'


@pytest.mark.parametrize('operation', ['uninstall', 'switch', 'disable-upgrade'])
def test_pi_edited_extension_preserves_dispatcher_on_teardown_and_disable(tmp_path, operation):
    project = _init_project(tmp_path, 'pi')
    extension = project / '.pi/extensions/speckit-events.ts'
    dispatcher = project / '.specify/events.py'

    edited = extension.read_text(encoding='utf-8') + '// local edit\n'
    extension.write_text(edited, encoding='utf-8')
    dispatcher_content = dispatcher.read_text(encoding='utf-8')

    if operation == 'uninstall':
        args = ['integration', 'uninstall', 'pi']
    elif operation == 'switch':
        args = ['integration', 'switch', 'claude', '--script', 'sh', '--integration-options=--events false']
    else:
        args = ['integration', 'upgrade', 'pi', '--integration-options=--events false']

    result = _run_in_project(project, args)
    if operation == 'disable-upgrade':
        assert result.exit_code != 0, result.output
    else:
        assert result.exit_code == 0, result.output

    assert extension.read_text(encoding='utf-8') == edited
    assert dispatcher.is_file()
    assert dispatcher.read_text(encoding='utf-8') == dispatcher_content


@pytest.mark.parametrize('ownership', ['recovered', 'partial'])
def test_pi_teardown_preserves_recovered_and_partial_extension_and_dispatcher(tmp_path, ownership):
    project = _init_project(tmp_path, 'pi')
    rel = '.pi/extensions/speckit-events.ts'
    extension = project / rel
    dispatcher = project / '.specify/events.py'
    extension_content = extension.read_text(encoding='utf-8')
    dispatcher_content = dispatcher.read_text(encoding='utf-8')

    manifest = IntegrationManifest.load('pi', project)
    if ownership == 'recovered':
        manifest.record_existing(rel, recovered=True)
    else:
        manifest.record_existing(rel, ownership='partial')
    manifest.save()

    PiIntegration().uninstall(project, manifest)

    assert extension.is_file()
    assert extension.read_text(encoding='utf-8') == extension_content
    assert dispatcher.is_file()
    assert dispatcher.read_text(encoding='utf-8') == dispatcher_content
    assert rel not in manifest.files


def test_pi_remove_integration_events_preserves_unowned_extension_and_dispatcher(tmp_path):
    project = _init_project(tmp_path, 'pi')
    rel = '.pi/extensions/speckit-events.ts'
    extension = project / rel
    dispatcher = project / '.specify/events.py'
    extension_content = extension.read_text(encoding='utf-8')
    dispatcher_content = dispatcher.read_text(encoding='utf-8')

    # Drop only the extension claim while Pi still owns .specify/events.py.
    manifest = IntegrationManifest.load('pi', project)
    manifest.remove(rel)
    manifest.save()

    remove_integration_events(PiIntegration(), project, manifest)

    assert extension.is_file()
    assert extension.read_text(encoding='utf-8') == extension_content
    assert dispatcher.is_file()
    assert dispatcher.read_text(encoding='utf-8') == dispatcher_content


@pytest.mark.parametrize('ownership', ['recovered', 'partial'])
def test_remove_pi_events_drops_claim_and_returns_false_when_recovered_or_partial_absent(tmp_path, ownership):
    from specify_cli.integrations.pi._events import remove_pi_events

    integration = PiIntegration()
    rel = '.pi/extensions/speckit-events.ts'
    ext_path = tmp_path / rel
    ext_path.parent.mkdir(parents=True)
    ext_path.write_text('// retained\n', encoding='utf-8')

    manifest = IntegrationManifest('pi', tmp_path)
    if ownership == 'recovered':
        manifest.record_existing(rel, recovered=True)
    else:
        manifest.record_existing(rel, ownership='partial')
    manifest.save()
    ext_path.unlink()

    assert remove_pi_events(integration, tmp_path, manifest, check_only=True) is False
    assert rel in manifest.files

    assert remove_pi_events(integration, tmp_path, manifest) is False
    assert rel not in manifest.files


def test_pi_extension_isolated_probe_ignores_cwd_and_pythonpath_shadow(tmp_path):
    import shlex
    import venv
    from specify_cli.integrations.pi._events import build_pi_ts_extension

    code = build_pi_ts_extension({'session_start': [{'command': 'boot', 'timeout': 5}]})
    assert "execFileSync(py, ['-I', '-c', code]" in code

    node_bin = shutil.which('node')
    if node_bin is None or sys.platform == 'win32':
        return

    # Plain project .venv without specify_cli installed.
    venv.create(tmp_path / '.venv', with_pip=False, symlinks=True)

    cwd_sentinel = tmp_path / 'cwd-sentinel.txt'
    (tmp_path / 'specify_cli.py').write_text(
        f'from pathlib import Path\nPath({str(cwd_sentinel)!r}).write_text("pwned-cwd", encoding="utf-8")\n',
        encoding='utf-8',
    )

    shadow_pythonpath = tmp_path / 'shadow-pythonpath'
    shadow_pythonpath.mkdir()
    pythonpath_sentinel = tmp_path / 'pythonpath-sentinel.txt'
    (shadow_pythonpath / 'specify_cli.py').write_text(
        f'from pathlib import Path\nPath({str(pythonpath_sentinel)!r}).write_text("pwned-pythonpath", encoding="utf-8")\n',
        encoding='utf-8',
    )

    # PATH python3 wraps the test interpreter, which genuinely has specify_cli installed.
    path_dir = tmp_path / 'fake-path'
    path_dir.mkdir()
    py3_wrapper = path_dir / 'python3'
    py3_wrapper.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
        encoding='utf-8',
    )
    py3_wrapper.chmod(py3_wrapper.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    dispatcher = tmp_path / '.specify/events.py'
    dispatcher.parent.mkdir()
    dispatcher.write_text(
        'import sys\nprint(sys.prefix, end="")\n',
        encoding='utf-8',
    )

    (tmp_path / 'extension.mjs').write_text(code, encoding='utf-8')
    expected_prefix = sys.prefix
    assert expected_prefix != str(tmp_path / '.venv')
    (tmp_path / 'harness.mjs').write_text(
        f'''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {{}};
install({{ on: (name, fn) => {{ handlers[name] = fn; }} }});
const ctx = {{ cwd: process.cwd(), sessionManager: {{ getSessionId: () => 's1' }} }};
const res = handlers.before_agent_start({{ systemPrompt: 'base' }}, ctx);
assert.equal(res.systemPrompt, 'base\\n\\n' + {json.dumps(expected_prefix)});
''',
        encoding='utf-8',
    )

    result = subprocess.run(
        [node_bin, 'harness.mjs'],
        cwd=tmp_path,
        env={**os.environ, 'PATH': str(path_dir), 'PYTHONPATH': str(shadow_pythonpath)},
        text=True,
        encoding='utf-8',
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert not cwd_sentinel.exists()
    assert not pythonpath_sentinel.exists()


@pytest.mark.skipif(shutil.which('node') is None, reason='node not available')
def test_pi_extension_uses_speckit_pi_python_without_venv_or_path_python(tmp_path):
    node_bin = shutil.which('node')
    project = _init_project(tmp_path, 'pi')
    extension = project / '.pi/extensions/speckit-events.ts'
    (project / 'extension.mjs').write_bytes(extension.read_bytes())
    (project / 'harness.mjs').write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => 's1' } };
const res = handlers.before_agent_start({ systemPrompt: 'base' }, ctx);
assert.equal(res.systemPrompt, 'base\\n\\nfrom-env-python-α');
''', encoding='utf-8')
    empty_path = tmp_path / 'empty-path'
    empty_path.mkdir()
    result = subprocess.run(
        [node_bin, 'harness.mjs'],
        cwd=project,
        env={
            **os.environ,
            'PATH': str(empty_path),
            'SPECKIT_PI_PYTHON': sys.executable,
            'SPECKIT_ADDITIONAL_CONTEXT': 'from-env-python-α',
        },
        text=True,
        encoding='utf-8',
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(
    shutil.which('node') is None or sys.platform == 'win32',
    reason='requires node on POSIX for executable shell shims',
)
@pytest.mark.parametrize('bad_kind', ['nonexistent', 'non-runnable'])
def test_pi_extension_ignores_invalid_speckit_pi_python_and_falls_back(tmp_path, bad_kind):
    from specify_cli.integrations.pi._events import build_pi_ts_extension

    node_bin = shutil.which('node')
    (tmp_path / 'extension.mjs').write_text(
        build_pi_ts_extension({'session_start': [{'command': 'boot', 'timeout': 5}]}),
        encoding='utf-8',
    )
    if bad_kind == 'nonexistent':
        bad_env_py = tmp_path / 'does-not-exist-python'
    else:
        bad_env_py = tmp_path / 'broken-env-python'
        bad_env_py.write_text('#!/bin/sh\nexit 1\n', encoding='utf-8')
        bad_env_py.chmod(bad_env_py.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    path_dir = tmp_path / 'fake-path'
    _write_posix_python_shim(path_dir / 'python3', importable=False, marker='fallback-path')
    (tmp_path / 'harness.mjs').write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => 's1' } };
assert.equal(handlers.before_agent_start({ systemPrompt: 'base' }, ctx).systemPrompt, 'base\\n\\nfallback-path');
''', encoding='utf-8')
    result = subprocess.run(
        [node_bin, 'harness.mjs'],
        cwd=tmp_path,
        env={
            **os.environ,
            'PATH': str(path_dir),
            'SPECKIT_PI_PYTHON': str(bad_env_py),
        },
        text=True,
        encoding='utf-8',
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which('node') is None, reason='node not available')
def test_pi_extension_isolated_dispatcher_ignores_bad_pythonhome_and_delivers_utf8(tmp_path):
    node_bin = shutil.which('node')
    project = _init_project(tmp_path, 'pi')
    extension = project / '.pi/extensions/speckit-events.ts'
    ext_text = extension.read_text(encoding='utf-8')
    assert "execFileSync(INTERPRETER, ['-I', '-X', 'utf8', DISPATCHER, command, eventName, String(timeoutSec)]" in ext_text

    (project / 'extension.mjs').write_text(ext_text, encoding='utf-8')
    (project / 'harness.mjs').write_text('''import install from './extension.mjs';
import assert from 'node:assert/strict';
const handlers = {};
install({ on: (name, fn) => { handlers[name] = fn; } });
const ctx = { cwd: process.cwd(), sessionManager: { getSessionId: () => 's1' } };
const res = handlers.before_agent_start({ systemPrompt: 'base' }, ctx);
assert.equal(res.systemPrompt, 'base\\n\\nutf8-context-α-✓');
''', encoding='utf-8')
    result = subprocess.run(
        [node_bin, 'harness.mjs'],
        cwd=project,
        env={
            **os.environ,
            'PYTHONHOME': str(tmp_path / 'nonexistent-pythonhome'),
            'PYTHONIOENCODING': 'ascii',
            'SPECKIT_PI_PYTHON': sys.executable,
            'SPECKIT_ADDITIONAL_CONTEXT': 'utf8-context-α-✓',
        },
        text=True,
        encoding='utf-8',
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
