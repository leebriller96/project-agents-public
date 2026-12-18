#!/usr/bin/env python3
# spec_lock.py — 기대 동작 테스트(spec)를 잠근다: 코드를 만드는 에이전트가 테스트를 고쳐 통과시키지 못하게
#
# 배경: 지금까지 특성화 테스트는 코드를 만든 developer 가 직접 썼다. 자기가 이해한 대로 코드를 만들고 같은 이해로
#       테스트를 쓰니, 이해가 틀려도 테스트는 통과한다(자기 확인 편향). 그래서 기대 동작 테스트는 behavior-spec-writer 가
#       AS-IS 동작 계약만 보고 구현 전에 쓰고, 여기서 해시로 잠근다. 잠긴 파일의 수정은 훅이 막고, gate 가 해시를 대조한다.
#       잠금 해제는 사람만 한다(에이전트가 실행하면 훅이 막는다).
#
# 사용법:
#   python tools/spec_lock.py lock --slice <id> [--files <경로…>] [--by <주체>]   # spec 파일 해시·테스트 수 기록 (추가만 가능)
#   python tools/spec_lock.py lock --slice <id> --files <경로…> --rr RR-xxxx       # RR 반영용 spec 이면 파일마다 RR 대응도 적는다
#   python tools/spec_lock.py verify [--slice <id>]                               # 해시 대조 (종료 코드 1 = 변경됨)
#   python tools/spec_lock.py list
#   python tools/spec_lock.py unlock --slice <id> --by <이름> --reason "…"       # 사람만. 매니페스트를 이력으로 옮긴다
#   python tools/spec_lock.py tag-rr --slice <id> --rr RR-xxxx --files <경로·glob…> --by <이름> --reason "…"
#                                                                                 # 사람만. 대응 없이 잠긴 파일에 RR 대응을 나중에 적는다
#
# RR 대응(매니페스트 "rr": {파일: RR 번호}): 한 slice 에 여러 RR 의 spec 이 잠기면, 아직 구현되지 않은 다른 RR 의 spec 이
#   실패하는 동안 다 끝난 RR 도 게이트를 닫지 못했다(실측). 대응이 기록된 파일의 실패만, 그 RR 이 열려 있고(open·in_progress)
#   이번 레포트의 RR 이 아닐 때 gate spec-lock 이 WARN 으로 면제한다. 대응은 잠금과 같이 추가만 되고, 바꾸는 것은 사람만 한다.
#
# spec 파일 위치(기본, config verification.spec_globs 로 바꿀 수 있다; target_dir 기준):
#   backend : **/src/test/java/**/spec/<slice 패키지명>/**    (예: …/spec/loan/LoanSpecTest.java)
#   frontend: **/__spec__/<slice>/**
# 의존성: pyyaml (config 읽기)

import argparse
import datetime
import glob
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (atomic_write_text, config, safe_relpath, file_lock, fix_console_encoding, load_yaml,  # noqa: E402
                     target_dir, workspace)

fix_console_encoding()

KST = datetime.timezone(datetime.timedelta(hours=9), name="KST")
DEFAULT_GLOBS = ["**/src/test/java/**/spec/{pkg}/**/*", "**/src/test/resources/spec/{pkg}/**/*",
                 "**/__spec__/{slice}/**/*"]
