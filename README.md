# 신뢰의 가계부 (trust-ledger)

우리 집 실시간 자산·가계부 웹앱(PWA). 아이폰 홈 화면에 두고 쓰며, 데이터는 Firebase Firestore(`fitness-log-bf1c3`)의 `ledger_shared/main` · `ledger_private/dohyeob` 문서에서 읽어온다.

- 라이브: <https://qkr29151202-png.github.io/trust-ledger/>
- 아내 모드: <https://qkr29151202-png.github.io/trust-ledger/?role=wife>
- 화면은 `index.html` 한 파일(외부 라이브러리 없이 인라인 SVG 차트·Firestore REST 사용)

## 파일

| 경로 | 설명 |
|---|---|
| `index.html` | 앱 본체 — 잠금 화면(PIN + Face ID/WebAuthn) + 밑줄 탭 4개(도협) / 3개(아내), `app-version` 자동 최신화 |
| `manifest.json`, `icon-*.png`, `apple-touch-icon.png`, `favicon-32.png` | 홈 화면 추가(PWA)용 |
| `scripts/ledger_quick.py` | 피클이 채팅·엑셀 내용을 Firestore에 즉시 반영하는 CLI |
| `tests/test_app.py` | Playwright 자가검증(가짜 Firestore, 합성 데이터) |
| `AI_GUIDE.md` | Firestore 스키마·수정 규격 (다른 AI가 먼저 읽는 가이드) |

## 보안 · 접근 구조

- **초기 화면은 항상 PIN 잠금 화면**이다. 인증 전에는 Firestore를 전혀 읽지 않고, 어떤 금액도 화면에 렌더링하지 않는다.
  (`index.html` 소스에는 실제 자산·지출 금액·PIN·계좌번호가 하나도 들어 있지 않다.)
- **역할 선택**: 잠금 화면의 `도협` / `아내` 세그먼트 또는 URL `?role=wife`.
- **도협 PIN**: PIN을 입력하면 `ledger_private/dohyeob` 만 먼저 조회해 `pin` 필드와 대조한다. 일치할 때만 `ledger_shared/main` 을 이어서 읽고 4탭 전체 + 개인용돈을 표시한다.
- **아내 PIN**: 처음에는 미설정(`wifePinHash` 없음). 아내 모드에서 처음 접속해 `처음 오셨나요? PIN 설정하기`를 누르면(또는 PIN을 입력하면) `ledger_shared/main` 만 조회해 미설정을 확인한 뒤 **"처음 오셨네요! 사용하실 4자리 PIN을 설정해 주세요"** 화면을 띄운다. 본인이 입력·확인한 4자리 PIN은 랜덤 salt + SHA-256 해시(`wifePinAlgo`, `wifePinSalt`, `wifePinHash`, `wifePinSetAt`)로만 `ledger_shared/main` 에 저장되며 평문은 저장하지 않는다.
- **아내 모드 제한**: 아내로 로그인하면 `ledger_private/dohyeob` 을 **절대 요청하지 않는다**. 탭은 `요약` · `지출·카드` · `집·자산` 3개만 보이고, 요약 탭에서도 개인용돈 체크카드·개인용돈 속도 그래프·개인용돈 가이드가 완전히 빠진다.
- **무차별 대입 방지**: PIN을 5회 연속 틀리면 30초 동안 입력·버튼이 잠긴다(도협·아내 공통, `localStorage`에 남아 새로고침으로도 풀리지 않음).
- **Face ID(WebAuthn 플랫폼 생체인증)**: `PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable()` 가 true 인 iOS Safari/홈 화면(PWA)에서만 노출한다(미지원 기기·iframe 에서는 숨기고 기존 PIN 인증 그대로). PIN 해제 후 상단 `Face ID 켜기` 로 `authenticatorAttachment: 'platform'` 패스키를 등록하고 `localStorage('trust_ledger_webauthn_v1')` 에 `{role, credId}` 만 저장한다(PIN 평문 저장 없음). 잠금 화면의 `🔐 Face ID로 열기`(페이지 진입 시 1회 자동 시도, 취소·실패 시 조용히 PIN 입력 대기)는 `navigator.credentials.get` assertion 의 rawId 일치 + UV 플래그를 확인한 뒤 해당 역할의 문서만 읽는다. `saved.role === 현재 역할` 일 때만 버튼·자동 트리거가 동작하므로 한 기기의 등록으로 다른 역할이 열리지 않는다.
- 검색엔진 노출 차단: `<meta name="robots" content="noindex, nofollow">`.
- 개인정보 최소화: 계좌번호·실명·전화번호·주소·생년월일은 화면과 Firestore 데이터 어디에도 넣지 않는다. 예금 구좌는 `카뱅 정기예금 ① (6개월)` 같은 라벨로만 구분한다.
- ⚠️ Firestore 보안 규칙은 `fitness-log-bf1c3` 프로젝트의 테스트 모드(만료 `2027-01-21`)를 함께 쓴다. 만료 전에 규칙을 조여야 한다.

## 탭

화이트 모노톤 에디토리얼 디자인: 순백 `#FFFFFF` 바탕, `1px solid #EDEDEF` 헤어라인 구분선, 넉넉한 여백, `Pretendard` + 모든 숫자 `tabular-nums`. 그래프는 뮤트 고대비 팔레트(네이비 `#1E3A5F` · 테라코타 `#B84A39` · 포레스트 그린 `#2E6F40` · 워크 오커 `#C28B2B` · 뮤트 플럼 `#7A3E65` · 슬레이트 `#4A6572`)이고, 모든 데이터 선그래프는 Catmull-Rom → Cubic Bezier Spline 곡선(`splinePath`)으로 그린다(기준·목표선은 직선 점선).

