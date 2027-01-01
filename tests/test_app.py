#!/usr/bin/env python3
"""신뢰의 가계부 저장소 자가검증 — 합성(가짜) 데이터 · 외부 Firestore 쓰기 없음

Playwright 로 로컬 index.html 을 열고 firestore.googleapis.com 요청을 메모리 가짜 Firestore로 가로채
잠금 화면 → PIN 인증 → 4탭(도협) → 아내 최초 PIN 설정 → 3탭 전용(개인용돈 미노출),
5회 실패 30초 잠금, 다크/라이트, 인증 전 Firestore 미호출을 확인한다.

    python3 tests/test_app.py
"""
import base64
import copy
import functools
import http.server
import json
import os
import re
import socketserver
import threading
from datetime import date, timedelta

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SHOTS = os.path.join(HERE, 'shots')
os.makedirs(SHOTS, exist_ok=True)

PROJECT = 'fitness-log-bf1c3'

# ---------------------------------------------------------------------------
# WebAuthn 플랫폼 생체인증(Face ID) mock — 컨텍스트 init script
# ---------------------------------------------------------------------------
WA_CRED_BYTES = bytes([9, 8, 7, 6, 5, 4, 3, 2, 1, 0, 11, 12, 13, 14, 15, 16])
WA_CRED_ID = base64.urlsafe_b64encode(WA_CRED_BYTES).decode().rstrip('=')

WEBAUTHN_MOCK = r"""
(() => {
  const st = window.__wa = { createCalls: 0, getCalls: 0, mode: 'ok', lastCreate: null, lastGet: null };
  function b64u(buf) {
    const b = new Uint8Array(buf); let s = '';
    for (let i = 0; i < b.length; i++) s += String.fromCharCode(b[i]);
    return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }
  const credId = new Uint8Array([CRED_BYTES]);
  st.credId = b64u(credId.buffer);
  function FakePKC() {}
  FakePKC.isUserVerifyingPlatformAuthenticatorAvailable = () => Promise.resolve(st.available !== false);
  Object.defineProperty(window, 'PublicKeyCredential', { value: FakePKC, configurable: true, writable: true });
  const fakeCredentials = {
    create(opts) {
      st.createCalls++; st.lastCreate = opts && opts.publicKey;
      if (st.mode === 'create-cancel') return Promise.reject(Object.assign(new Error('cancel'), { name: 'NotAllowedError' }));
      return Promise.resolve({ type: 'public-key', id: st.credId, rawId: credId.slice().buffer });
    },
    get(opts) {
      st.getCalls++; st.lastGet = opts && opts.publicKey;
      if (st.mode === 'get-cancel') return Promise.reject(Object.assign(new Error('cancel'), { name: 'NotAllowedError' }));
      if (st.mode === 'get-notfound') return Promise.reject(Object.assign(new Error('nf'), { name: 'NotFoundError' }));
      if (st.mode === 'get-baduv') {
        const bad = new Uint8Array(37); bad[32] = 0x01;
        return Promise.resolve({ type: 'public-key', rawId: credId.slice().buffer, response: { authenticatorData: bad.buffer } });
      }
      if (st.mode === 'get-badid') {
        return Promise.resolve({ type: 'public-key', rawId: new Uint8Array([1, 2, 3]).buffer, response: { authenticatorData: new Uint8Array(37).buffer } });
      }
      const ad = new Uint8Array(37); ad[0] = 0x40; ad[32] = 0x05; // UP + UV
      return Promise.resolve({
        type: 'public-key', id: st.credId, rawId: credId.slice().buffer,
        response: { authenticatorData: ad.buffer, clientDataJSON: new ArrayBuffer(8), signature: new ArrayBuffer(8) }
      });
    }
  };
  Object.defineProperty(navigator, 'credentials', { value: fakeCredentials, configurable: true });
})();
""".replace('CRED_BYTES', ','.join(str(b) for b in WA_CRED_BYTES))

# 미지원 환경(플랫폼 인증기 없음) 재현
WEBAUTHN_UNAVAILABLE = r"""
(() => {
  try {
    function NoPKC() {}
    NoPKC.isUserVerifyingPlatformAuthenticatorAvailable = () => Promise.resolve(false);
    Object.defineProperty(window, 'PublicKeyCredential', { value: NoPKC, configurable: true, writable: true });
  } catch (e) {}
})();
"""

# ---------------------------------------------------------------------------
# 합성 데이터 (실제 가계부 수치 아님)
# ---------------------------------------------------------------------------
def _synth_stock_chart():
    ds = []
    d = date(2026, 9, 1)
    while d <= date(2027, 1, 20):
        if d.weekday() < 5:
            ds.append(d.isoformat())
        d += timedelta(days=1)
    n = len(ds)
    posco = [round(10 + 30 * i / (n - 1) + (2 if i % 7 == 0 else 0), 2) for i in range(n)]
    etf = [round(4 - 16 * i / (n - 1), 2) for i in range(n)]
    tickers = []
    tnames = ['테스트 종목 A', '테스트 종목 B', '테스트 종목 C', '테스트 종목 D', '테스트 종목 E', '테스트 종목 F', '테스트 종목 G']
    for ti, nm in enumerate(tnames):
        code = 'TST%02d' % (ti + 1)
        series = [round((ti + 1) * 6 - (ti + 1) * 9.0 * j / (n - 1) + (1.5 if j % 6 == 0 else 0), 2) for j in range(n)]
        tickers.append({'code': code, 'name': nm, 'kind': 'stock' if ti == 0 else 'etf',
                        'series': series, 'latest': series[-1]})
    return {
        'asOf': ds[-1], 'startDate': ds[0], 'endDate': ds[-1], 'source': '테스트 일봉',
        'names': {'posco': '포스코퓨처엠', 'etf': 'ETF·연금 6종'},
        'dates': ds, 'posco': posco, 'etf': etf,
        'latest': {'posco': posco[-1], 'etf': etf[-1]},
        'tickers': tickers,
    }


