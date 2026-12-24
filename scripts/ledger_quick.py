#!/usr/bin/env python3
"""신뢰의 가계부 빠른 반영 CLI — Firestore `fitness-log-bf1c3` 원커맨드 유틸리티

문서
  ledger_shared/main        공유 3탭 데이터(요약·지출/카드·집/자산) + 아내 PIN 해시
  ledger_private/dohyeob    도협 PIN + 개인용돈 데이터 (앱은 도협 인증 시에만 읽음)

Firestore REST(테스트 모드, 인증 없음)로 읽고,
쓰기는 항상 `documents:commit` + `updateMask`(바꿀 필드만) + `currentDocument.updateTime`
선조건으로만 한다. 반영 뒤 문서를 다시 읽어 바뀐 경로가 기대값과 같은지 검증한다.
`--dry-run` 은 조회만 하고 아무것도 쓰지 않는다.

서브커맨드
  show        [--doc shared|dohyeob|all] [--path a.b.c]
              현재 문서(또는 일부 경로) JSON을 출력한다. (기본: shared)
  set         --doc shared|dohyeob --path a.b.c --value V
              단일 경로 값을 설정. V는 JSON으로 해석되면 그대로(숫자·true/false/null·배열·객체),
              아니면 문자열. 예) --value 900000  --value '"2026-12-25"'  --value '[1,2]'
  patch       --doc shared|dohyeob --json '{"a.b": 1, "c.d": "x"}'
              여러 경로를 한 번에 설정(dot-path → 값). 배열 경로는 배열 전체 교체.
  upload      --doc shared|dohyeob --file seed.json
              문서 전체를 교체(초기 시드·복구용).
  add-tx      --date YYYY-MM-DD --where 상호 --category 카테고리 --amount 금액
              [--note 메모] [--id id]   (ledger_shared/main 의 transactions 배열에 1건 추가)
  del-tx      --match <id 또는 where/날짜/카테고리 일부>
              transactions 에서 정확히 1건일 때만 삭제한다(0건·2건 이상은 후보 목록 + exit 2).
  set-dohyeob-pin --pin 4자리
              ledger_private/dohyeob 의 pin 값을 바꾼다.
  reset-wife-pin
              ledger_shared/main 의 아내 PIN 해시(wifePinHash 등)를 제거해 '처음 설정' 상태로 되돌린다.

공통 옵션
  --doc shared|dohyeob   대상 문서 (기본 shared). set/patch/upload 에서 사용.
  --dry-run              조회만 하고 쓰지 않음
  --json-out             show 결과를 한 줄 JSON으로 출력

예)
  python3 ledger_quick.py show
  python3 ledger_quick.py set --path meta.today --value '"2026-12-25"'
  python3 ledger_quick.py set --path jointVariable.used --value 900000 --dry-run
  python3 ledger_quick.py patch --doc shared --json '{"jointVariable.used": 900000, "jointVariable.dailyCumMan": [2.21, 8.93]}'
  python3 ledger_quick.py add-tx --date 2026-12-24 --where "스타벅스 천안점" --category "식비·배달" --amount 5600
  python3 ledger_quick.py del-tx --match 스타벅스 --dry-run
  python3 ledger_quick.py --doc dohyeob set --path personalAllowance.used --value 371272
  python3 ledger_quick.py reset-wife-pin
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

PROJECT_ID = "fitness-log-bf1c3"
DATABASE = "(default)"
API_KEY = "AIzaSyAVvDRCQcVwuEeR61Nwb_sHtRiHk9pBIqU"
KST = ZoneInfo("Asia/Seoul")

DOC_PATHS = {
    "shared": "ledger_shared/main",
    "dohyeob": "ledger_private/dohyeob",
}
DOC_TITLES = {
    "shared": "ledger_shared/main (공유 데이터)",
    "dohyeob": "ledger_private/dohyeob (도협 전용: PIN·개인용돈)",
}
BASE = f"https://firestore.googleapis.com/v1/projects/{PROJECT_ID}/databases/{DATABASE}/documents"
DOC_PREFIX = f"projects/{PROJECT_ID}/databases/{DATABASE}/documents/"
WIFE_PIN_FIELDS = ["wifePinHash", "wifePinSalt", "wifePinAlgo", "wifePinSetAt"]


class UserError(Exception):
    """사용자가 고칠 수 있는 오류 (종료 코드 2)."""


# ---------------------------------------------------------------------------
# Firestore 값 <-> Python 값
# ---------------------------------------------------------------------------
def fs_to_py(v):
    if not isinstance(v, dict):
        return v
    if "stringValue" in v:
        return v["stringValue"]
    if "integerValue" in v:
        return int(v["integerValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "booleanValue" in v:
        return bool(v["booleanValue"])
    if "nullValue" in v:
        return None
    if "timestampValue" in v:
        return v["timestampValue"]
    if "mapValue" in v:
        return {k: fs_to_py(x) for k, x in (v["mapValue"].get("fields") or {}).items()}
    if "arrayValue" in v:
        return [fs_to_py(x) for x in (v["arrayValue"].get("values") or [])]
    return None


def py_to_fs(v):
    if v is None:
        return {"nullValue": None}
    if isinstance(v, bool):
        return {"booleanValue": v}
    if isinstance(v, int):
        return {"integerValue": str(v)}
    if isinstance(v, float):
        if abs(v - round(v)) < 1e-9:
            return {"integerValue": str(int(round(v)))}
        return {"doubleValue": v}
    if isinstance(v, str):
        return {"stringValue": v}
    if isinstance(v, list):
        return {"arrayValue": {"values": [py_to_fs(x) for x in v]}}
    if isinstance(v, dict):
        return {"mapValue": {"fields": {k: py_to_fs(x) for k, x in v.items()}}}
    raise TypeError(f"Firestore로 인코딩할 수 없는 값: {type(v).__name__} {v!r}")


def encode_fields(data: dict) -> dict:
    return {k: py_to_fs(v) for k, v in (data or {}).items()}


def decode_doc(doc: dict) -> dict:
    return {k: fs_to_py(v) for k, v in (doc.get("fields") or {}).items()}


# ---------------------------------------------------------------------------
# Firestore REST
# ---------------------------------------------------------------------------
def fetch_doc(doc_key: str):
    url = f"{BASE}/{DOC_PATHS[doc_key]}?key={urllib.parse.quote(API_KEY)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            doc = json.loads(res.read().decode("utf-8"))
            return {"data": decode_doc(doc), "updateTime": doc.get("updateTime")}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"Firestore GET HTTP {e.code}: {body[:600]}")


def commit_doc(doc_key: str, data: dict, update_time: str | None, mask_paths: list[str] | None = None) -> dict:
    write = {
        "update": {
            "name": DOC_PREFIX + DOC_PATHS[doc_key],
            "fields": encode_fields(data),
        }
    }
    if mask_paths:
        write["updateMask"] = {"fieldPaths": mask_paths}
    if update_time:
        write["currentDocument"] = {"updateTime": update_time}
    body = {"writes": [write]}
    url = f"{BASE}:commit?key={urllib.parse.quote(API_KEY)}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        if e.code == 409 or "FAILED_PRECONDITION" in text:
            raise RuntimeError(
                "문서가 그사이 바뀌었습니다(updateTime 선조건 불일치). 다시 조회해 최신 문서 기준으로 실행하세요."
            )
        raise RuntimeError(f"Firestore commit HTTP {e.code}: {text[:800]}")


# ---------------------------------------------------------------------------
# 경로·값 도우미
# ---------------------------------------------------------------------------
def field_path(path: str) -> str:
    """dot-path → Firestore fieldPath (단순 식별자가 아니면 백틱으로 감싼다)."""
    out = []
    for seg in path.split("."):
        if seg == "":
            raise UserError(f"경로에 빈 구간이 있습니다: {path!r}")
        if all(c.isalnum() or c == "_" for c in seg) and not seg[0].isdigit():
            out.append(seg)
        else:
            out.append("`" + seg.replace("`", "\\`") + "`")
    return ".".join(out)


def get_path(data, path: str):
    cur = data
    for seg in path.split("."):
        if isinstance(cur, dict) and seg in cur:
            cur = cur[seg]
        else:
            return None, False
    return cur, True


def set_path(data, path: str, value):
    segs = path.split(".")
    cur = data
    for seg in segs[:-1]:
        if not isinstance(cur.get(seg), dict):
            cur[seg] = {}
        cur = cur[seg]
    cur[segs[-1]] = value


def parse_value(raw: str):
    s = raw.strip()
    if s == "":
        return ""
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return raw


def same_value(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return abs(float(a) - float(b)) < 1e-9
    return a == b


def now_iso() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def doc_key_of(args) -> str:
    return getattr(args, "doc", None) or "shared"


def print_doc_header(doc_key: str, doc: dict):
    print(f"문서   {DOC_TITLES[doc_key]}")
    print(f"버전   updateTime {doc['updateTime']}")


def verify_after(doc_key: str, expected: dict, paths: list[str]) -> bool:
    after = fetch_doc(doc_key)
    if after is None:
        print("검증   ✗ 재조회에서 문서가 없습니다")
        return False
    ok = True
    for p in paths:
        got, found = get_path(after["data"], p)
        want, _ = get_path(expected, p)
        if not found or not same_value(got, want):
            ok = False
            print(f"검증   ✗ {p}: 기대 {want!r} / 실제 {got if found else '(없음)'!r}")
        else:
            print(f"검증   ✓ {p}")
    print(f"문서 updateTime {after['updateTime']}")
    return ok


def apply_path_updates(args, updates: dict, title: str) -> int:
    """updates: {path: value} 를 한 번의 commit 으로 반영."""
    doc_key = doc_key_of(args)
    doc = fetch_doc(doc_key)
    if doc is None:
        raise UserError(f"{DOC_PATHS[doc_key]} 문서가 없습니다. 먼저 upload 로 시드를 올리세요.")
    new_data = copy.deepcopy(doc["data"])
    for p, v in updates.items():
        set_path(new_data, p, v)
    new_data["updatedAt"] = now_iso()
    paths = list(updates.keys())
    mask = [field_path(p) for p in paths] + ["updatedAt"]

    print(f"{'[DRY RUN] ' if args.dry_run else ''}{title} · {DOC_PATHS[doc_key]}")
    print_doc_header(doc_key, doc)
    for p in paths:
        old, found = get_path(doc["data"], p)
        new, _ = get_path(new_data, p)
        old_s = json.dumps(old, ensure_ascii=False) if found else "(없음)"
        new_s = json.dumps(new, ensure_ascii=False)
        if len(old_s) > 160:
            old_s = old_s[:160] + "…"
        if len(new_s) > 160:
            new_s = new_s[:160] + "…"
        print(f"변경   {p}: {old_s} → {new_s}")
    print(f"마스크 {', '.join(mask)}")

    if args.dry_run:
        print("[DRY RUN] Firestore에 쓰지 않았습니다.")
        return 0

    res = commit_doc(doc_key, new_data, doc["updateTime"], mask)
    wr = (res.get("writeResults") or [{}])[0]
    print(f"커밋 완료 · updateTime {wr.get('updateTime')} · commitTime {res.get('commitTime')}")
    ok = verify_after(doc_key, new_data, paths)
    print("반영 완료" if ok else "검증 실패 — 재조회 값을 확인하세요")
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# 서브커맨드
# ---------------------------------------------------------------------------
def cmd_show(args):
    keys = ["shared", "dohyeob"] if args.doc == "all" else [args.doc]
    for k in keys:
        doc = fetch_doc(k)
        if doc is None:
            print(f"{DOC_TITLES[k]} — 문서 없음")
            continue
        data = doc["data"]
        if args.path:
            val, found = get_path(data, args.path)
            if not found:
                raise UserError(f"{DOC_PATHS[k]} 에 경로 {args.path!r} 가 없습니다.")
            print(json.dumps(val, ensure_ascii=False, indent=2) if not args.json_out else json.dumps(val, ensure_ascii=False))
            continue
        if args.json_out:
            print(json.dumps(data, ensure_ascii=False))
        else:
            print(f"=== {DOC_TITLES[k]} · updateTime {doc['updateTime']} ===")
            print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def cmd_set(args):
    if args.path is None or args.value is None:
        raise UserError("set 은 --path 와 --value 가 필요합니다.")
    value = parse_value(args.value)
    return apply_path_updates(args, {args.path: value}, f"set {args.path}")


def cmd_patch(args):
    try:
        updates = json.loads(args.json)
    except json.JSONDecodeError as e:
        raise UserError(f"--json 이 올바른 JSON 이 아닙니다: {e}")
    if not isinstance(updates, dict) or not updates:
        raise UserError("--json 은 {\"경로\": 값} 형태의 비어 있지 않은 JSON 객체여야 합니다.")
    return apply_path_updates(args, updates, f"patch {len(updates)}개 경로")


def cmd_upload(args):
    doc_key = doc_key_of(args)
    try:
        with open(args.file, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise UserError(f"--file 을 읽을 수 없습니다: {e}")
    if not isinstance(data, dict):
        raise UserError("문서 JSON 은 객체여야 합니다.")
    existing = fetch_doc(doc_key)
    print(f"{'[DRY RUN] ' if args.dry_run else ''}upload → {DOC_TITLES[doc_key]} · {len(data)}개 최상위 키")
    print(f"기존   {'있음 · updateTime ' + existing['updateTime'] if existing else '없음(새 문서)'}")
    print("키     " + ", ".join(data.keys()))
    if args.dry_run:
        print("[DRY RUN] Firestore에 쓰지 않았습니다.")
        return 0
    res = commit_doc(doc_key, data, existing["updateTime"] if existing else None, None)
    wr = (res.get("writeResults") or [{}])[0]
    print(f"커밋 완료 · updateTime {wr.get('updateTime')} · commitTime {res.get('commitTime')}")
    after = fetch_doc(doc_key)
    ok = after is not None and after["data"].keys() == data.keys()
    print("검증   " + ("✓ 재조회 최상위 키 일치" if ok else "✗ 재조회 결과가 다릅니다"))
    for k in data.keys():
        v = after["data"].get(k) if after else None
        print(f"       {k}: {json.dumps(v, ensure_ascii=False)[:90]}")
    return 0 if ok else 1


def cmd_add_tx(args):
    dt = str(args.date).strip()
    try:
        datetime.strptime(dt, "%Y-%m-%d")
    except ValueError:
        raise UserError(f"--date 는 YYYY-MM-DD 형식이어야 합니다: {dt!r}")
    where = str(args.where).strip()
    cat = str(args.category).strip()
    if not where or not cat:
        raise UserError("--where 와 --category 는 비어 있을 수 없습니다.")
    try:
        amount = int(round(float(args.amount)))
    except ValueError:
        raise UserError(f"--amount 가 숫자가 아닙니다: {args.amount!r}")
    if amount <= 0:
        raise UserError("--amount 는 0보다 커야 합니다.")

    doc = fetch_doc("shared")
    if doc is None:
        raise UserError("ledger_shared/main 문서가 없습니다.")
    txs = list(doc["data"].get("transactions") or [])
    compact = dt[5:7] + dt[8:10]  # 기존 시드 id 와 같은 t-MMDD-NN 형식
    if args.id:
        tid = args.id.strip()
        if any(str(t.get("id")) == tid for t in txs):
            raise UserError(f"이미 같은 id 가 있습니다: {tid}")
    else:
        n = 1
        while any(str(t.get("id")) == f"t-{compact}-{n:02d}" for t in txs):
            n += 1
        tid = f"t-{compact}-{n:02d}"
    entry = {"id": tid, "date": dt, "where": where, "category": cat, "amount": amount}
    if args.note:
        entry["note"] = args.note.strip()
    txs.append(entry)
    txs.sort(key=lambda t: str(t.get("date") or ""), reverse=True)
    print("항목   " + json.dumps(entry, ensure_ascii=False))
    return apply_path_updates(args, {"transactions": txs}, f"add-tx {dt} · {where} · {amount:,}원")


def cmd_del_tx(args):
    q = str(args.match or "").strip()
    if not q:
        raise UserError("--match 값이 비어 있습니다.")
    doc = fetch_doc("shared")
    if doc is None:
        raise UserError("ledger_shared/main 문서가 없습니다.")
    txs = list(doc["data"].get("transactions") or [])
    exact = [i for i, t in enumerate(txs) if str(t.get("id") or "") == q]
    if len(exact) == 1:
        idxs = exact
    else:
        ql = q.lower()
        idxs = [
            i for i, t in enumerate(txs)
            if ql in " ".join(str(t.get(k) or "") for k in ("id", "date", "where", "category")).lower()
        ]
    if not idxs:
        lines = [f"'{q}' 와 일치하는 지출 내역이 없습니다. 삭제하지 않았습니다."]
        lines += [f"  - {t.get('id')} · {t.get('date')} · {t.get('where')} · {t.get('category')} · {t.get('amount')}" for t in txs[:30]]
        raise UserError("\n".join(lines))
    if len(idxs) > 1:
        lines = [f"'{q}' 가 {len(idxs)}건과 일치해 하나로 정할 수 없습니다. 삭제하지 않았습니다. 더 구체적으로 지정하세요:"]
        lines += [f"  - {txs[i].get('id')} · {txs[i].get('date')} · {txs[i].get('where')} · {txs[i].get('amount')}" for i in idxs]
        raise UserError("\n".join(lines))
    target = txs[idxs[0]]
    new_txs = [t for i, t in enumerate(txs) if i != idxs[0]]
    print("대상   " + json.dumps(target, ensure_ascii=False))
    return apply_path_updates(args, {"transactions": new_txs}, f"del-tx {target.get('id')}")


def cmd_set_dohyeob_pin(args):
    pin = str(args.pin or "").strip()
    if not (len(pin) == 4 and pin.isdigit()):
        raise UserError("--pin 은 숫자 4자리여야 합니다.")
    args.doc = "dohyeob"
    return apply_path_updates(args, {"pin": pin}, "set-dohyeob-pin")


def cmd_reset_wife_pin(args):
    doc = fetch_doc("shared")
    if doc is None:
        raise UserError("ledger_shared/main 문서가 없습니다.")
    if not any(k in doc["data"] for k in WIFE_PIN_FIELDS):
        print("이미 아내 PIN 이 미설정 상태입니다 (wifePinHash 없음). 변경 없음.")
        return 0
    new_data = copy.deepcopy(doc["data"])
    for k in WIFE_PIN_FIELDS:
        new_data.pop(k, None)
    new_data["updatedAt"] = now_iso()
    mask = [field_path(k) for k in WIFE_PIN_FIELDS] + ["updatedAt"]
    print(f"{'[DRY RUN] ' if args.dry_run else ''}reset-wife-pin · {DOC_PATHS['shared']}")
    print(f"제거   {', '.join(k for k in WIFE_PIN_FIELDS if k in doc['data'])}")
    print(f"마스크 {', '.join(mask)}")
    if args.dry_run:
        print("[DRY RUN] Firestore에 쓰지 않았습니다.")
        return 0
    res = commit_doc("shared", new_data, doc["updateTime"], mask)
    wr = (res.get("writeResults") or [{}])[0]
    print(f"커밋 완료 · updateTime {wr.get('updateTime')} · commitTime {res.get('commitTime')}")
    ok = verify_after("shared", new_data, WIFE_PIN_FIELDS)
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser():
    p = argparse.ArgumentParser(
        prog="ledger_quick.py",
        description="신뢰의 가계부 Firestore(fitness-log-bf1c3) 빠른 반영 CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("예)\n", 1)[1] if "예)\n" in __doc__ else None,
    )
    p.add_argument("--doc", choices=["shared", "dohyeob"], default="shared",
                   help="대상 문서 (기본 shared). set/patch/upload/show 에서 사용")
    p.add_argument("--dry-run", action="store_true", help="조회만 하고 쓰지 않음")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("show", help="문서(또는 경로) JSON 출력")
    s.add_argument("--doc", choices=["shared", "dohyeob", "all"], default=argparse.SUPPRESS)
    s.add_argument("--path", default=None, help="dot-path (예: jointVariable.used)")
    s.add_argument("--json-out", action="store_true")
    s.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    s.set_defaults(func=cmd_show)

    st = sub.add_parser("set", help="단일 경로 값 설정")
    st.add_argument("--doc", choices=["shared", "dohyeob"], default=argparse.SUPPRESS)
    st.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    st.add_argument("--path", required=True)
    st.add_argument("--value", required=True)
    st.set_defaults(func=cmd_set)

    pa = sub.add_parser("patch", help="여러 경로 한 번에 설정 (dot-path → 값)")
    pa.add_argument("--doc", choices=["shared", "dohyeob"], default=argparse.SUPPRESS)
    pa.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    pa.add_argument("--json", required=True)
    pa.set_defaults(func=cmd_patch)

    up = sub.add_parser("upload", help="문서 전체 교체 (초기 시드·복구)")
    up.add_argument("--doc", choices=["shared", "dohyeob"], default=argparse.SUPPRESS)
    up.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    up.add_argument("--file", required=True)
    up.set_defaults(func=cmd_upload)

    at = sub.add_parser("add-tx", help="주요 지출 내역(transactions) 1건 추가")
    at.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    at.add_argument("--date", required=True)
    at.add_argument("--where", required=True)
    at.add_argument("--category", required=True)
    at.add_argument("--amount", required=True)
    at.add_argument("--note", default=None)
    at.add_argument("--id", default=None)
    at.set_defaults(func=cmd_add_tx)

    dt = sub.add_parser("del-tx", help="주요 지출 내역 1건 삭제 (정확히 1건일 때만)")
    dt.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    dt.add_argument("--match", required=True)
    dt.set_defaults(func=cmd_del_tx)

    sp = sub.add_parser("set-dohyeob-pin", help="ledger_private/dohyeob 의 pin 변경")
    sp.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    sp.add_argument("--pin", required=True)
    sp.set_defaults(func=cmd_set_dohyeob_pin)

    rw = sub.add_parser("reset-wife-pin", help="아내 PIN 해시 제거 (처음 설정 상태로)")
    rw.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    rw.set_defaults(func=cmd_reset_wife_pin)

    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except UserError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 2
    except RuntimeError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 3
    except urllib.error.URLError as e:
        print(f"오류: 네트워크 요청 실패 — {e.reason}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
