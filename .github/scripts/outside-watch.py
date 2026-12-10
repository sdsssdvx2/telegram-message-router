"""Outside watch: read the public, data-free health pages from GitHub.

Fails (exit 1, one ::error:: line) when a page answers 503 or another error,
does not answer, says "warn", or the webtoon server's daily run is paused,
stuck or more than a day old. Reads only; sends nothing anywhere.
"""
import json
import sys
import time
import urllib.error
import urllib.request

DAY, STUCK = 24 * 3600, 6 * 3600
TARGETS = (
    ('레시피', 'https://my-little-kitchen.joj2035.workers.dev/healthz', 'checks'),
    ('영양제', 'https://supplement-ledger.joj2035.workers.dev/healthz', 'checks'),
    # Render free plan sleeps; the first request may take about a minute.
    ('웹툰 서버', 'https://notion-webtoon-sync-sdsssdvx2.onrender.com/healthz', 'webtoon'),
)
HEADERS = {'User-Agent': 'telegram-message-router-outside-watch/1', 'Accept': 'application/json'}


def fetch(url, timeout):
    """(HTTP status or None when nothing answered, parsed JSON or None)."""
    request = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status, body = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, body = error.code, b''
    except (urllib.error.URLError, TimeoutError, OSError):
        return None, None
    try:
        data = json.loads(body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        data = None
    return status, data if isinstance(data, dict) else None


def seconds(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def checks_problem(name, data):
    if data.get('status') == 'ok':
        return None
    if data.get('status') != 'warn':
        return '%s 상태 값 이상' % name
    warned = []
    for check in data.get('checks') or []:
        if isinstance(check, dict) and check.get('status') == 'warn':
            why = ','.join(str(w) for w in check.get('why') or [])
            warned.append(str(check.get('name') or '?') + ('(%s)' % why if why else ''))
    return '%s warn: %s' % (name, ' / '.join(warned) or '항목 모름')


def webtoon_problem(name, data, now):
    if data.get('status') != 'ok':
        return '%s 상태 값 이상' % name
    refresh = data.get('refresh')
    if not isinstance(refresh, dict) or not refresh.get('loaded'):
        return '%s 하루 갱신 상태를 아직 못 읽음' % name
    if refresh.get('worker_error'):
        return '%s warn: 하루 갱신이 오류로 멈춤(%s)' % (name, str(refresh['worker_error'])[:40])
    phase = refresh.get('phase')
    started, finished = seconds(refresh.get('started_at')), seconds(refresh.get('finished_at'))
    if phase == 'running':
        if started is not None and 0 <= now - started <= STUCK:
            return None
        return '%s warn: 하루 갱신이 6시간 넘게 안 끝남' % name
    last = finished if finished is not None else (started if phase == 'done' else None)
    if last is None:
        return '%s warn: 하루 갱신 완료 기록 없음' % name
    age = now - last
    if age <= DAY or (refresh.get('worker_running') and age <= 2 * DAY):
        return None
    return '%s warn: 하루 갱신 마지막 완료가 %d시간 전' % (name, int(age // 3600))


def check(name, url, kind, attempts=3, pause=20, timeout=90, sleep=time.sleep, now=time.time):
    for attempt in range(attempts):
        status, data = fetch(url, timeout)
        refresh = data.get('refresh') if data is not None else None
        retry = status is None or status >= 500 or (
            kind == 'webtoon' and status == 200 and data is not None
            and not (isinstance(refresh, dict) and refresh.get('loaded')))
        if not retry or attempt == attempts - 1:
            break
        sleep(pause)
    if status is None:
        return '%s 응답 없음' % name
    if status != 200:
        return '%s HTTP %s' % (name, status)
    if data is None:
        return '%s 응답이 JSON이 아님' % name
    return webtoon_problem(name, data, now()) if kind == 'webtoon' else checks_problem(name, data)


def main(targets=TARGETS, **options):
    problems = []
    for name, url, kind in targets:
        problem = check(name, url, kind, **options)
        print('%s: %s' % (name, problem or 'ok'), flush=True)
        if problem:
            problems.append(problem)
    if problems:
        line = '바깥 감시 실패: ' + '; '.join(problems)
        print('::error::' + line, flush=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