RR_ID_RE = re.compile(r"^RR-\d{4,}$")
# 구현 전 spec 의 실패를 면제받을 수 있는 RR 상태. 닫힌(done·rejected) RR 의 spec 은 통과해야 한다.
RR_PENDING_STATUSES = ("open", "in_progress")
# 단순명(@Test)과 완전 한정명(@org.junit.jupiter.api.Test) 모두
JAVA_TEST_RE = re.compile(r"@(?:[\w$]+\.)*(?:Test|ParameterizedTest|RepeatedTest|TestFactory|TestTemplate)\b")
# TS/JS 테스트 수는 정규식이 아니라 토큰 스캐너로 센다(count_ts_tests).
# 실측: 종전 정규식(it.each\s*\([^)]*\))은 each 테이블 문자열 안의 ')' 에서 멈춰 그 it.each 를 세지 않았다(31건을 30건으로).
# 세는 꼴: it("…") · test("…") · it.each(…)("…") · test.each(…)("…") · it.each`…`("…") · it.each<T>(…)("…")
#   - 첫 인자가 문자열·템플릿 리터럴일 때만 센다. each 는 행 수와 무관하게 1건(실행 수의 하한).
#   - describe·describe.each 는 묶음이라 세지 않고, 안의 it/test 를 센다. it.skip·it.only·it.todo 등 수식어 꼴은 종전대로 세지 않는다.
#   - 문자열·템플릿·주석·정규식 리터럴 안의 it( 는 세지 않는다.
_TS_WS_RE = re.compile(r"\s+")
_TS_ID_RE = re.compile(r"[$\w]+")
_TS_QUOTE_RE = {q: re.compile(q + r"(?:[^" + q + r"\\\n]|\\[\s\S])*" + q) for q in ("'", '"')}
_TS_REGEX_RE = re.compile(r"/(?![*/])(?:[^/\\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[A-Za-z]*")
_TS_TPL_CHUNK_RE = re.compile(r"[^`\\$]+")
# 이 낱말 뒤의 '/' 는 나눗셈이 아니라 정규식 리터럴의 시작이다
_TS_REGEX_AFTER_WORD = {"return", "typeof", "instanceof", "in", "of", "new", "delete", "void", "throw",
                        "case", "do", "else", "yield", "await"}


def _ts_regex_allowed(toks):
    if not toks:
        return True
    kind, val = toks[-1][:2]
    if kind == "id":
        return val in _TS_REGEX_AFTER_WORD
    if kind in ("num", "str", "tpl", "re"):
        return False
    return val not in (")", "]")


def _ts_scan_template(text, i):
    """여는 ` 바로 뒤 i 부터 닫는 ` 뒤 위치까지. ${…} 안은 코드로 건너뛴다."""
    n = len(text)
    while i < n:
        m = _TS_TPL_CHUNK_RE.match(text, i)
        if m:
            i = m.end()
            continue
        c = text[i]
        if c == "\\":
            i += 2
        elif c == "`":
            return i + 1
        elif text.startswith("${", i):
            i = _ts_scan_code(text, i + 2, [], in_tpl_expr=True)
        else:
            i += 1
    return n


def _ts_scan_code(text, i, toks, in_tpl_expr=False):
    """코드를 토큰 (종류, 값, 위치) 으로 toks 에 쌓는다. in_tpl_expr 면 짝 맞는 '}' 뒤 위치를 돌려준다.

    한 줄 문자열·정규식이 줄끝까지 닫히지 않으면(예: tsx 의 JSX 글자 Don't) 리터럴이 아니라 기호 한 글자로 보고 넘어간다 -
    잘못 읽어도 피해가 그 줄에서 끝난다.
    """
    n = len(text)
    depth = 0
    while i < n:
        m = _TS_WS_RE.match(text, i)
        if m:
            i = m.end()
            continue
        c = text[i]
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c in ("'", '"'):
            m = _TS_QUOTE_RE[c].match(text, i)
            if m:
                toks.append(("str", c, i))
                i = m.end()
            else:
                toks.append(("p", c, i))
                i += 1
            continue
        if c == "`":
            toks.append(("tpl", "`", i))
            i = _ts_scan_template(text, i + 1)
            continue
        if c == "/":
            m = _TS_REGEX_RE.match(text, i) if _ts_regex_allowed(toks) else None
            if m:
                toks.append(("re", "/", i))
                i = m.end()
            else:
                toks.append(("p", "/", i))
                i += 1
            continue
        m = _TS_ID_RE.match(text, i)
        if m:
            toks.append(("num" if c.isdigit() else "id", m.group(), i))
            i = m.end()
            continue
        if text.startswith("=>", i) or (text.startswith("?.", i) and not text[i + 2:i + 3].isdigit()):
            toks.append(("p", text[i:i + 2], i))
            i += 2
            continue
        if in_tpl_expr:
            if c == "{":
                depth += 1
            elif c == "}":
                if depth == 0:
                    return i + 1
                depth -= 1
        toks.append(("p", c, i))
        i += 1
    return n


