# AGENTS.md — telegram-message-router

이 문서는 2026-12-12 기준 코드·워크플로·설정을 읽고 적었다. 확인하지 못한 것은 '확인 못 함'으로 표시했다.

## 1. 이 저장소가 하는 일

본래 일은 텔레그램 라우터다. `router_once.py`가 Pyrogram 사용자 세션으로 한 채팅을 읽어, 파일(문서)은 문서용 채팅으로, URL이 든 일반 글은 링크용 채팅으로 전달하고, 마지막 처리 위치를 계정의 "저장한 메시지"에 기록한다(`README.md`, `router_once.py`). 채널·단체방·봇 대화는 누가 올렸든 그곳의 글을 모두, 사람과의 1:1 대화는 계정 주인이 올린 글(전달한 글 포함)만 옮긴다. 운영은 상시 켜진 서버에서 `ROUTER_LOOP_SECONDS=60`으로 돌고, GitHub Actions `router.yml`은 수동 실행용으로만 남아 있다(`README.md`, `.github/workflows/router.yml` 주석). 이 공개 저장소는 그 밖에 다른 저장소·서비스를 위한 예약 워크플로도 품고 있다: 비공개 `eternal-android-builds`·`onetab-private-sync-builds` 빌드를 조건부로 dispatch하는 감시(`eternal-android-monitor.yml`, `onetab-upstream-monitor.yml`, `eternal-bridge-validate-once.yml`), Render의 노션 웹툰 동기화 서버를 깨우는 디스패처(`notion-webtoon-refresh.yml` — 주 깨우기는 허브 서버의 `webtoon-keeper.timer`(10분)이고 이것은 **예비**, 웹툰 동기화 저장소는 `sdsssdvx2/notion-webtoon-sync`), 다른 서비스들의 `/healthz`를 읽는 바깥 감시(`outside-watch.yml`), 예약 워크플로 자동 정지를 막는 주간 keepalive 커밋(`keepalive.yml`).

## 2. 운영 브랜치와 배포 방식

- 기본 브랜치이자 운영 브랜치: `main` (GitHub 저장소 설정 `default_branch`, 공개 저장소). 예약 워크플로는 기본 브랜치의 파일로 돈다.
- 라우터 자체의 배포(2026-12-12 서버 실물 확인): 주인의 상시 서버 `music-sync`(Oracle Cloud, 접속 정보는 주인의 비공개 기록에)의 systemd `telegram-message-router.service` — 사용자 `tgrouter`, `/opt/telegram-message-router/router_once.py`(**git 저장소가 아닌 파일 복사본**) + `venv`, 비밀값은 `/etc/telegram-message-router.env`(위 4개), `ROUTER_LOOP_SECONDS=60`은 유닛 파일의 `Environment=`, `Restart=always`·`RestartSec=60`. 12-12 서버본 sha256 앞 12자리 `a84677526bd7` = `main`의 `router_once.py`와 같음. **`main`에 push해도 서버는 바뀌지 않는다** — 배포는 손으로: 배포 잠금 `sudo mkdir /var/lock/claude-deploy-telegram-message-router` → 서버본을 `/var/backups/telegram-message-router/`에 복사 → 새 `router_once.py`를 `/opt/telegram-message-router/`에 넣고(소유 `tgrouter`) `sudo systemctl restart telegram-message-router` → `journalctl -u telegram-message-router` 확인 → 잠금 지움. 의존성(`requirements.txt`)이 바뀌면 그 venv에 설치.
- `main` push로 즉시 도는 워크플로(paths 조건):
  - `.github/workflows/eternal-android-monitor.yml` 변경 → 감시 실행, 대상이 바뀌었으면 `sdsssdvx2/eternal-android-builds`의 `build-android.yml`을 `main`에서 dispatch.
  - `.github/workflows/eternal-bridge-validate-once.yml` 변경 → `eternal-android-builds`의 `validate-release-bridge.yml`을 dispatch.
  - `.github/workflows/onetab-upstream-monitor.yml` 변경 → 공식 OneTab이 더 새로우면 `onetab-private-sync-builds`의 `onetab-upstream-build.yml`을 dispatch.
  - `.github/workflows/notion-webtoon-refresh.yml` 변경 → Render 웹툰 서버 `/api/scheduled-refresh`를 OIDC 토큰으로 호출.