SHARED = {
    'schemaVersion': 1,
    'updatedAt': '2027-01-20T09:00:00+09:00',
    'meta': {
        'title': '신뢰의 가계부', 'month': '2027-01', 'today': '2027-01-20', 'dataThrough': '2027-01-19',
        'daysInMonth': 31, 'householdIncome': 5000000, 'savingsTarget': 1000000, 'variableBudget': 800000,
        'periodNote': '1/1~19 원장 기준 · 1/20 확정 분류 반영', 'note': '합성 데이터로 동작 확인',
    },
    'stockChart': _synth_stock_chart(),
    'stockAccounts': [
        {'key': 'test-broker', 'name': '테스트 증권 종합매매', 'type': 'brokerage',
         'nav': 20000100, 'eval': 20000000, 'cash': 100, 'cashLabel': '예수금(USD)',
         'pnl': 5000000, 'pnlPct': 33.33, 'note': '장기 보유',
         'holdings': [{'code': 'TST01', 'name': '테스트 종목 A', 'qty': 100, 'avg': 150000, 'price': 200000,
                       'value': 20000000, 'pnl': 5000000, 'pnlPct': 33.33}]},
        {'key': 'test-dc', 'name': '테스트 퇴직연금', 'type': 'pension',
         'nav': 6000000, 'eval': 5000000, 'cash': 1000000, 'cashLabel': '현금성자산',
         'pnl': -1000000, 'pnlPct': -16.66, 'note': '장기 홀딩 · 손절 없음', 'riskPct': 60.0,
         'holdings': [{'code': 'TST02', 'name': '테스트 종목 B', 'qty': 50, 'avg': 120000, 'price': 100000,
                       'value': 5000000, 'pnl': -1000000, 'pnlPct': -16.66}]},
        {'key': 'test-pension', 'name': '테스트 연금저축', 'type': 'pension',
         'nav': 3000000, 'eval': 2990000, 'cash': 10000, 'cashLabel': '예수금',
         'pnl': -10000, 'pnlPct': -0.33, 'note': '장기 홀딩 · 손절 없음',
         'holdings': [{'code': 'TST03', 'name': '테스트 종목 C', 'qty': 10, 'avg': 300000, 'price': 299000,
                       'value': 2990000, 'pnl': -10000, 'pnlPct': -0.33}]},
        {'key': 'test-isa', 'name': '테스트 ISA', 'type': 'pension',
         'nav': 1000000, 'eval': 900000, 'cash': 100000, 'cashLabel': '현금',
         'pnl': -100000, 'pnlPct': -10.0, 'note': '장기 홀딩 · 손절 없음',
         'isa': {'openDate': '2024-01-02', 'mandatoryEnd': '2027-01-02', 'maturity': '9999-12-31', 'yearLimit': 12345678},
         'holdings': [{'code': 'TST04', 'name': '테스트 종목 D', 'qty': 90, 'avg': 11111, 'price': 10000,
                       'value': 900000, 'pnl': -100000, 'pnlPct': -10.0}]},
    ],
    'jointVariable': {
        'budget': 800000, 'used': 400000, 'day': 19,
        'dailyCumMan': [2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 30, 32, 34, 36, 40],
        'categories': [
            {'key': 'food', 'name': '식비·배달', 'amount': 250000, 'color': '#EF4444'},
            {'key': 'transport', 'name': '교통·철도', 'amount': 100000, 'color': '#8B5CF6'},
            {'key': 'living', 'name': '쇼핑·생활', 'amount': 50000, 'color': '#3B82F6'},
        ],
    },
    'fixedExpenses': {
        'total': 1500000,
        'groups': [
            {'key': 'rent', 'name': '월세', 'amount': 700000, 'color': '#0284C7'},
            {'key': 'phone', 'name': '통신비', 'amount': 100000, 'color': '#0EA5E9'},
            {'key': 'ins', 'name': '보험', 'amount': 200000, 'color': '#6366F1'},
            {'key': 'etc', 'name': '기타 고정', 'amount': 500000, 'color': '#94A3B8'},
        ],
        'items': [
            {'name': '월세', 'amount': 700000}, {'name': '통신비', 'amount': 100000},
            {'name': '보험', 'amount': 200000}, {'name': '기타 고정', 'amount': 500000},
        ],
    },
    'cards': [
        {'key': 'a', 'name': '예시 카드 A', 'shortName': 'A', 'used': 120000, 'target': 200000, 'note': '테스트 카드', 'color': '#2563EB'},
        {'key': 'b', 'name': '예시 카드 B', 'shortName': 'B', 'used': 45000, 'target': None, 'note': '무실적 카드', 'color': '#0D9488'},
        {'key': 'c', 'name': '예시 카드 C', 'shortName': 'C', 'used': 150000, 'target': 100000, 'note': '달성 카드 내역', 'color': '#B84A39'},
    ],
    'recentTrend': {
        'months': ['10월', '11월', '12월', '1월'],
        'totalMan': [300, 320, 310, 280], 'variableMan': [90, 70, 80, 60], 'targetMan': 80,
    },
    'housing': {
        'current': 50000000, 'goal': 100000000, 'monthlySaving': 1000000, 'annualRate': 0.02, 'months': 36,
        'labels': ['27.01', '28.01', '29.01', '30.01'], 'labelMonths': [0, 12, 24, 36], 'goalDate': '2030-01',
        'history': [
            {'month': '26.01', 'actual': 3800}, {'month': '26.02', 'actual': 3920}, {'month': '26.03', 'actual': 4060},
            {'month': '26.04', 'actual': 4180}, {'month': '26.05', 'actual': 4560}, {'month': '26.06', 'actual': 4300},
            {'month': '26.07', 'actual': 4210}, {'month': '26.08', 'actual': 4380}, {'month': '26.09', 'actual': 4520},
            {'month': '26.10', 'actual': 4660}, {'month': '26.11', 'actual': 4810}, {'month': '26.12', 'actual': 4940},
            {'month': '27.01', 'actual': 5000},
        ],
    },
    'assets': {
        'total': 60000000,
        'groups': [
            {'key': 'housing', 'name': '집 자금', 'amount': 50000000, 'color': '#0F766E'},
            {'key': 'retirement', 'name': '연금·ISA', 'amount': 10000000, 'color': '#6D28D9'},
        ],
        'items': [
            {'key': 'savings', 'name': '예금·파킹', 'amount': 20000000, 'color': '#0D9488',
             'sub': '테스트예금 1,000만 + 수시 1,000만'},
            {'key': 'stock', 'name': '테스트 주식 100주', 'amount': 20000000, 'color': '#2563EB'},
            {'key': 'deposit', 'name': '보증금', 'amount': 5000000, 'color': '#F59E0B'},
            {'key': 'checking', 'name': '입출금', 'amount': 5000000, 'color': '#10B981'},
            {'key': 'dc', 'name': 'DC형', 'amount': 6000000, 'color': '#7C3AED'},
            {'key': 'isa', 'name': '연저펀·ISA', 'amount': 4000000, 'color': '#EC4899'},
        ],
    },
    'accounts': [
        {'key': 'test-d1', 'group': 'savings', 'type': 'deposit', 'name': '테스트은행 정기예금 ① (6개월)',
         'amount': 10000000, 'ratePct': 3.0, 'start': '2027-01-20', 'maturity': '2027-07-20', 'termMonths': 6,
         'days': 181, 'interestPreTax': 150000, 'interestAfterTax': 126900, 'note': '테스트 예금', 'color': '#0D9488'},
        {'key': 'test-p1', 'group': 'savings', 'type': 'parking', 'name': '테스트 수시 입금',
         'amount': 10000000, 'note': '수시 입출금', 'color': '#0F766E'},
        {'key': 'test-s1', 'group': 'other', 'type': 'stock', 'name': '테스트 주식 100주',
         'amount': 20000000, 'note': '평가액', 'color': '#2563EB'},
        {'key': 'test-o1', 'group': 'other', 'type': 'deposit-etc', 'name': '보증금',
         'amount': 5000000, 'note': '보증금', 'color': '#F59E0B'},
        {'key': 'test-c1', 'group': 'other', 'type': 'cash', 'name': '입출금',
         'amount': 5000000, 'note': '생활비', 'color': '#10B981'},
        {'key': 'test-r1', 'group': 'retirement', 'type': 'pension', 'name': 'DC형',
         'amount': 6000000, 'note': '중도 인출 어려움', 'color': '#7C3AED'},
        {'key': 'test-r2', 'group': 'retirement', 'type': 'pension', 'name': '연저펀·ISA',
         'amount': 4000000, 'note': '중도 인출 어려움', 'color': '#EC4899'},
        {'key': 'test-l1', 'group': 'living', 'kind': 'living', 'excludeFromHousing': True, 'type': 'cash',
         'name': '테스트 생활비 통장', 'amount': 1234567, 'note': '생활비 · 고정지출 · 카드대금', 'color': '#F43F5E'},
    ],
    'guide': ['테스트 공동 가이드 1', '테스트 공동 가이드 2'],
    'monthlyClosings': [
        {'month': '2026-12', 'label': '2026년 12월 마감', 'status': 'closed',
         'incomeBase': 5000000, 'incomeExtra': 200000, 'incomeExtraShort': '지원·상금', 'incomeExtraNote': '지원금 20만',
         'incomeTotal': 5200000, 'fixed': 1500000, 'fixedNote': '테스트 고정 예산', 'variable': 800000, 'special': 400000,
         'expenseTotal': 2700000, 'expenseCore': 2300000, 'savedBase': 2300000, 'savedTotal': 2500000, 'savedCore': 2700000,
         'savingsTarget': 1000000, 'savingsRatePct': 48.1, 'note': '합성 마감 12월 메모'},
        {'month': '2026-11', 'label': '2026년 11월 마감', 'status': 'closed',
         'incomeBase': 5000000, 'incomeBaseLabel': '급여', 'incomeExtra': 0, 'incomeExtraShort': '급여 외', 'incomeExtraNote': '',
         'incomeTotal': 5000000, 'fixed': 1600000, 'fixedNote': '테스트 고정 예산', 'variable': 900000, 'special': 300000,
         'expenseTotal': 2800000, 'expenseCore': 2500000, 'savedBase': 2200000, 'savedTotal': 2200000, 'savedCore': 2500000,
         'savingsTarget': 1000000, 'savingsRatePct': 44.0, 'note': '합성 마감 11월 메모'},
        {'month': '2026-10', 'label': '2026년 10월 마감', 'status': 'closed',
         'incomeBase': 4000000, 'incomeBaseLabel': '급여', 'incomeExtra': 100000, 'incomeExtraShort': '급여 외', 'incomeExtraNote': '금융 10만',
         'incomeTotal': 4100000, 'fixed': 1300000, 'fixedNote': '테스트 고정 예산', 'variable': 1500000, 'special': 1800000,
         'expenseTotal': 4600000, 'expenseCore': 2800000, 'savedBase': -600000, 'savedTotal': -500000, 'savedCore': 1200000,
         'savingsTarget': 1000000, 'savingsRatePct': -12.2, 'note': '합성 마감 10월 메모'},
    ],
    'transactions': [
        {'id': 't-0119-01', 'date': '2027-01-19', 'where': '예시 상호', 'category': '식비·배달', 'amount': 12500},
        {'id': 't-0118-01', 'date': '2027-01-18', 'where': '예시 카페', 'category': '식비·배달', 'amount': 4800},
    ],
}

PRIVATE = {
    'schemaVersion': 1, 'updatedAt': '2027-01-20T09:00:00+09:00', 'role': 'dohyeob', 'pin': '1357',
    'personalAllowance': {
        'budget': 200000, 'used': 150000, 'day': 19,
        'dailyCumMan': [1, 2, 3, 5, 6, 8, 9, 10, 11, 12, 13, 14, 14.5, 15, 15, 15, 15, 15, 15],
        'categories': [
            {'key': 'snack', 'name': '간식', 'amount': 90000, 'color': '#8B5CF6'},
            {'key': 'cafe', 'name': '카페', 'amount': 60000, 'color': '#F59E0B'},
        ],
        'details': [
            {'name': '간식', 'amount': 90000, 'color': '#8B5CF6'},
            {'name': '카페', 'amount': 60000, 'color': '#F59E0B'},
        ],
        'lunchMeal': {
            'total': 12000, 'rule': '테스트 규칙: 평일 점심은 공동 지출로 분리',
            'items': [{'date': '2027-01-05', 'time': '12:00', 'where': '테스트 식당', 'amount': 12000}],
        },
    },
    'guide': ['테스트 개인 가이드'],
}


