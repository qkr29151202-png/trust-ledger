# 신뢰의 가계부 — AI 가이드 (v3)

이 문서는 **신뢰의 가계부**(`https://qkr29151202-png.github.io/trust-ledger/`)의 Firestore 구조와 데이터 반영 규격이다.
다른 피클이 채팅·엑셀·캡처의 숫자를 앱에 반영할 때 먼저 읽는다. 구조가 바뀌면 `index.html` 의 `ai-guide-version` 을 올린다.

## 0. 한눈에

| 항목 | 값 |
|---|---|
| 앱 주소 | `https://qkr29151202-png.github.io/trust-ledger/` (아내 모드 `?role=wife`) |
| Firestore 프로젝트 | `fitness-log-bf1c3` (득근득근과 같은 프로젝트 · 테스트 모드 규칙 만료 `2027-01-21`) |
| 공유 문서 | `ledger_shared/main` — 3탭(요약·지출/카드·집/자산) 데이터 + 아내 PIN 해시 |
| 도협 전용 문서 | `ledger_private/dohyeob` — 도협 PIN + 개인용돈 데이터 |
| 반영 CLI | `scripts/ledger_quick.py` (저장소에 있음 · 이 문서와 같은 폴더) |
| 화면 | `index.html` 한 파일 · 라이브러리 없음 · 인라인 SVG 차트 |

## 1. 절대 규칙

1. **화면·Firestore 어디에도 개인식별정보를 넣지 않는다** — 계좌번호, 실명(성 포함), 전화번호, 주소, 생년월일, 주민번호. 예금 구좌명은 `카뱅 정기예금 ① (6개월)` 처럼 번호·기간만 쓴다(계좌번호 금지).
2. **`index.html` 소스에 실제 자산·지출 금액·PIN·계좌번호를 하드코딩하지 않는다**(주석·fallback 포함). 금액은 인증 후 Firestore에서만 읽는다.
3. **개인용돈 데이터는 `ledger_private/dohyeob` 에만 둔다.** 공유 문서(`ledger_shared/main`)에 개인용돈 항목·합계·가이드·차트를 넣으면 아내 모드로도 보인다.
4. **아내 PIN 평문을 저장하지 않는다.** 아내가 앱에서 직접 설정하며, 앱이 `wifePinSalt` + SHA-256(`salt:pin`)으로 `wifePinHash` 를 쓴다. 초기 상태를 유지하려면 `reset-wife-pin` 으로 해시 관련 필드를 지운다.
5. **도협 PIN 은 `ledger_private/dohyeob.pin`** (문자열 4자리)에 있다. 값을 바꾸려면 `ledger_quick.py set-dohyeob-pin --pin ****`.
6. 쓰기는 `ledger_quick.py` 로만 한다(부분 업데이트 + `updateTime` 선조건 + 재조회 검증). 문서 전체를 덮어쓰지 않는다.
7. **Face ID(WebAuthn)는 PIN 을 대신하는 기기 잠금 해제일 뿐**이다. 등록은 PIN 해제 후에만 가능하고 `localStorage('trust_ledger_webauthn_v1')` 에 `{role, credId}` 만 저장한다(PIN 평문 저장 금지). `saved.role === 현재 역할` 일 때만 잠금 화면 버튼·자동 트리거가 동작하고, 미지원 환경·iframe 에서는 숨긴다. 잠금 해제 성공 시에도 아내 모드는 `ledger_shared/main` 만 조회한다.
8. **배포마다 `<meta name="app-version" content="YYYYMMDD-HHMM">` 를 새로 올린다.** 앱은 로드·포그라운드 복귀 때 서버의 `app-version` 을 `cache: 'no-store'` 로 비교해 더 새로우면 `?v=<serverVer>` 로 자동 리로드한다(sessionStorage 가드, `role` 쿼리 보존).

## 2. Firestore 스키마

### 2.1 `ledger_shared/main`