1. **요약** — 내 집 마련 자금 히어로, **월별 마감 · 수입/지출/저축**(`monthlyClosings`: 최신 달 즉시 표시, 가로 스크롤 월 칩 `26.12`…`26.01`, 수입 대비 고정·변동·특별·저축 비율 막대, 월별 수입·지출·저축 추이 미니 막대 차트·선택 달 강조·막대 클릭 전환), 공동 변동지출·도협 개인용돈 체크 카드(2열), 오늘의 지출 가이드, 공동 변동지출 속도 라인 차트(터치·호버 툴팁), 도협 개인용돈 속도 차트(*도협 전용*), 최근 4개월 소비 추이 막대 차트.
2. **지출·카드** — 카드별 실적 프로그레스 바(4px 직각 바), 공동 변동지출 도넛(얇은 링 + 우측 정렬 금액 범례, 조각/범례를 누르면 상세), 확정 고정지출 도넛, 주요 지출 내역 리스트.
3. **집·자산** — 내 집 마련 추세선(과거 12개월 실측 `housing.history` 실선 Spline → 오늘 세로 점선 → 2028.07 월 저축 예상 점선 Spline vs 목표선, 터치·호버 툴팁), 전체 자산 이중 도넛(집 자금 vs 연금·ISA + 세부 항목), 매수 시점 대비 주식 수익률 추이(포스코퓨처엠 vs ETF·연금 6종, 평단가 0% 기준선 · 전체/3개월/1개월 칩 · 터치·호버 툴팁), 계좌별 잔고 & 예금 만기(금리·만기일·D-day·예상 세후이자).
4. **내 용돈** (*도협 전용*) — 개인용돈 도넛·세부 내역·평일 점심 식대(공동지출 분리) 안내.

상단 헤더: `신뢰의 가계부` + 역할 배지, 새로고침·잠금 아이콘 버튼, 서브타이틀 오른쪽 작은 `Face ID 켜기/끄기`(지원 기기에서 PIN 해제 후에만 보임), 그 아래 모노톤 밑줄 탭. 화이트 모노톤 고정이며 다크 모드 토글은 없다. 새로고침하면 항상 잠금 화면부터 시작한다.

## ledger_quick.py — 피클의 빠른 반영 CLI

```bash
python3 scripts/ledger_quick.py show                       # ledger_shared/main 전체 JSON
python3 scripts/ledger_quick.py show --doc dohyeob --path personalAllowance.used
python3 scripts/ledger_quick.py set --path jointVariable.used --value 400000
python3 scripts/ledger_quick.py patch --doc shared --json '{"jointVariable.used": 400000, "meta.note": "..."}'
python3 scripts/ledger_quick.py add-tx --date 2027-01-16 --where "예시 상호" --category "식비·배달" --amount 5600
python3 scripts/ledger_quick.py del-tx --match 예시 --dry-run
python3 scripts/ledger_quick.py --doc dohyeob set --path personalAllowance.used --value 150000
python3 scripts/ledger_quick.py reset-wife-pin            # 아내 PIN 해시 제거(처음 설정 상태로)
python3 scripts/ledger_quick.py update-stocks --dry-run  # 장 마감 후: 네이버 종가로 주식 차트+자산 평가액 갱신
python3 scripts/ledger_quick.py update-stocks
python3 scripts/ledger_quick.py upload --doc shared --file seed.json
```

- 모든 쓰기는 `documents:commit` + `updateMask`(바꿀 필드만) + `updateTime` 선조건으로 하고, 반영 뒤 다시 읽어 검증한다.
- `--dry-run` 은 조회만 하고 쓰지 않는다. `del-tx` 는 정확히 1건이 일치할 때만 삭제한다.
- 값은 JSON으로 해석되면 그대로(숫자·배열·객체), 아니면 문자열로 들어간다. 문자열 날짜는 `'"2027-01-16"'` 처럼 따옴표로 감싼다.

## 배포

- `main` 과 `gh-pages` 두 브랜치에 같은 내용을 푸시하고, GitHub Pages 는 `gh-pages / (root)` 를 본다.
- **매 배포마다 `<meta name="app-version" content="YYYYMMDD-HHMM">` 값을 새로 올린다.** 앱은 페이지 로드와 포그라운드 복귀(`visibilitychange`, 30초 쿨다운) 때 `fetch(location.pathname + '?_=' + Date.now(), { cache: 'no-store' })` 로 서버 `index.html` 의 `app-version` 을 비교해 더 새로우면 `sessionStorage` 가드(무한 리로드 방지)를 남기고 `?v=<serverVer>` 로 `location.replace` 한다(`role` 등 기존 쿼리·해시 보존, 문자열 비교라 캐시된 옛 사본으로 되돌아가지 않음).
- 수정 후에는 `?v=<커밋 sha>` 를 붙여 열면 Pages HTML 캐시(약 10분)를 우회한다.
- Firebase API 키는 공개 식별자이며(같은 프로젝트의 다른 앱과 공유), 접근 제어는 앱의 PIN 게이트와 Firestore 규칙으로 한다.

## 테스트

```bash
# 저장소 자가검증 (합성 데이터 · 외부 Firestore 쓰기 없음)
python3 tests/test_app.py
```

Chromium 라이브러리가 기본 경로에 없으면 브라우저 실행 전에 `LD_LIBRARY_PATH` 를 맞춰 준다.