# ---------------------------------------------------------------------------
# 가짜 Firestore
# ---------------------------------------------------------------------------
def to_fs(v):
    if v is None:
        return {'nullValue': None}
    if isinstance(v, bool):
        return {'booleanValue': v}
    if isinstance(v, int):
        return {'integerValue': str(v)}
    if isinstance(v, float):
        return {'integerValue': str(int(round(v)))} if abs(v - round(v)) < 1e-9 else {'doubleValue': v}
    if isinstance(v, str):
        return {'stringValue': v}
    if isinstance(v, list):
        return {'arrayValue': {'values': [to_fs(x) for x in v]}}
    if isinstance(v, dict):
        return {'mapValue': {'fields': {k: to_fs(x) for k, x in v.items()}}}
    raise TypeError(type(v))


def from_fs(v):
    if 'stringValue' in v:
        return v['stringValue']
    if 'integerValue' in v:
        return int(v['integerValue'])
    if 'doubleValue' in v:
        return float(v['doubleValue'])
    if 'booleanValue' in v:
        return bool(v['booleanValue'])
    if 'nullValue' in v:
        return None
    if 'mapValue' in v:
        return {k: from_fs(x) for k, x in (v['mapValue'].get('fields') or {}).items()}
    if 'arrayValue' in v:
        return [from_fs(x) for x in (v['arrayValue'].get('values') or [])]
    return None


class FakeFirestore:
    def __init__(self):
        self.docs = {
            'ledger_shared/main': {'data': copy.deepcopy(SHARED), 'updateTime': '2027-01-20T00:00:00.000000Z'},
            'ledger_private/dohyeob': {'data': copy.deepcopy(PRIVATE), 'updateTime': '2027-01-20T00:00:01.000000Z'},
        }
        self.log = []
        self.seq = 0

    def paths(self, kind):
        return [e['path'] for e in self.log if kind in e['path']]

    def handle(self, route):
        req = route.request
        url = req.url.split('?')[0]
        entry = {'method': req.method, 'path': url}
        self.log.append(entry)
        if url.endswith(':commit'):
            body = json.loads(req.post_data or '{}')
            w = body['writes'][0]
            path = w['update']['name'].split('/documents/', 1)[1]
            data_in = {k: from_fs(v) for k, v in (w['update'].get('fields') or {}).items()}
            cur = self.docs.get(path)
            pre = (w.get('currentDocument') or {}).get('updateTime')
            if pre and (not cur or cur['updateTime'] != pre):
                return route.fulfill(status=409, content_type='application/json',
                                     body=json.dumps({'error': {'code': 409, 'status': 'FAILED_PRECONDITION'}}))
            mask = (w.get('updateMask') or {}).get('fieldPaths')
            target = copy.deepcopy(cur['data']) if (mask and cur) else {}
            for fp in (mask or data_in.keys()):
                segs = [s.strip('`') for s in fp.split('.')]
                src = data_in
                for s in segs:
                    src = src[s] if isinstance(src, dict) and s in src else None
                dst = target
                for s in segs[:-1]:
                    dst = dst.setdefault(s, {})
                dst[segs[-1]] = copy.deepcopy(src)
            self.seq += 1
            ut = f'2027-01-20T00:01:{self.seq:02d}.000000Z'
            self.docs[path] = {'data': target, 'updateTime': ut}
            entry['commit'] = True
            return route.fulfill(status=200, content_type='application/json',
                                 body=json.dumps({'writeResults': [{'updateTime': ut}], 'commitTime': ut}))
        m = re.search(r'/documents/(.+)$', url)
        path = m.group(1) if m else ''
        doc = self.docs.get(path)
        if not doc:
            return route.fulfill(status=404, content_type='application/json', body='{}')
        return route.fulfill(status=200, content_type='application/json', body=json.dumps({
            'name': f'projects/{PROJECT}/databases/(default)/documents/{path}',
            'fields': {k: to_fs(v) for k, v in doc['data'].items()},
            'updateTime': doc['updateTime'],
        }))


# ---------------------------------------------------------------------------
# 테스트
# ---------------------------------------------------------------------------
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


httpd = socketserver.ThreadingTCPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=REPO))
port = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f'http://127.0.0.1:{port}/index.html'

res = []


def check(name, cond, extra=''):
    res.append((name, bool(cond)))
    print(('PASS ' if ok(cond) else 'FAIL ') + name + ((' — ' + str(extra)[:200]) if extra and not cond else ''))


def ok(c):
    return bool(c)


def overflow(page):
    return page.evaluate('() => document.documentElement.scrollWidth - window.innerWidth')