| 필드 | 타입 | 설명 |
|---|---|---|
| `schemaVersion` | number | 1 |
| `updatedAt` | string(ISO) | 마지막 갱신 시각 (CLI가 자동으로 채움) |
| `meta.title` | string | 화면 타이틀 |
| `meta.month` | string | `YYYY-MM` |
| `meta.today` | string | 기준일 `YYYY-MM-DD` (날짜 표기·D-day 계산에 사용) |
| `meta.dataThrough` | string | 원장 반영 마지막 날 `YYYY-MM-DD` |
| `meta.daysInMonth` | number | 그 달 일수(31) |
| `meta.householdIncome` | number(원) | 부부 실수령 합계 — 고정지출 비율 계산 |
| `meta.savingsTarget` | number(원) | 월 목표 저축 |
| `meta.variableBudget` | number(원) | 공동 변동지출 월 한도 |
| `meta.periodNote` | string | 헤더 서브타이틀 꼬리 (예: `12/1~23 원장 기준 · 12/24 확정 분류 반영`). 앱은 `원장 기준` 구간을 빼고 `YYYY년 M월 D일 (요일) 기준 · 뱅크샐러드 원장 기준 · 나머지` 로 표시한다 |
| `meta.note` | string | 구 안내 배너 문구 — 현재 화면에는 표시하지 않는다(배너 제거) |
| `jointVariable.budget` | number(원) | 공동 변동지출 한도 |
| `jointVariable.used` | number(원) | 누적 사용액 |
| `jointVariable.day` | number | 누적이 반영된 마지막 일(예: 23) |
| `jointVariable.dailyCumMan` | number[](만원) | 1일~day 일별 누적 배열 길이 `day`. 마지막 값 = `used/10000` |
| `jointVariable.categories[]` | `{key, name, amount, color}` | 합계 = `used` |
| `fixedExpenses.total` | number(원) | 확정 고정지출 합계 |
| `fixedExpenses.groups[]` | `{key, name, amount, color}` | 도넛 조각 (합계 = total) |
| `fixedExpenses.items[]` | `{name, amount}` | 세부 항목 (합계 = total) |
| `cards[]` | `{key, name, shortName, used, target\|null, note, color}` | `target: null` 이면 "무실적" 카드 |
| `recentTrend.months[]` | string[] | 최근 4개월 라벨 |
| `recentTrend.totalMan[]` | number[](만원) | 월 총 지출 |
| `recentTrend.variableMan[]` | number[](만원) | 월 순수 변동비 |
| `recentTrend.targetMan` | number(만원) | 변동 목표선 |
| `monthlyClosings[]` | 아래 참고 | **월별 마감(수입·지출·저축)** 배열. 최신 달이 맨 앞. 요약 탭 `월별 마감 · 수입/지출/저축` 카드 + 가로 스크롤 월 칩(`26.12`…) + 월별 추이 미니 차트가 이 배열만 읽어 렌더한다 |
| `housing.current` | number(원) | 현재 집 자금 |
| `housing.goal` | number(원) | 목표 집 자금 |
| `housing.monthlySaving` | number(원) | 월 저축액 |
| `housing.annualRate` | number | 연 이율(예: `0.02`) |
| `housing.months` | number | 지금부터 목표 시점까지 개월 수 |
| `housing.labels[]`, `labelMonths[]` | string[], number[] | X축 라벨과 위치(개월 인덱스, 0 = 지금) |
| `housing.goalDate` | string | `YYYY-MM` (예: `2028-07`) |
| `housing.history[]` | `{month, actual}[]` | 최근 12개월 실측 집 자금 추이(오래된 달 → 현재 달 순). `month` 는 `YY.MM`(예: `25.12`), `actual` 은 **만원** 단위 정수(예: `14414` = 1억 4,414만). 마지막 항목은 현재 달이며 `housing.current` 와 같은 값. 뱅크샐러드 가계부 월별 순저축(수입−지출)을 현재 집 자금에서 역산(주식 평가손익 제외). 차트는 이 배열만 읽어 과거~현재 실선 + 현재→미래 점선을 그린다. **쓰기는 `patch` 로 `housing.history` 경로만 updateMask**(다른 필드 덮어쓰기 금지) |
| `assets.total` | number(원) | 전체 자산 (groups·items 합계와 일치) |
| `assets.groups[]` | `{key, name, amount, color}` | 이중 도넛 안쪽(보통 `집 자금` · `연금·ISA`) |
| `assets.items[]` | `{key, name, amount, color, sub?}` | 이중 도넛 바깥쪽(6개 내외) |
| `accounts[]` | 아래 참고 | 계좌별 잔고·예금 만기 카드 |
| `guide[]` | string[] | 공동 지출 가이드 (아내 모드에도 보임) |
| `transactions[]` | `{id, date, where, category, amount, note?}` | 주요 지출 내역(최신순). `add-tx`로 1건 추가 |
| `stockChart` | map | 매수 시점(평단가 0%) 대비 보유 주식·ETF 누적 수익률 추이 + 7종목 개별 `tickers` — `update-stocks`가 네이버 금융 일봉 종가로 생성. 아래 참고 |
| `stockAccounts[]` | 아래 참고 | NH 실계좌 4개(종합매매·DC형 퇴직연금·연금저축펀드·중개형 ISA) 현황 카드 — `update-stocks`가 생성·갱신. 아래 참고 |
| `wifePinAlgo/Salt/Hash/SetAt` | string | 아내 PIN 해시. **앱이 직접 쓴다. 손으로 넣지 않는다** (없으면 "처음 설정" 상태) |