- 예약: Eternal 감시 `11 */2 * * *`, OneTab 감시 `37 * * * *`, 웹툰 디스패처 UTC 21~23시 여러 번 + `17 3,9 * * *`, 바깥 감시 `30 0,12 * * *`, keepalive `37 4 * * 0`(일요일, `main`에 커밋·push) (각 워크플로 파일).
- PR 때만 도는 테스트: `eternal-android-monitor-test.yml`, `watch-tests.yml`, `router-tests.yml`(정해진 paths가 바뀐 PR만).
- 이 문서 같은 PR은 `main`으로 올린다. 루트 `AGENTS.md`는 어떤 워크플로의 paths에도 없어 병합해도 아무 워크플로가 돌지 않는다.

- 바깥 감시의 판정: 처리 못 한 주문 줄 1~2개와 웹툰 서버의 429는 바로 실패시키지 않고 실행 화면에 경고(`::warning::`)로만 남긴다. 줄이 3개 이상이거나 7일 이어지면, 429가 다음 실행(6시간 넘게 뒤)에도 그대로면 실패한다. 한도는 `.github/scripts/outside-watch.py` 맨 위 상수, 언제 처음 봤는지는 Actions 캐시(`outside-watch-memory-…`)에 있다. 캐시를 지우면 세던 날수만 처음으로 돌아간다.

- 2026-12-24부터 라우터는 파일 둘이다: `router_once.py`와 그 옆의 `linkfetch.py`(파일 사이트 링크를 받아 문서용 채팅에 올림). 서버에 넣을 때 둘을 함께 복사한다.

## 3. 로컬에서 시험 돌리는 명령

워크플로의 test 단계 기준. 둘 다 `urllib.request.urlopen`을 가짜로 바꿔 네트워크 없이 돈다(keepalive 시험은 임시 폴더의 git 저장소를 쓴다).

```
python .github/scripts/test-eternal-android-monitor.py   # eternal-android-monitor-test.yml
python3 .github/scripts/test-watch-workflows.py          # watch-tests.yml
python .github/scripts/test-router.py                    # router-tests.yml (requirements.txt의 패키지 필요)
```

라우터 실행(실제 텔레그램 계정에 접속해 메시지를 전달하므로 시험용이 아님):

```
python -m pip install -r requirements.txt   # Pyrogram==2.0.106, TgCrypto==1.2.5
python router_once.py                        # TG_SESSION_STRING 등 4개 환경 변수 필요
```

라우터용 단위 테스트는 `test-router.py`다(2026-12-24 추가). 지어낸 메시지를 Pyrogram의 실제 해석 코드로 만들어 `router_once.py`의 한 바퀴를 돌리며, 접속도 세션도 쓰지 않는다.

## 4. 건드리면 안 되는 것

- `router_once.py`를 운영 세션(`TG_SESSION_STRING`)으로 실행하거나 `router.yml`을 수동 실행하지 않는다: 상시 서버와 같은 텔레그램 세션을 동시에 쓰면 안 된다고 적혀 있다(`README.md`, `router.yml` 주석). 실행하면 실제 채팅으로 메시지가 전달되고 "저장한 메시지"의 처리 위치가 바뀐다(`router_once.py`).
- 위 2절의 워크플로 파일을 `main`에서 고치면 push만으로 다른 저장소의 빌드 dispatch나 Render 서버 호출이 바로 일어난다. Eternal 감시 코드 주석은 "expensive acceptance workflows"를 반복 실행하지 말라고 적고 있다(`eternal-android-monitor.yml`).
- `workflow_dispatch`로 감시 워크플로를 손으로 돌려도 같은 dispatch·호출이 일어날 수 있다.
- `.github/keepalive.txt`와 `keepalive.yml`: 지우거나 멈추면 60일 활동이 없을 때 GitHub가 예약 워크플로를 자동으로 끈다(`README.md`, `keepalive.yml` 주석).
- 비밀값: `TG_SESSION_STRING`은 텔레그램 계정 접속 세션이고, `PRIVATE_AUTOMATION_TOKEN`은 비공개 저장소에 워크플로를 dispatch하는 토큰이다. 공개 저장소이므로 값이나 채팅 ID를 커밋하지 않는다(`README.md`).

## 5. 되돌리는 방법

- 워크플로·스크립트: 문제 커밋을 `git revert` 해 `main`에 올리면 다음 예약 실행부터 이전 내용으로 돈다. 되돌린 파일이 2절의 paths에 걸리면 push 때 한 번 더 실행된다.
- 이미 일어난 다른 저장소 dispatch, 텔레그램 전달, Render 호출을 되돌리는 수단은 저장소에 없다. 확인 못 함.
- 라우터 처리 위치: "저장한 메시지"에 태그 `telegram-message-router-state-v1`로 저장된다(`router_once.py`). 손으로 고치는 절차는 문서에 없어 확인 못 함.
- 상시 서버의 라우터를 이전 판으로: `/var/backups/telegram-message-router/`에 둔 이전 `router_once.py`를 `/opt/telegram-message-router/`에 되돌려 넣고 `sudo systemctl restart telegram-message-router`(2절 배포 잠금 그대로). 백업이 없으면 `main`의 이전 커밋에서 `git show <커밋>:router_once.py`로 꺼낸다.