with sync_playwright() as p:
    browser = p.chromium.launch(args=['--no-sandbox'])

    # 정적 검사
    src = open(os.path.join(REPO, 'index.html'), encoding='utf-8').read()
    check('S1 robots noindex, nofollow', 'name="robots" content="noindex, nofollow"' in src)
    check('S2 금액·PIN 하드코딩 없음(합성값·실값)', all(x not in src for x in ['50000000', '1357', '1억 4,414', '3388-16', '854952']))
    check('S3 주식 차트 실제 수치 하드코딩 없음(데이터는 Firestore stockChart 전용)',
          all(x not in src for x in ['70.43', '70.4%', '13.96', '101800', '101,800', '173,500', '18,759,190']))
    ver_m = re.search(r'<meta name="app-version" content="([0-9]{8}-[0-9]{4})">', src)
    check('S4 app-version 메타 태그(YYYYMMDD-HHMM) 존재', bool(ver_m), src[:0])
    cur_ver = ver_m.group(1) if ver_m else ''
    check('S5 Face ID/최신화 구현 흔적: webauthn_v1 · app-version 비교 · 자동 replace',
          "'trust_ledger_webauthn_v1'" in src and 'app-version' in src and 'location.replace(buildVersionedUrl' in src
          and 'authenticatorAttachment' in src and 'isUserVerifyingPlatformAuthenticatorAvailable' in src)
    check('S6 화이트 모노톤 에디토리얼 + Spline: 흰 배경 · Pretendard · tabular-nums · 뮤트 팔레트 · splinePath',
          '--ground: #FFFFFF' in src and 'Pretendard' in src and 'font-variant-numeric: tabular-nums' in src
          and all(c in src for c in ['#1E3A5F', '#B84A39', '#2E6F40', '#C28B2B', '#7A3E65', '#4A6572'])
          and 'function splinePath' in src and 'linear-gradient' not in src and 'data-theme' not in src)
    check('S7 월별 마감: 금액 하드코딩 0 · monthlyClosings(Firestore) 렌더 코드 존재',
          all(x not in src for x in ['9123335', '9,123,335', '5906826', '5,906,826', '3216509', '3,216,509',
                                     '8610000', '8,610,000', '3492815', '3,492,815', '1272222', '1141789'])
          and 'monthlyClosings' in src and 'closingCardHtml' in src and 'renderClosingChart' in src)
    check('S8 월·목표연도 하드코딩 0: 12월/12/1~/2028년 문자열 없음 · meta.month 기반 monthNo() 사용',
          all(x not in src for x in ['12월', '12/1~', '2028년'])
          and 'function monthNo' in src and 'monthNo()' in src and 'monthNo()' in src.split('function monthNo')[1]
          and 'stockAccounts' in src and 'sc.tickers' in src)

    fake = FakeFirestore()
    ctx = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                              timezone_id='Asia/Seoul', locale='ko-KR')
    ctx.add_init_script(WEBAUTHN_UNAVAILABLE)
    ctx.route('**/firestore.googleapis.com/**', lambda route: fake.handle(route))
    page = ctx.new_page()
    errs = []
    page.on('pageerror', lambda e: errs.append(str(e)))
    page.on('console', lambda m: errs.append(m.text) if m.type == 'error' and 'favicon' not in m.text.lower() else None)
    page.goto(BASE, wait_until='domcontentloaded')
    page.wait_for_selector('#lock-screen', state='visible')
    page.wait_for_timeout(350)

    check('A1 초기 화면 = 잠금 화면 · 앱 숨김', page.locator('#app-screen').is_hidden() and page.locator('#lock-screen').is_visible())
    check('A1b 미지원 기기: Face ID 버튼·토글 숨김 · 버전 리로드 URL 없음',
          page.locator('#faceid-unlock-btn').is_hidden() and 'v=' not in page.url, page.url)
    check('A2 인증 전 Firestore 요청 0 · 패널 빈 상태 · 금액 미노출',
          len(fake.log) == 0 and page.evaluate("() => ['summary','cards','assets','allowance'].every(k => document.getElementById('panel-' + k).innerHTML === '')")
          and '5,000만' not in page.inner_text('body'))
    page.fill('#pin-input', '0000')
    page.click('#pin-submit')
    page.wait_for_timeout(350)
    check('A3 오답 1회 → 오류 · private 만 조회 · shared 미조회',
          'PIN이 맞지 않아요' in page.inner_text('#pin-error') and len(fake.paths('private')) == 1 and len(fake.paths('shared')) == 0)
    for _ in range(4):
        page.fill('#pin-input', '0000')
        page.click('#pin-submit')
        page.wait_for_timeout(300)
    check('A4 5회 실패 → 30초 잠금 · 입력 비활성',
          page.locator('#pin-input').is_disabled() and '30초' in page.inner_text('#lockout-msg') and page.locator('#app-screen').is_hidden())
    page.evaluate("() => localStorage.setItem('trust_ledger_pin_fail_v1', JSON.stringify({fails: 0, until: Date.now() - 1000}))")
    page.reload(wait_until='domcontentloaded')
    page.wait_for_selector('#pin-input', state='visible')
    page.fill('#pin-input', '1357')
    page.click('#pin-submit')
    page.wait_for_selector('#app-screen:not([hidden])', timeout=10000)
    page.wait_for_timeout(300)
    check('A5 도협 PIN 성공 → 4탭 · 4월 개인용돈 포함', all(page.locator('#tab-' + t).is_visible() for t in ['summary', 'cards', 'assets', 'allowance']))
    check('A5b 미지원 기기(플랫폼 인증기 false) → PIN 해제 후에도 Face ID 토글 숨김 · 기존 PIN 인증 그대로',
          page.locator('#faceid-toggle-btn').is_hidden() and page.locator('#faceid-unlock-btn').is_hidden())
    s = page.inner_text('#panel-summary')
    jd = page.locator('#chart-joint-speed svg path.actual-line').first.get_attribute('d')
    pd = page.locator('#chart-personal-speed svg path.actual-line').first.get_attribute('d')
    check('A6 요약 값: 5,000만 · 50.0% · 공동 40만/80만 · 개인 15만/20만/75.0% + 차트 3종(선그래프 Spline C 곡선)',
          all(x in s for x in ['5,000만', '50.0%', '40만', '80만', '15만', '20만', '75.0%'])
          and page.locator('#chart-joint-speed svg path.actual-line').count() == 1
          and page.locator('#chart-personal-speed svg path.actual-line').count() == 1
          and ' C' in jd and ' C' in pd and 'L' not in jd and 'L' not in pd
          and page.locator('#chart-trend svg rect.bar-total').count() == 4, s[:200])
    check('A7 요약 넘침 0', overflow(page) == 0)
    cs = page.inner_text('#card-closing')
    csvg = page.locator('#closing-trend-chart svg')
    check('A8 월별 마감 카드: 최신 12월 즉시 표시 · 총수입/총지출/저축 · 목표·저축률 · 배지',
          '2026년 12월 마감' in cs and '5,200,000' in cs and '2,700,000' in cs and '2,500,000' in cs
          and '기본 500만 + 지원·상금 20만' in cs and '목표 100만 대비 +150만' in cs and '저축률 48.1%' in cs
          and page.locator('#card-closing .closing-badge').inner_text() == '2026년 12월 마감'
          and page.locator('#card-closing .closing-bar > i').count() == 4
          and all(x in cs for x in ['고정', '150만', '변동', '80만', '특별', '40만', '저축', '250만'])
          and '고정·변동만 보면 230만 지출 / 기본수입 대비 270만 남음' in cs, cs[:200])
    check('A9 월 선택 칩 12→11→10 · 가로 스크롤 · 선택 달 강조 · 추이 차트 3개월×3막대',
          page.locator('#closing-months .closing-month-chip').count() == 3
          and [c.inner_text() for c in page.locator('#closing-months .closing-month-chip').all()] == ['26.12', '26.11', '26.10']
          and page.locator('#closing-months .closing-month-chip[aria-pressed="true"]').inner_text() == '26.12'
          and 'overflow-x: auto' in src
          and csvg.count() == 1 and csvg.locator('rect.cc-hit').count() == 3
          and csvg.locator('rect.cc-sel-band').count() == 1
          and csvg.locator('rect[fill="#1E3A5F"]').count() == 3
          and csvg.locator('rect[fill="#B84A39"]').count() == 3
          and csvg.locator('rect[fill="#2E6F40"]').count() == 3)
    page.click('#closing-months [data-closing-month="2026-11"]')
    page.wait_for_timeout(200)
    cs11 = page.inner_text('#card-closing')
    check('A10 26.11 선택: 11월 수치·배지·차트 강조 이동',
          '2026년 11월 마감' in cs11 and '5,000,000' in cs11 and '2,800,000' in cs11 and '2,200,000' in cs11
          and '목표 100만 대비 +120만' in cs11 and '저축률 44.0%' in cs11
          and page.locator('#closing-months .closing-month-chip[aria-pressed="true"]').inner_text() == '26.11'
          and page.locator('#closing-trend-chart text.cc-sel-lbl').text_content() == '11')
    page.click('#closing-months [data-closing-month="2026-10"]')
    page.wait_for_timeout(200)
    cs10 = page.inner_text('#card-closing')
    check('A11 26.10 선택: 적자 달(저축 -500,000 · 저축률 -12.2% · neg 색상)',
          '2026년 10월 마감' in cs10 and '-500,000' in cs10 and '저축률 -12.2%' in cs10
          and page.locator('#card-closing .closing-cell.save.neg').count() == 1
          and '-12.2%' in page.inner_text('#card-closing .closing-rate.neg'))
    page.click('#closing-months [data-closing-month="2026-12"]')
    page.wait_for_timeout(150)
    check('A11b 요약 넘침 0 (마감 카드 포함)', overflow(page) == 0)
    page.click('#tab-cards')
    page.wait_for_timeout(200)
    check('B1 카드 3종 · 공동 파이 3조각 · 고정 파이 4조각 · 지출 2건',
          page.locator('.card-prog').count() == 3 and page.locator('#donut-joint .slice').count() == 3
          and page.locator('#donut-fixed .slice').count() == 4 and page.locator('#card-tx .tx-item').count() == 2)
    csum = page.text_content('#card-card-progress') or ''
    check('B2 카드 실적 1줄 요약: 미달 8만 원 남음 · 무실적 · 목표 달성 · 부제 짧게(1/1~19 기준)',
          all(x in csum for x in ['60.0%', '8만 원 남음', '무실적', '실적 조건 없음', '150.0%', '10만 원 목표 달성'])
          and page.locator('#card-card-progress .card-sub').inner_text().strip() == '1/1~19 기준'
          and page.locator('#card-card-progress details.cp-more').count() == 3
          and not page.locator('#card-card-progress .cp-note').first.is_visible(), csum[:200])
    check('B2b 월 문구는 meta.month(2027-01) 기반: 1월 카드별 실적 현황 · 1월 공동 지출 · 1/1~19',
          '1월 카드별 실적 현황' in csum
          and '1월 공동 지출' in page.inner_text('#card-tx')
          and '1/1~19' in page.inner_text('#card-joint-donut')
          and '12월' not in page.inner_text('#panel-cards'))
    page.click('#card-card-progress details.cp-more >> nth=0 >> summary')
    page.wait_for_timeout(150)
    check('B3 내역 토글: 누르면 원래 note 펼침 · 다시 누르면 접힘',
          page.locator('#card-card-progress .cp-note').first.is_visible()
          and '테스트 카드' in page.locator('#card-card-progress .cp-note').first.inner_text())
    page.click('#card-card-progress details.cp-more >> nth=0 >> summary')
    page.wait_for_timeout(150)
    check('B4 파이 그래프: 가운데 구멍 없음(중심 시작 path) · 그래프 안 글씨 없음 · 총액 위로',
          page.locator('#donut-joint svg text').count() == 0 and page.locator('#donut-fixed svg text').count() == 0
          and page.locator('#donut-joint .slice').first.get_attribute('d').startswith('M100.00 100.00 L')
          and '40만' in page.inner_text('#card-joint-donut .pie-top') and '150만' in page.inner_text('#card-fixed-donut .pie-top'))
    check('B5 하단 고정 탭바: position fixed · bottom=viewport 하단 · 헤더 밖',
          page.evaluate("() => getComputedStyle(document.getElementById('tabbar')).position") == 'fixed'
          and page.evaluate("() => Math.abs(document.getElementById('tabbar').getBoundingClientRect().bottom - innerHeight) < 1.5")
          and page.locator('header .tabbar').count() == 0)
    page.click('#tab-summary')
    page.wait_for_timeout(150)
    lbl_hit = page.evaluate("""() => { const svg = document.querySelector('#chart-joint-speed svg');
      const a = svg.querySelector('.budget-label').getBoundingClientRect(), b = svg.querySelector('.actual-dot').getBoundingClientRect();
      return !(a.right < b.left || a.left > b.right || a.bottom < b.top || a.top > b.bottom); }""")
    check('B6 속도 차트 한도 라벨이 현재 점과 겹치지 않음', lbl_hit is False)
    page.click('#tab-cards')
    page.wait_for_timeout(150)
    page.click('#tab-assets')
    page.wait_for_timeout(200)
    check('C1 자산: 추세선 · 이중 파이 6+2조각 · 계좌 7개 · 테스트 예금 D-day/이자',
          page.locator('#chart-housing svg path.hist-line').count() == 1 and page.locator('#donut-assets .slice').count() == 8
          and page.locator('#card-accounts .acct-card').count() == 7
          and '+126,900원' in page.inner_text('#card-accounts') and 'D-181' in page.inner_text('#card-accounts'))
    check('C1d 자산 이중 파이: 안쪽 꽉 찬 원(중심 시작)·그래프 안 글씨 없음·총액 위로·범례 부제 없음',
          page.locator('#donut-assets svg text').count() == 0
          and page.locator('#donut-assets .slice[data-donut="assets-inner"]').first.get_attribute('d').startswith('M120.00 120.00 L')
          and page.locator('#donut-assets .slice[data-donut="assets"]').count() == 6
          and '총 6,000만' in page.inner_text('#card-assets-donut .pie-top')
          and page.locator('#donut-assets .donut-leg-sub').count() == 0)
    check('C1b 추세선 과거~미래: 실측 Spline 선+점 13 · 오늘 세로 점선 · 예상 Spline 점선 · 목표선 · 산출 기준 문구',
          page.locator('#chart-housing svg path.hist-line').count() == 1
          and ' C' in page.locator('#chart-housing svg path.hist-line').first.get_attribute('d')
          and ' C' in page.locator('#chart-housing svg path.exp-line').first.get_attribute('d')
          and page.locator('#chart-housing svg circle.hist-dot').count() == 13
          and page.locator('#chart-housing svg line.today-sep').count() == 1
          and page.locator('#chart-housing svg path.exp-line').count() == 1
          and page.locator('#chart-housing svg line.goal-line').count() == 1
          and page.locator('#chart-housing svg text').filter(has_text='오늘 5,000만').count() == 1
          and '뱅크샐러드 가계부 월별 순저축' in page.inner_text('#housing-basis'),
          page.inner_text('#card-housing')[:300])
    check('C2 주식 수익률 차트: 카드·두 시리즈 Spline 선·0% 기준선·기간 칩 3개',
          page.locator('#card-stock-chart').count() == 1
          and page.locator('#chart-stock svg path.stock-line').count() == 2
          and all(' C' in page.locator('#chart-stock svg path.stock-line').nth(i).get_attribute('d') and 'L' not in page.locator('#chart-stock svg path.stock-line').nth(i).get_attribute('d') for i in range(2))
          and page.locator('#chart-stock svg line.stock-zero').count() == 1
          and page.locator('#stock-filters .range-chip').count() == 3
          and page.locator('#stock-filters .range-chip[aria-pressed="true"]').inner_text() == '전체',
          page.inner_text('#card-stock-chart')[:200] if page.locator('#card-stock-chart').count() else 'no card')
    def _line_pts():
        return page.evaluate("() => document.querySelector('#chart-stock path.stock-line').getAttribute('d').split('C').length - 1")
    full_pts = _line_pts()
    page.click('#stock-filters .range-chip[data-range="3m"]')
    page.wait_for_timeout(120)
    three_pts = _line_pts()
    page.click('#stock-filters .range-chip[data-range="1m"]')
    page.wait_for_timeout(120)
    one_pts = _line_pts()
    check('C3 기간 칩 필터: 전체 > 3개월 > 1개월 · 선택 칩 aria-pressed',
          full_pts > three_pts > one_pts >= 2
          and page.locator('#stock-filters .range-chip[aria-pressed="true"]').inner_text() == '1개월',
          (full_pts, three_pts, one_pts))
    page.click('#stock-filters .range-chip[data-range="all"]')
    page.wait_for_timeout(120)
    box = page.locator('#chart-stock svg').bounding_box()
    page.mouse.move(box['x'] + box['width'] * 0.6, box['y'] + box['height'] * 0.5)
    page.wait_for_timeout(120)
    tip = page.inner_text('#chart-stock .chart-tip')
    check('C4 터치·호버 툴팁: 날짜 + 두 시리즈 % 표시',
          page.locator('#chart-stock .chart-tip.show').count() == 1
          and bool(re.search(r'\d{4}\.\d{2}\.\d{2}', tip)) and tip.count('%') >= 2
          and '포스코퓨처엠' in tip and 'ETF·연금 6종' in tip, tip)
    check('C5 헤더 서브타이틀: 뱅크샐러드 원장 기준 · 안내 배너 제거',
          '뱅크샐러드 원장 기준' in page.inner_text('#topbar-sub')
          and '1/20 확정 분류 반영' in page.inner_text('#topbar-sub')
          and page.locator('#banner-note').count() == 0
          and '자동 반영' not in page.inner_text('body'), page.inner_text('#topbar-sub'))
    check('C6 자산 탭 넘침 0', overflow(page) == 0)
    lv = page.inner_text('#card-living-accounts')
    check('C1c 생활비 통장은 집 자금 제외 별도 카드 · 정확 금액 · 총 자산 미합산',
          page.locator('#card-living-accounts .acct-card').count() == 1
          and '테스트 생활비 통장' in lv and '1,234,567원' in lv
          and '집 자금 제외 · 생활비' in lv and '집 자금 제외' in lv
          and '120만' not in page.inner_text('#card-accounts')
          and '1,234,567' not in page.inner_text('#card-accounts')
          and '6,000만' in page.inner_text('#card-assets-donut')
          and '5,000만' in page.inner_text('#card-housing'),
          (lv[:160], page.inner_text('#card-assets-donut')[:120]))
    page.locator('#chart-housing').scroll_into_view_if_needed()
    page.wait_for_timeout(150)
    hbox = page.locator('#chart-housing svg').bounding_box()
    page.mouse.move(hbox['x'] + hbox['width'] * 0.18, hbox['y'] + hbox['height'] * 0.5)
    page.wait_for_timeout(120)
    htip = page.inner_text('#chart-housing .chart-tip')
    check('C6b 추세선 툴팁(과거 실측 월 · 금액)',
          page.locator('#chart-housing .chart-tip.show').count() == 1
          and bool(re.search(r'26\.\d{2}', htip)) and '실측 집 자금' in htip and '만' in htip, htip)
    page.mouse.move(hbox['x'] + hbox['width'] * 0.78, hbox['y'] + hbox['height'] * 0.5)
    page.wait_for_timeout(120)
    htip2 = page.inner_text('#chart-housing .chart-tip')
    check('C6c 추세선 툴팁(미래 예상 월 · 금액)',
          bool(re.search(r'\d{2}\.\d{2} · \d+개월 후', htip2)) and '예상 (월 100만)' in htip2, htip2)
    sa = page.inner_text('#card-stock-accounts') if page.locator('#card-stock-accounts').count() else ''
    check('C7 주식 계좌별 현황: 4계좌 카드 · 순자산/평가손익/수익률/현금성자산 · 종목별 주수·평단·현재가·평가액·수익률',
          page.locator('#card-stock-accounts .sa-card').count() == 4
          and all(x in sa for x in ['테스트 증권 종합매매', '테스트 퇴직연금', '테스트 연금저축', '테스트 ISA'])
          and '20,000,100원' in sa and '+5,000,000원' in sa and '+33.33%' in sa
          and '1,000,000원' in sa and '위험자산비율' in sa and '60.00%' in sa
          and '100주' in sa and '평단 150,000원' in sa and '현재가 200,000원' in sa and '20,000,000원' in sa, sa[:260])
    check('C8 계좌 배지: 연금 3계좌 "장기 홀딩 · 손절 없음" · ISA 가입/의무가입 종료/만기(무기한)/올해 납입가능 한도',
          sa.count('장기 홀딩 · 손절 없음') == 3
          and '가입 2024.01.02' in sa and '의무가입 종료 2027.01.02' in sa and '만기 9999.12.31(무기한)' in sa
          and '올해 납입가능 한도 12,345,678원' in sa, sa[-300:])
    page.locator('#card-stock-accounts').screenshot(path=os.path.join(SHOTS, 'test_stock_accounts.png'))
    check('C9 종목 칩: 전체 비교 + 7종목 · 가로 스크롤 · 기본 전체 비교(2줄)',
          page.locator('#stock-tickers .ticker-chip').count() == 8
          and page.locator('#stock-tickers .ticker-chip[aria-pressed="true"]').inner_text() == '전체 비교'
          and page.locator('#stock-tickers .ticker-chip').nth(1).inner_text().strip() == '테스트 종목 A'
          and 'overflow-x: auto' in src)
    page.click('#stock-tickers .ticker-chip[data-ticker="TST02"]')
    page.wait_for_timeout(150)
    check('C10 종목 칩 선택: 개별 추이 굵은 선 + 전체 2줄 참고선 · 범례에 종목명',
          page.locator('#chart-stock svg path.stock-line').count() == 3
          and page.locator('#chart-stock svg path.stock-line.focus').count() == 1
          and page.locator('#chart-stock svg path.stock-line.ref').count() == 2
          and page.locator('#stock-tickers .ticker-chip[aria-pressed="true"]').get_attribute('data-ticker') == 'TST02'
          and '테스트 종목 B' in page.inner_text('#chart-stock .chart-legend'))
    page.locator('#card-stock-chart').screenshot(path=os.path.join(SHOTS, 'test_stock_chart_ticker.png'))
    sbox = page.locator('#chart-stock svg').bounding_box()
    page.mouse.move(sbox['x'] + sbox['width'] * 0.5, sbox['y'] + sbox['height'] * 0.5)
    page.wait_for_timeout(120)
    stip = page.inner_text('#chart-stock .chart-tip')
    check('C11 종목 선택 툴팁: 날짜 + 선택 종목 + 전체 2줄 % 3개',
          page.locator('#chart-stock .chart-tip.show').count() == 1 and '테스트 종목 B' in stip
          and stip.count('%') >= 3 and '포스코퓨처엠' in stip, stip)
    page.click('#stock-tickers .ticker-chip[data-ticker="all"]')
    page.wait_for_timeout(120)
    check('C11b 전체 비교 복귀: 2줄 차트 · focus 없음',
          page.locator('#chart-stock svg path.stock-line').count() == 2
          and page.locator('#chart-stock svg path.stock-line.focus').count() == 0)
    page.click('#stock-tickers .ticker-chip[data-ticker="TST01"]')
    page.wait_for_timeout(120)
    lg1 = page.inner_text('#chart-stock .chart-legend')
    check('C11b2 주식(kind=stock) 종목 선택: 전체 포스코 참고선 중복 제거 → focus + ETF 참고선 2줄',
          page.locator('#chart-stock svg path.stock-line').count() == 2
          and page.locator('#chart-stock svg path.stock-line.focus').count() == 1
          and page.locator('#chart-stock svg path.stock-line.ref').count() == 1
          and '테스트 종목 A' in lg1 and 'ETF·연금 6종' in lg1 and '포스코퓨처엠' not in lg1, lg1)
    page.click('#stock-tickers .ticker-chip[data-ticker="all"]')
    page.wait_for_timeout(120)
    check('C11c 자산 탭 넘침 0 (계좌별 카드·종목 칩 포함)', overflow(page) == 0)
    page.click('#tab-allowance')
    page.wait_for_timeout(200)
    check('D1 내 용돈: 75.0% · 도넛 2조각 · 점심 12,000원', '75.0%' in page.inner_text('#panel-allowance')
          and page.locator('#donut-personal .slice').count() == 2 and '12,000원' in page.inner_text('#panel-allowance'))
    check('E1 화이트 모노톤 고정(다크 토글 없음) · 본문 흰 배경 · 카드 실적 막대 4px · 도넛 얇은 링',
          page.locator('#theme-btn').count() == 0
          and page.evaluate("() => getComputedStyle(document.body).backgroundColor") == 'rgb(255, 255, 255)'
          and page.evaluate("() => getComputedStyle(document.documentElement).backgroundColor") == 'rgb(255, 255, 255)')
    page.click('#tab-cards')
    page.wait_for_timeout(150)
    check('E1b 카드 실적 프로그레스 바 4px · 도넛 범례 우측 정렬 금액 · 뮤트 팔레트(#1E3A5F 시작)',
          page.evaluate("() => getComputedStyle(document.querySelector('.card-prog .bar')).height") == '4px'
          and page.evaluate("() => getComputedStyle(document.querySelector('#donut-joint .slice')).fill") == 'rgb(30, 58, 95)'
          and page.evaluate("() => getComputedStyle(document.querySelector('.donut-leg-amt')).textAlign") == 'right')
    page.reload(wait_until='domcontentloaded')
    page.wait_for_selector('#lock-screen', state='visible')
    check('E2 새로고침 → 잠금 화면 먼저 · 흰 배경 유지',
          page.locator('#app-screen').is_hidden()
          and page.evaluate("() => getComputedStyle(document.body).backgroundColor") == 'rgb(255, 255, 255)')
    page.fill('#pin-input', '1357')
    page.click('#pin-submit')
    page.wait_for_selector('#app-screen:not([hidden])', timeout=10000)
    page.wait_for_timeout(200)
    page.click('#lock-btn')
    page.wait_for_timeout(150)
    check('E3 🔒 잠금 → 잠금 화면 · 패널 비움', page.locator('#lock-screen').is_visible()
          and page.evaluate("() => document.getElementById('panel-summary').innerHTML === ''"))
    page.screenshot(path=os.path.join(SHOTS, 'test_lock_white.png'))
    ctx.close()

    # 아내 모드
    fake2 = FakeFirestore()
    ctx2 = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                               timezone_id='Asia/Seoul', locale='ko-KR')
    ctx2.route('**/firestore.googleapis.com/**', lambda route: fake2.handle(route))
    page2 = ctx2.new_page()
    errs2 = []
    page2.on('pageerror', lambda e: errs2.append(str(e)))
    page2.on('console', lambda m: errs2.append(m.text) if m.type == 'error' and 'favicon' not in m.text.lower() else None)
    page2.goto(BASE + '?role=wife', wait_until='domcontentloaded')
    page2.wait_for_selector('#lock-screen', state='visible')
    page2.wait_for_timeout(300)
    check('G1 ?role=wife · 인증 전 요청 0 · 최초 설정 버튼 · 피클 문구 없음', page2.get_attribute('#role-chip-wife', 'aria-pressed') == 'true'
          and len(fake2.log) == 0 and page2.locator('#wife-setup-btn').is_visible()
          and '피클' not in page2.inner_text('body'))
    page2.click('#wife-setup-btn')
    page2.wait_for_selector('#setup-form:not([hidden])')
    page2.wait_for_timeout(150)
    check('G2 최초 설정 문구 · shared 1회만 조회 · private 0 · 데이터 미렌더링',
          '처음 오셨네요!' in page2.inner_text('#setup-form') and '사용하실 4자리 PIN을 설정해 주세요' in page2.inner_text('#setup-form')
          and len(fake2.paths('shared')) == 1 and len(fake2.paths('private')) == 0 and page2.locator('#app-screen').is_hidden())
    page2.fill('#setup-pin', '2468')
    page2.fill('#setup-pin2', '2468')
    page2.click('#setup-submit')
    page2.wait_for_selector('#app-screen:not([hidden])', timeout=10000)
    page2.wait_for_timeout(250)
    wd = fake2.docs['ledger_shared/main']['data']
    check('G3 PIN 해시 저장 · 평문 없음', bool(wd.get('wifePinHash')) and len(wd['wifePinHash']) == 64 and '2468' not in json.dumps(wd))
    check('G4 아내 3탭 전용 · 개인용돈 미노출 · private 요청 0',
          [t for t in ['summary', 'cards', 'assets', 'allowance'] if page2.locator('#tab-' + t).is_visible()] == ['summary', 'cards', 'assets']
          and page2.locator('[data-check="personal"]').count() == 0 and page2.locator('#chart-personal-speed').count() == 0
          and '개인용돈' not in page2.inner_text('#panel-summary') and '15만' not in page2.inner_text('body')
          and len(fake2.paths('private')) == 0)
    check('G5 아내 탭 넘침 0', overflow(page2) == 0)
    wcs = page2.inner_text('#card-closing') if page2.locator('#card-closing').count() else ''
    check('G5b 아내 모드에도 월별 마감 카드 보임 · 민감 문구 0',
          page2.locator('#card-closing').count() == 1 and '5,200,000' in wcs and '2026년 12월 마감' in wcs
          and all(x not in wcs for x in ['Apple', '디지털', '개인용돈']), wcs[:160])
    page2.click('#tab-assets')
    page2.wait_for_timeout(200)
    check('G6 아내 모드에도 주식 차트 보임 · 서브타이틀 뱅크샐러드 · 피클 문구 없음',
          page2.locator('#card-stock-chart').count() == 1
          and page2.locator('#chart-stock svg path.stock-line').count() == 2
          and '뱅크샐러드 원장 기준' in page2.inner_text('#topbar-sub')
          and '피클' not in page2.inner_text('body')
          and page2.locator('#banner-note').count() == 0
          and overflow(page2) == 0)
    page2.screenshot(path=os.path.join(SHOTS, 'test_wife_summary.png'))
    ctx2.close()

    ctx3 = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                               timezone_id='Asia/Seoul', locale='ko-KR')
    ctx3.route('**/firestore.googleapis.com/**', lambda route: fake2.handle(route))
    page3 = ctx3.new_page()
    page3.goto(BASE + '?role=wife', wait_until='domcontentloaded')
    page3.wait_for_selector('#lock-screen', state='visible')
    page3.wait_for_timeout(250)
    page3.fill('#pin-input', '2468')
    page3.click('#pin-submit')
    page3.wait_for_selector('#app-screen:not([hidden])', timeout=10000)
    page3.wait_for_timeout(200)
    check('G7 재접속: 본인 PIN 2468 → 3탭 · private 요청 0',
          page3.locator('#tab-allowance').is_hidden() and page3.locator('#tab-summary').is_visible()
          and len(fake2.paths('private')) == 0)
    ctx3.close()

    # ------------------------------------------------------------------
    # Face ID (WebAuthn mock) — 도협 모드
    # ------------------------------------------------------------------
    fakeF = FakeFirestore()
    ctxF = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                               timezone_id='Asia/Seoul', locale='ko-KR')
    ctxF.route('**/firestore.googleapis.com/**', lambda route: fakeF.handle(route))
    ctxF.add_init_script(WEBAUTHN_MOCK)
    pageF = ctxF.new_page()
    errsF = []
    pageF.on('pageerror', lambda e: errsF.append(str(e)))
    pageF.on('console', lambda m: errsF.append(m.text) if m.type == 'error' and 'favicon' not in m.text.lower() else None)
    pageF.goto(BASE, wait_until='domcontentloaded')
    pageF.wait_for_selector('#lock-screen', state='visible')
    pageF.wait_for_timeout(400)
    check('F1 지원 기기·미등록: Face ID 버튼/토글 숨김 · get/create 0 · 자동 트리거 없음',
          pageF.locator('#faceid-unlock-btn').is_hidden() and pageF.locator('#faceid-toggle-btn').is_hidden()
          and pageF.evaluate('() => __wa.getCalls') == 0 and pageF.evaluate('() => __wa.createCalls') == 0)
    pageF.fill('#pin-input', '1357')
    pageF.click('#pin-submit')
    pageF.wait_for_selector('#app-screen:not([hidden])', timeout=10000)
    pageF.wait_for_timeout(250)
    check('F2 PIN 해제 후 상단 Face ID 켜기 버튼 표시 · 넘침 0',
          pageF.locator('#faceid-toggle-btn').is_visible()
          and pageF.inner_text('#faceid-toggle-btn') == 'Face ID 켜기'
          and overflow(pageF) == 0, pageF.inner_text('#faceid-toggle-btn'))
    pageF.screenshot(path=os.path.join(SHOTS, 'test_faceid_app.png'))
    pageF.click('#faceid-toggle-btn')
    pageF.wait_for_timeout(400)
    saved_raw = pageF.evaluate("() => localStorage.getItem('trust_ledger_webauthn_v1')")
    savedF = json.loads(saved_raw) if saved_raw else {}
    pk_create = pageF.evaluate('() => __wa.lastCreate')
    ls_dump = pageF.evaluate('() => JSON.stringify(Object.entries(localStorage))')
    check('F3 등록: platform·userVerification=required·rp.id=hostname · localStorage {role, credId} · PIN 평문 미저장',
          savedF.get('role') == 'dohyeob' and savedF.get('credId') == WA_CRED_ID
          and (pk_create.get('authenticatorSelection') or {}).get('authenticatorAttachment') == 'platform'
          and (pk_create.get('authenticatorSelection') or {}).get('userVerification') == 'required'
          and (pk_create.get('rp') or {}).get('id') == '127.0.0.1'
          and '1357' not in ls_dump and 'trust_ledger_pin' not in ls_dump
          and pageF.inner_text('#faceid-toggle-btn') == 'Face ID 끄기'
          and pageF.evaluate('() => __wa.createCalls') == 1,
          (savedF, pk_create, ls_dump[:200]))
    check('F3b 등록 후 토스트 · aria-pressed · 넘침 0',
          'Face ID로 열기를 켰어요' in pageF.inner_text('#toast')
          and pageF.get_attribute('#faceid-toggle-btn', 'aria-pressed') == 'true'
          and overflow(pageF) == 0)
    # 재접속(페이지 진입) → 자동 1회 트리거 → PIN 없이 열림
    fakeF.log.clear()
    pageF.reload(wait_until='domcontentloaded')
    pageF.wait_for_selector('#app-screen:not([hidden])', timeout=10000)
    pageF.wait_for_timeout(300)
    lg = pageF.evaluate("() => { const p = __wa.lastGet; return { uv: p.userVerification, rpId: p.rpId, n: p.allowCredentials.length, type: p.allowCredentials[0].type, transports: p.allowCredentials[0].transports, idLen: p.allowCredentials[0].id.length || p.allowCredentials[0].id.byteLength }; }")
    check('F4 페이지 진입 자동 Face ID 1회 → PIN 없이 도협 4탭 · assertion 옵션(required/internal/allowCredentials)',
          pageF.locator('#app-screen').is_visible() and pageF.locator('#tab-allowance').is_visible()
          and all(pageF.locator('#tab-' + t).is_visible() for t in ['summary', 'cards', 'assets', 'allowance'])
          and pageF.evaluate('() => __wa.getCalls') == 1
          and lg['uv'] == 'required' and lg['rpId'] == '127.0.0.1' and lg['n'] == 1
          and lg['type'] == 'public-key' and 'internal' in (lg['transports'] or [])
          and len(fakeF.paths('private')) >= 1 and len(fakeF.paths('shared')) >= 1,
          (lg, len(fakeF.paths('private')), len(fakeF.paths('shared'))))
    check('F4b PIN 평문 없이 데이터 로드 · 잠금 해제 시 입력한 PIN 값 없음', pageF.input_value('#pin-input') == '')
    pageF.click('#lock-btn')
    pageF.wait_for_timeout(250)
    gc = pageF.evaluate('() => __wa.getCalls')
    check('F5 🔒 잠금 → Face ID로 열기 버튼 크게 표시 · 자동 재트리거 없음',
          pageF.locator('#faceid-unlock-btn').is_visible()
          and 'Face ID로 열기' in pageF.inner_text('#faceid-unlock-btn')
          and pageF.evaluate('() => __wa.getCalls') == gc
          and pageF.locator('#app-screen').is_hidden())
    pageF.screenshot(path=os.path.join(SHOTS, 'test_faceid_lock.png'))
    fakeF.log.clear()
    pageF.evaluate("() => { __wa.mode = 'get-cancel'; }")
    pageF.click('#faceid-unlock-btn')
    pageF.wait_for_timeout(350)
    check('F6 Face ID 취소 → 안내 메시지 · 앱 숨김 · Firestore 요청 0 · PIN 폼 그대로',
          '취소' in pageF.inner_text('#faceid-msg') and pageF.locator('#app-screen').is_hidden()
          and len(fakeF.log) == 0 and pageF.locator('#pin-form, #lock-form').count() == 1
          and pageF.locator('#pin-input').is_enabled(), pageF.inner_text('#faceid-msg'))
    pageF.evaluate("() => { __wa.mode = 'get-baduv'; }")
    pageF.click('#faceid-unlock-btn')
    pageF.wait_for_timeout(300)
    check('F6b UV 플래그 없는 assertion 거부 · Firestore 0',
          '확인하지 못했어요' in pageF.inner_text('#faceid-msg') and pageF.locator('#app-screen').is_hidden() and len(fakeF.log) == 0)
    pageF.evaluate("() => { __wa.mode = 'get-badid'; }")
    pageF.click('#faceid-unlock-btn')
    pageF.wait_for_timeout(300)
    check('F6c 다른 credId assertion 거부 · Firestore 0',
          '등록된 Face ID를 찾을 수 없어요' in pageF.inner_text('#faceid-msg') and len(fakeF.log) == 0)
    pageF.evaluate("() => { __wa.mode = 'ok'; }")
    pageF.click('#faceid-unlock-btn')
    pageF.wait_for_selector('#app-screen:not([hidden])', timeout=10000)
    pageF.wait_for_timeout(250)
    check('F7 Face ID 재시도 성공 → PIN 없이 4탭 · 메시지 비움 · private+shared 로드',
          pageF.locator('#tab-allowance').is_visible() and pageF.locator('#faceid-msg').is_hidden()
          and len(fakeF.paths('private')) >= 1 and len(fakeF.paths('shared')) >= 1)
    # iframe에서는 Face ID 숨김 (같은 localStorage에 등록이 있어도)
    pageI = ctxF.new_page()
    pageI.set_content('<iframe id="fr" src="%s" style="width:390px;height:844px;border:0"></iframe>' % BASE)
    pageI.frame_locator('#fr').locator('#lock-screen').wait_for(state='visible', timeout=10000)
    pageI.wait_for_timeout(500)
    fr = [f for f in pageI.frames if f.url.startswith(BASE)][0]
    check('F8 iframe: 등록이 있어도 Face ID 버튼/토글 숨김 · 자동 get 0',
          fr.locator('#faceid-unlock-btn').is_hidden() and fr.locator('#faceid-toggle-btn').is_hidden()
          and fr.evaluate('() => window.__wa.getCalls') == 0)
    pageI.close()
    pageF.click('#faceid-toggle-btn')
    pageF.wait_for_timeout(300)
    check('F9 Face ID 끄기 → localStorage 제거 · 토글 Face ID 켜기 · 토스트',
          pageF.evaluate("() => localStorage.getItem('trust_ledger_webauthn_v1')") is None
          and pageF.inner_text('#faceid-toggle-btn') == 'Face ID 켜기'
          and 'Face ID로 열기를 껐어요' in pageF.inner_text('#toast'))
    pageF.reload(wait_until='domcontentloaded')
    pageF.wait_for_timeout(500)
    check('F9b 끈 뒤 재접속: 자동 get 0 · Face ID 버튼 숨김 · PIN 폼 대기',
          pageF.evaluate('() => __wa.getCalls') == 0 and pageF.locator('#faceid-unlock-btn').is_hidden()
          and pageF.locator('#lock-form').is_visible())
    ctxF.close()

    # 자동 트리거가 취소·실패했을 때: 조용히 기존 PIN 입력 대기 → 버튼으로 재시도 가능
    fakeA = FakeFirestore()
    ctxA = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                               timezone_id='Asia/Seoul', locale='ko-KR')
    ctxA.route('**/firestore.googleapis.com/**', lambda route: fakeA.handle(route))
    ctxA.add_init_script(WEBAUTHN_MOCK)
    ctxA.add_init_script("try { localStorage.setItem('trust_ledger_webauthn_v1', JSON.stringify({role: 'dohyeob', credId: '%s'})); window.__wa.mode = 'get-cancel'; } catch (e) {}" % WA_CRED_ID)
    pageA = ctxA.new_page()
    errsA = []
    pageA.on('pageerror', lambda e: errsA.append(str(e)))
    pageA.on('console', lambda m: errsA.append(m.text) if m.type == 'error' and 'favicon' not in m.text.lower() else None)
    pageA.goto(BASE, wait_until='domcontentloaded')
    pageA.wait_for_selector('#lock-screen', state='visible')
    pageA.wait_for_timeout(500)
    check('F10 자동 Face ID 취소 → 조용히 PIN 입력 대기(오류 문구 없음) · Firestore 0 · 버튼 남음',
          pageA.evaluate('() => __wa.getCalls') == 1 and pageA.locator('#app-screen').is_hidden()
          and pageA.inner_text('#faceid-msg') == '' and pageA.inner_text('#pin-error') == ''
          and pageA.locator('#pin-input').is_enabled() and pageA.locator('#lock-form').is_visible()
          and pageA.locator('#faceid-unlock-btn').is_visible() and len(fakeA.log) == 0,
          (pageA.evaluate('() => __wa.getCalls'), pageA.inner_text('#faceid-msg'), len(fakeA.log)))
    pageA.evaluate("() => { __wa.mode = 'ok'; }")
    pageA.click('#faceid-unlock-btn')
    pageA.wait_for_selector('#app-screen:not([hidden])', timeout=10000)
    pageA.wait_for_timeout(200)
    check('F10b 자동 취소 후 수동 Face ID 재시도 → 4탭 열림', pageA.locator('#tab-allowance').is_visible())
    ctxA.close()

    # ------------------------------------------------------------------
    # Face ID — 아내 모드 역할 격리 (도협 등록으로 아내 모드가 열리지 않음)
    # ------------------------------------------------------------------
    ctxW = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                               timezone_id='Asia/Seoul', locale='ko-KR')
    ctxW.route('**/firestore.googleapis.com/**', lambda route: fake2.handle(route))
    ctxW.add_init_script(WEBAUTHN_MOCK)
    ctxW.add_init_script("try { if (!localStorage.getItem('trust_ledger_webauthn_v1')) localStorage.setItem('trust_ledger_webauthn_v1', JSON.stringify({role: 'dohyeob', credId: '%s'})); } catch (e) {}" % WA_CRED_ID)
    pageW = ctxW.new_page()
    errsW = []
    pageW.on('pageerror', lambda e: errsW.append(str(e)))
    pageW.on('console', lambda m: errsW.append(m.text) if m.type == 'error' and 'favicon' not in m.text.lower() else None)
    pageW.on('dialog', lambda d: d.accept())
    pageW.goto(BASE + '?role=wife', wait_until='domcontentloaded')
    pageW.wait_for_selector('#lock-screen', state='visible')
    pageW.wait_for_timeout(450)
    check('W1 도협 Face ID 등록만 있는 기기 · ?role=wife → Face ID 버튼 숨김 · 자동 get 0',
          pageW.get_attribute('#role-chip-wife', 'aria-pressed') == 'true'
          and pageW.locator('#faceid-unlock-btn').is_hidden()
          and pageW.evaluate('() => __wa.getCalls') == 0, pageW.evaluate('() => __wa.getCalls'))
    pageW.fill('#pin-input', '2468')
    pageW.click('#pin-submit')
    pageW.wait_for_selector('#app-screen:not([hidden])', timeout=10000)
    pageW.wait_for_timeout(250)
    priv_before = len(fake2.paths('private'))
    check('W2 아내 PIN 로그인 → 3탭 · 상단 Face ID 켜기(현재 역할 등록 없음)',
          pageW.inner_text('#faceid-toggle-btn') == 'Face ID 켜기' and pageW.locator('#tab-allowance').is_hidden()
          and priv_before == 0)
    pageW.click('#faceid-toggle-btn')
    pageW.wait_for_timeout(500)
    savedW = json.loads(pageW.evaluate("() => localStorage.getItem('trust_ledger_webauthn_v1')") or '{}')
    check('W3 기존 도협 등록 → 확인 대화상자 후 아내 모드로 재등록 · role=wife',
          savedW.get('role') == 'wife' and savedW.get('credId') == WA_CRED_ID
          and pageW.evaluate('() => __wa.createCalls') == 1
          and len(fake2.paths('private')) == 0, savedW)
    pageW.click('#lock-btn')
    pageW.wait_for_timeout(250)
    check('W4 잠금 → 아내 모드 Face ID로 열기 버튼 표시', pageW.locator('#faceid-unlock-btn').is_visible())
    pageW.click('#faceid-unlock-btn')
    pageW.wait_for_selector('#app-screen:not([hidden])', timeout=10000)
    pageW.wait_for_timeout(250)
    check('W5 아내 Face ID 열기 → 3탭 전용 · 개인용돈 미노출 · private 요청 0 유지',
          pageW.locator('#tab-allowance').is_hidden() and pageW.locator('#tab-assets').is_visible()
          and '개인용돈' not in pageW.inner_text('#panel-summary') and len(fake2.paths('private')) == 0)
    pageW.reload(wait_until='domcontentloaded')
    pageW.wait_for_selector('#app-screen:not([hidden])', timeout=10000)
    pageW.wait_for_timeout(250)
    check('W6 ?role=wife 재접속 자동 Face ID → PIN 없이 아내 모드 · private 0',
          pageW.evaluate('() => __wa.getCalls') == 1 and pageW.locator('#role-badge').inner_text() == '아내'
          and pageW.locator('#tab-allowance').is_hidden() and len(fake2.paths('private')) == 0)
    pageW.goto(BASE, wait_until='domcontentloaded')
    pageW.wait_for_selector('#lock-screen', state='visible')
    pageW.wait_for_timeout(450)
    check('W7 아내 Face ID 등록만 남긴 채 도협 모드 → Face ID 버튼 숨김 · 자동 get 0 · PIN 필요',
          pageW.get_attribute('#role-chip-dohyeob', 'aria-pressed') == 'true'
          and pageW.locator('#faceid-unlock-btn').is_hidden()
          and pageW.evaluate('() => __wa.getCalls') == 0 and len(fake2.paths('private')) == 0)
    ctxW.close()

    # ------------------------------------------------------------------
    # 자동 최신화 (app-version 비교 · 캐시 우회 리로드 · 무한 리로드 가드)
    # ------------------------------------------------------------------
    cur_meta = '<meta name="app-version" content="%s">' % cur_ver
    newer_html = src.replace(cur_meta, '<meta name="app-version" content="20991231-2359">')
    older_html = src.replace(cur_meta, '<meta name="app-version" content="20200101-0000">')
    fakeV = FakeFirestore()
    ctxV = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2,
                               timezone_id='Asia/Seoul', locale='ko-KR')
    ctxV.route('**/firestore.googleapis.com/**', lambda route: fakeV.handle(route))
    pageV = ctxV.new_page()
    errsV = []
    pageV.on('pageerror', lambda e: errsV.append(str(e)))
    pageV.on('console', lambda m: errsV.append(m.text) if m.type == 'error' and 'favicon' not in m.text.lower() else None)
    v_reqs = []
    v_docs = []
    pageV.on('request', lambda r: (v_reqs.append(r.url) if '?_=' in r.url else None, v_docs.append(r.url) if r.resource_type == 'document' else None))
    pageV.route(re.compile(r'.*index\.html\?_.*'), lambda route: route.fulfill(status=200, content_type='text/html; charset=utf-8', body=newer_html))
    pageV.goto(BASE, wait_until='domcontentloaded')
    pageV.wait_for_url(re.compile(r'.*v=20991231-2359.*'), timeout=6000)
    pageV.wait_for_timeout(1000)
    guard = pageV.evaluate("() => sessionStorage.getItem('trust_ledger_ver_reload_v1')")
    check('V1 서버 app-version 더 새로움 → fetch(?_, no-store) → ?v=serverVer replace · 문서 2회뿐(무한 리로드 없음)',
          'v=20991231-2359' in pageV.url and len(v_docs) == 2 and len(v_reqs) == 2
          and pageV.locator('#lock-screen').is_visible(), (pageV.url, len(v_docs), v_reqs))
    check('V2 sessionStorage 가드 = 시도한 서버 버전', guard == '20991231-2359', guard)
    pageV.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
    pageV.wait_for_timeout(350)
    n_vis = len(v_reqs)
    pageV.evaluate("() => { const o = Date.now; Date.now = () => o() + 40000; document.dispatchEvent(new Event('visibilitychange')); }")
    pageV.wait_for_timeout(450)
    n_cd = len(v_reqs)
    check('V3 포그라운드 복귀: 30초 쿨다운 내 재확인 0 · 30초 경과 후 재확인 1 · 가드로 추가 리로드 0',
          n_vis == 2 and n_cd == 3 and len(v_docs) == 2, (n_vis, n_cd, len(v_docs)))
    pageV2 = ctxV.new_page()
    v2_docs = []
    pageV2.on('request', lambda r: (v2_docs.append(r.url) if r.resource_type == 'document' else None))
    pageV2.route(re.compile(r'.*index\.html\?_.*'), lambda route: route.fulfill(status=200, content_type='text/html; charset=utf-8', body=newer_html))
    pageV2.goto(BASE + '?role=wife', wait_until='domcontentloaded')
    pageV2.wait_for_url(re.compile(r'.*v=20991231-2359.*'), timeout=6000)
    pageV2.wait_for_timeout(450)
    check('V4 ?role=wife 쿼리 보존한 채 ?v=serverVer 로 리로드 · 아내 모드 유지',
          'role=wife' in pageV2.url and 'v=20991231-2359' in pageV2.url
          and pageV2.get_attribute('#role-chip-wife', 'aria-pressed') == 'true' and len(v2_docs) == 2, pageV2.url)
    pageV3 = ctxV.new_page()
    v3_docs = []
    pageV3.on('request', lambda r: (v3_docs.append(r.url) if r.resource_type == 'document' else None))
    pageV3.route(re.compile(r'.*index\.html\?_.*'), lambda route: route.fulfill(status=200, content_type='text/html; charset=utf-8', body=older_html))
    pageV3.goto(BASE, wait_until='domcontentloaded')
    pageV3.wait_for_timeout(800)
    check('V5 서버가 옛 버전을 돌려줘도 뒤로 리로드하지 않음(문서 1회 · v 파라미터 없음)',
          'v=' not in pageV3.url and len(v3_docs) == 1, (pageV3.url, v3_docs))
    pageV3.close()
    pageV2.close()
    ctxV.close()

    check('Z1 콘솔/페이지 에러 0', len(errs) == 0 and len(errs2) == 0 and len(errsF) == 0 and len(errsW) == 0 and len(errsV) == 0 and len(errsA) == 0,
          (errs[:2], errs2[:2], errsF[:2], errsW[:2], errsV[:2], errsA[:2]))
    browser.close()

fails = [n for n, good in res if not good]
print('\n==== %d PASS / %d FAIL ====' % (len(res) - len(fails), len(fails)))
raise SystemExit(1 if fails else 0)