`accounts[]` 항목

| 필드 | 설명 |
|---|---|
| `key`, `name`, `amount`(원), `color`, `note` | 공통. `group` 은 `savings` \| `other` \| `retirement` \| `living` |
| `type` | `deposit`(정기예금) · `parking`(수시) · `stock` · `deposit-etc` · `cash` · `pension` |
| `ratePct` | 정기예금 연이율(%) — 예: `3.6` |
| `start`, `maturity` | `YYYY-MM-DD` |
| `termMonths`, `days` | 개월 수, 실제 일수 |
| `interestPreTax`, `interestAfterTax` | 만기 예상 이자(원). 세후는 이자소득세 15.4% 적용값이 기본 |
| `group: "living"` (또는 `kind: "living"`, `excludeFromHousing: true`) | **생활비·고정지출·카드대금 통장**. 집·자산 탭의 `생활비 · 고정지출 통장` 별도 카드에 원 단위 금액과 `집 자금 제외 · 생활비` 배지로 표시된다. `housing.current`·`assets.*`·`assets.total` 합계에 절대 넣지 않는다 |

`assets.items` 의 `예금·파킹` 항목 합계는 `accounts` 중 `group: "savings"` 합계와 같아야 한다. `assets.items` 합계·`assets.groups` 합계·`assets.total` 도 서로 같아야 한다. `group: "living"` 계좌는 이 합계와 `housing.current` 에서 제외한다.

`stockChart` 항목 (`update-stocks` 명령이 생성·갱신)

| 필드 | 설명 |
|---|---|
| `asOf` | 마지막 종가 거래일 `YYYY-MM-DD` |
| `startDate`, `endDate` | 시리즈 시작·끝 거래일 (최근 150거래일) |
| `source` | `네이버 금융 일봉 종가` |
| `names.posco`, `names.etf` | 범례 이름 (`포스코퓨처엠`, `ETF·연금 6종`) |
| `dates[]` | 거래일 배열 `YYYY-MM-DD` (길이 150) |
| `posco[]` | 포스코퓨처엠 평단가(101,800원) 0% 대비 수익률 % (소수 2자리) |
| `etf[]` | ETF·연금 6종 평단가 합산 0% 대비 수익률 % (소수 2자리, 취득금액 가중 합산) |
| `latest` | `{posco, etf}` 마지막 수익률 % |
| `tickers[]` | 7종목 개별 시리즈 `{code, name, kind, series[], latest}`. `kind`는 `stock`(포스코퓨처엠) 또는 `etf`. `series`(길이 150)는 종목별 가중 평단가(취득금액/수량) 0% 대비 수익률 % 소수 2자리. 종목 칩 선택 시 이 시리즈를 굵은 선으로 그리고 `posco`·`etf` 두 줄을 흐린 참고선으로 남긴다 |

