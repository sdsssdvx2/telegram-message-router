"""Outside watch: read the public, data-free health pages from GitHub.

Fails (exit 1, one ::error:: line) when a page answers 503 or another error,
does not answer, says "warn", or the webtoon server's daily run is paused,
stuck or more than a day old. Reads only; sends nothing anywhere.

Two things are not a breakdown by themselves. They show as a ::warning:: line
and fail the run only when they last (the limits are just below):
- a few order lines the recipe site could not sort. It retries them itself and
  drops them from its count after about 6 days.
- HTTP 429 from the webtoon server. Render answers 429 for a sleeping free
  server at times; the request never reaches the server.
How long something has lasted comes from a small memory file, which the
workflow keeps in the Actions cache between runs.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

HOUR = 3600
DAY, STUCK = 24 * HOUR, 6 * HOUR

# Limits for the two tolerated cases.
LINES_FAIL_AT = 3            # this many unsorted order lines at once: fail right away
LINES_FAIL_AFTER = 7 * DAY   # fewer, but there on every run for this long: fail
BUSY_TRIES, BUSY_PAUSE = 6, 60  # a 429 is asked again, 6 times over 5 minutes
BUSY_FAIL_AFTER = 6 * HOUR   # still 429 on a later run at least this long after the first: fail
FORGET = 3 * DAY             # a memory not refreshed for this long starts over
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


def unsorted_lines(check):
    """How many order lines, when that is all this check warns about; else None."""
    last_run = check.get('last_run')
    count = last_run.get('unresolved') if isinstance(last_run, dict) else None
    if check.get('why') != ['unresolved_lines'] or type(count) is not int:
        return None
    return count if 0 < count < LINES_FAIL_AT else None


def checks_problem(name, data):
    """(problem that fails now or None, tolerated case or None)."""
    if data.get('status') == 'ok':
        return None, None
    if data.get('status') != 'warn':
        return '%s 상태 값 이상' % name, None
    warned, tolerated = [], None
    for check in data.get('checks') or []:
        if isinstance(check, dict) and check.get('status') == 'warn':
            why = ','.join(str(w) for w in check.get('why') or [])
            text = str(check.get('name') or '?') + ('(%s)' % why if why else '')
            count = unsorted_lines(check)
            if count:
                tolerated = ('lines', LINES_FAIL_AFTER, '%s warn: %s %d줄' % (name, text, count))
            else:
                warned.append(text)
    if warned or not tolerated:
        return '%s warn: %s' % (name, ' / '.join(warned) or '항목 모름'), tolerated
    return None, tolerated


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
    """(problem that fails now or None, tolerated case or None, whether the page was read)."""
    tries = busy = 0
    while True:
        status, data = fetch(url, timeout)
        if status == 429:
            busy += 1
            if busy >= BUSY_TRIES:
                break
            sleep(BUSY_PAUSE)
            continue
        tries += 1
        refresh = data.get('refresh') if data is not None else None
        retry = status is None or status >= 500 or (
            kind == 'webtoon' and status == 200 and data is not None
            and not (isinstance(refresh, dict) and refresh.get('loaded')))
        if not retry or tries >= attempts:
            break
        sleep(pause)
    if status is None:
        return '%s 응답 없음' % name, None, False
    if status == 429 and kind == 'webtoon':
        return None, ('busy', BUSY_FAIL_AFTER, '%s HTTP 429' % name), False
    if status != 200:
        return '%s HTTP %s' % (name, status), None, False
    if data is None:
        return '%s 응답이 JSON이 아님' % name, None, False
    if kind == 'webtoon':
        return webtoon_problem(name, data, now()), None, True
    return checks_problem(name, data) + (True,)


def load_memory(path, now):
    """{case: {'since': first seen, 'last': last seen}}; anything odd or old is dropped."""
    try:
        with open(path, encoding='utf-8') as file:
            data = json.load(file)
    except (OSError, ValueError, TypeError):
        return {}
    memory = {}
    for key, entry in (data.items() if isinstance(data, dict) else ()):
        since, last = (seconds(entry.get(k)) for k in ('since', 'last')) if isinstance(entry, dict) else (None, None)
        if since is not None and last is not None and since <= last <= now and now - last <= FORGET:
            memory[key] = {'since': since, 'last': last}
    return memory


def lasted(age):
    return '%d일' % (age // DAY) if age >= DAY else '%d시간' % (age // HOUR)


def main(targets=TARGETS, memory_path=None, now=time.time, **options):
    memory, kept, problems = load_memory(memory_path, now()), {}, []
    for name, url, kind in targets:
        problem, tolerated, was_read = check(name, url, kind, now=now, **options)
        found = [problem] if problem else []
        if not was_read:
            # Nothing was learned about older cases of this target: keep their clock.
            kept.update({key: entry for key, entry in memory.items() if key.startswith(name + ':')})
        if tolerated:
            case, limit, text = tolerated
            key, moment = '%s:%s' % (name, case), now()
            since = memory[key]['since'] if key in memory else moment
            kept[key] = {'since': since, 'last': moment}
            age = moment - since
            if age >= limit:
                found.append('%s, %s째 이어짐' % (text, lasted(age)))
            else:
                print('::warning::아직 실패로 보지 않음: %s (처음 본 지 %s, %s 이상 이어지면 실패)'
                      % (text, lasted(age), lasted(limit)), flush=True)
        print('%s: %s' % (name, '; '.join(found) or ('지켜보는 중' if tolerated else 'ok')), flush=True)
        problems += found
    if memory_path:
        with open(memory_path, 'w', encoding='utf-8') as file:
            json.dump(kept, file, ensure_ascii=False)
    if problems:
        line = '바깥 감시 실패: ' + '; '.join(problems)
        print('::error::' + line, flush=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(memory_path=os.environ.get('OUTSIDE_WATCH_MEMORY')))