def _ts_skip_group(toks, j, open_, close):
    """toks[j] 가 open_ 일 때 짝 맞는 close 뒤 위치. 짝이 없으면 None."""
    depth = 0
    for k in range(j, len(toks)):
        if toks[k][:2] == ("p", open_):
            depth += 1
        elif toks[k][:2] == ("p", close):
            depth -= 1
            if depth == 0:
                return k + 1
    return None


def ts_test_positions(text):
    """TS/JS spec 본문에서 세는 it/test 호출의 글자 위치 목록 (each 는 1건). 위 '세는 꼴' 참고."""
    toks = []
    _ts_scan_code(text, 0, toks)
    kv = [t[:2] for t in toks]
    n = len(kv)
    out = []
    for k, (kind, val) in enumerate(kv):
        if kind != "id" or val not in ("it", "test"):
            continue
        if k and kv[k - 1] in (("p", "."), ("p", "?.")):
            continue  # regex.test( · obj.it( 같은 멤버 호출
        j = k + 1
        if kv[j:j + 2] == [("p", "."), ("id", "each")]:
            j += 2
            if j < n and kv[j] == ("p", "<"):
                j = _ts_skip_group(toks, j, "<", ">")
            if j is None or j >= n:
                continue
            if kv[j] == ("p", "("):
                j = _ts_skip_group(toks, j, "(", ")")
            elif kv[j][0] == "tpl":
                j += 1
            else:
                continue
            if j is None:
                continue
        if j + 1 < n and kv[j] == ("p", "(") and kv[j + 1][0] in ("str", "tpl"):
            out.append(toks[k][2])
    return out


def count_ts_tests(text):
    """TS/JS spec 본문의 테스트 수 - 잠금 매니페스트 tests·test_count 와 gate spec-lock 하한에 쓴다."""
    return len(ts_test_positions(text))


def now():
    return datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M")


def spec_dir():
    return os.path.join(workspace(), "specs")


def manifest_path(slice_id):
    return os.path.join(spec_dir(), f"{slice_id}.lock.json")


def rel(p, base):
    return safe_relpath(p, base)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_eol_variants(path):
    """줄끝만 다른 같은 내용의 해시들 - 원본·LF 로 맞춘 것·CRLF 로 맞춘 것.

    실측: 같은 커밋을 .gitattributes eol=lf 로 꺼낸 검증 작업 트리에서 CRLF 로 잠근 파일이 '수정됨' 으로 나왔다.
    내용은 같고 줄끝만 다른 경우는 잠금 위반이 아니다.
    """
    with open(path, "rb") as f:
        raw = f.read()
    lf = raw.replace(b"\r\n", b"\n")
    crlf = lf.replace(b"\n", b"\r\n")
    return {hashlib.sha256(b).hexdigest() for b in (raw, lf, crlf)}


def count_tests(path):
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return 0
    if path.endswith(".java") or path.endswith(".kt"):
        return len(JAVA_TEST_RE.findall(text))
    if re.search(r"\.(test|spec)\.[jt]sx?$", path) or "__spec__" in path.replace(os.sep, "/"):
        return count_ts_tests(text)
    return 0


def slice_globs(slice_id):
    pkg = slice_id.replace("-", "")
    globs = (config().get("verification") or {}).get("spec_globs") or DEFAULT_GLOBS
    return [g.format(slice=slice_id, pkg=pkg) for g in globs]


def discover(td, slice_id):
    out = set()
    for g in slice_globs(slice_id):
        for p in glob.glob(os.path.join(td, g), recursive=True):
            if os.path.isfile(p) and "/node_modules/" not in p.replace(os.sep, "/"):
                out.add(os.path.normpath(p))
    return sorted(out)


def load_manifest(slice_id):
    p = manifest_path(slice_id)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def all_manifests():
    out = {}
    for p in sorted(glob.glob(os.path.join(spec_dir(), "*.lock.json"))):
        try:
            with open(p, encoding="utf-8") as f:
                m = json.load(f)
            out[m["slice"]] = m
        except (OSError, ValueError, KeyError):
            continue
    return out


def locked_slice_of(path, td=None):
    """path(절대·상대)가 잠긴 spec 파일이면 그 slice id."""
    td = td or target_dir()
    if not td:
        return None
    ap = os.path.abspath(path if os.path.isabs(path) else os.path.join(td, path))
    try:
        r = rel(ap, td)
    except ValueError:
        return None
    for sl, m in all_manifests().items():
        if r in (m.get("files") or {}):
            return sl
    return None