`stockAccounts[]` 항목 (`update-stocks` 명령이 생성·갱신)

| 필드 | 설명 |
|---|---|
| `key`, `name`, `type` | `nh-brokerage`(NH 종합매매) · `dc`(DC형 퇴직연금) · `pension-savings`(연금저축펀드) · `isa`(중개형 ISA). `type`은 `brokerage` \| `pension` |
| `nav` | 계좌 순자산(원) = `eval` + `cash` |
| `eval` | 보유 종목 평가금액 합계(원) |
| `cash`, `cashLabel` | 예수금·현금성자산(원)과 라벨(`예수금(USD)` · `현금성자산` · `예수금` · `현금`) |
| `pnl`, `pnlPct` | 계좌 평가손익(원)과 수익률(%, 소수 2자리 절사 — 증권사 표기와 같게). NH 기준으로 DC형만 매입금액에 현금성자산을 포함해 계산한다 |
| `riskPct`(선택) | DC형 위험자산비율(%). `holdings[].risk`가 있는 계좌에만 계산 |
| `note` | 카드 배지 문구. 연금 3계좌(DC·연금저축·중개형 ISA)은 `장기 홀딩 · 손절 없음`, NH 종합매매는 `장기 보유` |
| `isa`(선택) | 중개형 ISA 메타 `{openDate, mandatoryEnd, maturity, yearLimit}` — 가입일·의무가입 종료일·만기일(`9999-12-31` → `(무기한)` 표시)·올해 납입가능 한도(원) |
| `holdings[]` | `{code, name, qty, avg, price, value, pnl, pnlPct}` — 종목명·주수·평단가·현재가·평가액·평가손익·수익률 |

`stockAccounts`에는 계좌번호·실명·전화번호·주소를 넣지 않는다. 계좌 `nav`(stockAccounts) 합계는 `accounts`의 `stock`(평가액, USD 현금 제외) + `dc` + `isa`(= 연금저축펀드 + 중개형 ISA)와 같아야 한다.

`monthlyClosings[]` 항목

| 필드 | 타입 | 설명 |
|---|---|---|
| `month` | string | `YYYY-MM` (정렬 키, 최신순 정렬은 앱이 한다) |
| `label` | string | 배지 문구 (예: `2026년 12월 마감`) |
| `status` | string | `closed` |
| `incomeBase` | number(원) | 기본 월수입(12월은 부부 기본 861만) / 1~11월은 원장 급여성 수입 합 |
| `incomeExtra` | number(원) | 추가 수입(지원·상금·상여·금융 등) |
| `incomeExtraNote` | string | 추가 수입 내역 한 줄 (카드 하단 메모) |
| `incomeExtraShort` | string(선택) | 카드 부제 라벨 (12월 `지원·상금`, 1~11월 `급여 외`) |
| `incomeBaseLabel` | string(선택) | `기본` 대신 쓸 라벨 (1~11월 `급여`) |
| `incomeTotal` | number(원) | 총수입 = `incomeBase + incomeExtra` |
| `fixed` | number(원) | 고정지출 |
| `fixedNote` | string | 고정지출 메모 |
| `variable` | number(원) | 공동 변동지출 |
| `special` | number(원) | 특별지출(경조사·여행·의복/미용·가전 등 비정기) |
| `expenseTotal` | number(원) | 총지출 = `fixed + variable + special` |
| `expenseCore` | number(원) | 고정 + 변동 |
| `savedBase` | number(원) | `incomeBase - expenseTotal` |
| `savedTotal` | number(원) | `incomeTotal - expenseTotal` (저축/남은 돈, 마이너스 가능) |
| `savedCore` | number(원) | `incomeBase - expenseCore` |
| `savingsTarget` | number(원) | 월 저축 목표(400만) |
| `savingsRatePct` | number(%) | `savedTotal / incomeTotal * 100` 소수 1자리 |
| `note` | string | 카드 하단 한 줄 메모(집계 기준) |