## 6. 환경 변수·시크릿 이름

| 이름 | 종류 | 어디서 쓰는지 |
|---|---|---|
| `TG_SESSION_STRING` | secret | 라우터 텔레그램 세션(`router.yml`, `router_once.py`) |
| `SOURCE_CHAT_ID` | secret | 읽을 채팅(`router.yml`, `router_once.py`) |
| `DOCUMENT_TARGET_CHAT_ID` | secret | 파일을 보낼 채팅(`router.yml`, `router_once.py`) |
| `LINK_TARGET_CHAT_ID` | secret | 링크를 보낼 채팅(`router.yml`, `router_once.py`) |
| `ROUTER_LOOP_SECONDS` | 환경 변수(선택) | 0이면 한 번, 양수면 N초마다 반복(`router_once.py`, `README.md`) |
| `PRIVATE_AUTOMATION_TOKEN` | secret | 비공개 저장소 워크플로 조회·dispatch(`eternal-android-monitor.yml`, `eternal-bridge-validate-once.yml`, `onetab-upstream-monitor.yml`) |
| `github.token` | 자동 | 공개 API 조회(`eternal-android-monitor.yml`의 `PUBLIC_GITHUB_TOKEN`) |
| `ACTIONS_ID_TOKEN_REQUEST_URL`, `ACTIONS_ID_TOKEN_REQUEST_TOKEN` | 자동(OIDC, `id-token: write`) | Render 웹툰 서버 인증(`notion-webtoon-refresh.yml`) |
| `KEEPALIVE_FILE` | 환경 변수(선택) | keepalive 대상 파일(`.github/scripts/keepalive.sh`) |

## 7. 지금 실패 중인 워크플로·눈에 띄는 문제

워크플로별 가장 최근 실행(Actions API, 2026-12-12 조회)은 모두 성공이다: OneTab 감시 2026-12-11 21:17, 웹툰 디스패처 2026-12-11 19:49, Eternal 감시 2026-12-11 18:00, 바깥 감시 2026-12-11 15:37, keepalive 2026-12-06 13:52, Test watch workflows 2026-12-10, router(수동) 2026-11-18, bridge 1회 검증 2026-11-01, Eternal 감시 테스트 2026-11-02 (UTC).

최근 실패(지금은 회복됨):
- 웹툰 디스패처: 2026-12-11 10:57·11:31·11:59 UTC 실패, 오류 "웹툰 서버 작업이 6시간 넘게 끝나지 않음".
- 바깥 감시: 2026-12-10 23:03 UTC 수동 실행 실패, 오류는 영양제 서비스 `/healthz`의 아이허브 주문 수신 경고(`no_receipt_50h`).
- Eternal 감시: 2026-11-30 ~ 2026-12-02 사이 여러 번 실패, 이후 성공.

눈에 띄는 것:
- 예약 실행 시각이 cron과 크게 어긋난다. 예: 웹툰 디스패처 cron은 UTC 21:17~23:07, 03:17, 09:17인데 2026-12-11 실행은 10:57·11:31·11:59·19:49 UTC였다(Actions API).
- `README.md` 첫 문단은 "주기적으로 확인하는 GitHub Actions 워크플로"라고 하지만 `router.yml`은 수동 실행만 있다(같은 README의 Schedule 절은 상시 서버라고 맞게 적음). README는 저장소에 있는 다른 감시·디스패처 워크플로들을 설명하지 않는다.
- `router_once.py`는 Pyrogram 2.0.106의 채널 ID 범위를 코드에서 넓혀 쓴다(`router_once.py` 17~19행 주석).

## 8. 사람 손이 남는 곳

- `TG_SESSION_STRING`이 무효가 되면(텔레그램 앱 '기기' 목록에서 이 세션을 끊었거나 계정 보안 조치) 라우터는 접속 오류로 60초마다 재시작만 되풀이한다. 새 세션 문자열은 텔레그램 로그인 코드(사용자 폰으로 옴)가 있어야 만들 수 있다 — 사람 손이 필요한 유일한 곳. 서버 `/etc/telegram-message-router.env`의 그 줄만 바꾸고 재시작.
- `PRIVATE_AUTOMATION_TOKEN`(PAT)은 만료일이 있으면 그때 감시 워크플로의 dispatch가 실패한다 — 만료일은 저장소에서 확인 못 함.