def rr_record(rr_id):
    """요구서(refactor-requests/<id>.yaml)의 status·slice. 파일이 없거나 읽지 못하면 None(면제 쪽으로 기울지 않게)."""
    p = os.path.join(workspace(), "refactor-requests", f"{rr_id}.yaml")
    if not os.path.isfile(p):
        return None
    try:
        d = load_yaml(p) or {}
    except Exception:  # noqa: BLE001 - 읽지 못한 요구서는 없는 것으로 본다
        return None
    return {"status": str(d.get("status") or "").strip(), "slice": str(d.get("slice") or "").strip()}


def rr_tag_check(rr_id, slice_id):
    """spec 파일에 RR 대응을 적어도 되는가 -> (막는 사유 또는 None, 알릴 말 또는 None)."""
    if not RR_ID_RE.match(rr_id or ""):
        return f"RR 번호 형식이 아니다: {rr_id} (예: RR-0001)", None
    rec = rr_record(rr_id)
    if rec is None:
        return f"{rr_id} 요구서 파일이 없다 (refactor-requests/{rr_id}.yaml)", None
    if rec["status"] not in RR_PENDING_STATUSES:
        return (f"{rr_id} 는 {rec['status'] or '상태 없음'} 이다 - 열린(open·in_progress) RR 의 구현 전 spec 에만 "
                "대응을 적는다"), None
    if rec["slice"] and rec["slice"] != slice_id:
        # 한 RR 이 공통 잠금과 업무 잠금에 spec 을 함께 두는 경우가 있어 막지는 않는다
        return None, f"주의: {rr_id} 의 slice({rec['slice']}) 가 잠금 slice({slice_id}) 와 다르다"
    return None, None


def case_files(m, classname):
    """JUnit testcase 의 classname 이 가리키는 이 매니페스트의 잠긴 spec 파일(상대 경로) 목록.

    Java·Kotlin 은 완전 한정 이름(패키지.클래스, 중첩 클래스는 $ 앞)을 경로로 바꿔 파일 끝과 맞춘다.
    vitest·Playwright 는 classname 이 파일 경로다. 패키지 없는 단순 이름은 여러 파일과 맞을 수 있다 - 부르는 쪽이 가르지 않는다.
    """
    norm = (classname or "").strip().replace("\\", "/")
    if not norm:
        return []
    files = list((m.get("files") or {}))
    if "/" in norm or re.search(r"\.(?:[cm]?[jt]sx?|vue)$", norm):
        suf = norm[2:] if norm.startswith("./") else norm
        return sorted(r for r in files if r == suf or r.endswith("/" + suf))
    stem = norm.split("$", 1)[0].replace(".", "/")
    return sorted(r for r in files for ext in (".java", ".kt") if r == stem + ext or r.endswith("/" + stem + ext))


def verify(slice_id, td):
    """[(문제 종류, 파일, 설명)] — 빈 목록이면 잠금 그대로."""
    m = load_manifest(slice_id)
    if not m:
        return [("no-lock", "", f"{slice_id} 의 잠금 매니페스트가 없다")]
    out = []
    for r, h in sorted((m.get("files") or {}).items()):
        p = os.path.join(td, r)
        if not os.path.exists(p):
            out.append(("deleted", r, "잠긴 spec 파일이 삭제됐다"))
        elif h not in sha256_eol_variants(p):
            out.append(("modified", r, "잠긴 spec 파일이 수정됐다"))
    return out


def latest_history(slice_id):
    """해제 이력 중 가장 최근 매니페스트. 없으면 None."""
    hist_dir = os.path.join(spec_dir(), "history")
    if not os.path.isdir(hist_dir):
        return None
    names = sorted(n for n in os.listdir(hist_dir)
                   if n.startswith(slice_id + ".") and n.endswith(".json")
                   and n[len(slice_id) + 1:-5].isdigit())
    if not names:
        return None
    with open(os.path.join(hist_dir, names[-1]), encoding="utf-8") as f:
        return json.load(f)