`monthlyClosings` 에는 개인용돈 상세·민감 상호명·Apple 등 디지털 결제 상호를 넣지 않는다(아내 모드에도 보이는 카드). 2026-01~11 은 뱅크샐러드 `가계부 내역` 엑셀의 `수입`/`지출` 행만 실거래로 집계(이체·카드대금·내부이동 제외), 2026-12 는 확정 정밀 마감 수치다. 새 달을 추가할 때는 배열 **앞쪽에 prepend** 하고 `patch` 로 `monthlyClosings` 경로만 updateMask 한다.

`index.html` 의 🏠 집·자산 탭 `📈 매수 시점 대비 주식 수익률 추이` 카드가 이 필드만 읽어 차트를 그린다(종목 칩 `전체 비교`+7종목·기간 칩 전체·3개월·1개월, 0% 점선, 터치·호버 툴팁). `stockAccounts`는 같은 탭의 `주식 계좌별 현황` 카드가 읽는다. `stockChart` 에 계좌번호·수량·금액은 넣지 않는다.

### 2.2 `ledger_private/dohyeob`

| 필드 | 타입 | 설명 |
|---|---|---|
| `schemaVersion` | number | 1 |
| `updatedAt` | string(ISO) | |
| `role` | string | `dohyeob` |
| `pin` | string | 도협 PIN 4자리 (문자열, 앞자리 0 유지) |
| `personalAllowance.budget` | number(원) | 월 개인용돈 한도 |
| `personalAllowance.used` | number(원) | 누적 사용액 |
| `personalAllowance.day` | number | 누적 마지막 일 |
| `personalAllowance.dailyCumMan[]` | number[](만원) | 일별 누적(길이 = day, 마지막 = used/10000) |
| `personalAllowance.categories[]` | `{key, name, amount, color}` | 개인용돈 도넛 (합계 = used) |
| `personalAllowance.details[]` | `{name, amount, color, subitems?[{name, amount}]}` | 세부 내역 (합계 = used) |
| `personalAllowance.lunchMeal` | `{total, rule, items[{date, time, where, amount}]}` | 평일 점심 식대(공동지출 분리) 안내 · `total` = items 합계 |
| `guide[]` | string[] | 개인용돈 가이드 (요약 탭 가이드에 합쳐지고 아내 모드에서는 숨김) |

### 2.3 앱이 계산해서 쓰는 값 (저장하지 않음)

- 공동 변동 남은 한도 = `budget − used`, 사용률 = `used / budget`, **하루 허용액 = 남은 한도 ÷ (daysInMonth − day)**
- `day`일 적정선 = `budget × day / daysInMonth`, 적정 대비 차이 = `used − 적정선`
- 고정지출 비율 = `fixedExpenses.total / meta.householdIncome`
- 내 집 마련 19개월 예상액: 매달 `잔액 = 잔액 × (1 + annualRate/12) + monthlySaving`
- 예금 D-day = `meta.today` 기준 `maturity` 까지 남은 일수

따라서 하루치를 반영할 때는 `used` 와 `dailyCumMan`(또는 개인용돈 `budget/used/dailyCumMan`)을 함께, `day` 도 맞춰 갱신한다.

## 3. ledger_quick.py 사용법

