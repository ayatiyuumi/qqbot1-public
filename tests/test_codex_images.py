"""Codex 原生图片：合成文件与假子进程，不调用模型或 QQ。"""

import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from PIL import Image
from src.bot_core import codex_images as ci


def png():
    out = io.BytesIO()
    Image.new('RGB', (12, 12), 'blue').save(out, format='PNG')
    return out.getvalue()


class CodexImageFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.thread = str(uuid4())
        self.folder = self.root / self.thread
        self.folder.mkdir()

    def test_trusted_thread_and_verified_native_artifact(self):
        log = self.root / 'events.jsonl'
        log.write_text(json.dumps({'type': 'thread.started', 'thread_id': self.thread}) + '\n', encoding='utf-8')
        self.assertEqual(ci._thread_id(log), self.thread)
        (self.folder / 'exec-native.png').write_bytes(png())
        self.assertEqual(ci._generated_image(self.root, self.thread, time.time()), (png(), 'image/png'))

    def test_model_claimed_path_is_not_a_native_artifact(self):
        unrelated = self.root / 'secret.png'
        unrelated.write_bytes(png())
        log = self.root / 'events.jsonl'
        log.write_text(json.dumps({'type': 'item.completed', 'item': {
            'type': 'agent_message', 'text': str(unrelated)}}), encoding='utf-8')
        self.assertIsNone(ci._thread_id(log))
        self.assertIsNone(ci._generated_image(self.root, self.thread, time.time()))

    def test_bad_uuid_cannot_select_an_arbitrary_directory(self):
        log = self.root / 'events.jsonl'
        log.write_text(json.dumps({'type': 'thread.started', 'thread_id': '../outside'}), encoding='utf-8')
        self.assertIsNone(ci._thread_id(log))
        with self.assertRaises(ValueError):
            ci._generated_image(self.root, '../outside', time.time())

    def test_old_other_session_and_invalid_files_are_rejected(self):
        current = self.folder / 'exec-old.png'
        current.write_bytes(png())
        os.utime(current, (10, 10))
        (self.folder / 'exec-bad.png').write_bytes(b'not an image')
        (self.folder / 'not-native.png').write_bytes(png())
        another = self.root / str(uuid4())
        another.mkdir()
        (another / 'exec-other.png').write_bytes(png())
        self.assertIsNone(ci._generated_image(self.root, self.thread, time.time()))

    def test_size_limit_and_format_validation(self):
        path = self.folder / 'exec-test.png'
        path.write_bytes(png())
        with patch.object(ci, '_MAX_BYTES', 4):
            self.assertIsNone(ci._generated_image(self.root, self.thread, time.time()))
        gif = self.folder / 'exec-test.gif'
        Image.new('RGB', (2, 2)).save(gif)
        with self.assertRaises(ValueError):
            ci._image_bytes(gif)


class CodexImageProcessTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows package registration')
    def test_uses_registered_desktop_cli_when_path_does_not_have_it(self):
        with TemporaryDirectory() as temp:
            install = Path(temp) / 'OpenAI.Codex_new_version'
            binary = install / 'app/resources/codex.exe'
            binary.parent.mkdir(parents=True)
            binary.touch()
            result = ci.subprocess.CompletedProcess([], 0, stdout=str(install) + '\n')
            with patch.object(ci.shutil, 'which', return_value=None) as which, \
                 patch.object(ci.subprocess, 'run', return_value=result) as query:
                self.assertEqual(ci._find_codex(), str(binary))
            which.assert_called_once_with('codex.exe')
            self.assertIn('Get-AppxPackage -Name OpenAI.Codex', query.call_args.args[0][-1])

    def test_command_disables_host_tools_and_keeps_native_image_host(self):
        command = ci._command('codex.exe', 'gpt-6-luna', [Path('reference.png')])
        self.assertIn('--ephemeral', command)
        self.assertIn('read-only', command)
        self.assertIn('forced_login_method="chatgpt"', command)
        self.assertIn('memories.use_memories=false', command)
        self.assertIn('memories.generate_memories=false', command)
        disabled = [command[i + 1] for i, arg in enumerate(command[:-1]) if arg == '--disable']
        self.assertTrue({'shell_tool', 'apps', 'plugins', 'multi_agent', 'view_image',
                         'browser_use', 'browser_use_external', 'browser_use_full_cdp_access',
                         'computer_use', 'in_app_browser', 'browser_annotation_api',
                         'external_agent_memory_import'} <= set(disabled))
        self.assertNotIn('code_mode_host', disabled)
        self.assertEqual(command[-3:], ['--image', 'reference.png', '-'])

    def test_process_returns_only_its_image_and_strips_api_key_environment(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            thread = str(uuid4())
            process = Mock()
            process.poll.return_value = 0
            seen = {}

            def start(command, **kwargs):
                seen.update(kwargs)
                seen['command'] = command
                kwargs['stdout'].write((json.dumps({'type': 'thread.started', 'thread_id': thread}) + '\n').encode())
                kwargs['stdout'].flush()
                folder = root / 'generated_images' / thread
                folder.mkdir(parents=True)
                (folder / 'exec-native.png').write_bytes(png())
                return process

            with patch.object(ci, '_JOBS', root / 'jobs'), \
                 patch.object(ci.shutil, 'which', return_value='codex.exe'), \
                 patch.dict(os.environ, {'CODEX_HOME': str(root), 'OPENAI_API_KEY': 'synthetic-key',
                                         'OPENAI_BASE_URL': 'https://example.invalid'}), \
                 patch.object(ci.subprocess, 'Popen', side_effect=start), \
                 patch.object(ci, '_stop') as stop:
                result = ci._run('画一只猫', [(png(), 'image/png')], 'gpt-6-luna')
            self.assertEqual(result, (png(), 'image/png'))
            self.assertNotIn('OPENAI_API_KEY', seen['env'])
            self.assertNotIn('OPENAI_BASE_URL', seen['env'])
            self.assertIn('--image', seen['command'])
            self.assertIn('画一只猫', process.stdin.write.call_args.args[0].decode())
            self.assertIn('不得调用其它工具', process.stdin.write.call_args.args[0].decode())
            stop.assert_called_once_with(process)
            self.assertFalse(Path(seen['cwd']).exists())

    def test_process_checks_final_file_after_seeing_the_cli_exit(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            thread = str(uuid4())
            process = Mock()

            def launch(command, **kwargs):
                def finish_writing():
                    # The CLI completes its last writes immediately before it exits.
                    kwargs['stdout'].write((json.dumps({'type': 'thread.started', 'thread_id': thread}) + '\n').encode())
                    kwargs['stdout'].flush()
                    folder = root / 'generated_images' / thread
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / 'exec-last.png').write_bytes(png())
                    return 0
                process.poll.side_effect = finish_writing
                return process

            with (
                patch.object(ci, '_JOBS', root / 'jobs'),
                patch.object(ci, '_find_codex', return_value='codex.exe'),
                patch.dict(os.environ, {'CODEX_HOME': str(root)}),
                patch.object(ci.subprocess, 'Popen', side_effect=launch),
                patch.object(ci, '_stop'),
            ):
                self.assertEqual(ci._run('画一只猫', [], 'gpt-6-luna'), (png(), 'image/png'))

    def test_cli_failure_and_assistant_report_are_distinct(self):
        with TemporaryDirectory() as temp:
            log = Path(temp) / 'events.jsonl'
            report = {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': '工具安全拦截'}}
            log.write_text(json.dumps(report) + '\n', encoding='utf-8')
            self.assertEqual(ci._terminal_report(log), {'assistant_report': '工具安全拦截'})
            error = {'type': 'turn.failed', 'error': {'message': 'synthetic transport error'}}
            with log.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(error) + '\n')
            self.assertEqual(ci._terminal_report(log), {
                'assistant_report': '工具安全拦截', 'cli_error': 'synthetic transport error',
            })

    def test_timeout_stops_child_before_windows_temp_cleanup(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            process = Mock()
            process.poll.return_value = None
            seen = {}
            def start(*args, **kwargs):
                seen.update(kwargs)
                return process
            def stop(child):
                self.assertIs(child, process)
                self.assertTrue(Path(seen['cwd']).exists())
                process.poll.return_value = -1
            with patch.object(ci, '_JOBS', root / 'jobs'), \
                 patch.object(ci, '_TIMEOUT', 0), \
                 patch.object(ci.shutil, 'which', return_value='codex.exe'), \
                 patch.object(ci.subprocess, 'Popen', side_effect=start), \
                 patch.object(ci, '_stop', side_effect=stop) as kill:
                with self.assertRaises(ci.CodexImageError) as caught:
                    ci._run('画一只猫', [], 'gpt-6-luna')
            self.assertIn('timeout', caught.exception.detail)
            self.assertFalse(Path(seen['cwd']).exists())
            kill.assert_called_once()

    def test_one_generation_at_a_time(self):
        ci._BUSY.acquire()
        try:
            with self.assertRaisesRegex(ci.CodexImageError, '正在画'):
                ci._run('画一只猫', [], 'gpt-6-luna')
        finally:
            ci._BUSY.release()


class CodexImageAccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_and_profile_must_match_before_starting_a_process(self):
        with patch.object(ci.chatgpt_plus, 'configured_owner', return_value='1'), \
             patch.object(ci.chatgpt_plus, 'read_profile', return_value={'owner_qq': '2'}), \
             patch.object(ci, '_run') as run:
            for owner in ('2', '1'):
                with self.assertRaises(ci.CodexImageError):
                    await ci.generate_image(owner, '画一只猫')
            run.assert_not_called()

    async def test_image_uses_selected_gpt_model_and_current_refs(self):
        refs = [(png(), 'image/png')]
        with patch.object(ci.chatgpt_plus, 'configured_owner', return_value='1'), \
             patch.object(ci.chatgpt_plus, 'read_profile', return_value={'owner_qq': '1', 'model': 'gpt-6-luna'}), \
             patch.object(ci.asyncio, 'to_thread', new_callable=AsyncMock, return_value=(png(), 'image/png')) as run:
            await ci.generate_image('1', '把这张图改成蓝色', refs)
        self.assertEqual(run.await_args.args[1:], ('把这张图改成蓝色', refs, 'gpt-6-luna'))
