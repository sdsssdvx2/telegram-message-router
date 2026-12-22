"""Tests for the webtoon refresh check, the outside watch and the keepalive push."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch
import urllib.error

ROOT = Path(__file__).resolve().parents[2]
REFRESH = ROOT / '.github/workflows/notion-webtoon-refresh.yml'
REFRESH_CODE = compile(textwrap.dedent(
    REFRESH.read_text(encoding='utf-8').split("python - <<'PY'\n", 1)[1].rsplit('          PY', 1)[0]
), str(REFRESH), 'exec')
spec = importlib.util.spec_from_file_location('outside_watch', ROOT / '.github/scripts/outside-watch.py')
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)
KEEPALIVE = ROOT / '.github/scripts/keepalive.sh'
NOW = 1_800_000_000.0
HOUR = 3600


class Response:
    def __init__(self, data):
        self.data = json.dumps(data).encode()
        self.status = 200
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self): return self.data


class WebtoonRefreshTests(unittest.TestCase):
    def run_refresh(self, result=None, http_error=None):
        def fetch(request, timeout=None):
            if 'token' in request.full_url:
                return Response({'value': 'oidc-fixture-only'})
            if http_error:
                raise urllib.error.HTTPError(request.full_url, http_error, 'error', {}, None)
            return Response(result)
        env = {'ACTIONS_ID_TOKEN_REQUEST_URL': 'https://example.invalid/token?x=1',
               'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'request-fixture-only'}
        output = io.StringIO()
        code = 0
        with patch.dict(os.environ, env), patch('urllib.request.urlopen', fetch), \
                patch('time.time', return_value=NOW), patch('time.sleep'), contextlib.redirect_stdout(output):
            try:
                exec(REFRESH_CODE, {})
            except SystemExit as stopped:
                code = stopped.code
        return code, output.getvalue()

    def test_recent_finish_passes(self):
        code, out = self.run_refresh({'status': 'done', 'done': True, 'phase': 'done', 'finished_at': NOW - 2 * HOUR})
        self.assertEqual(code, 0)
        self.assertNotIn('::error::', out)

    def test_worker_error_fails(self):
        code, out = self.run_refresh({'status': 'running', 'phase': 'running', 'started_at': NOW - HOUR,
                                      'worker_error': {'type': 'NotionError', 'at': NOW - 60}})
        self.assertIn('오류로 멈춤(NotionError)', str(code))
        self.assertIn('::error::', out)

    def test_old_finish_fails(self):
        code, _ = self.run_refresh({'status': 'done', 'done': True, 'phase': 'done', 'finished_at': NOW - 30 * HOUR})
        self.assertIn('마지막 완료가 30시간 전', str(code))

    def test_missing_finish_fails(self):
        code, _ = self.run_refresh({'status': 'waiting', 'done': False})
        self.assertIn('완료 기록이 없음', str(code))

    def test_todays_run_in_progress_passes(self):
        code, _ = self.run_refresh({'status': 'running', 'phase': 'running', 'started_at': NOW - 2 * HOUR})
        self.assertEqual(code, 0)

    def test_stuck_run_fails(self):
        code, _ = self.run_refresh({'status': 'running', 'phase': 'running', 'started_at': NOW - 7 * HOUR})
        self.assertIn('6시간', str(code))

    def test_new_day_just_started_passes(self):
        code, _ = self.run_refresh({'status': 'running', 'done': False, 'phase': 'done', 'finished_at': NOW - 25 * HOUR})
        self.assertEqual(code, 0)

    def test_authorization_failure_still_fails(self):
        code, _ = self.run_refresh(http_error=401)
        self.assertIn('HTTP 401', str(code))


class OutsideWatchTests(unittest.TestCase):
    def run_watch(self, answers, now=NOW, memory=None):
        """answers: url -> list of (status, data) returned in order."""
        calls = {}
        def fetch(url, timeout):
            calls[url] = calls.get(url, 0) + 1
            queue = answers[url]
            return queue.pop(0) if len(queue) > 1 else queue[0]
        output = io.StringIO()
        with patch.object(watch, 'fetch', fetch), contextlib.redirect_stdout(output):
            code = watch.main(sleep=lambda s: None, now=lambda: now, memory_path=memory)
        return code, output.getvalue(), calls

    def healthy(self):
        mlk, ledger, webtoon = (url for _, url, _ in watch.TARGETS)
        return {
            mlk: [(200, {'status': 'ok', 'checks': []})],
            ledger: [(200, {'status': 'ok', 'checks': []})],
            webtoon: [(200, {'status': 'ok', 'refresh': {'loaded': True, 'phase': 'done', 'finished_at': NOW - 3 * HOUR}})],
        }

    def error_line(self, out):
        lines = [line for line in out.splitlines() if line.startswith('::error::')]
        self.assertEqual(len(lines), 1)
        return lines[0]

    def test_all_healthy_passes(self):
        code, out, _ = self.run_watch(self.healthy())
        self.assertEqual(code, 0)
        self.assertNotIn('::error::', out)

    def test_503_fails_after_retries(self):
        answers = self.healthy()
        ledger = watch.TARGETS[1][1]
        answers[ledger] = [(503, {'ok': False, 'error': 'd1'})]
        code, out, calls = self.run_watch(answers)
        self.assertEqual(code, 1)
        self.assertEqual(calls[ledger], 3)
        self.assertIn('영양제 HTTP 503', self.error_line(out))

    def test_no_answer_fails(self):
        answers = self.healthy()
        answers[watch.TARGETS[0][1]] = [(None, None)]
        code, out, _ = self.run_watch(answers)
        self.assertEqual(code, 1)
        self.assertIn('레시피 응답 없음', self.error_line(out))

    def test_warn_names_the_check(self):
        answers = self.healthy()
        answers[watch.TARGETS[0][1]] = [(200, {'status': 'warn', 'checks': [
            {'name': '레시피 매일 백업', 'status': 'warn', 'why': ['no_daily_backup_30h']},
            {'name': '레시피 야간 영양 보충', 'status': 'ok', 'why': []}]})]
        code, out, _ = self.run_watch(answers)
        self.assertEqual(code, 1)
        line = self.error_line(out)
        self.assertIn('레시피 warn: 레시피 매일 백업(no_daily_backup_30h)', line)
        self.assertNotIn('야간', line)

    def test_cold_start_retries_until_loaded(self):
        answers = self.healthy()
        webtoon = watch.TARGETS[2][1]
        answers[webtoon] = [(None, None), (200, {'status': 'ok', 'refresh': {'loaded': False}}),
                            (200, {'status': 'ok', 'refresh': {'loaded': True, 'phase': 'running', 'started_at': NOW - HOUR}})]
        code, _, calls = self.run_watch(answers)
        self.assertEqual(code, 0)
        self.assertEqual(calls[webtoon], 3)

    def test_webtoon_worker_error_fails(self):
        answers = self.healthy()
        answers[watch.TARGETS[2][1]] = [(200, {'status': 'ok', 'refresh': {
            'loaded': True, 'phase': 'running', 'started_at': NOW - HOUR, 'worker_error': 'TimeoutError'}})]
        code, out, _ = self.run_watch(answers)
        self.assertEqual(code, 1)
        self.assertIn('웹툰 서버 warn: 하루 갱신이 오류로 멈춤(TimeoutError)', self.error_line(out))

    def test_webtoon_old_finish_fails(self):
        answers = self.healthy()
        answers[watch.TARGETS[2][1]] = [(200, {'status': 'ok', 'refresh': {
            'loaded': True, 'phase': 'done', 'finished_at': NOW - 40 * HOUR}})]
        code, out, _ = self.run_watch(answers)
        self.assertEqual(code, 1)
        self.assertIn('마지막 완료가 40시간 전', self.error_line(out))

    def test_several_problems_share_one_line(self):
        answers = self.healthy()
        answers[watch.TARGETS[0][1]] = [(None, None)]
        answers[watch.TARGETS[1][1]] = [(503, None)]
        code, out, _ = self.run_watch(answers)
        self.assertEqual(code, 1)
        line = self.error_line(out)
        self.assertIn('레시피 응답 없음; 영양제 HTTP 503', line)

    # ---- tolerated once, reported when it lasts ----
    def memory(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        return os.path.join(folder, 'memory.json')

    def with_lines(self, count, now=NOW, why=('unresolved_lines',), extra=()):
        """The recipe page with unsorted order lines; the other two are healthy at `now`."""
        answers = self.healthy_at(now)
        answers[watch.TARGETS[0][1]] = [(200, {'status': 'warn', 'checks': [
            {'name': '주문 자동 등록', 'status': 'warn', 'why': list(why), 'last_run': {'unresolved': count}}, *extra]})]
        return answers

    def healthy_at(self, now):
        answers = self.healthy()
        answers[watch.TARGETS[2][1]] = [(200, {'status': 'ok', 'refresh': {
            'loaded': True, 'phase': 'done', 'finished_at': now - 3 * HOUR}})]
        return answers

    def with_429(self, now=NOW, target=2, then=()):
        answers = self.healthy_at(now)
        answers[watch.TARGETS[target][1]] = [(429, None), *then]
        return answers

    def test_429_that_clears_within_the_run_passes(self):
        good = self.healthy()[watch.TARGETS[2][1]][0]
        code, out, calls = self.run_watch(self.with_429(then=[(429, None), good]))
        self.assertEqual((code, calls[watch.TARGETS[2][1]]), (0, 3))
        self.assertNotIn('::', out)

    def test_waking_up_after_a_429_still_gets_its_own_retries(self):
        good = self.healthy()[watch.TARGETS[2][1]][0]
        code, _, calls = self.run_watch(self.with_429(then=[(None, None), (502, None), good]))
        self.assertEqual((code, calls[watch.TARGETS[2][1]]), (0, 4))

    def test_webtoon_429_for_one_whole_run_only_warns(self):
        code, out, calls = self.run_watch(self.with_429(), memory=self.memory())
        self.assertEqual((code, calls[watch.TARGETS[2][1]]), (0, 6))
        self.assertIn('::warning::', out)
        self.assertIn('웹툰 서버 HTTP 429', out)

    def test_webtoon_429_on_the_next_run_too_fails(self):
        memory = self.memory()
        self.run_watch(self.with_429(), memory=memory)
        code, out, _ = self.run_watch(self.with_429(NOW + 9 * HOUR), now=NOW + 9 * HOUR, memory=memory)
        self.assertEqual(code, 1)
        self.assertIn('웹툰 서버 HTTP 429, 9시간째 이어짐', self.error_line(out))

    def test_a_good_answer_between_two_429_starts_over(self):
        memory = self.memory()
        for hours, answers in ((0, self.with_429()), (12, self.healthy_at(NOW + 12 * HOUR)),
                               (24, self.with_429(NOW + 24 * HOUR))):
            code, out, _ = self.run_watch(answers, now=NOW + hours * HOUR, memory=memory)
            self.assertEqual(code, 0, out)

    def test_a_503_between_two_429_does_not_reset_the_clock(self):
        memory = self.memory()
        down = self.healthy()
        down[watch.TARGETS[2][1]] = [(503, None)]
        codes = [self.run_watch(answers, now=NOW + hours * HOUR, memory=memory)[0] for hours, answers in (
            (0, self.with_429()), (12, down), (24, self.with_429(NOW + 24 * HOUR)))]
        self.assertEqual(codes, [0, 1, 1])

    def test_lasting_429_from_another_site_fails_at_once(self):
        code, out, calls = self.run_watch(self.with_429(target=0), memory=self.memory())
        self.assertEqual((code, calls[watch.TARGETS[0][1]]), (1, 6))
        self.assertIn('레시피 HTTP 429', self.error_line(out))

    def test_one_unsorted_line_passes_until_the_site_drops_it(self):
        memory = self.memory()
        for hours in range(0, 6 * 24 + 12, 12):  # the site stops counting it after about 6 days
            now = NOW + hours * HOUR
            code, out, _ = self.run_watch(self.with_lines(1, now), now=now, memory=memory)
            self.assertEqual(code, 0, out)
            self.assertIn('::warning::', out)
            self.assertIn('주문 자동 등록(unresolved_lines) 1줄', out)

    def test_lines_that_stay_for_a_week_fail(self):
        memory = self.memory()
        codes = [self.run_watch(self.with_lines(2, NOW + h * HOUR), now=NOW + h * HOUR, memory=memory)
                 for h in range(0, 7 * 24 + 12, 12)]
        self.assertEqual([code for code, _, _ in codes], [0] * 14 + [1])
        self.assertIn('2줄, 7일째 이어짐', self.error_line(codes[-1][1]))

    def test_no_answer_in_between_keeps_the_week_running(self):
        memory = self.memory()
        self.run_watch(self.with_lines(1), memory=memory)
        for days in (2, 4, 6):
            now = NOW + days * 24 * HOUR
            down = self.healthy_at(now)
            down[watch.TARGETS[0][1]] = [(None, None)]
            self.assertEqual(self.run_watch(down, now=now - HOUR, memory=memory)[0], 1)
            self.assertEqual(self.run_watch(self.with_lines(1, now), now=now, memory=memory)[0], 0)
        now = NOW + 7 * 24 * HOUR
        self.assertEqual(self.run_watch(self.with_lines(1, now), now=now, memory=memory)[0], 1)

    def test_piled_up_lines_fail_at_once(self):
        code, out, _ = self.run_watch(self.with_lines(3), memory=self.memory())
        self.assertEqual(code, 1)
        self.assertIn('unresolved_lines', self.error_line(out))

    def test_unsorted_lines_never_hide_another_reason(self):
        for why in (('fail_streak', 'unresolved_lines'), ('unresolved_lines', 'no_run_3h'), ('no_orders_72h',)):
            code, out, _ = self.run_watch(self.with_lines(1, why=why), memory=self.memory())
            self.assertEqual(code, 1)
            self.assertIn(why[-1], self.error_line(out))

    def test_unsorted_lines_never_hide_another_check(self):
        backup = {'name': '매일 백업', 'status': 'warn', 'why': ['no_daily_backup_30h']}
        code, out, _ = self.run_watch(self.with_lines(1, extra=[backup]), memory=self.memory())
        self.assertEqual(code, 1)
        self.assertIn('매일 백업(no_daily_backup_30h)', self.error_line(out))

    def test_unknown_number_of_lines_fails(self):
        for count in (None, 'x', True, 0):
            code, _, _ = self.run_watch(self.with_lines(count), memory=self.memory())
            self.assertEqual(code, 1)

    def test_broken_or_old_memory_starts_over(self):
        case = {'레시피:lines': {'since': NOW - 30 * 24 * HOUR, 'last': NOW - 4 * 24 * HOUR}}
        future = {'레시피:lines': {'since': NOW + HOUR, 'last': NOW + 2 * HOUR}}
        for text in ('', '[]', '{"x": 1}', '{"레시피:lines": {"since": "y"}}', json.dumps(case), json.dumps(future)):
            memory = self.memory()
            Path(memory).write_text(text, encoding='utf-8')
            self.assertEqual(self.run_watch(self.with_lines(1), memory=memory)[0], 0, text)
            self.assertEqual(json.loads(Path(memory).read_text(encoding='utf-8')),
                             {'레시피:lines': {'since': NOW, 'last': NOW}})

    def test_healthy_run_empties_the_memory(self):
        memory = self.memory()
        self.run_watch(self.with_lines(1), memory=memory)
        self.run_watch(self.healthy(), memory=memory)
        self.assertEqual(Path(memory).read_text(encoding='utf-8'), '{}')  # the workflow compares this text


@unittest.skipUnless(shutil.which('git') and shutil.which('bash'), 'git and bash are required')
class KeepaliveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = {**os.environ, 'GIT_CONFIG_GLOBAL': str(self.tmp / 'gitconfig'), 'GIT_CONFIG_NOSYSTEM': '1'}
        self.remote = self.tmp / 'remote.git'
        self.git('init', '--bare', '-b', 'main', str(self.remote), cwd=self.tmp)
        seed = self.tmp / 'seed'
        self.git('clone', str(self.remote), str(seed), cwd=self.tmp)
        (seed / '.github').mkdir()
        (seed / '.github/keepalive.txt').write_text('start\n')
        self.git('-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'add', '.', cwd=seed)
        self.git('-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-m', 'seed', cwd=seed)
        self.git('push', 'origin', 'HEAD:refs/heads/main', cwd=seed)
        self.work = self.tmp / 'work'
        self.git('clone', str(self.remote), str(self.work), cwd=self.tmp)

    def git(self, *args, cwd):
        return subprocess.run(['git', *args], cwd=cwd, env=self.env, check=True, capture_output=True, text=True).stdout

    def run_keepalive(self):
        return subprocess.run(['bash', str(KEEPALIVE)], cwd=self.work, env=self.env, capture_output=True, text=True)

    def test_push_reaches_remote(self):
        result = self.run_keepalive()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        head = self.git('rev-parse', 'HEAD', cwd=self.work).strip()
        remote = self.git('rev-parse', 'refs/heads/main', cwd=self.remote).strip()
        self.assertEqual(head, remote)

    def test_refused_push_fails_the_run(self):
        hook = self.remote / 'hooks/pre-receive'
        hook.write_text('#!/bin/sh\necho refused >&2\nexit 1\n')
        hook.chmod(0o755)
        result = self.run_keepalive()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('::error::keepalive 커밋을 main에 올리지 못함', result.stdout)


if __name__ == '__main__':
    unittest.main(verbosity=2)