```bash
# 조회
python3 scripts/ledger_quick.py show
python3 scripts/ledger_quick.py show --doc dohyeob --path personalAllowance.used

# 한두 필드 바꾸기 (값은 JSON 해석 → 숫자는 숫자, 문자열은 따옴표로 감싼 JSON 문자열)
python3 scripts/ledger_quick.py set --path jointVariable.used --value 412300
python3 scripts/ledger_quick.py patch --doc shared --json '{"jointVariable.used": 412300, "jointVariable.dailyCumMan": [2.21, 8.93], "jointVariable.day": 2}'

# 지출 내역 추가·삭제 (transactions)
python3 scripts/ledger_quick.py add-tx --date 2027-01-16 --where "예시 상호" --category "식비·배달" --amount 5600
python3 scripts/ledger_quick.py del-tx --match 예시 --dry-run

# 개인용돈 (도협 전용 문서)
python3 scripts/ledger_quick.py --doc dohyeob set --path personalAllowance.used --value 150000

# PIN · 초기화
python3 scripts/ledger_quick.py set-dohyeob-pin --pin 1234
python3 scripts/ledger_quick.py reset-wife-pin

# 문서 전체 교체 (초기 시드 · 복구용. 평소에는 쓰지 않는다)
python3 scripts/ledger_quick.py upload --doc shared --file seed.json

# 장 마감(15:40) 후: 네이버 일봉 종가로 주식 차트 + 자산 평가액 한 번에 갱신
python3 scripts/ledger_quick.py update-stocks --dry-run
python3 scripts/ledger_quick.py update-stocks
```

- `--dry-run` 을 붙이면 조회·계획만 출력하고 쓰지 않는다.
- 쓰기는 `updateMask` + `currentDocument.updateTime` 선조건으로만 하며, 커밋 뒤 재조회로 각 경로를 검증해 `검증 ✓` 를 출력한다. `✗` 가 나오면 재조회 값을 확인한다.
- `del-tx` 는 **정확히 1건**과 일치할 때만 삭제한다(0건·2건 이상은 후보 목록을 출력하고 종료 코드 2).
- `set` 의 값 예: 숫자 `412300` · 문자열 `'"2027-01-16"'` · 불리언 `true` · 배열 `[1,2,3]` · 객체 `{"name":"월세","amount":1000000}`.
- `update-stocks` 는 보유 7종목(포스코퓨처엠 `003670` 179주 + ETF 6종)의 네이버 금융 일봉(`fchart.stock.naver.com`) 종가를 읽어 ① `stockChart` (최근 150거래일, 평단가 0% 대비 수익률 % + `tickers` 7종목 개별) ② `stockAccounts` (4개 계좌 현황·보유 종목별 평가) ③ `assets.items` 의 `stock`·`dc`·`isa` 평가액, `assets.groups`(`housing`/`retirement`), `assets.total`, `accounts` 의 같은 계좌, `housing.current`(집 자금) ④ 현재 달이 `housing.history` 마지막 항목이면 그 값을 `housing.current`와 같은 만원 값으로 맞춤 — 을 한 커밋으로 갱신한다. **15:35 KST 이전에 돌리면 오늘 장중 행은 제외**하고 마지막 종가까지로 계산한다(휴장일은 자동으로 직전 거래일). 보유 수량·평단가·취득금액(`cost`)·계좌 배분·현금성자산 설정은 `ledger_quick.py` 상단 `STOCK_ACCOUNTS` 하나에 있다.

## 4. 반영 후 체크리스트

1. `ledger_quick.py show` 로 `updatedAt` 이 갱신됐는지, 합계 불변식(카테고리 합 = used, groups/products 합 = total)이 맞는지 확인.
2. 개인용돈 관련 값이 `ledger_shared/main` 에 섞여 들어가지 않았는지 확인.
3. 계좌번호·실명·전화번호·주소가 새로 들어가지 않았는지 확인.
4. 사용자에게는 `?v=<커밋 sha>` 를 붙인 링크로 전달(Pages HTML 캐시 약 10분).