def cmd_lock(args):
    td = args.target or target_dir()
    if not td or not os.path.isdir(td):
        sys.exit(f"[spec_lock] target_dir 이 없다: {td}")
    rr_note = None
    if args.rr:
        # 자동 수집·--previous 는 같은 폴더에서 다른 RR 이 쓰는 중인 spec 까지 잡아 대응을 잘못 적을 수 있다 - 파일을 이름으로 준다
        if args.previous:
            sys.exit("[spec_lock] --previous 는 직전 잠금의 RR 대응을 그대로 잇는다 - --rr 와 함께 쓰지 않는다")
        if not args.files:
            sys.exit("[spec_lock] --rr 는 --files 와 함께 쓴다 (그 RR 의 spec 파일만 이름으로 준다)")
        err, rr_note = rr_tag_check(args.rr, args.slice)
        if err:
            sys.exit(f"[spec_lock] {err}")
    if args.previous:
        # 해제 뒤 재잠금을 직전 잠금의 파일로만 한다 - 같은 폴더에서 다른 RR 이 쓰는 중인 spec 이 자동 수집으로 섞이지 않게
        # (실측: 한 RR 의 spec 보정 뒤 재잠금하려니 같은 slice 의 다른 RR spec 작성자가 만드는 중인 파일 3개가 잡혔다)
        if args.files:
            sys.exit("[spec_lock] --previous 와 --files 는 함께 쓰지 않는다")
        if load_manifest(args.slice) is not None:
            sys.exit(f"[spec_lock] {args.slice} 는 이미 잠겨 있다 - --previous 는 해제 뒤 재잠금에만 쓴다")
        prev_files = sorted(((latest_history(args.slice) or {}).get("files") or {}))
        if not prev_files:
            sys.exit(f"[spec_lock] {args.slice} 의 해제 이력이 없다 - --previous 를 쓸 수 없다")
        # 개정에서 지운 파일은 --allow-drop 일 때만 빼고 잠근다(없으면 아래 '빠진다' 검사가 막는다)
        # (실측: 새 목업 개정으로 spec 파일 하나를 지운 뒤 --previous --allow-drop 이 없는 파일을 열다 멈췄다)
        gone = [r for r in prev_files if not os.path.isfile(os.path.join(td, r))]
        if gone:
            if not args.allow_drop:
                sys.exit(f"[spec_lock] 직전 잠금의 파일 {len(gone)}개가 없다 - 의도한 삭제면 --allow-drop 을 붙인다: "
                         + ", ".join(gone[:5]) + (" ..." if len(gone) > 5 else ""))
            print(f"[spec_lock] 직전 잠금에서 없어진 파일 {len(gone)}개는 빼고 잠근다(--allow-drop): " + ", ".join(gone[:5]))
            prev_files = [r for r in prev_files if r not in gone]
        args.files = prev_files
    files = [os.path.abspath(f if os.path.isabs(f) else os.path.join(td, f)) for f in args.files] if args.files \
        else discover(td, args.slice)
    if not args.files:
        # 자동 수집은 폴더 이름(__spec__/<slice>)으로 잡으므로, 다른 잠금(예: <slice>-cr0065)에 이미 든 파일까지 잡는다.
        # 그 파일은 그 잠금의 것이라 빼고 알린다. 정말 옮기려면 --files 로 명시한다.
        others = {r for sl, m in all_manifests().items() if sl != args.slice for r in (m.get("files") or {})}
        owned = [f for f in files if rel(f, td) in others]
        if owned:
            print(f"[spec_lock] 다른 잠금에 이미 든 파일 {len(owned)}개는 뺐다(옮기려면 --files): "
                  + ", ".join(rel(f, td) for f in owned[:5]) + (" ..." if len(owned) > 5 else ""))
            files = [f for f in files if f not in owned]
        # 해제 뒤 재잠금은 직전 잠금에 --files 로 넣었던 파일(자동 수집 위치 밖, 예: tests/e2e/...)도 다시 잡는다
        # (실측: common 재잠금이 직전 잠금의 e2e spec 1개를 자동 수집하지 못해 '빠진다' 로 막혔다)
        if load_manifest(args.slice) is None:
            prev_files = (latest_history(args.slice) or {}).get("files") or {}
            have = {rel(f, td) for f in files}
            for r in sorted(prev_files):
                p = os.path.join(td, r)
                if r not in have and os.path.isfile(p):
                    files.append(os.path.abspath(p))
            # 직전 잠금에 없던 파일이 새로 잡히면 알린다 - 이번 RR 의 새 spec 인지, 다른 RR 이 쓰는 중인 파일인지 가른다
            fresh_new = sorted(rel(f, td) for f in files if rel(f, td) not in prev_files) if prev_files else []
            if fresh_new:
                print(f"[spec_lock] 직전 잠금에 없던 파일 {len(fresh_new)}개가 새로 잡혔다(다른 RR 이 작성 중인 spec 이면 "
                      "--previous 로 직전 파일만 잠근다): " + ", ".join(fresh_new[:5]) + (" ..." if len(fresh_new) > 5 else ""))
    if not files:
        sys.exit(f"[spec_lock] {args.slice} 의 spec 파일을 찾지 못했다. 위치: {', '.join(slice_globs(args.slice))}")
    os.makedirs(spec_dir(), exist_ok=True)
    path = manifest_path(args.slice)
    with file_lock(path):
        m = load_manifest(args.slice)
        fresh = m is None
        m = m or {"slice": args.slice, "files": {}, "tests": {}, "rr": {}, "history": []}
        rr_map = m.setdefault("rr", {})
        prev = latest_history(args.slice) if fresh else None
        # 해제 뒤 재잠금은 직전 잠금의 RR 대응을 경로 기준으로 잇는다 - 해제가 대응을 지우거나 바꾸는 길이 되지 않게
        carried = dict(((prev or {}).get("rr") or {})) if fresh else {}
        added, changed, retag = [], [], []
        for f in files:
            r = rel(f, td)
            h = sha256(f)
            if r in m["files"]:
                # verify 와 같은 기준 - 줄바꿈(CRLF/LF)만 다른 것은 같은 파일이다
                # (실측: 같은 커밋을 다른 작업 트리로 꺼내자 autocrlf 차이로 잠긴 파일 11개가 '바뀌었다' 로 막혔다)
                if m["files"][r] not in sha256_eol_variants(f):
                    changed.append(r)
                if args.rr and rr_map.get(r) != args.rr:
                    retag.append(f"{r} (지금 {rr_map.get(r) or '대응 없음'})")
                continue
            if args.rr and carried.get(r) and carried[r] != args.rr:
                retag.append(f"{r} (직전 잠금 {carried[r]})")
                continue
            m["files"][r] = h
            m["tests"][r] = count_tests(f)
            if args.rr:
                rr_map[r] = args.rr
            elif carried.get(r):
                rr_map[r] = carried[r]
            added.append(r)
        if changed:
            sys.exit("[spec_lock] 이미 잠긴 파일이 바뀌었다 — 잠금은 추가만 가능하다. 사람이 unlock 후 다시 잠근다:\n  "
                     + "\n  ".join(changed))
        if retag:
            # RR 대응을 바꾸면 다른 RR 의 실패로 면제받는 길이 된다 - 잠금처럼 사람만 바꾼다
            sys.exit("[spec_lock] 이미 잠긴(또는 직전에 잠겼던) 파일의 RR 대응은 lock 으로 바꾸지 않는다. "
                     "대응이 비어 있으면 사람이 tag-rr 로 적고, 다르면 사람이 tag-rr --replace 로 바꾼다:\n  "
                     + "\n  ".join(retag))
        # 해제 뒤 재잠금이 직전 잠금의 파일을 빠뜨리면 막는다
        # (실측: 다른 작업 트리를 --target 으로 재잠금하자 그 트리에 없는 잠긴 spec 1개가 소리 없이 잠금에서 빠졌다)
        dropped = sorted(set((prev or {}).get("files") or {}) - set(m["files"])) if prev else []
        if dropped and not args.allow_drop:
            sys.exit("[spec_lock] 직전 잠금에 있던 파일이 이번 잠금에서 빠진다 - 그 파일이 있는 작업 트리를 --target 으로 주거나, "
                     "의도한 삭제면 --allow-drop 을 준다:\n  " + "\n  ".join(dropped))
        m["test_count"] = sum(m["tests"].values())
        m["locked_at"] = m.get("locked_at") or now()
        m["updated_at"] = now()
        m["locked_by"] = args.by or m.get("locked_by") or "orchestrator"
        # 병렬 작업 트리에서는 잠근 트리가 기본 target_dir 과 다를 수 있다 - verify 가 다른 트리와 비교하는 것을 알린다
        m["locked_target"] = os.path.abspath(td)
        if args.rr and added:
            m.setdefault("history", []).append({"at": now(), "by": m["locked_by"], "event": "lock-rr",
                                                "rr": args.rr, "files": sorted(added)})
        atomic_write_text(path, json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    if rr_note:
        print(f"[spec_lock] {rr_note}")
    tail = f" · {args.rr} 대응 {len(added)}개" if args.rr else ""
    print(f"{args.slice}: 잠금 {len(m['files'])}개 파일 (신규 {len(added)}) · 테스트 {m['test_count']}건{tail} → {path}")
    return 0


def _expand_locked(td, items):
    """--files 의 경로·glob(target 기준)을 target 상대 경로로 푼다. glob 이 아무것도 못 잡으면 그 패턴을 그대로 둔다."""
    out = []
    for it in items or []:
        p = it if os.path.isabs(it) else os.path.join(td, it)
        if any(ch in it for ch in "*?["):
            hits = sorted(os.path.normpath(x) for x in glob.glob(p, recursive=True) if os.path.isfile(x))
            if hits:
                out.extend(rel(x, td) for x in hits)
            else:
                out.append(it)
        else:
            out.append(rel(os.path.abspath(p), td))
    return sorted(dict.fromkeys(out))


def cmd_tag_rr(args):
    """잠긴 spec 파일에 RR 대응을 나중에 적는다 - 사람만(훅이 에이전트 실행을 막는다).

    대응 없이 잠긴 파일(이 기능 전 잠금, --rr 를 빠뜨린 잠금)을 채울 때 쓴다. 이미 다른 RR 에 대응된 파일은 --replace 로만 바꾼다.
    잠근 뒤 바뀐 파일·잠기지 않은 파일은 막는다 - 대응은 잠긴 그 내용에 대한 기록이다.
    """
    td = args.target or target_dir()
    if not td or not os.path.isdir(td):
        sys.exit(f"[spec_lock] target_dir 이 없다: {td}")
    err, note = rr_tag_check(args.rr, args.slice)
    if err:
        sys.exit(f"[spec_lock] {err}")
    path = manifest_path(args.slice)
    with file_lock(path):
        m = load_manifest(args.slice)
        if not m:
            sys.exit(f"[spec_lock] {args.slice} 는 잠겨 있지 않다")
        rr_map = m.setdefault("rr", {})
        rels = _expand_locked(td, args.files)
        problems = []
        for r in rels:
            p = os.path.join(td, r)
            if r not in (m.get("files") or {}):
                problems.append(f"{r}: 이 잠금에 든 파일이 아니다")
            elif not os.path.isfile(p):
                problems.append(f"{r}: 작업 트리에 없다 (--target 확인)")
            elif m["files"][r] not in sha256_eol_variants(p):
                problems.append(f"{r}: 잠근 뒤 바뀌었다")
            elif rr_map.get(r) and rr_map[r] != args.rr and not args.replace:
                problems.append(f"{r}: 이미 {rr_map[r]} 에 대응돼 있다 (바꾸려면 --replace)")
        if not rels:
            problems.append("대상 파일이 없다")
        if problems:
            sys.exit("[spec_lock] RR 대응을 적지 않았다:\n  " + "\n  ".join(problems))
        replaced = {r: rr_map[r] for r in rels if rr_map.get(r) and rr_map[r] != args.rr}
        changed = [r for r in rels if rr_map.get(r) != args.rr]
        for r in changed:
            rr_map[r] = args.rr
        if changed:
            ev = {"at": now(), "by": args.by, "event": "tag-rr", "rr": args.rr, "files": changed, "reason": args.reason}
            if replaced:
                ev["replaced"] = replaced
            m.setdefault("history", []).append(ev)
            m["updated_at"] = now()
            atomic_write_text(path, json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    if note:
        print(f"[spec_lock] {note}")
    print(f"{args.slice}: {args.rr} 대응 {len(changed)}개 파일 적음 (그대로 {len(rels) - len(changed)}개, "
          f"바꿈 {len(replaced)}개) ({args.by}: {args.reason})")
    return 0


def cmd_verify(args):
    td = args.target or target_dir()
    targets = [args.slice] if args.slice else sorted(all_manifests())
    bad = 0
    for sl in targets:
        probs = verify(sl, td)
        for kind, r, msg in probs:
            print(f"- [{sl}] {kind} {r}: {msg}")
        lt = (load_manifest(sl) or {}).get("locked_target")
        if probs and not args.target and lt and os.path.normcase(os.path.abspath(lt)) != os.path.normcase(os.path.abspath(td)):
            print(f"  주의: [{sl}] 는 다른 작업 트리({lt})에서 잠갔다 - 그 트리를 보려면 --target 을 준다 (지금 비교: {td})")
        bad += len(probs)
        if not probs:
            print(f"[{sl}] 잠금 그대로")
    return 1 if bad else 0


def cmd_list(args):
    ms = all_manifests()
    if not ms:
        print("잠긴 spec 없음")
    for sl, m in ms.items():
        rrs = {}
        for v in (m.get("rr") or {}).values():
            rrs[v] = rrs.get(v, 0) + 1
        tail = (" · RR 대응 " + " ".join(f"{k}:{n}" for k, n in sorted(rrs.items()))) if rrs else ""
        print(f"{sl:<20} 파일 {len(m.get('files') or {}):>3} · 테스트 {m.get('test_count', 0):>4} · 잠금 {m.get('locked_at')} ({m.get('locked_by')}){tail}")
    return 0


def cmd_unlock(args):
    path = manifest_path(args.slice)
    with file_lock(path):
        m = load_manifest(args.slice)
        if not m:
            sys.exit(f"[spec_lock] {args.slice} 는 잠겨 있지 않다")
        hist_dir = os.path.join(spec_dir(), "history")
        os.makedirs(hist_dir, exist_ok=True)
        m["unlocked_at"], m["unlocked_by"], m["unlock_reason"] = now(), args.by, args.reason
        stamp = datetime.datetime.now(KST).strftime("%y%m%d%H%M%S")
        atomic_write_text(os.path.join(hist_dir, f"{args.slice}.{stamp}.json"),
                          json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        os.remove(path)
    print(f"{args.slice}: 잠금 해제 ({args.by}: {args.reason}) — 수정 후 다시 lock 한다")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="기대 동작 테스트(spec) 잠금")
    ap.add_argument("--target", help="target_dir (기본: config)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("lock")
    p.add_argument("--slice", required=True)
    p.add_argument("--files", nargs="*")
    p.add_argument("--by")
    p.add_argument("--allow-drop", action="store_true",
                   help="해제 직전 잠금에 있던 파일을 이번 잠금에서 빼는 것을 허용(의도한 삭제일 때만)")
    p.add_argument("--previous", action="store_true",
                   help="해제 뒤 재잠금을 직전 잠금의 파일로만 한다(같은 slice 에서 다른 RR 이 쓰는 중인 spec 을 섞지 않을 때)")
    p.add_argument("--rr", help="이 spec 이 반영하는 RR(open·in_progress). --files 로 준 새 파일마다 대응을 적는다")
    p.set_defaults(fn=cmd_lock)
    p = sub.add_parser("verify")
    p.add_argument("--slice")
    p.set_defaults(fn=cmd_verify)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    p = sub.add_parser("unlock")
    p.add_argument("--slice", required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--reason", required=True)
    p.set_defaults(fn=cmd_unlock)
    p = sub.add_parser("tag-rr", help="사람만: 잠긴 spec 파일에 RR 대응을 나중에 적는다")
    p.add_argument("--slice", required=True)
    p.add_argument("--rr", required=True)
    p.add_argument("--files", nargs="+", required=True, help="target 기준 경로 또는 glob")
    p.add_argument("--by", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--replace", action="store_true", help="이미 다른 RR 에 대응된 파일도 바꾼다")
    p.set_defaults(fn=cmd_tag_rr)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
