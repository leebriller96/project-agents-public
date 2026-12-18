#!/usr/bin/env python3
# gate.py — 단계 레포트의 게이트 메타(pa-meta 블록)를 기계적으로 검증한다.
#
# 목적: "빌드·테스트 통과", "확인 필요 있음" 같은 문장을 사람이 읽고 믿는 대신
#       (1) 실행 증거(명령·종료코드·테스트 개수)가 실제로 있는지
#       (2) target_dir 의 git 실측(HEAD/브랜치/dirty/변경파일)이 레포트 기재와 같은지
#       (3) slice 의 traits 가 요구하는 검증 축이 닫히거나 예약됐는지
#       (4) 요구사항 ID 가 테스트까지 이어지는지
#       (5) 미해결 항목(open item)이 RR 이나 승인 없이 조용히 사라지지 않는지
#       (6) 레포트에 자격증명·개인정보가 섞이지 않았는지
#       (7) 바뀐 소스가 상품화 품질 규칙(Javadoc·로깅·traceId·Mapper 주석·이모지 금지)을 지키는지 (tools/quality.py)
#       (8) 테스트 개수·실패 수가 실제 결과 파일(JUnit XML)과 같은지 (gates[].results)
#       (9) 레포트에 이모지가 없는지
#       (12) 브라우저 화면 기준 이미지가 모두 승인됐고 픽셀 비교 실패가 없는지 (tools/visual.py)
#       (11) 잠긴 기대 동작 테스트(spec)가 그대로이고 전부 실행·통과했는지 (tools/spec_lock.py)
#       (10) 공통 계약 준수 — 업무 slice 의 공통 복제·공통 영역 침범, common-port 의 계약 이행 (tools/common_contract.py)
#       (14) 착수 보류(hold) slice 의 완료 기록, slice 의 모듈(module) 경로 밖 변경 (config project.module_paths)
#       (15) 판단으로 정한 것(대체 매핑·'불필요' 판정·의미 차이 수용·범위 제외·지시와 다른 결정)이 판단 기록(JD)으로 남고,
#            검증 단계(5·7)가 영향 slice 마다 다시 확인했는지 (tools/judgment.py, pipeline-core §21)
#       (16) 외부 데이터소스 테이블을 우리 DB 에 CREATE(TABLE·VIEW·SYNONYM) 하지 않았는지, 데이터소스 지도가 규격대로인지
#            (tools/datasources.py, knowledge/DATASOURCES.yaml, pipeline-core §22)
#       (17) 4단계 화면 주소가 slices.yaml routes(0단계 주소 규칙으로 1단계가 정한 것)와 같고, 메뉴 시드 menu_uri 도 같은지
#            (routes-match, pipeline-core §25)
#       (13) 큰 slice 의 unit 분할 — unit 은 배정된 AS-IS 를 빠짐없이 다뤘는지, slice 완료는 모든 unit 완료·흐름 테스트·
#            AS-IS 전수 대조를 거쳤는지 (tools/slice_units.py)
#       를 도구가 대조한다.
#
# 사용법:
#   python tools/gate.py check --report workspace/<p>/reports/2609221130_stage2_notice_....md
#   python tools/gate.py check --stage 2 --slice notice          # 최신 레포트 자동 탐색
#   python tools/gate.py check --stage 5 --slice notice --format json
#   python tools/gate.py check --stage 2 --slice claim --unit intake   # unit 레포트 (큰 slice 를 나눈 경우)
#   python tools/gate.py template --stage 2 --slice notice        # 메타 블록 골격 출력
#   python tools/gate.py plan [--to 5] [--max 4]                  # /run 진행 계획(웨이브·축·멈춤 조건)
#   python tools/gate.py trace [--slice notice] [--strict]        # 요구사항 → 계약 → 테스트 추적 대조
#   python tools/gate.py secrets <파일|디렉토리> ...              # 비밀정보 스캔만
#   python tools/gate.py oi new --stage 2 --slice notice --kind unverified --severity high \
#          --summary "..." --evidence "파일:라인" --target 5
#   python tools/gate.py oi import --report <레포트> --write     # pa-meta 의 open_items 일괄 채번
#   python tools/gate.py oi list [--status open] [--slice notice]
#   python tools/gate.py oi set OI-0003 converted --rr RR-0041 [--note "..."]
#   python tools/gate.py oi set OI-0004 accepted --approved-by 사용자 --expiry 2026-10-31 --note "..."
#   python tools/gate.py oi set OI-0004 open --target 2 --note "..."        # 닫을 단계 재예약
#   python tools/gate.py oi set OI-0005 resolved --jd JD-0002              # decision 해소는 판단 기록과 연결
#
# 종료 코드: 0 통과(WARN 포함) · 1 차단(FAIL) · 2 입력/실행 오류
# 의존성: pyyaml

import argparse
import datetime
import glob
import itertools
import json
import os
import re
import subprocess
import sys

from _common import (ROOT, config, dump_yaml, file_lock, fix_console_encoding, load_yaml, numbering_start,
                     safe_relpath, target_dir, workspace)
import judgment

# Windows 콘솔(cp949)에서도 한글이 깨지지 않도록 출력 인코딩을 고정한다
fix_console_encoding()

KST = datetime.timezone(datetime.timedelta(hours=9), name="KST")

META_START = "<!-- pa-meta:start"
META_END = "pa-meta:end -->"

RESULTS = ("done", "done_with_gaps", "blocked", "failed")
OI_KINDS = ("evidence_gap", "contradiction", "decision", "unverified", "risk", "deferred")

# 검증 축 — "앞 단계가 보지 못하는 축" 에서만 새 결함이 나온다는 실측(채점표 7건)에서 나온 분류
AXES = ("unit", "module", "real-db", "real-server", "browser", "concurrency", "security-static")
# 모든 slice 가 공통으로 요구하는 축. module 이상은 slice 특성(traits)이 요구할 때만 본다 —
# 기본 요구를 넓히면 axis 를 적지 않은 기존 관행이 곧바로 차단돼 도구가 무시당한다.
BASE_AXES = ("unit",)
# slice 특성(traits) → 반드시 닫아야 하는 축. config 의 verification.trait_axes 로 덮어쓸 수 있다.
TRAIT_AXES = {
    "file-upload": ["real-server"],       # 서블릿/파서 단계가 서비스보다 먼저 갈린다 (multipart NUL·413 실측)
    "transaction": ["real-db"],           # H2 로는 못 보는 방언·캐스트 (Timestamp·H2 override 실측)
    "batch": ["real-db"],
    "counter": ["concurrency"],           # 조회수·시퀀스 (REQUIRES_NEW 커넥션 2중 점유 실측)
    "concurrency-sensitive": ["concurrency"],
    "rich-text": ["browser"],             # jsdom 이 못 잡는 로드 크래시 (Tiptap 실측)
    "dom-heavy": ["browser"],
    "auth": ["real-server"],              # 필터·프록시 경로 (XFF 위조 실측)
    "proxy-header": ["real-server"],
    "external-io": ["real-server"],
    "external-db": ["real-server"],       # 외부 데이터소스 statement 는 로컬 DB 로 실행 검증이 안 된다 (pipeline-core §22)
    "sanitizer": ["security-static"],
}
# 각 축을 닫는 것이 자연스러운 단계 (안내용)
AXIS_STAGE = {"unit": 2, "module": 2, "real-db": 5, "real-server": 5,
              "browser": 4, "concurrency": 7, "security-static": 6}
# 포함 관계 — 바깥 축을 닫으면 안쪽 축도 닫힌 것으로 본다 (실 서버 테스트는 컨텍스트·로직을 이미 지난다)
AXIS_IMPLIES = {
    "module": ["unit"],
    "real-db": ["unit", "module"],
    "real-server": ["unit", "module"],
    "browser": ["unit"],
}


def expand_axes(axes):
    out = set()
    for a in axes:
        if not a:
            continue
        out.add(a)
        out.update(AXIS_IMPLIES.get(a, []))
    return out


def gate_axes(g):
    """gates[].axis 는 문자열 또는 배열."""
    a = g.get("axis")
    if isinstance(a, str):
        return [a]
    if isinstance(a, list):
        return [x for x in a if isinstance(x, str)]
    return []
SEVERITIES = ("blocker", "high", "medium", "low")
OI_STATUSES = ("open", "resolved", "converted", "accepted")
BLOCKING_SEV = ("blocker", "high")
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")

# 개발 단계(빌드·테스트 게이트가 완료 조건인 단계)
DEV_STAGES = (2, 3, 4)

# 자격증명·개인정보 패턴. 값이 플레이스홀더면 건너뛴다.
SECRET_PATTERNS = {
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{6,}\b"),
    "private-key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----"),
    "bearer": re.compile(r"(?i)authorization\s*[:=]\s*bearer\s+[A-Za-z0-9._~+/-]{12,}"),
    "password": re.compile(r"(?i)(?:password|passwd|pwd|secret|token|api[_-]?key)\s*[:=]\s*(\S+)"),
    "cookie": re.compile(r"(?i)(?:set-cookie|jsessionid|session(?:id|token))\s*[:=]\s*(\S+)"),
    "phone": re.compile(r"(?<!\d)01[016789][- ]?\d{3,4}[- ]?\d{4}(?!\d)"),
    "rrn": re.compile(r"(?<!\d)\d{6}[- ]\d{7}(?!\d)"),
}
# 플레이스홀더로 간주해 넘기는 값.
# 빈 컬렉션(`[]`·`{}`)·빈 문자열·YAML 빈 값(`-`)도 넣는다 — 값이 없으면 비밀값일 수 없다.
# 실측(2026-10-05): OpenAPI 의 보안 요구 선언 `csrfToken: []` 이 password 규칙에 걸렸다.
# 스키마 이름이 token·secret 으로 끝나는 것은 흔하다(csrfToken·accessToken·apiKey) — 오검출은 검출 실패보다 위험하다(§14-10).
PLACEHOLDER_RE = re.compile(
    r"^[\"'`]?(?:\*+|x{3,}|<[^>]*>|\{\{?[^}]*\}?\}|\$\{[^}]*\}|\[\s*\]|-|""|''|redacted|masked|dummy|sample|example|changeme|"
    r"password|secret|token|test|none|null|nil|생략|마스킹|비공개)[\"'`,.]?$",
    re.IGNORECASE,
)


def now_kst(full=True) -> str:
    n = datetime.datetime.now(KST)
    return n.strftime("%Y-%m-%d %H:%M") if full else n.strftime("%y%m%d%H%M")


WS = workspace()
REPORTS = os.path.join(WS, "reports")
OI_FILE = os.path.join(WS, "open-items.yaml")
RR_DIR = os.path.join(WS, "refactor-requests")
# 쓰기 훅(guard.py)은 기록하려는 새 state 를 임시 파일로 넘겨, 쓰기 전에 그 내용으로 판정하게 한다
STATE = os.environ.get("PA_STATE_FILE") or os.path.join(WS, "state.yaml")


# ---------------------------------------------------------------- 결과 형식

def finding(severity, field, message, action=""):
    return {"severity": severity, "field": field, "message": message, "action": action}


def result_of(hook, findings, evidence, skipped=False):
    blocking = any(f["severity"] in ("FAIL", "CRITICAL") for f in findings)
    # INFO 는 "이래서 통과했다" 를 남기는 설명이다 - 통과를 WARN 으로 깎지 않는다.
    # (WARN 이 설명으로 늘어나면 진짜 경고가 묻힌다)
    noteworthy = [f for f in findings if f["severity"] != "INFO"]
    if skipped:
        res = "SKIPPED"
    elif blocking:
        res = "FAIL"
    elif noteworthy:
        res = "WARN"
    else:
        res = "PASS"
    return {"hook": hook, "result": res, "findings": findings, "evidence": evidence}


def fail(field, message, action=""):
    return finding("FAIL", field, message, action)


def warn(field, message, action=""):
    return finding("WARN", field, message, action)


def info(field, message, action=""):
    """통과의 근거를 남긴다 - 검사 결과를 깎지 않는다(WARN 과 구분되는 이유는 result_of 주석 참고)."""
    return finding("INFO", field, message, action)


# ---------------------------------------------------------------- 메타 파싱

def extract_meta(path):
    """레포트에서 pa-meta 블록의 JSON 을 꺼낸다. (meta, error)"""
    if not os.path.exists(path):
        return None, f"레포트가 없다: {path}"
    with open(path, encoding="utf-8") as f:
        text = f.read()
    s, e = text.find(META_START), text.find(META_END)
    if s < 0 or e < 0 or e <= s:
        return None, "pa-meta 블록이 없다 (templates/report-meta.md 형식으로 레포트 끝에 넣는다)"
    block = text[s + len(META_START):e]
    l, r = block.find("{"), block.rfind("}")
    if l < 0 or r < l:
        return None, "pa-meta 블록에 JSON 객체가 없다"
    try:
        meta = json.loads(block[l:r + 1])
    except json.JSONDecodeError as ex:
        msg = f"pa-meta JSON 파싱 실패: {ex.msg} (line {ex.lineno})"
        if "escape" in ex.msg:
            # Windows 경로(C:\Users\...)를 그대로 적으면 \U 등이 잘못된 이스케이프가 된다(실측: 옛 레포트 하나가 게이트를 막음).
            near = block[l:r + 1][max(0, ex.pos - 30):ex.pos + 10].replace("\n", " ")
            msg += f" - 근처 '{near}'. 경로는 / 로 쓰거나 \\\\ 로 두 번 적는다"
        return None, msg
    if not isinstance(meta, dict):
        return None, "pa-meta 는 객체여야 한다"
    return meta, None


def find_report(stage, slice_id, unit=None):
    """최신 레포트 자동 탐색: yymmddhhmm_stage<N>_<slice|all>_*.md, unit 레포트는 yymmddhhmm_stage<N>_<slice>_unit-<unit>_*.md"""
    if not os.path.isdir(REPORTS):
        return None
    if unit:
        pat = f"*_stage{stage}_{slice_id}_unit-{unit}_*.md"
    else:
        pat = f"*_stage{stage}_{slice_id}_*.md" if slice_id else f"*_stage{stage}_*.md"
    hits = glob.glob(os.path.join(REPORTS, pat))
    if not unit:   # slice 레포트를 찾을 때 unit 레포트를 집지 않는다
        hits = [h for h in hits if "_unit-" not in os.path.basename(h)]
    return sorted(hits)[-1] if hits else None


# ---------------------------------------------------------------- 훅

def hook_report_meta(ctx):
    meta, err = ctx["meta"], ctx["meta_error"]
    ev = [ctx["report"]]
    if err:
        return result_of("report-meta", [fail("meta", err, "레포트 끝에 pa-meta 블록을 넣는다")], ev)
    f = []
    if meta.get("schema") != 1:
        f.append(fail("schema", "schema 는 1 이어야 한다"))
    for key in ("stage", "result", "agent"):
        if not meta.get(key) and meta.get(key) != 0:
            f.append(fail(key, f"{key} 가 비었다"))
    if meta.get("result") not in RESULTS:
        f.append(fail("result", f"result 는 {'|'.join(RESULTS)} 중 하나여야 한다 (현재: {meta.get('result')})"))
    try:
        stage = int(meta.get("stage"))
    except (TypeError, ValueError):
        stage = None
        f.append(fail("stage", "stage 는 정수여야 한다"))
    if stage is not None and ctx["stage"] is not None and stage != ctx["stage"]:
        f.append(fail("stage", f"레포트 메타의 stage({stage}) 가 검사 대상 stage({ctx['stage']}) 와 다르다"))
    if ctx["slice"] and meta.get("slice") and meta.get("slice") != ctx["slice"]:
        f.append(fail("slice", f"메타 slice({meta.get('slice')}) 가 검사 대상({ctx['slice']}) 과 다르다"))
    if ctx.get("unit") and meta.get("unit") != ctx["unit"]:
        f.append(fail("unit", f"메타 unit({meta.get('unit') or '-'}) 가 검사 대상({ctx['unit']}) 과 다르다"))
    if not meta.get("finished_at"):
        f.append(warn("finished_at", "종료 시각이 없다"))
    # deviations 는 **키 자체가 있어야** 한다(빈 배열이면 "벗어난 것이 없다" 는 선언이다).
    # 2026-09-26 실측: 산문에는 "지시와 다른 결정" 6건이 있었는데 pa-meta 에 이 칸이 없어
    # 인계 시점에 5건이 사라졌고 reviewer 가 판정할 수 없었다(EMP-13). §11 이 경고한 "산문에만 남은 것" 형태다.
    if isinstance(stage, int) and stage in DEV_STAGES and "deviations" not in meta:
        f.append(fail("deviations", "deviations 키가 없다 - 벗어난 것이 없으면 빈 배열로 선언한다",
                      "지시·규약과 다르게 한 결정을 전부 적는다(근거 포함). 산문에만 적으면 인계 시점에 사라진다"))
    return result_of("report-meta", f, ev)


def hook_gate_proof(ctx):
    """빌드·테스트 실행 증거 검사. '조용한 0건 매칭'(EXIT 0 · 0 tests)을 차단한다."""
    meta = ctx["meta"]
    ev = [ctx["report"]]
    if not meta:
        return result_of("gate-proof", [], ev, skipped=True)
    f = []
    stage = meta.get("stage")
    gates = meta.get("gates")
    if not isinstance(gates, list):
        return result_of("gate-proof", [fail("gates", "gates 배열이 없다")], ev)
    kinds = set()
    for i, g in enumerate(gates):
        fld = f"gates[{i}]"
        if not isinstance(g, dict):
            f.append(fail(fld, "게이트 항목은 객체여야 한다"))
            continue
        kind = g.get("kind")
        kinds.add(kind)
        if kind not in ("build", "test", "lint", "typecheck", "smoke", "scan", "other"):
            f.append(fail(f"{fld}.kind", f"알 수 없는 kind: {kind}"))
        if kind in ("test", "smoke", "scan"):
            axes = gate_axes(g)
            if g.get("axis") is None:
                f.append(warn(f"{fld}.axis", f"검증 축이 없다 ({'|'.join(AXES)})", "어느 축을 닫은 실행인지 적는다"))
            elif not axes:
                f.append(fail(f"{fld}.axis", "axis 는 문자열 또는 문자열 배열이어야 한다"))
            for a in axes:
                if a not in AXES:
                    f.append(fail(f"{fld}.axis", f"알 수 없는 axis: {a}"))
        if not str(g.get("command", "")).strip():
            f.append(fail(f"{fld}.command", "실행한 명령을 그대로 적는다"))
        if not isinstance(g.get("exit_code"), int):
            f.append(fail(f"{fld}.exit_code", "종료 코드(정수)를 적는다"))
        elif g["exit_code"] != 0 and meta.get("result") in ("done", "done_with_gaps"):
            f.append(fail(f"{fld}.exit_code",
                          f"종료 코드 {g['exit_code']} 인데 result={meta.get('result')} 다",
                          "게이트를 통과시키거나 result 를 blocked/failed 로 내린다"))
        if not g.get("executed_at"):
            f.append(warn(f"{fld}.executed_at", "실행 시각이 없다"))
        else:
            # 에이전트가 시각을 실측하지 않고 지어 적으면 미래 시각이 나온다 (실측: 기록 시점보다 30분 뒤)
            ts = parse_kst(g["executed_at"])
            if ts is not None and ts > datetime.datetime.now(KST).timestamp() + STALE_SLACK_SEC:
                f.append(fail(f"{fld}.executed_at", f"실행 시각 {g['executed_at']} 이 현재보다 미래다",
                              "python tools/kst_now.py --full 로 실측한 값을 적는다"))
        if kind in ("test", "smoke"):
            tc = g.get("test_count")
            if not isinstance(tc, int):
                f.append(fail(f"{fld}.test_count", "테스트 개수를 적는다 (집계 명령 근거 포함)"))
            elif tc <= 0:
                f.append(fail(f"{fld}.test_count",
                              "테스트가 0건인데 통과로 기록됐다 (필터가 아무것도 매칭하지 않은 경우)",
                              "필터 패턴을 고쳐 실제 실행 개수를 확인한다"))
            # 기준선(기존 실패 목록·기준선 결과 폴더)을 적은 회귀 게이트는 실패 수가 아니라 기준선 밖 실패로 판정한다 -
            # 그 대조는 test-evidence 가 결과 파일로 한다(실측: 이전 차수 기존 실패 때문에 회귀 게이트를 done 으로 못 적었다).
            if (isinstance(g.get("failures"), int) and g["failures"] > 0 and meta.get("result") == "done"
                    and not g.get("baseline")):
                f.append(fail(f"{fld}.failures", f"실패 {g['failures']}건인데 result=done 이다",
                              "기존 실패라면 baseline(기준선 목록 파일 또는 기준선 결과 폴더)을 적어 기준선 밖 실패 0 을 증명한다"))
    if isinstance(stage, int) and stage in DEV_STAGES and meta.get("result") in ("done", "done_with_gaps"):
        for need in ("build", "test"):
            if need not in kinds:
                f.append(fail("gates", f"{stage}단계 완료에는 {need} 게이트 기록이 필요하다"))
    # 9단계(납품 패키징): 패키지를 만든 실행(코드 불변 검증 포함)과 패키지 폴더 빌드가 있어야 한다
    if stage == 9 and meta.get("result") in ("done", "done_with_gaps"):
        if not any(isinstance(g, dict) and "package_delivery.py" in str(g.get("command", ""))
                   and ("--out" in str(g.get("command", "")) or "--in-place" in str(g.get("command", ""))) for g in gates):
            f.append(fail("gates", "9단계 완료에는 package_delivery.py --out 또는 --in-place 실행 기록이 필요하다 (코드 불변 검증 포함)",
                          "--check 만 돌린 것은 리허설이다 - 패키지를 만든 실행을 gates 에 적는다"))
        if "build" not in kinds:
            f.append(fail("gates", "9단계 완료에는 패키지 폴더 build 게이트 기록이 필요하다"))
    return result_of("gate-proof", f, ev)


def git(cwd, *args):
    try:
        # core.quotepath=false - 한글 경로를 8진수 따옴표 꼴로 내면 레포트에 적은 경로와 어긋난다
        p = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=cwd, text=True, capture_output=True, check=False,
                           encoding="utf-8", errors="replace")
    except OSError as ex:
        return None, str(ex)
    if p.returncode != 0:
        return None, (p.stderr or "").strip() or f"git exit {p.returncode}"
    return p.stdout.strip(), None


def hook_repo_consistency(ctx):
    """레포트가 적은 브랜치/HEAD/dirty/변경파일을 target_dir 의 git 으로 실측 대조."""
    meta = ctx["meta"]
    ev = [ctx["report"]]
    if not meta:
        return result_of("repo-consistency", [], ev, skipped=True)
    repo = meta.get("repo")
    stage = meta.get("stage")
    if repo is None:
        sev = fail if (isinstance(stage, int) and stage in DEV_STAGES) else warn
        return result_of("repo-consistency", [sev("repo", "repo(브랜치·HEAD·변경파일) 기록이 없다")], ev)
    if not isinstance(repo, dict):
        return result_of("repo-consistency", [fail("repo", "repo 는 객체여야 한다")], ev)
    f = []
    head = repo.get("head")
    if head != "NOT_CHANGED" and not (isinstance(head, str) and SHA_RE.match(head or "")):
        f.append(fail("repo.head", "head 는 커밋 SHA 또는 NOT_CHANGED 여야 한다"))
    if head == "NOT_CHANGED" and repo.get("changed_files"):
        f.append(fail("repo.changed_files", "head=NOT_CHANGED 인데 변경 파일이 있다"))
    td = ctx["target_dir"]
    # git worktree 는 .git 이 디렉토리가 아니라 파일(gitdir: …)이다 — 둘 다 인정한다
    if not td or not os.path.exists(os.path.join(td, ".git")):
        f.append(warn("repo.actual", f"target_dir git 을 찾지 못해 메타 내부 검사만 했다: {td}"))
        return result_of("repo-consistency", f, ev)
    ev.append(td)
    actual_head, e1 = git(td, "rev-parse", "HEAD")
    actual_branch, e2 = git(td, "branch", "--show-current")
    status, e3 = git(td, "status", "--porcelain")
    if e1 or e2 or e3:
        f.append(warn("repo.actual", f"git 실행 실패: {e1 or e2 or e3}"))
        return result_of("repo-consistency", f, ev)
    # 레포트는 **쓰여진 시점**의 상태를 적은 것이다. 그 뒤 오케스트레이터가 커밋하면 HEAD 가 앞으로 나가고
    # dirty 는 False 가 된다 - 그것은 불일치가 아니라 정상 진행이다. 1차 구현은 현재 HEAD 와 문자열 비교만 해서
    # **커밋 직후 모든 레포트가 영원히 FAIL** 이었다(2026-09-26 실측, 배치B 커밋 d44e804).
    # 그래서 "기재 HEAD 가 현재 HEAD 의 조상인가" 를 묻는다. 조상이면 그 사이에 커밋이 쌓인 것이고,
    # 조상이 아니면 트리가 갈라진 것(reset·rebase·다른 브랜치)이라 진짜 결함이다.
    committed_since = False
    if head and head != "NOT_CHANGED" and actual_head and not actual_head.startswith(head):
        _, anc_err = git(td, "merge-base", "--is-ancestor", head, "HEAD")
        if anc_err is None:
            committed_since = True
            f.append(info("repo.head", f"기재 HEAD({head[:12]}) 이후 커밋이 쌓였다 - 현재 {actual_head[:12]}"))
        else:
            f.append(fail("repo.head", f"기재 HEAD({head}) 가 현재 HEAD({actual_head[:12]}) 의 조상이 아니다",
                          "트리가 갈라졌다(reset·rebase·다른 브랜치) - 레포트의 근거가 현재 코드와 맞지 않는다"))
    if repo.get("branch") and actual_branch and repo["branch"] != actual_branch:
        f.append(fail("repo.branch", f"기재 브랜치({repo['branch']}) ≠ 실제({actual_branch})"))
    if isinstance(repo.get("dirty"), bool) and repo["dirty"] != bool(status):
        # dirty=True → 실제 clean 은 "그 사이에 커밋됐다" 가 정상 설명이다. 그 반대(기재 clean·실제 dirty)는 결함이다.
        if repo["dirty"] and not status and committed_since:
            f.append(info("repo.dirty", "기재 dirty=true 였고 그 뒤 커밋되어 지금은 clean 이다"))
        else:
            f.append(fail("repo.dirty", f"기재 dirty={repo['dirty']} ≠ 실제 {bool(status)}",
                          "커밋하지 않은 변경이 있으면 dirty=true 로 적는다"))
    declared = repo.get("changed_files")
    base = repo.get("base")
    if isinstance(declared, list) and declared:
        for p in declared:
            if not isinstance(p, str) or os.path.isabs(p) or ".." in p.replace("\\", "/").split("/"):
                f.append(fail("repo.changed_files", f"repo 기준 상대경로여야 한다: {p}"))
        if base:
            # 기재 HEAD 이후 커밋이 쌓였으면(병합한 다른 작업 트리 등) 그 커밋까지 이 단계 변경으로 세면 안 된다.
            # 대조 끝점은 기재 HEAD 다(실측: 공통 트리 병합 뒤 업무 레포트가 공통 파일 누락으로 FAIL).
            end = head if committed_since else "HEAD"
            # 커밋하지 않은 작업(기재 dirty 이고 지금도 dirty, 그 뒤 커밋 없음)은 base...HEAD 가 비어 기재 파일이
            # 모두 '초과' 가 된다(실측: 커밋 전 화면 수정 회차 두 건이 base=HEAD 로 FAIL). 이때는 base 부터 작업 트리까지
            # (추적 파일 + 추적 안 된 새 파일)와 대조하고, 같은 작업 트리의 다른 커밋 전 작업이 섞일 수 있으므로
            # 누락은 INFO 로만 남긴다. 초과(기재했는데 바뀌지 않은 파일)는 그대로 FAIL 이다.
            uncommitted = repo.get("dirty") is True and bool(status) and not committed_since
            if uncommitted:
                diff, e4 = git(td, "diff", "--name-only", base)
                if not e4:
                    untracked, e5 = git(td, "ls-files", "--others", "--exclude-standard")
                    e4 = e5
                    diff = (diff or "") + "\n" + (untracked or "")
            else:
                diff, e4 = git(td, "diff", "--name-only", f"{base}...{end}")
            if e4:
                f.append(warn("repo.changed_files", f"base({base}) 대조 불가: {e4}"))
            else:
                actual = {l.strip() for l in (diff or "").splitlines() if l.strip()}
                decl = {p.replace("\\", "/").strip() for p in declared if isinstance(p, str)}
                missing = sorted(actual - decl)
                extra = sorted(decl - actual)
                if uncommitted and missing:
                    f.append(info("repo.changed_files",
                                  f"커밋 전 작업 트리 대조 - 기재 밖 변경 {len(missing)}건(같은 트리의 다른 작업일 수 있다): "
                                  + ", ".join(missing[:5]) + (" …" if len(missing) > 5 else "")))
                    missing = []
                if missing or extra:
                    detail = []
                    if missing:
                        detail.append("누락: " + ", ".join(missing[:8]) + (" …" if len(missing) > 8 else ""))
                    if extra:
                        detail.append("초과: " + ", ".join(extra[:8]) + (" …" if len(extra) > 8 else ""))
                    f.append(fail("repo.changed_files", "기재 변경 파일이 git diff 와 다르다 (" + "; ".join(detail) + ")",
                                  ("커밋 전 작업이면 git diff --name-only base 와 추적 안 된 새 파일로 갱신한다"
                                   if uncommitted else f"git diff --name-only base...{end} 결과로 갱신한다")))
        else:
            f.append(warn("repo.base", "base 가 없어 변경 파일 대조를 건너뛰었다"))
    return result_of("repo-consistency", f, ev)


def load_open_items():
    if not os.path.exists(OI_FILE):
        return {"items": []}
    data = load_yaml(OI_FILE)
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return {"items": []}
    return data


def rr_exists(rid):
    return bool(rid) and os.path.exists(os.path.join(RR_DIR, f"{rid}.yaml"))


def hook_open_items(ctx):
    """미해결 항목이 RR·승인 없이 사라지지 않는지. (레포트 메타 ↔ open-items.yaml 대조)"""
    meta = ctx["meta"]
    ev = [ctx["report"], OI_FILE]
    if not meta:
        return result_of("open-items", [], ev, skipped=True)
    f = []
    store = {i.get("id"): i for i in load_open_items()["items"] if isinstance(i, dict)}
    items = meta.get("open_items")
    if items is None:
        return result_of("open-items", [warn("open_items", "open_items 키가 없다 (없으면 빈 배열로 적는다)")], ev)
    if not isinstance(items, list):
        return result_of("open-items", [fail("open_items", "open_items 는 배열이어야 한다")], ev)
    for i, it in enumerate(items):
        fld = f"open_items[{i}]"
        if not isinstance(it, dict):
            f.append(fail(fld, "항목은 객체여야 한다"))
            continue
        oid = it.get("id")
        if not oid:
            f.append(fail(f"{fld}.id", "OI-NNNN id 가 필요하다 (python tools/gate.py oi new …)"))
        elif oid not in store:
            f.append(fail(f"{fld}.id", f"{oid} 가 open-items.yaml 에 없다", "gate.py oi new 로 먼저 채번한다"))
        if it.get("kind") not in OI_KINDS:
            f.append(fail(f"{fld}.kind", f"kind 는 {'|'.join(OI_KINDS)} 중 하나여야 한다"))
        sev = it.get("severity")
        if sev not in SEVERITIES:
            f.append(fail(f"{fld}.severity", f"severity 는 {'|'.join(SEVERITIES)} 중 하나여야 한다"))
        if not str(it.get("evidence", "")).strip():
            f.append(fail(f"{fld}.evidence", "근거(파일:라인·명령·레포트 절)가 없다"))
        target = it.get("target_stage")
        if target is None or target == "":
            f.append(fail(f"{fld}.target_stage", "어느 단계가 닫을 항목인지 적는다 (사람 결정 대기는 0)"))
        status = (store.get(oid) or it).get("status", "open")
        rid = (store.get(oid) or it).get("rr_id") or it.get("rr_id")
        # RR(리팩토링 요구서)은 "이미 있는 코드의 결함" 을 고치라는 요구다. 그래서 RR 전환을 요구할 수 있는 것은
        # 코드가 존재하는 단계(2~7)에서 나온 unverified·risk 뿐이다.
        # decision·contradiction·evidence_gap·deferred 는 다음 단계가 자기 일로 받아 닫는 정상 경로이므로 예약(target_stage)만 있으면 된다.
        stage_num = meta.get("stage") if isinstance(meta.get("stage"), int) else None
        code_exists = stage_num is not None and stage_num >= 2
        rr_applicable = it.get("kind") in ("unverified", "risk") and code_exists
        if sev in BLOCKING_SEV and meta.get("result") in ("done", "done_with_gaps"):
            if not rr_applicable and status == "open":
                where = "사람 결정 대기" if str(target) == "0" else f"stage{target} 가 닫을 항목으로 예약"
                f.append(warn(f"{fld}", f"{sev} 항목이 열린 채 넘어간다 ({where})",
                              "사용자 보고에 포함하고, 그 단계 착수 시 oi list --target 으로 받아 처리한다"))
            elif status == "open" and not rid:
                f.append(fail(f"{fld}", f"{sev} 항목이 RR 연결·사람 승인 없이 열린 채로 완료 처리됐다",
                              "RR 로 변환(gate.py oi set <id> converted --rr RR-xxxx)하거나 accepted 승인을 받는다"))
            if rid and not rr_exists(rid):
                f.append(fail(f"{fld}.rr_id", f"{rid} 파일이 없다"))
            if status == "accepted":
                rec = store.get(oid, {})
                if not rec.get("approved_by"):
                    f.append(fail(f"{fld}", "accepted 는 approved_by(사람) 기록이 필요하다"))
                exp = str(rec.get("expiry") or "")
                try:
                    ok = datetime.date.fromisoformat(exp) >= datetime.datetime.now(KST).date()
                except ValueError:
                    ok = False
                if not ok:
                    f.append(fail(f"{fld}", f"accepted 의 expiry({exp or '없음'}) 가 없거나 지났다"))
    # 이번 단계·slice 가 닫기로 한 항목이 레포트에서 언급되지 않은 경우.
    # 같은 단계라도 레포트는 slice 마다 나뉘므로, 이름이 정확히 일치하는 항목만 누락으로 본다.
    # slice 가 특정되지 않은 항목(all·공란)은 어느 레포트가 닫을지 알 수 없어 건수만 알린다.
    stage, sl = meta.get("stage"), meta.get("slice")
    listed = {it.get("id") for it in items if isinstance(it, dict)}
    pending_other = 0
    for oid, rec in store.items():
        if rec.get("status") != "open" or str(rec.get("target_stage")) != str(stage) or oid in listed:
            continue
        if sl and rec.get("slice") == sl:
            f.append(warn("open_items", f"{oid} 는 이 단계·이 slice 가 닫기로 한 항목인데 레포트에 없다",
                          "처리했으면 resolved 로, 남았으면 메타에 싣는다"))
        else:
            pending_other += 1
    if pending_other:
        f.append(warn("open_items",
                      f"이 단계가 닫기로 한 항목 {pending_other}건이 아직 열려 있다(다른 slice 몫이거나 미배정)",
                      f"python tools/gate.py oi list --status open --target {stage} 로 확인한다"))
    if not isinstance(meta.get("rr_ids"), list):
        f.append(warn("rr_ids", "rr_ids 배열이 없다"))
    else:
        for rid in meta["rr_ids"]:
            if not rr_exists(rid):
                f.append(fail("rr_ids", f"{rid} 파일이 없다"))
    return result_of("open-items", f, ev)


def hook_judgments(ctx):
    """판단으로 정한 것이 판단 기록(JD)으로 남고, 검증 단계가 그것을 다시 확인했는지. (pipeline-core §21)"""
    meta = ctx["meta"]
    ev = [ctx["report"], judgment.JD_FILE]
    if not meta:
        return result_of("judgments", [], ev, skipped=True)
    f = [finding(sev, fld, msg, act) for sev, fld, msg, act in judgment.meta_findings(meta)]
    return result_of("judgments", f, ev)


ASIS_SOURCE_VALUES = ("present", "absent", "partial")


def asis_source_state(cfg):
    """(상태, 경로, 파일 수) — migration 의 AS-IS 원본이 실제로 있는가.

    실측된 공백(BG-05): 0단계 선행 조건이 AS-IS 원본 부재를 걸러내지 못했다.
    `config.asis.source_dir` 이 **없는 경로**를 가리켜도 0단계가 그대로 돌아 분석 자료(인벤토리·문서)만으로
    brief 를 만들었고, "원본이 없다" 는 사실은 사람이 나중에 알아차렸다. 이관 slice 는 원본 없이 시작할 수 없으므로
    이 사실은 0단계에서 드러나야 한다.
    """
    d = (cfg.get("asis") or {}).get("source_dir")
    if not d:
        return "missing", None, 0
    path = d if os.path.isabs(d) else os.path.normpath(os.path.join(ROOT, d))
    if not os.path.isdir(path):
        return "missing", path, 0
    n = 0
    for dp, dns, fns in os.walk(path):
        dns[:] = [x for x in dns if x not in (".git", "node_modules", "target", "build", "dist")]
        n += len(fns)
        if n > 2000:
            break
    return ("present" if n else "empty"), path, n


def hook_asis_source(ctx):
    """(migration) AS-IS 원본이 없으면 0단계가 그 사실을 선언해야 한다 (BG-05)."""
    cfg = ctx["cfg"] if "cfg" in ctx else config()
    ev = [ctx["report"]]
    if (cfg.get("project") or {}).get("mode") != "migration":
        return result_of("asis-source", [], ev, skipped=True)
    st8, path, n = asis_source_state(cfg)
    if st8 == "present":
        return result_of("asis-source", [info("asis-source", f"AS-IS 원본 {n}개 파일 ({path})", "")], ev)
    try:
        st = load_yaml(STATE) if os.path.exists(STATE) else {}
    except Exception:
        st = {}
    ev.append(STATE)
    declared = str(st.get("asis_source") or "").strip()
    where = path or "config.asis.source_dir 미설정"
    if declared in ("absent", "partial"):
        # 선언했으면 통과시키되, 그 때문에 못 하는 일을 드러낸다 — 선언이 사실을 가리지 않게.
        held = [i for i, v in (st.get("slices") or {}).items()
                if isinstance(v, dict) and "asis" in str(v.get("blocked_reason") or "")]
        return result_of("asis-source", [warn(
            "asis-source",
            f"AS-IS 원본이 {declared} 로 선언돼 있다 ({where}, 파일 {n}개). "
            + (f"그 때문에 멈춘 slice: {', '.join(sorted(held))}" if held else
               "이관 slice 는 원본 없이 시작할 수 없다"),
            "원본을 반입하면 state.yaml 의 asis_source 를 present 로 바꾸고 멈춘 slice 를 다시 본다. "
            "반입 전에는 신규 개발 slice 만 진행한다")], ev)
    if declared and declared not in ASIS_SOURCE_VALUES:
        return result_of("asis-source", [fail(
            "asis-source", f"state.yaml 의 asis_source 값이 잘못됐다 ({declared})",
            f"{' | '.join(ASIS_SOURCE_VALUES)} 중 하나를 쓴다")], ev)
    return result_of("asis-source", [fail(
        "asis-source",
        f"mode=migration 인데 AS-IS 원본을 찾지 못했다 ({where}, 파일 {n}개) — 선언도 없다",
        "원본을 반입하거나, state.yaml 에 asis_source: absent(또는 partial)를 적고 "
        "blocker 확인 필요 항목으로 채번한다. 이관 slice 는 원본 없이 시작할 수 없다 — "
        "분석 자료(인벤토리·문서)만으로 만들면 업무 로직·SQL 원문이 빠진다")], ev)


ELSEWHERE_KEYS = (("where", "어디에서 끝났나 — 브랜치·커밋·환경"),
                  ("evidence", "그쪽에서 끝났다는 근거 — 문서 경로·커밋"),
                  ("not_verified_here", "이 환경에서 **확인하지 못한 것** — 레포트·매니페스트·게이트 중 무엇이 없나"),
                  ("declared_by", "이렇게 보기로 정한 주체 — '사람:<이름>'"))


def elsewhere_record(st, key):
    """state.yaml 의 `elsewhere.<key>` — "이 단계는 다른 작업 환경에서 끝났다" 는 **사람 선언**.

    실측된 공백(BG-01): 공통 선행 변환을 다른 PC 에서 끝낸 뒤 이 환경에서는 레포트·pa-meta·잠금 매니페스트가
    없어 게이트가 완료를 확인할 수 없었다. 종전에는 상태 값에 그 개념이 없어 `skipped`(사실과 다르다) 또는
    `blocked`(사유를 산문으로 길게 적는다) 중에 골라야 했고, 어느 쪽도 "무엇을 확인하지 못했나" 를 남기지 못했다.

    `status: external`(공통 계약)과 같은 규칙으로 둔다 — **사람만 선언할 수 있고, 확인하지 못한 것을 반드시 적는다.**
    """
    rec = (st.get("elsewhere") or {}).get(key)
    return rec if isinstance(rec, dict) else None


def elsewhere_errors(rec):
    """선언 기록의 빠뜨림. 비어 있으면 선언으로 인정하지 않는다."""
    out = []
    for k, what in ELSEWHERE_KEYS:
        if not str(rec.get(k) or "").strip():
            out.append(f"elsewhere.{k}({what})가 비었다")
    by = str(rec.get("declared_by") or "")
    if by and not by.startswith("사람:"):
        out.append("elsewhere.declared_by 는 '사람:<이름>' 이어야 한다 — "
                   "증거 없이 완료로 보는 것은 에이전트가 정할 수 없다")
    return out


def hook_state_consistency(ctx):
    """state.yaml 의 상태와 레포트 result 가 모순되지 않는지."""
    meta = ctx["meta"]
    ev = [ctx["report"], STATE]
    if not meta or not os.path.exists(STATE):
        return result_of("state-consistency", [], ev, skipped=True)
    try:
        st = load_yaml(STATE)
    except Exception as ex:
        return result_of("state-consistency", [warn("state", f"state.yaml 읽기 실패: {ex}")], ev)
    f = []
    stage, sl = meta.get("stage"), meta.get("slice")
    expect = {"done": "done", "done_with_gaps": "done", "blocked": "blocked", "failed": "blocked"}.get(meta.get("result"))
    key_by_stage = {0: "stage0_ingest", 1: "stage1_slicing", 3: "stage3_common", 5: "stage5_integration",
                    6: "stage6_security", 7: "stage7_qa", 8: "stage8_deliverables", 9: "stage9_packaging"}
    if sl == "common-port":                 # 공통 선행 변환도 단계 단위 항목이다
        key_by_stage.update({2: "stage2_common_port"})
        sl = None
    if sl in ("scaffold", "scaffold-fe"):   # 골격 레포트는 slices 가 아니라 stages 를 본다
        key_by_stage.update({2: "stage2_scaffold", 4: "stage4_scaffold"})
        sl = None
    actual = None
    skey = {2: "stage2_backend", 4: "stage4_frontend", 5: "stage5_integration"}.get(stage, "")
    if sl and isinstance(st.get("slices"), dict) and sl in st["slices"]:
        node = st["slices"][sl] or {}
        if meta.get("unit"):   # unit 레포트는 slices.<id>.units.<unit> 을 본다
            node = ((node.get("units") or {}).get(meta["unit"]) or {})
        actual = node.get(skey, None)
    if actual is None and stage in key_by_stage:
        actual = (st.get("stages") or {}).get(key_by_stage[stage])
    if actual is None:
        f.append(warn("state", "state.yaml 에서 해당 항목을 찾지 못했다"))
    elif actual == "done_elsewhere":
        # 다른 작업 환경에서 끝났다는 사람 선언. 통과시키되 **무엇을 확인하지 못했는지** 를 남긴다.
        key = (f"slices.{meta.get('slice')}.{skey}" if (meta.get("slice") and skey
               and isinstance(st.get("slices"), dict) and meta.get("slice") in st["slices"])
               else key_by_stage.get(stage, ""))
        rec = elsewhere_record(st, key) or elsewhere_record(st, key_by_stage.get(stage, ""))
        if not rec:
            f.append(fail("state", f"{key or stage} 가 done_elsewhere 인데 elsewhere 선언이 없다",
                          "state.yaml 의 elsewhere.<키> 에 where·evidence·not_verified_here·declared_by('사람:<이름>')를 적는다"))
        else:
            for e in elsewhere_errors(rec):
                f.append(fail("state", f"{key}: {e}", "선언을 채운다 — 비어 있으면 선언으로 보지 않는다"))
            if not elsewhere_errors(rec):
                f.append(info("state", f"{key} 는 다른 작업 환경에서 끝났다는 선언이다 ({rec.get('declared_by')}). "
                                       f"이 환경에서 확인하지 못한 것: {rec.get('not_verified_here')}",
                              f"근거: {rec.get('evidence')} ({rec.get('where')})"))
    elif expect and actual not in (expect, "in_progress"):
        f.append(fail("state", f"레포트 result={meta.get('result')} 인데 state.yaml 은 {actual} 이다",
                      "웨이브 종료 시 state.yaml 을 갱신한다"))
    return result_of("state-consistency", f, ev)


def load_slices():
    path = os.path.join(WS, "slices", "slices.yaml")
    if not os.path.exists(path):
        return None, path
    try:
        return load_yaml(path), path
    except Exception:
        return None, path


def slice_entry(slice_id):
    data, path = load_slices()
    if not data or not slice_id:
        return None, path
    for s in (data.get("slices") or []):
        if isinstance(s, dict) and s.get("id") == slice_id:
            return s, path
    return None, path


def trait_axis_map():
    cfg = (config().get("verification") or {})
    custom = cfg.get("trait_axes")
    if isinstance(custom, dict):
        merged = dict(TRAIT_AXES)
        merged.update({k: list(v) for k, v in custom.items() if isinstance(v, list)})
        return merged
    return TRAIT_AXES


def hook_coverage_axis(ctx):
    """slice 의 특성(traits)이 요구하는 검증 축이 닫혔거나, 닫을 단계가 예약돼 있는지.

    실측 근거: 파이프라인이 스스로 만든 결함 7건은 전부 '앞 단계가 보지 못한 축'에서만 잡혔다.
    """
    meta = ctx["meta"]
    if not meta:
        return result_of("coverage-axis", [], [ctx["report"]], skipped=True)
    slice_id = meta.get("slice")
    entry, spath = slice_entry(slice_id)
    ev = [ctx["report"], spath]
    if not slice_id or slice_id == "all" or entry is None:
        return result_of("coverage-axis", [], ev, skipped=True)
    traits = entry.get("traits")
    if not isinstance(traits, list) or not traits:
        return result_of("coverage-axis",
                         [warn("traits", f"slices.yaml 의 {slice_id} 에 traits 가 없어 축 검사를 건너뛴다",
                               "stage1 에서 traits(file-upload·transaction·counter·rich-text·auth 등)를 채운다")], ev)
    amap = trait_axis_map()
    required = set(BASE_AXES)
    unknown = []
    for t in traits:
        if t in amap:
            required.update(amap[t])
        else:
            unknown.append(t)
    declared = []
    for g in (meta.get("gates") or []):
        if not isinstance(g, dict) or g.get("exit_code") != 0:
            continue
        axes = gate_axes(g)
        if axes:
            declared.extend(axes)
        elif g.get("kind") in ("test", "smoke"):
            declared.append("unit")   # 축 미기재 테스트는 가장 약한 축만 닫은 것으로 본다
    covered = expand_axes(declared)
    # 예약(축을 닫을 단계가 지정된 확인 필요 항목)은 **두 곳**에서 모은다.
    # 레포트의 open_items 만 보면 이전 회차에 이미 채번된 예약을 회차마다 다시 실어야 하고,
    # 그 중복 기재를 잊으면 닫힌 것이 다시 열린 것처럼 보인다(2026-09-26 developer 실측 - 3회차가 OI-0169 를
    # 다시 실어야 WARN 이 사라졌다). 정본은 open-items.yaml 이고 레포트는 이번 회차의 신규 입고분이다.
    deferred = {i.get("axis") for i in (meta.get("open_items") or [])
                if isinstance(i, dict) and i.get("axis")}
    for item in load_open_items()["items"]:
        if not isinstance(item, dict) or item.get("slice") != slice_id:
            continue
        if item.get("status") == "resolved":
            continue
        if item.get("axis"):
            deferred.add(item["axis"])
    f = []
    for t in unknown:
        f.append(warn("traits", f"알 수 없는 trait: {t}", "config 의 verification.trait_axes 에 매핑을 추가한다"))
    missing = sorted(required - covered - deferred)
    stage = meta.get("stage")
    for axis in missing:
        owner = AXIS_STAGE.get(axis, 5)
        blocking = isinstance(stage, int) and stage >= owner
        msg = f"{slice_id}({','.join(traits)}) 가 요구하는 '{axis}' 축이 닫히지도, 예약되지도 않았다"
        act = (f"그 축으로 실행해 gates[].axis={axis} 로 남기거나, "
               f"python tools/gate.py oi new --stage {stage} --slice {slice_id} --kind unverified "
               f"--axis {axis} --target {owner} … 로 넘긴다")
        f.append(finding("FAIL" if blocking else "WARN", f"axis.{axis}", msg, act))
    return result_of("coverage-axis", f, ev)


TEST_GLOBS = ("**/src/test/**/*.java", "**/*.test.ts", "**/*.test.tsx", "**/*.spec.ts", "**/*.spec.tsx")


def collect_test_text(td, cache={}):
    if td in cache:
        return cache[td]
    chunks = []
    for pat in TEST_GLOBS:
        for p in glob.glob(os.path.join(td, pat), recursive=True):
            # 빌드 산출물은 target_dir 안쪽 경로로만 판정한다 (target_dir 자체가 .../target 이면 전부 빠지던 문제)
            r = os.sep + os.path.relpath(p, td)
            if "node_modules" in r or os.sep + "target" + os.sep in r or os.sep + "dist" + os.sep in r:
                continue
            try:
                with open(p, encoding="utf-8", errors="replace") as fh:
                    chunks.append(fh.read())
            except OSError:
                continue
    cache[td] = "\n".join(chunks)
    return cache[td]


def trace_slice(td, entry):
    """slice 의 요구사항 ID 가 테스트까지 살아 있는지. (found, missing, contract_ok)"""
    reqs = [str(r) for r in (entry.get("requirements") or [])]
    text = collect_test_text(td) if td else ""
    found, missing = [], []
    for r in reqs:
        (found if r and r in text else missing).append(r)
    contract = os.path.join(td, "docs", "api", f"{entry.get('id')}.yaml") if td else ""
    contract_ok = (not entry.get("apis")) or (contract and os.path.exists(contract))
    return found, missing, contract_ok, contract


def hook_traceability(ctx):
    """요구사항 ID 가 slices → 테스트까지 이어지는지. 8단계에서 '끊긴 추적' 으로 드러나던 것을 앞당긴다."""
    meta = ctx["meta"]
    if not meta:
        return result_of("traceability", [], [ctx["report"]], skipped=True)
    slice_id = meta.get("slice")
    entry, spath = slice_entry(slice_id)
    ev = [ctx["report"], spath]
    td = ctx["target_dir"]
    if entry is None or not td or not os.path.isdir(td):
        return result_of("traceability", [], ev, skipped=True)
    found, missing, contract_ok, contract = trace_slice(td, entry)
    stage = meta.get("stage")
    blocking = isinstance(stage, int) and stage == 8
    f = []
    if not found and not missing:
        return result_of("traceability", [warn("requirements", f"{slice_id} 에 requirements 가 없다")], ev)
    for r in missing:
        f.append(finding("FAIL" if blocking else "WARN", f"trace.{r}",
                         f"{r} 을 인용한 테스트를 찾지 못했다 (8단계 추적표에서 끊긴 연결이 된다)",
                         "요구사항을 다루는 테스트의 @DisplayName·describe 에 요구사항 ID 를 적는다"))
    if not contract_ok:
        f.append(finding("FAIL" if blocking else "WARN", "trace.contract",
                         f"API 가 있는 slice 인데 계약 파일이 없다: {contract}", "2단계에서 계약을 산출한다"))
    return result_of("traceability", f, ev)


def hook_cost_record(ctx):
    """단계 비용(소요·tool call) 기록. 회차 간 비교 근거이며 누락은 경고만 한다."""
    meta = ctx["meta"]
    if not meta:
        return result_of("cost-record", [], [ctx["report"]], skipped=True)
    cost = meta.get("cost")
    f = []
    if cost is None:
        f.append(warn("cost", "cost(소요 시간·tool call·토큰) 기록이 없다",
                      "cost: {duration_min, tool_calls, tokens_k} 를 남기면 회차 간 비용 비교가 된다"))
    elif not isinstance(cost, dict):
        f.append(fail("cost", "cost 는 객체여야 한다"))
    else:
        for k in ("duration_min", "tool_calls"):
            v = cost.get(k)
            if v is not None and not isinstance(v, (int, float)):
                f.append(fail(f"cost.{k}", f"{k} 는 숫자여야 한다"))
        if cost.get("duration_min") is None:
            f.append(warn("cost.duration_min", "소요 시간이 없다"))
    # 판별력 실측(mutation·수정 전 재현) 기록 — 산문에만 남으면 기계 추적이 안 된다(실측: 범위를 한 클래스로 좁혀
    # 보고한 것을 reviewer 가 잡았다). gates[] 에 실으면 gate-proof 가 "실패를 통과로 기재" 로 읽으므로 별도 칸이다.
    disc = meta.get("discrimination")
    if disc is not None:
        if not isinstance(disc, list):
            f.append(fail("discrimination", "discrimination 은 배열이어야 한다"))
        else:
            for i, d in enumerate(disc):
                fld = f"discrimination[{i}]"
                if not isinstance(d, dict):
                    f.append(fail(fld, "항목은 객체여야 한다"))
                    continue
                if not str(d.get("target", "")).strip():
                    f.append(fail(f"{fld}.target", "무엇의 판별력을 증명했는지(테스트·지적 id) 적는다"))
                method = d.get("method")
                if method not in ("mutation", "pre_fix_repro", "absent_pre_fix", "harm_evidence", "other"):
                    f.append(fail(f"{fld}.method",
                                  "method 는 mutation | pre_fix_repro | absent_pre_fix | harm_evidence | other"))
                if not str(d.get("scope", "")).strip():
                    f.append(fail(f"{fld}.scope", "실행 범위(모듈·클래스)를 적는다 — 범위를 좁혀 일반화한 오보가 실측됐다",
                                  "모듈 전체(-pl <모듈> test)로 1회 실행하는 것이 기준이다"))
                # harm_evidence = 이 회차가 고친 것이 운영 코드가 아니라 **규약·호출 순서**여서 변이시킬 구현이 없는 경우.
                # 규약을 어긴 형태를 실행해 해악을 직접 재현(positive control)하되, 변이 자리가 테스트 픽스처이므로
                # "테스트가 자기 픽스처를 검증한다" 는 순환이다. 그래서 mutation 으로 적지 못하게 하고,
                # **강제 수단을 따로 밝히도록** 요구한다(규약 검사 등). 2026-09-26 reviewer CA2-03.
                # (absent_pre_fix 가 요구하는 harm_evidence **필드**와 다르다 - 이쪽은 method 값이다.)
                if method == "harm_evidence":
                    if not str(d.get("enforced_by", "")).strip():
                        f.append(fail(f"{fld}.enforced_by",
                                      "harm_evidence 는 enforced_by 가 필요하다 - 해악을 재현했을 뿐 "
                                      "규약을 강제하는 수단(규약 검사·게이트)이 무엇인지 밝혀야 한다"))
                # absent_pre_fix = 수정 전에는 판별 수단(메서드·오류코드)이 없어 재현 단언을 쓸 수조차 없던 경우.
                # 이때만 failures 0 을 허용하되, 해악의 실재 증거와 mutation 을 둘 다 요구한다 —
                # "재현 불가" 가 판별력 면제로 쓰이면 규격이 자리끼움 숫자를 부른다(실측: failures:1 로 적고 통과).
                if method == "absent_pre_fix":
                    if d.get("failures") not in (0, None):
                        f.append(warn(f"{fld}.failures", "absent_pre_fix 는 failures 0 이 정상이다"))
                    if not str(d.get("harm_evidence", "")).strip():
                        f.append(fail(f"{fld}.harm_evidence",
                                      "결함의 해악이 실재함을 증명하는 통과 단언(예: FK 위반 재현)을 적는다"))
                    if not str(d.get("mutation", "")).strip():
                        f.append(fail(f"{fld}.mutation",
                                      "수정 후 구현에 결함을 주입해 새 테스트가 잡는지 확인한 기록을 적는다",
                                      "absent_pre_fix 는 mutation 을 면제하지 않는다 — 재현이 불가능하면 mutation 이 의무다"))
                elif not isinstance(d.get("failures"), int) or d["failures"] <= 0:
                    f.append(fail(f"{fld}.failures", "재현 실패 건수(1 이상)를 적는다 — 0 이면 판별력을 증명하지 못했다"))
                ev = str(d.get("evidence", "")).strip()
                if not ev:
                    f.append(warn(f"{fld}.evidence", "실패 실행의 surefire XML 사본 경로를 남긴다",
                                  "최종 실행이 XML 을 덮어써 독립 검증이 불가능했다(실측)"))
                else:
                    # evidence 의 XML 을 실제로 읽어 declared failures·tests 와 대조한다.
                    # scope 를 "모듈 전체" 로 적고 단일 클래스만 돌린 오보가 두 회차 연속 실측됐다(§14-6).
                    tests, fails, found = 0, 0, 0
                    for token in re.split(r"[,\s]+", ev):
                        token = token.strip().rstrip(",")
                        if not token or not token.endswith(".xml") and "*" not in token:
                            continue
                        base = token if os.path.isabs(token) else os.path.join(ROOT, token)
                        for xml in sorted(glob.glob(base)):
                            try:
                                text = open(xml, encoding="utf-8", errors="replace").read(4000)
                            except OSError:
                                continue
                            found += 1
                            mt = re.search(r'tests="(\d+)"', text)
                            mf = re.search(r'failures="(\d+)"', text)
                            me = re.search(r'errors="(\d+)"', text)
                            tests += int(mt.group(1)) if mt else 0
                            fails += (int(mf.group(1)) if mf else 0) + (int(me.group(1)) if me else 0)
                    if not found:
                        f.append(warn(f"{fld}.evidence", f"XML 사본을 찾지 못했다: {ev[:60]}",
                                      "경로를 repo 기준 상대경로로 적는다"))
                    else:
                        declared = d.get("failures")
                        if isinstance(declared, int) and declared > 0 and fails != declared:
                            f.append(fail(f"{fld}.failures",
                                          f"선언한 실패 {declared}건 ≠ XML 실측 {fails}건 (사본 {found}개)",
                                          "실패 실행의 XML 사본과 선언을 일치시킨다"))
                        scope = str(d.get("scope", ""))
                        if "전체" in scope and str(tests) not in scope:
                            f.append(warn(f"{fld}.scope",
                                          f"scope 에 '전체' 라고 적혔는데 XML 사본의 테스트 수는 {tests}건이다",
                                          "모듈 전체로 돌렸다면 그 건수를 scope 에 적는다 — 단일 클래스 결과를 전체로 일반화한 오보가 2회 실측됐다"))
                if not str(d.get("restored", "")).strip():
                    f.append(warn(f"{fld}.restored", "되돌림 확인 방법(grep·재통과 건수)을 적는다"))
    risks = meta.get("risk_surface")
    if risks is not None:
        if not isinstance(risks, list):
            f.append(fail("risk_surface", "risk_surface 는 배열이어야 한다"))
        else:
            for i, r in enumerate(risks):
                if not isinstance(r, dict):
                    f.append(fail(f"risk_surface[{i}]", "항목은 객체여야 한다"))
                    continue
                if not str(r.get("what", "")).strip():
                    f.append(fail(f"risk_surface[{i}].what", "이 변경이 무엇을 깨뜨릴 수 있는지 적는다"))
                if r.get("axis") and r["axis"] not in AXES:
                    f.append(fail(f"risk_surface[{i}].axis", f"알 수 없는 axis: {r['axis']}"))
                if not str(r.get("covered_by", "")).strip():
                    f.append(fail(f"risk_surface[{i}].covered_by",
                                  "무엇으로 덮었는지(테스트명) 또는 '미검증' 을 적는다",
                                  "미검증이면 확인 필요 항목으로 남긴다"))
                elif "미검증" in str(r.get("covered_by", "")):
                    # 미검증 위험을 적어 두고 open_items 에 올리지 않으면 검증 단계 예약이 끊긴다.
                    # 실측: 같은 밤 두 회차 연속 검토자가 같은 누락(운영 크기 ALTER·조회 성능 미검증)을 잡았다.
                    ois = meta.get("open_items") or []
                    oi_axes = {o.get("axis") for o in ois if isinstance(o, dict)}
                    if r.get("axis") not in oi_axes:
                        f.append(warn(f"risk_surface[{i}].covered_by",
                                      f"'미검증' 위험인데 같은 축({r.get('axis') or '축 없음'})의 open_items 가 없다",
                                      "그 위험을 open_items 에 같은 axis 로 올리거나(검증할 단계 target_stage), 덮은 시험을 covered_by 에 적는다"))
    return result_of("cost-record", f, [ctx["report"]])


def scan_secrets_text(text, label):
    f = []
    for line_no, line in enumerate(text.splitlines(), 1):
        for name, pat in SECRET_PATTERNS.items():
            m = pat.search(line)
            if not m:
                continue
            value = m.group(1) if m.groups() else m.group(0)
            if PLACEHOLDER_RE.match(value.strip()):
                continue
            if name == "password" and re.search(r"(?i)(?:password|token|secret|api[_-]?key)\s*[:=]\s*[\"'`]?\$?\{", line):
                continue
            snippet = line.strip()[:110]
            f.append(finding("FAIL", f"{label}:{line_no}", f"{name} 로 보이는 값이 있다: {snippet}",
                             "값을 마스킹(***)하거나 참조 경로만 남긴다"))
    return f


def hook_secret_scan(ctx):
    ev = [ctx["report"]]
    if not os.path.exists(ctx["report"]):
        return result_of("secret-scan", [], ev, skipped=True)
    with open(ctx["report"], encoding="utf-8") as fp:
        text = fp.read()
    return result_of("secret-scan", scan_secrets_text(text, os.path.basename(ctx["report"])), ev)


def parse_kst(s):
    """'YYYY-MM-DD HH:MM' (KST) → epoch 초. 형식이 다르면 None."""
    try:
        d = datetime.datetime.strptime(str(s).strip(), "%Y-%m-%d %H:%M")
    except ValueError:
        return None
    return d.replace(tzinfo=KST).timestamp()


STALE_SLACK_SEC = 120   # started_at 은 분 단위로 적으므로 2분 여유를 둔다


def hook_test_evidence(ctx):
    """테스트 개수·실패 수를 에이전트 기재값이 아니라 실제 결과 파일(JUnit XML)로 대조한다.

    gates[].results 에 결과 파일 glob(target_dir 기준)을 적는다. 도구가 <testcase> 를 세어
    test_count·failures 와 비교하고, 결과 파일이 이번 단계 시작(started_at) 이전 것이면 재사용으로 본다.
    results 가 없을 때는 config pipeline.gate.test_evidence: strict 면 차단, 아니면 경고.
    """
    meta = ctx["meta"]
    ev = [ctx["report"]]
    if not meta or not isinstance(meta.get("gates"), list):
        return result_of("test-evidence", [], ev, skipped=True)
    import _junit
    mode = ((config().get("pipeline") or {}).get("gate") or {}).get("test_evidence", "warn")
    strict = mode == "strict"
    base = ctx["target_dir"] or ROOT
    started = parse_kst(meta.get("started_at"))
    f = []
    checked = 0
    for i, g in enumerate(meta["gates"]):
        if not isinstance(g, dict) or g.get("kind") not in ("test", "smoke"):
            continue
        fld = f"gates[{i}]"
        results = g.get("results")
        if not results:
            msg = "결과 파일 경로(results)가 없어 테스트 수를 자기 기재값으로만 믿었다"
            act = "results 에 JUnit XML glob 을 적는다 (예: backend/build/test-results/test/*.xml, frontend/reports/junit.xml)"
            f.append(fail(f"{fld}.results", msg, act) if strict else warn(f"{fld}.results", msg, act))
            continue
        # target 기준이 먼저, 없으면 이 저장소 기준(실행 직후 workspace/<project>/reports/gate-evidence 로 뜬 사본)
        files = _junit.resolve(results, base) or _junit.resolve(results, ROOT)
        if not files:
            f.append(fail(f"{fld}.results", f"결과 파일이 없다: {results}", "실제 실행 후 생성된 경로를 적는다"))
            continue
        s = _junit.summarize(files)
        checked += 1
        ev.append(f"{fld}: files={s['files']} tests={s['tests']} failures={s['failures']} "
                  f"errors={s['errors']} skipped={s['skipped']}")
        if s["parse_errors"]:
            f.append(fail(f"{fld}.results", f"결과 파일 파싱 실패 {len(s['parse_errors'])}개: "
                                            f"{os.path.basename(s['parse_errors'][0])}"))
        tc = g.get("test_count")
        if isinstance(tc, int) and tc != s["tests"]:
            f.append(fail(f"{fld}.test_count", f"기재 {tc}건 ≠ 결과 파일 실측 {s['tests']}건 ({s['files']}개 파일)",
                          "결과 파일에서 센 값을 적는다 (필터·캐시로 일부만 실행됐을 수 있다)"))
        declared_fail = g.get("failures") if isinstance(g.get("failures"), int) else 0
        actual_fail = s["failures"] + s["errors"]
        if declared_fail != actual_fail:
            f.append(fail(f"{fld}.failures", f"기재 실패 {declared_fail}건 ≠ 결과 파일 실측 {actual_fail}건"))
        bl = g.get("baseline")
        if actual_fail and bl and meta.get("result") in ("done", "done_with_gaps"):
            # 전체 회귀는 "전부 통과" 가 아니라 "기준선보다 나빠지지 않았는가" 로 본다 — 기준선 밖 실패만 막는다.
            bl_path = bl if os.path.isabs(bl) else next(
                (p for p in (os.path.join(base, bl), os.path.join(ROOT, bl)) if os.path.exists(p)), None)
            if not bl_path:
                f.append(fail(f"{fld}.baseline", f"기준선 파일이 없다: {bl}", "target 또는 이 저장소 기준 경로를 적는다"))
            else:
                new_fail = _junit.outside_baseline(s["failed_names"], _junit.load_baseline(bl_path))
                ev.append(f"{fld}: 기준선 {os.path.basename(bl_path)} 대조 - 실패 {actual_fail}건 중 기준선 밖 {len(new_fail)}건")
                if new_fail:
                    f.append(fail(f"{fld}", f"기준선 밖 새 실패 {len(new_fail)}건: {', '.join(new_fail[:5])}"
                                            + (" 외" if len(new_fail) > 5 else ""),
                                  "이번 변경이 깬 것이다. 고치거나 blocked 로 기록한다"))
        elif actual_fail and meta.get("result") in ("done", "done_with_gaps"):
            f.append(fail(f"{fld}", f"결과 파일에 실패 {actual_fail}건이 있는데 result={meta.get('result')} 다",
                          "전체 회귀처럼 기존 실패가 섞인 실행이면 gates[].baseline 에 기존 실패 목록 파일을 적는다"))
        if isinstance(g.get("skipped"), int) and g["skipped"] != s["skipped"]:
            f.append(warn(f"{fld}.skipped", f"기재 skip {g['skipped']}건 ≠ 결과 파일 {s['skipped']}건"))
        if started and s["oldest_mtime"] is not None and s["oldest_mtime"] < started - STALE_SLACK_SEC:
            f.append(fail(f"{fld}.results", "이번 단계 시작(started_at) 이전에 만들어진 결과 파일이 섞여 있다",
                          "이전 실행 결과를 재사용하지 않는다. clean 후 다시 실행한다 (Gradle: cleanTest test --no-build-cache)"))
    if not checked and not f:
        return result_of("test-evidence", [], ev, skipped=True)
    return result_of("test-evidence", f, ev)


def hook_no_emoji(ctx):
    """레포트에 이모지가 없는지 (CLAUDE.md 이모지 금지 — 예외 없음)."""
    ev = [ctx["report"]]
    if not os.path.exists(ctx["report"]):
        return result_of("no-emoji", [], ev, skipped=True)
    from _emoji import find_emoji
    with open(ctx["report"], encoding="utf-8", errors="replace") as fp:
        hits = find_emoji(fp.read())
    f = [fail(f"{os.path.basename(ctx['report'])}:{no}", f"이모지 {cp} ({col}열)", "텍스트로 바꾼다 (예: 완료·주의·[의미차이:태그명])")
         for no, col, _ch, cp in hits[:20]]
    if len(hits) > 20:
        f.append(fail("no-emoji", f"외 {len(hits) - 20}건"))
    return result_of("no-emoji", f, ev)


def hook_common_integrity(ctx):
    """공통 계약 준수 — 업무 slice 의 공통 복제·공통 영역 침범, common-port 의 계약 이행 (tools/common_contract.py).

    배경(실측): 업무 단위 변환 중 공통 클래스가 업무별로 쪼개지거나 private 으로 복제됐고, 공통만 따로 변환하면
    업무 코드와 어긋났다. 공통은 계약으로 먼저 확정하고 common-porter 만 수정하며, 업무 slice 는 소비만 한다.
    """
    meta = ctx["meta"]
    ev = [ctx["report"]]
    if not meta or meta.get("stage") not in (2, 3, 4):
        return result_of("common-integrity", [], ev, skipped=True)
    import common_contract as ccm
    cfg = config()
    data = ccm.load_contract()
    sl = meta.get("slice")
    done = meta.get("result") in ("done", "done_with_gaps")
    mode = (cfg.get("project") or {}).get("mode")
    strict = ((cfg.get("pipeline") or {}).get("gate") or {}).get("common_contract") == "strict"
    if not data:
        if mode == "migration" and meta.get("stage") == 2 and sl not in ("scaffold",):
            msg = "공통 계약(contracts/common-contract.yaml)이 없다 — 업무 변환 전에 공통을 확정하지 않으면 공통 클래스가 업무별로 쪼개진다"
            act = "python tools/common_usage.py → python tools/common_contract.py init → 사람 검토·승인 → /stage2 common-port"
            return result_of("common-integrity", [fail("common-contract", msg, act) if strict else warn("common-contract", msg, act)], ev)
        return result_of("common-integrity", [], ev, skipped=True)
    ev.append(ccm.contract_path())
    f = []
    if not data.get("approved") and done and sl not in ("scaffold",):
        f.append(fail("common-contract", "공통 계약이 승인되지 않은 채 단계가 완료됐다",
                      "사람이 직접 python tools/common_contract.py approve --by <이름> 로 승인한다"))
    # 외부 확정 계약(공통 선행 변환이 파이프라인 밖에서 끝난 경우)은 항목이 없다 -> 항목 단위 검사(복제·침범·이행)를
    # 할 수 없다. 통과로 넘기지 않고 **무엇을 검사하지 않았는지** 를 INFO 로 남긴다 (pipeline-core §23).
    if data.get("status") == "external":
        f.append(info("common-contract",
                      f"외부 확정 계약 — 외부 확정 본문의 항목 단위 검사(공통 복제·공통 영역 침범·common-port 이행)를 "
                      f"하지 않았다. 정본: {data.get('source')} · 번호 대역: {data.get('numbering')}",
                      "정본 문서의 공통 대응표와 slice 코드를 사람·reviewer 가 대조한다"))
        # 외부 확정 본문은 검사할 수 없지만, **이 파이프라인이 더한 공통 항목**(additions)은 우리가 만든 것이므로 검사한다.
        # 이 둘을 섞어 "전부 검사 못 한다" 로 넘기면 우리가 더한 공통의 미이행이 가려진다.
        adds = data.get("additions") or []
        if adds:
            opened = sum(1 for it in adds if it.get("status") == "open")
            f.append(info("common-contract",
                          f"파이프라인이 더한 공통 {len(adds)}건 — 미이행 {opened} · 이행 "
                          f"{sum(1 for it in adds if it.get('status') == 'ported')} (이쪽은 항목 단위로 검사했다)",
                          "python tools/common_contract.py status 로 목록을 본다"))
            td0 = ctx["target_dir"]
            ported = [it for it in adds if it.get("status") == "ported"]
            if ported and td0 and os.path.isdir(td0):
                for it in ccm.fulfillment_findings(td0, {"items": ported}):
                    sev = fail if it[0] == "FAIL" else warn
                    f.append(sev("common-contract", f"{it[1]}: {it[2]}", it[3]))
            for it in adds:
                if it.get("status") == "open":
                    f.append(warn("common-contract",
                                  f"{it.get('id')} ({it.get('cr')}) 가 아직 이행되지 않았다 — {(ccm.tobe_values(it) or ['?'])[0]}",
                                  "common-porter 가 공통에 만든 뒤 python tools/common_contract.py addition-done --id <id>. "
                                  "업무 패키지에 임시 구현·복제하지 않는다 (pipeline-core §17)"))
        return result_of("common-integrity", f, ev)
    td = ctx["target_dir"]
    if not td or not os.path.isdir(td):
        return result_of("common-integrity", f, ev)
    asis = (cfg.get("asis") or {}).get("source_dir")
    if asis and not os.path.isabs(asis):
        asis = os.path.normpath(os.path.join(ROOT, asis))
    repo = meta.get("repo") if isinstance(meta.get("repo"), dict) else {}
    files = [p for p in (repo.get("changed_files") or []) if isinstance(p, str)]
    if sl == "common-port":
        found = ccm.fulfillment_findings(td, data) if done else []
    elif meta.get("stage") == 3:
        found = []   # 공통화 단계는 공통 영역을 고칠 수 있는 유일한 자리다
    else:
        entry, _sp = slice_entry(sl)
        mpaths = (cfg.get("project") or {}).get("module_paths")
        found = ccm.integrity_findings(sl, files, td, data, asis, (entry or {}).get("module"),
                                       mpaths if isinstance(mpaths, dict) else None)
    for sev, where, msg, act in found[:PRODUCTIZATION_SHOW]:
        f.append(finding(sev, where, msg, act))
    if len(found) > PRODUCTIZATION_SHOW:
        f.append(warn("common-integrity", f"외 {len(found) - PRODUCTIZATION_SHOW}건",
                      "python tools/common_contract.py check 로 전체를 본다"))
    return result_of("common-integrity", f, ev)


BACKEND_SPEC_EXT = (".java", ".kt", ".groovy", ".py", ".sql")


def stage_spec_count(manifest, stage):
    """잠금 매니페스트에서 이 단계가 실행해야 할 spec 건수.

    한 slice 매니페스트에 서버(2단계)와 화면(4단계) spec 이 함께 잠긴다. 4단계 spec 을 먼저 잠그면
    2단계 레포트가 화면 spec 까지 돌리라는 FAIL 을 받았다(실측). 파일별 건수(tests)가 있으면 단계 몫만 센다 -
    서버 쪽은 백엔드 확장자 파일, 화면 쪽은 그 밖. 파일별 건수가 없으면 종전대로 전체.
    """
    total = int(manifest.get("test_count") or 0)
    tests = manifest.get("tests")
    if stage not in (2, 4) or not isinstance(tests, dict) or not tests:
        return total
    backend = sum(int(n or 0) for p, n in tests.items() if str(p).lower().endswith(BACKEND_SPEC_EXT))
    return backend if stage == 2 else total - backend


def spec_failures_split(meta, spec_gates, base):
    """잠긴 spec 실패를 '다른 열린 RR 의 구현 전 spec' 과 나머지로 가른다.

    배경(실측): 한 slice 에 여러 RR 의 spec 이 잠기면, 아직 구현되지 않은 다른 RR 의 spec 실패 때문에 다 끝난 RR 도
    2단계 게이트를 닫지 못했다. 면제는 아래가 모두 기계로 확인될 때만 한다 — 손으로 쓴 기준선 파일은 보지 않는다.
      (1) 그 spec 게이트의 결과 파일(JUnit XML)에서 실패 testcase 를 이름으로 읽는다(결과 파일이 없으면 면제 없음)
      (2) testcase classname 이 잠긴 spec 파일 정확히 하나와 맞는다(모든 잠금 매니페스트에서 찾는다)
      (3) 그 파일의 잠금 매니페스트에 RR 대응(rr)이 있다 — 잠글 때 --rr 로 적거나 사람이 tag-rr 로 적은 것
      (4) 그 RR 이 이 레포트의 rr_ids(이번에 처리한 RR)가 아니다. rr_ids 가 비면 이번 RR 을 알 수 없어 면제하지 않는다
      (5) 요구서 status 가 open·in_progress 다(닫힌 RR 의 spec 은 통과해야 한다)
    반환: (exempt {RR: {"status", "cases": [이름…], "errors": 오류 건수}}, rest [(이름, 사유)…])
    """
    import _junit
    import spec_lock
    this = {x.strip() for x in (meta.get("rr_ids") or []) if isinstance(x, str) and x.strip()}
    manifests = spec_lock.all_manifests()
    exempt, rest, rr_cache = {}, [], {}
    for i, g in enumerate(spec_gates):
        declared = g.get("failures") if isinstance(g.get("failures"), int) else 0
        if declared <= 0:
            continue
        label = f"spec 게이트 {i + 1}번째"
        results = g.get("results")
        files = (_junit.resolve(results, base) or _junit.resolve(results, ROOT)) if results else []
        if not files:
            rest.append((f"{label} 실패 {declared}건", "results(결과 파일)가 없어 실패 시험 이름을 알 수 없다"))
            continue
        cases = _junit.summarize(files)["failed_cases"]
        if declared > len(cases):
            rest.append((f"{label} 이름 없는 실패 {declared - len(cases)}건", "기재 실패 수가 결과 파일의 실패보다 많다"))
        for c in cases:
            name = f"{_junit.class_key(c['classname'])}.{c['name']}"
            if not this:
                rest.append((name, "rr_ids 가 비어 이번 RR 을 알 수 없다"))
                continue
            hits = [(sl, r) for sl, mm in manifests.items() for r in spec_lock.case_files(mm, c["classname"])]
            if not hits:
                rest.append((name, "잠긴 spec 파일과 대응하지 않는다"))
                continue
            if len(hits) > 1:
                rest.append((name, f"잠긴 spec 파일 {len(hits)}개와 겹쳐 가를 수 없다"))
                continue
            sl, r = hits[0]
            rr = str((manifests[sl].get("rr") or {}).get(r) or "").strip()
            if not rr:
                rest.append((name, f"잠금 매니페스트({sl})에 RR 대응이 없다"))
                continue
            if rr in this:
                rest.append((name, f"이번 RR({rr}) 의 spec 이다"))
                continue
            if rr not in rr_cache:
                rr_cache[rr] = spec_lock.rr_record(rr)
            rec = rr_cache[rr]
            if rec is None:
                rest.append((name, f"{rr} 요구서 파일이 없다"))
                continue
            if rec["status"] not in spec_lock.RR_PENDING_STATUSES:
                rest.append((name, f"{rr} 이 {rec['status'] or '상태 없음'} 이다 - 닫힌 RR 의 spec 은 통과해야 한다"))
                continue
            e = exempt.setdefault(rr, {"status": rec["status"], "cases": [], "errors": 0})
            e["cases"].append(name)
            e["errors"] += 1 if c.get("kind") == "error" else 0
    return exempt, rest


def hook_spec_lock(ctx):
    """잠긴 기대 동작 테스트(spec) — 해시가 그대로인지, spec 스위트를 전부 실행해 통과했는지 (tools/spec_lock.py).

    기대 동작 테스트는 behavior-spec-writer 가 구현 전에 AS-IS 동작 계약만 보고 쓰고 잠근다. developer 가 테스트를 고쳐
    통과시키는 자기 확인 편향을 막는다. config verification.locked_spec: required 면 잠금 없는 완료를 차단한다.
    실패가 모두 '다른 열린 RR 의 구현 전 spec' 으로 증명되면(spec_failures_split) 차단하지 않고 WARN 으로 드러낸다.
    config verification.spec_pending_rr: fail 이면 종전처럼 실패가 하나라도 있으면 차단한다.
    """
    meta = ctx["meta"]
    ev = [ctx["report"]]
    if not meta or meta.get("stage") not in (2, 4):
        return result_of("spec-lock", [], ev, skipped=True)
    sl = meta.get("slice")
    if sl in ("scaffold", "scaffold-fe", None, "", "all"):
        return result_of("spec-lock", [], ev, skipped=True)
    import spec_lock
    cfg = config()
    policy = (cfg.get("verification") or {}).get("locked_spec", "optional")
    done = meta.get("result") in ("done", "done_with_gaps")
    m = spec_lock.load_manifest(sl)
    if not m:
        if policy == "required" and done:
            # "잠기지 않았다" 와 "이 환경에 매니페스트가 없어 검사할 수 없다" 는 다른 주장이다.
            # spec 파일이 있으면 다른 작업 환경에서 잠근 것이므로 전자는 사실이 아니다
            # (실측 2026-10-06: 공통 선행 변환을 다른 PC 에서 끝낸 slice 에 이 문구가 나와 원인을 다시 조사했다).
            # 매니페스트는 workspace/ 에 있어 git 에 올라가지 않는다 — 기준선과 같은 공백이다.
            found = []
            try:
                if ctx["target_dir"] and os.path.isdir(ctx["target_dir"]):
                    found = spec_lock.discover(ctx["target_dir"], sl)
            except Exception:
                found = []
            if found:
                msg = (f"{sl} 의 기대 동작 테스트 {len(found)}개가 target 에 있는데 잠금 매니페스트가 이 작업 환경에 없다 "
                       "— 잠겼는지 검사할 수 없다(다른 환경에서 잠근 것으로 보인다)")
                # 사람이 "이 단계는 다른 환경에서 끝났다" 고 선언했으면(BG-01) 차단이 아니라 경고로 둔다 —
                # 선언 자체가 "확인하지 못한 것" 을 적게 하므로 숨지 않는다. 선언이 없으면 그대로 차단한다.
                rec = None
                try:
                    stt = load_yaml(STATE) if os.path.exists(STATE) else {}
                    k = "stage2_common_port" if sl == "common-port" else f"slices.{sl}.stage2_backend"
                    rec = elsewhere_record(stt, k)
                    if rec and elsewhere_errors(rec):
                        rec = None
                except Exception:
                    rec = None
                if rec:
                    return result_of("spec-lock", [warn(
                        "spec", msg + f" · 다른 환경 완료 선언이 있다({rec.get('declared_by')})",
                        f"선언이 적은 미확인 항목을 닫는다: {rec.get('not_verified_here')}")], ev)
                return result_of("spec-lock", [fail(
                    "spec", msg,
                    "매니페스트(workspace/<project>/specs/<slice>.lock.json)를 이 환경으로 가져온다. "
                    "workspace 는 git 에 올라가지 않으므로 환경이 둘 이상이면 저장소 안에 둘지 사람이 결정한다 "
                    "— 또는 state.yaml 에 done_elsewhere + elsewhere 선언을 둔다(사람만)")], ev)
            return result_of("spec-lock", [fail("spec", f"{sl} 의 기대 동작 테스트가 잠기지 않은 채 완료됐다",
                                                "behavior-spec-writer 로 spec 을 쓰고 python tools/spec_lock.py lock --slice <id> 후 구현한다")], ev)
        if policy != "off" and (cfg.get("project") or {}).get("mode") == "migration":
            return result_of("spec-lock", [warn("spec", f"{sl} 에 잠긴 기대 동작 테스트가 없다 — 자기 확인 편향을 막는 장치가 없다",
                                                "verification.locked_spec: required 를 권장")], ev)
        return result_of("spec-lock", [], ev, skipped=True)
    td = ctx["target_dir"]
    ev.append(spec_lock.manifest_path(sl))
    f = []
    if td and os.path.isdir(td):
        for kind, r, msg in spec_lock.verify(sl, td):
            f.append(fail(f"spec:{r}", msg, "잠긴 테스트를 원래대로 되돌리고 코드를 고친다. 테스트가 틀렸으면 사람이 unlock"))
    spec_gates = [g for g in meta.get("gates") or [] if isinstance(g, dict) and g.get("suite") == "spec"]
    if not spec_gates:
        f.append(fail("gates", "잠긴 기대 동작 테스트(spec 스위트) 실행 기록이 없다",
                      "gates[] 에 suite: spec 인 test 게이트(명령·결과 파일 포함)를 적는다"))
    else:
        ran = sum(g.get("test_count") or 0 for g in spec_gates if isinstance(g.get("test_count"), int))
        expected = stage_spec_count(m, meta.get("stage"))
        if ran < expected:
            f.append(fail("gates", f"잠긴 기대 동작 테스트(이 단계 몫) {expected}건 중 {ran}건만 실행됐다",
                          "spec 스위트 전체를 실행한다 (필터로 일부만 돌리지 않는다)"))
        failed = sum(g.get("failures") or 0 for g in spec_gates if isinstance(g.get("failures"), int))
        if failed and done:
            if (cfg.get("verification") or {}).get("spec_pending_rr", "exempt") != "exempt":
                f.append(fail("gates", f"기대 동작 테스트 실패 {failed}건인데 완료로 기록됐다"))
            else:
                exempt, rest = spec_failures_split(meta, spec_gates, td or ROOT)
                n_ex = sum(len(e["cases"]) for e in exempt.values())
                by_rr = ", ".join(f"{rr} {len(e['cases'])}건({e['status']}"
                                  + (f", 그중 오류 {e['errors']}건" if e["errors"] else "") + ")"
                                  for rr, e in sorted(exempt.items()))
                for rr, e in sorted(exempt.items()):
                    ev.append(f"spec 면제 {rr}({e['status']}) {len(e['cases'])}건: " + ", ".join(e["cases"][:5])
                              + (" 외" if len(e["cases"]) > 5 else ""))
                if rest:
                    head = "; ".join(f"{n} - {why}" for n, why in rest[:5]) + (" 외" if len(rest) > 5 else "")
                    f.append(fail("gates", f"기대 동작 테스트 실패 {failed}건인데 완료로 기록됐다 - 면제하지 못한 {len(rest)}건: {head}"
                                  + (f" (다른 열린 RR 의 구현 전 spec 으로 확인된 {n_ex}건: {by_rr})" if n_ex else ""),
                                  "이번 변경이 깬 것이면 고친다. 다른 열린 RR 의 구현 전 spec 이면 그 파일을 잠글 때 --rr 로 대응을 적는다"
                                  "(이미 잠긴 파일은 사람이 spec_lock.py tag-rr)"))
                else:
                    f.append(warn("spec:pending-rr",
                                  f"잠긴 spec 실패 {n_ex}건을 다른 열린 RR 의 구현 전 spec 으로 면제했다: {by_rr}",
                                  "그 RR 들이 구현되면 이 실패가 사라져야 한다. RR 을 닫은 뒤에도 실패하면 면제되지 않는다"))
    return result_of("spec-lock", f, ev)


def hook_visual(ctx):
    """브라우저 화면 검증 — 기준 이미지가 모두 승인됐고 픽셀 비교 실패(diff)가 없는지 (tools/visual.py).

    config verification.visual.enabled: true 일 때만. 4단계(slice)·5단계에서 본다.
    """
    meta = ctx["meta"]
    ev = [ctx["report"]]
    vc = (config().get("verification") or {}).get("visual") or {}
    if not meta or not vc.get("enabled") or meta.get("stage") not in (4, 5):
        return result_of("visual", [], ev, skipped=True)
    td = ctx["target_dir"]
    if not td or not os.path.isdir(td):
        return result_of("visual", [], ev, skipped=True)
    import visual
    sl = meta.get("slice")
    r = visual.pending(td, None if sl in (None, "", "all", "scaffold-fe") else sl)
    ev.append(f"baselines={r['baselines']} approved={r['approved']} pending={r['images']} tokens~{r['estimated_tokens']}")
    f = []
    if r["baselines"] == 0 and meta.get("stage") == 4 and sl not in ("scaffold-fe",):
        f.append(warn("visual", "이 slice 의 기준 이미지(toHaveScreenshot)가 없다", "화면·상태마다 Playwright 스크린샷 단언을 둔다"))
    for i in r["items"][:PRODUCTIZATION_SHOW]:
        msg = {"new-baseline": "승인되지 않은 새 기준 이미지", "changed-baseline": "승인 후 바뀐 기준 이미지",
               "failed-diff": "픽셀 비교 실패(diff)",
               "missing-baseline": "기준 이미지가 없다. 스냅샷 없음 실행은 actual 을 남기지 않는다",
               "orphan-baseline": "어느 화면 시험도 부르지 않는 기준 이미지"}[i["reason"]]
        f.append(fail(i["file"], msg, "ui-verifier 가 검토해 승인(python tools/visual.py approve)하거나 결함이면 RR"))
    return result_of("visual", f, ev)


PRODUCTIZATION_SHOW = 30   # 게이트 출력에 싣는 상세 건수 상한 (전체는 tools/quality.py 로 본다)


def added_line_numbers(td, base, rel):
    """base 이후(작업 트리 포함) rel 파일에서 새로 생기거나 바뀐 줄 번호 집합. git 이 실패하면 None."""
    out, _err = git(td, "diff", "-U0", "--no-color", base, "--", rel)
    if out is None:
        return None
    nums = set()
    for ln in out.splitlines():
        m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", ln)
        if m:
            start, cnt = int(m.group(1)), int(m.group(2) or "1")
            nums.update(range(start, start + cnt))
    return nums


def hook_productization(ctx):
    """생성 소스의 상품화 품질(Javadoc·로깅·traceId·Mapper 주석·콘솔 출력) — tools/quality.py 규칙으로 점검.

    이번 단계가 바꾼 파일(repo.changed_files)만 본다. 목록이 없으면 target_dir 전체를 본다.
    critical 은 항상 차단, major 는 config pipeline.gate.productization: strict 일 때 차단(기본은 경고).
    """
    meta = ctx["meta"]
    ev = [ctx["report"]]
    td = ctx["target_dir"]
    if not meta or not td or not os.path.isdir(td):
        return result_of("productization", [], ev, skipped=True)
    repo = meta.get("repo") if isinstance(meta.get("repo"), dict) else {}
    if repo.get("head") == "NOT_CHANGED":
        return result_of("productization", [], ev, skipped=True)
    files = [p for p in (repo.get("changed_files") or []) if isinstance(p, str)]
    import quality   # tools/ 가 sys.path[0] 이므로 같은 폴더 모듈로 불러온다
    # 이번 차수에 **새로 만든** 파일은 기존 부채 완화 대상이 아니다 (BG-10).
    # repo.base 가 있으면 git 으로 추가(A) 파일을 직접 계산한다 - 레포트에 새 칸을 요구하지 않는다.
    new_files, base = None, str(repo.get("base") or "").strip()
    if base:
        out, err = git(td, "diff", "--name-status", f"{base}...HEAD")
        if out is not None:
            added = [ln.split("	", 1)[1].strip() for ln in out.splitlines()
                     if ln[:1] == "A" and "	" in ln]
            new_files = [a for a in added if not files or a in files] or None
    res = quality.scan(td, files or None, new_files)
    mode = ((config().get("pipeline") or {}).get("gate") or {}).get("productization", "warn")
    strict = mode == "strict"
    f = []
    if new_files:
        f.append(info("productization", f"이번 차수 신규 파일 {len(new_files)}개 — major 를 완화하지 않는다 "
                                        f"(기준 {base[:12]})", ""))
    elif not base:
        f.append(info("productization", "repo.base 가 없어 신규 파일과 기존 파일을 구분하지 못했다 — "
                                        "기존 부채 완화가 신규 파일에도 적용된다",
                      "pa-meta 의 repo.base 에 웨이브 시작 커밋을 적는다"))
    # 기존 파일의 손대지 않은 줄에 원래 있던 이모지는 이번 변경이 만든 것이 아니다 - 차단하지 않고 경고로 남긴다.
    # 실측(brownfield): 공유 브랜치의 다른 개발자가 쓴 수동 DDL 묶음 주석 이모지 때문에, 그 파일에 한 줄 더한 slice 가
    # 막혔고 남의 줄을 고치는 것도 금지라 풀 길이 없었다. 이번에 더한 줄의 이모지는 그대로 차단한다. 정리는 9단계 몫이다.
    added_cache = {}

    def preexisting(it):
        if it["rule"] != "NO-EMOJI" or not base or it.get("new_file"):
            return False
        rel = it["file"]
        if rel not in added_cache:
            added_cache[rel] = added_line_numbers(td, base, rel)
        added = added_cache[rel]
        return added is not None and it["line"] not in added

    for it in res["findings"][:PRODUCTIZATION_SHOW]:
        old_line = preexisting(it)
        block = not old_line and (it["severity"] == "critical"
                                  or ((strict or it.get("new_file")) and it["severity"] == "major"))
        f.append(finding("FAIL" if block else "WARN", f"{it['file']}:{it['line']}",
                         f"{it['rule']} {it['detail']}" + (" (기존 줄 - 이번 변경 아님)" if old_line else ""),
                         quality.RULES[it["rule"]][2]))
    rest = len(res["findings"]) - PRODUCTIZATION_SHOW
    if rest > 0:
        f.append(warn("productization", f"외 {rest}건 생략",
                      f"python tools/quality.py {td} --format json 으로 전체를 본다"))
    cov = {k: v for k, v in res["coverage"].items() if v is not None}
    ev.append(f"quality mode={res['mode']} strict={strict} counts={res['counts']} coverage={cov}")
    return result_of("productization", f, ev)


def hook_datasource_ddl(ctx):
    """데이터소스 지도(knowledge/DATASOURCES.yaml) — 지도 규격·비밀정보, 그리고 외부 데이터소스 테이블을 우리 DB 에
    CREATE(TABLE·VIEW·SYNONYM) 하지 않았는지 (tools/datasources.py, pipeline-core §22).

    배경(실측): 외부 데이터소스 쿼리가 이관 대상과 같은 이름의 테이블을 써서 "이관 대상 DB 에 있으면 이관" 한 축만으로는
    외부 쿼리를 대상 방언으로 바꾸고 외부 테이블을 우리 DB 에 만들 위험이 있었다. 지도가 없으면 migration 에서만 WARN.
    """
    ev = [ctx["report"]]
    import datasources as dsm
    path = dsm.datasources_path()
    mode = (config().get("project") or {}).get("mode")
    if not os.path.exists(path):
        if mode == "migration":
            return result_of("datasource-ddl", [warn("DATASOURCES", "데이터소스 지도가 없어 외부 테이블 CREATE 검사를 건너뛰었다",
                                                      "0단계에서 templates/DATASOURCES.yaml 로 knowledge/DATASOURCES.yaml 을 만든다")], ev)
        return result_of("datasource-ddl", [], ev, skipped=True)
    ev.append(path)
    data = dsm.load(path)
    errs, warns = dsm.validate(data, dsm.base_dir(path))
    f = [fail("DATASOURCES.yaml", e, "지도를 고친다: python tools/datasources.py validate") for e in errs]
    f += [warn("DATASOURCES.yaml", w) for w in warns]
    meta = ctx["meta"] or {}
    stage = meta.get("stage") if isinstance(meta.get("stage"), int) else ctx["stage"]
    td = ctx["target_dir"]
    if errs or stage in (0, 1) or not td or not os.path.isdir(td):
        return result_of("datasource-ddl", f, ev)
    repo = meta.get("repo") if isinstance(meta.get("repo"), dict) else {}
    files = [p for p in (repo.get("changed_files") or []) if isinstance(p, str)]
    res = dsm.scan_ddl(td, data, dsm.base_dir(path), files or None)
    shown = 0
    for it in res["findings"]:
        if it["severity"] == "info" or shown >= PRODUCTIZATION_SHOW:
            continue
        shown += 1
        if it["severity"] == "critical":
            f.append(fail(f"{it['file']}:{it['line']}", it["detail"],
                          "외부 데이터소스 테이블은 만들지 않는다 — 그 데이터소스 연결로 원래 방언 그대로 실행한다. "
                          "실제로 우리 DB 소유(수신·합침)면 지도의 main.inbound_tables·merged_tables 에 근거와 함께 올린다"))
        else:
            f.append(warn(f"{it['file']}:{it['line']}", it["detail"]))
    rest = res["counts"]["critical"] + res["counts"]["warn"] - shown
    if rest > 0:
        f.append(warn("datasource-ddl", f"외 {rest}건 생략", f"python tools/datasources.py check {td} 로 전체를 본다"))
    ev.append(f"datasource-ddl mode={res['mode']} files={res['scanned_files']} counts={res['counts']}")
    return result_of("datasource-ddl", f, ev)


CREATE_TABLE_RE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"]?(\w+)", re.I)


def hook_asis_table_reuse(ctx):
    """(migration) AS-IS 를 옮기는 slice 가 새 테이블을 만들지 않았는지 — 기존 테이블 재사용 원칙.

    배경(사용자 지시): 레거시 변환은 추가 요건·프로세스 변경이 없는 한 AS-IS 테이블을 그대로 쓴다.
    같은 용도의 테이블을 다른 이름으로 CREATE 하면 이관·운영 데이터가 갈라진다. 신규 기능 slice(AS-IS 없음)만 새 테이블을 만든다.
    판정: 변경 파일의 CREATE TABLE 마다 — slice 에 AS-IS 프로그램이 있으면, 그 테이블 이름을 언급한 판단(judgments)이 없을 때 FAIL.
    판단이 있어도 AS-IS DDL 에 비슷한 이름이 있으면 WARN(같은 용도인지 다시 본다).
    """
    ev = [ctx["report"]]
    meta = ctx["meta"] or {}
    mode = (config().get("project") or {}).get("mode")
    stage = meta.get("stage") if isinstance(meta.get("stage"), int) else ctx["stage"]
    td = ctx["target_dir"]
    if mode != "migration" or stage not in (2, 3) or not td or not os.path.isdir(td):
        return result_of("asis-table-reuse", [], ev, skipped=True)
    repo = meta.get("repo") if isinstance(meta.get("repo"), dict) else {}
    sqls = [p for p in (repo.get("changed_files") or []) if isinstance(p, str) and p.lower().endswith(".sql")]
    # repo.base 가 있으면 이번 차수에 **더한 줄** 의 CREATE TABLE 만 본다. 통합 초기화 스크립트처럼 원래 AS-IS 표를
    # 전부 CREATE 하던 파일에 ALTER 한 줄을 더해도 파일 전체의 CREATE 가 새 표로 잡히던 것을 막는다.
    base = str(repo.get("base") or "").strip()
    created = []
    for rel in sqls:
        fp = rel if os.path.isabs(rel) else os.path.join(td, rel)
        if not os.path.isfile(fp):
            continue
        text = None
        if base and not os.path.isabs(rel):
            out, _err = git(td, "diff", "-U0", f"{base}...HEAD", "--", rel)
            if out is not None:
                text = "\n".join(ln[1:] for ln in out.splitlines()
                                 if ln.startswith("+") and not ln.startswith("+++"))
        if text is None:
            with open(fp, encoding="utf-8", errors="ignore") as fh:
                text = fh.read()
        for m in CREATE_TABLE_RE.finditer(text):
            created.append((rel, m.group(1)))
    if not created:
        return result_of("asis-table-reuse", [], ev)
    entry, _ = slice_entry(meta.get("slice"))
    asis = (entry or {}).get("asis") or {}
    has_asis = any(v for v in (asis.values() if isinstance(asis, dict) else [asis]) if v)
    jtext = json.dumps(meta.get("judgments") or [], ensure_ascii=False).lower()
    asis_names = set()
    for fp in glob.glob(os.path.join(td, "**", "*asis*ddl*", "*.sql"), recursive=True):
        with open(fp, encoding="utf-8", errors="ignore") as fh:
            asis_names |= {m.group(1).lower() for m in CREATE_TABLE_RE.finditer(fh.read())}
    f = []
    for rel, name in created:
        low = name.lower()
        similar = sorted(a for a in asis_names if a != low and (a.replace("_", "") in low.replace("_", "")
                                                              or low.replace("_", "") in a.replace("_", "")))
        if low in asis_names:
            f.append(fail(rel, f"AS-IS 테이블 {name} 을 다시 CREATE 한다",
                          "기존 DDL(AS-IS ddl 디렉터리)의 테이블을 그대로 쓴다. 컬럼 추가는 ALTER 로, 근거와 함께"))
        elif has_asis and low not in jtext:
            f.append(fail(rel, f"AS-IS 변환 slice 가 새 테이블 {name} 을 만든다 - 근거 판단(judgments) 없음",
                          "기존 테이블을 쓴다. 정말 새 요건이면 그 테이블 이름과 요구사항 근거를 judgments 에 적는다"))
        elif similar:
            f.append(warn(rel, f"새 테이블 {name} 이 AS-IS 테이블과 이름이 비슷하다: {', '.join(similar[:3])}",
                          "같은 용도면 AS-IS 테이블을 쓴다"))
    ev.append(f"CREATE TABLE {len(created)}건, slice AS-IS 있음={has_asis}, AS-IS 테이블 {len(asis_names)}개")
    return result_of("asis-table-reuse", f, ev)


def latest_unit_meta(stage, slice_id, unit):
    rp = find_report(stage, slice_id, unit)
    if not rp:
        return None, None
    meta, _err = extract_meta(rp)
    return meta, rp


def unit_state(st, slice_id, unit, stage):
    key = {2: "stage2_backend", 4: "stage4_frontend"}.get(stage)
    node = (((st.get("slices") or {}).get(slice_id) or {}).get("units") or {}).get(unit) or {}
    return node.get(key) if key else None


def hook_unit_scope(ctx):
    """큰 slice 를 업무 프로세스 기준 unit 으로 나눈 경우의 범위·완결성 (tools/slice_units.py).

    unit 레포트(meta.unit): 선행 unit 이 끝났는지, 배정된 AS-IS(프로그램·메서드·statement)를 asis_covered 에 빠짐없이 적었는지.
    행렬은 methods 키가 없는 옛 형식도 읽는다(slice_units.load_assignment).
    slice 레포트(2·4단계): 모든 unit 완료, unit 레포트들의 asis_covered 합이 배정 전체를 덮는지, (2단계) 흐름 테스트 실행.
    5단계: 흐름 id 를 인용한 테스트가 있는지(경고).
    """
    meta = ctx["meta"]
    ev = [ctx["report"]]
    if not meta or meta.get("stage") not in (2, 4, 5):
        return result_of("unit-scope", [], ev, skipped=True)
    sl = meta.get("slice")
    entry, spath = slice_entry(sl)
    unit = meta.get("unit") or ""
    if entry is None or not entry.get("units"):
        if unit:
            return result_of("unit-scope", [fail("unit", f"{sl} 에 units 가 없는데 unit 레포트({unit})다",
                                                 "slices.yaml 에 units 를 정의하고 승인받는다")], ev)
        return result_of("unit-scope", [], ev, skipped=True)
    import slice_units as su
    ev.append(spath)
    units = {u.get("id"): u for u in su.units_of(entry)}
    assignment, apath = su.load_assignment(entry)
    if apath:
        ev.append(apath)
    stage = meta.get("stage")
    done = meta.get("result") in ("done", "done_with_gaps")
    f = []
    try:
        st = load_yaml(STATE) if os.path.exists(STATE) else {}
    except Exception:
        st = {}
    if unit:
        if unit not in units:
            return result_of("unit-scope", [fail("unit", f"{sl} 에 unit {unit} 이 없다")], ev)
        if stage == 5:
            return result_of("unit-scope", [fail("unit", "5단계는 slice 단위로 돈다 (unit 레포트 없음)")], ev)
        for d in sorted(su.transitive_deps(list(units.values())).get(unit, set())):
            ds = unit_state(st, sl, d, stage)
            if ds != "done":
                f.append(fail(f"depends_on.{d}", f"선행 unit {d} 가 끝나지 않았다 (state: {ds or '없음'})",
                              f"python tools/slice_units.py order --slice {sl} 순서대로 돈다"))
        if stage == 2:
            # 배정 항목: 클래스 통째(File.java)·메서드 단위(File.java#메서드)·statement. 메서드는 .java 유무를 같게 본다
            want = {su.norm_item(x) for x in su.unit_items(assignment, unit)}
            got = {su.norm_item(x) for x in (meta.get("asis_covered") or [])}
            missing = sorted(want - got)
            if missing and done:
                f.append(fail("asis_covered", f"unit {unit} 에 배정된 AS-IS {len(missing)}건을 다뤘다는 기록이 없다: "
                                              + ", ".join(missing[:10]) + (" …" if len(missing) > 10 else ""),
                              "변환했으면 pa-meta asis_covered 에 적고, 못 했으면 result 를 done 으로 두지 않는다"))
            other = {}
            for uid in units:
                if uid != unit:
                    for x in su.unit_items(assignment, uid):
                        other[su.norm_item(x)] = uid
            for x in sorted(got):
                if x in other:
                    f.append(warn(f"asis_covered.{x}", f"{x} 는 unit {other[x]} 소유다 — 범위를 벗어났다",
                                  "다른 unit 의 AS-IS 는 읽기만 한다. 공유가 필요하면 core 로 올리는 재분할을 요청한다"))
        return result_of("unit-scope", f, ev)

    # slice 단위 레포트
    flows = [fl for fl in (entry.get("flows") or []) if isinstance(fl, dict) and fl.get("id")]
    if stage in (2, 4) and done:
        for uid in units:
            us = unit_state(st, sl, uid, stage)
            if us != "done":
                f.append(fail(f"units.{uid}", f"unit {uid} 가 끝나지 않았다 (state: {us or '없음'})",
                              "slice 는 모든 unit 이 게이트를 통과한 뒤에만 완료한다"))
    if stage == 2 and done:
        covered = set()
        for uid in units:
            um, _rp = latest_unit_meta(stage, sl, uid)
            covered |= {su.norm_item(x) for x in ((um or {}).get("asis_covered") or [])}
        want = set()
        for uid in units:
            want |= {su.norm_item(x) for x in su.unit_items(assignment, uid)}
        missing = sorted(want - covered)
        if missing:
            f.append(fail("asis_covered", f"AS-IS 전수 대조: {len(missing)}건이 어느 unit 레포트에도 없다: "
                                          + ", ".join(missing[:10]) + (" …" if len(missing) > 10 else ""),
                          "빠진 항목을 소유 unit 에서 변환하고 그 unit 레포트의 asis_covered 에 적는다"))
        if not apath and (config().get("project") or {}).get("mode") == "migration":
            f.append(warn("matrix", "unit 배정 행렬이 없어 slices.yaml 선언만으로 대조했다",
                          f"python tools/slice_units.py matrix --slice {sl}"))
    if flows and stage in (2, 5):
        td = ctx["target_dir"]
        text = collect_test_text(td) if td and os.path.isdir(td) else ""
        blocking = stage == 2 and done
        if stage == 2:
            fg = [g for g in meta.get("gates") or [] if isinstance(g, dict) and g.get("suite") == "flow"]
            ran = sum(g.get("test_count") or 0 for g in fg if isinstance(g.get("test_count"), int) and g.get("exit_code") == 0)
            if not ran and done:
                f.append(fail("gates", "unit 을 가로지르는 흐름 테스트(suite: flow) 실행 기록이 없다",
                              "flows 의 시나리오를 테스트로 만들어 gates[] 에 suite: flow 로 적는다"))
        if td and os.path.isdir(td):
            for fl in flows:
                if fl["id"] not in text:
                    f.append(finding("FAIL" if blocking else "WARN", f"flow.{fl['id']}",
                                     f"{fl['id']}({fl.get('name', '')}) 를 인용한 테스트가 없다 — unit 사이 이음매가 검증되지 않는다",
                                     "흐름 테스트의 @DisplayName·describe 에 flow id 를 적는다"))
    return result_of("unit-scope", f, ev)


def held(s):
    """slices.yaml 의 hold — 근거 부족으로 착수 보류. true 또는 사유 문자열."""
    return bool(isinstance(s, dict) and s.get("hold"))


def hold_text(s):
    reason = s.get("hold_reason") or (s.get("hold") if isinstance(s.get("hold"), str) else "")
    return f"근거 대기 hold{(' — ' + str(reason)) if reason else ''}"


def hook_slice_scope(ctx):
    """slice 의 착수 보류(hold)와 모듈 경계.

    hold: 근거가 모자라 착수를 보류한 slice 의 2·4단계 완료는 차단한다 (slices 승인·공통 계약 계산에는 포함된다).
    module: slice 에 module 이 있고 config project.module_paths 에 그 모듈 경로가 있으면, 변경 파일이 자기 모듈 경로와
            승인된 공통 경로(공통 계약 tobe·project.common_module 의 경로) 밖일 때 경고한다. 매핑이 없으면 검사하지 않는다.
    """
    meta = ctx["meta"]
    ev = [ctx["report"]]
    if not meta or meta.get("stage") not in (2, 4):
        return result_of("slice-scope", [], ev, skipped=True)
    sl = meta.get("slice")
    if sl in ("scaffold", "common-port", None, "") or str(sl).startswith("common"):
        return result_of("slice-scope", [], ev, skipped=True)
    entry, spath = slice_entry(sl)
    if not entry:
        return result_of("slice-scope", [], ev, skipped=True)
    ev.append(spath)
    f = []
    if held(entry) and meta.get("result") in ("done", "done_with_gaps"):
        f.append(fail("hold", f"{sl} 는 {hold_text(entry)} 인데 완료로 기록됐다",
                      "근거를 확보해 slices.yaml 의 hold 를 풀고(사람 승인) 다시 진행한다"))
    module = entry.get("module")
    proj = config().get("project") or {}
    mpaths = proj.get("module_paths") if isinstance(proj.get("module_paths"), dict) else {}
    if module and mpaths.get(module):
        own = [str(p) for p in (mpaths.get(module) if isinstance(mpaths.get(module), list) else [mpaths.get(module)])]
        allowed = list(own)
        cm = proj.get("common_module")
        if cm and mpaths.get(cm):
            allowed += [str(p) for p in (mpaths[cm] if isinstance(mpaths[cm], list) else [mpaths[cm]])]
        try:
            import common_contract as ccm
            data = ccm.load_contract() or {}
        except Exception:
            data = {}
        tobe = data.get("tobe") or {}
        allowed += [str(tobe.get("common_module") or "")]
        for k in ("shared_mapper_dir", "shared_mapper_dirs"):
            v = tobe.get(k)
            allowed += [str(p) for p in (v if isinstance(v, list) else [v]) if p]
        mc = tobe.get("module_common") if isinstance(tobe.get("module_common"), dict) else {}
        allowed += [str(p) for p in (mc.get(module) if isinstance(mc.get(module), list) else [mc.get(module)]) if p]
        allowed += [str(p) for p in (entry.get("existing_code") or []) if isinstance(p, str)]
        repo = meta.get("repo") if isinstance(meta.get("repo"), dict) else {}
        roots = [a.replace("\\", "/").strip("/") for a in allowed if a and a.strip("/")]
        outside = []
        for p in repo.get("changed_files") or []:
            if not isinstance(p, str):
                continue
            fr = p.replace("\\", "/").strip("/")
            if not any(fr == r or fr.startswith(r + "/") for r in roots):
                outside.append(p)
        for p in outside[:PRODUCTIZATION_SHOW]:
            f.append(warn(f"module.{module}", f"변경 파일 {p} 가 {module} 모듈 경로({', '.join(own)})·승인된 공통 경로 밖이다",
                          "다른 모듈 코드는 복사 규약(공통 계약 copy)을 따르거나, 공통이면 공통 요청(CR)으로 돌린다"))
        if len(outside) > PRODUCTIZATION_SHOW:
            f.append(warn(f"module.{module}", f"외 {len(outside) - PRODUCTIZATION_SHOW}건"))
    return result_of("slice-scope", f, ev)


CONSUMES_KEYS = ("item", "kind", "source")
CONSUMES_KINDS = ("class", "method", "mapper", "statement", "service")


def common_packages(proj):
    """TO-BE 에서 공통으로 인정하는 패키지 접두어. config `project.tobe_common_packages` 가 있으면 그것을 쓴다.

    없으면 `base_package` 에서 관례대로 유도한다 — `<base>.<common_module>` 과 `<base>.<module>.common`.
    (실측 관례: 모듈 안에도 공통이 있다. 전 모듈 공통과 한 모듈 공통이 둘 다 쓰인다)

    이름 주의: `asis.common_packages` 는 **AS-IS** 쪽 설정이고 뜻이 다르다
    (slice 패키지 아래에 있어도 공통으로 볼 AS-IS 패키지 — 공통 사용 행렬이 쓴다).
    둘을 섞지 않도록 이 키는 `tobe_` 를 붙였다.
    """
    given = proj.get("tobe_common_packages")
    if given:
        return [str(x) for x in (given if isinstance(given, list) else [given]) if str(x).strip()]
    base = str(proj.get("base_package") or "").strip(".")
    if not base:
        return []
    out = []
    cm = proj.get("common_module")
    if cm:
        out.append(f"{base}.{cm}")
    for m in (proj.get("modules") or []):
        out.append(f"{base}.{m}.common")
    return out


def hook_consumes(ctx):
    """slice 가 "이미 있는 공통에서 무엇을 소비하는가" 를 적었는지, 적은 것이 실제로 있는지 본다 (BG-08).

    greenfield 는 공통 사용 행렬이 "누가 무엇을 쓰는가" 를 계산하므로 slice 쪽에 소비 목록이 필요 없었다.
    brownfield(공통이 먼저 있고 slice 가 나중에 온다)에서는 **방향이 반대**라 계산할 수 없다 — slice 가 적어야 한다.
    적히지 않으면 (1) developer 가 공통에 있는 기능을 업무 안에 다시 만들고(실측된 §17 사고)
    (2) 공통을 고칠 때 영향 slice 를 역추적할 수 없고 (3) 8단계 공통 명세에 "어느 업무가 어느 공통을 쓰나" 가 빈다.
    """
    meta = ctx["meta"]
    ev = [ctx["report"]]
    if not meta or meta.get("stage") not in (2, 4):
        return result_of("consumes-integrity", [], ev, skipped=True)
    sl = meta.get("slice")
    if sl in ("scaffold", "common-port", None, "") or str(sl).startswith("common"):
        return result_of("consumes-integrity", [], ev, skipped=True)
    entry, spath = slice_entry(sl)
    if not entry:
        return result_of("consumes-integrity", [], ev, skipped=True)
    ev.append(spath)
    f = []
    proj = config().get("project") or {}
    cons = entry.get("consumes")
    try:
        import common_contract as ccm
        contract = ccm.load_contract() or {}
    except Exception:
        contract = {}
    external = contract.get("status") == "external"
    if cons is None:
        # 외부 확정 계약이면 행렬이 없으므로 소비 목록이 유일한 연결 수단이다 — 비면 경고한다.
        if external:
            f.append(warn("consumes", f"{sl} 에 consumes 가 없다 — 공통 계약이 외부 확정이라 사용 행렬이 없고 "
                                      "이 slice 가 어느 공통을 쓰는지 도구가 알 수 없다",
                          "slices.yaml 의 slice 에 consumes: [{item, kind, source}] 를 적는다 (주석은 도구가 읽지 못한다)"))
        else:
            f.append(info("consumes", f"{sl} 에 consumes 가 없다 — 공통 사용 행렬로 계산한다"))
        return result_of("consumes-integrity", f, ev)
    if not isinstance(cons, list):
        f.append(fail("consumes", f"{sl} 의 consumes 가 목록이 아니다", "consumes: [{item, kind, source}] 꼴로 적는다"))
        return result_of("consumes-integrity", f, ev)
    declared, seen = [], set()
    for i, it in enumerate(cons):
        where = f"{sl}.consumes[{i}]"
        if not isinstance(it, dict):
            f.append(fail("consumes", f"{where}: 항목이 사전(dict)이 아니다", "{item, kind, source} 를 적는다"))
            continue
        for k in CONSUMES_KEYS:
            if not str(it.get(k) or "").strip():
                f.append(fail("consumes", f"{where}: {k} 가 비었다",
                              "item(FQCN·Mapper statement) · kind · source(계약 id 또는 문서#절)"))
        kind = str(it.get("kind") or "")
        if kind and kind not in CONSUMES_KINDS:
            f.append(fail("consumes", f"{where}: kind 가 {'·'.join(CONSUMES_KINDS)} 중 하나가 아니다 ({kind})", ""))
        item = str(it.get("item") or "").strip()
        if item:
            if item in seen:
                f.append(warn("consumes", f"{where}: {item} 이 중복됐다", "한 번만 적는다"))
            seen.add(item)
            declared.append((item, kind, it))
    td = ctx["target_dir"]
    if td and os.path.isdir(td) and declared:
        try:
            methods, stmts, classes = ccm.scan_target_names(td)
        except Exception:
            methods, stmts, classes = set(), set(), set()
        if classes or methods or stmts:
            for item, kind, it in declared:
                if kind in ("mapper", "statement"):
                    # statement 는 namespace.id 로 모은다. slice 가 Mapper 인터페이스 표기(namespace#id)로 적어도
                    # 같은 statement 다(실측: 있는 statement 를 표기 차이로 '찾지 못했다' FAIL).
                    if item not in stmts and item.replace("#", ".") not in stmts:
                        f.append(fail("consumes", f"{sl} 가 소비한다고 적은 statement {item} 를 target 에서 찾지 못했다",
                                      "공통에 실제로 있는 statement 인지 확인한다 — 없으면 공통 요청(CR)"))
                elif "#" in item:
                    if item not in methods:
                        f.append(fail("consumes", f"{sl} 가 소비한다고 적은 {item} 를 target 에서 찾지 못했다",
                                      "공통에 실제로 있는지 확인한다 — 없으면 공통 요청(CR)"))
                elif item not in classes:
                    f.append(fail("consumes", f"{sl} 가 소비한다고 적은 클래스 {item} 를 target 에서 찾지 못했다",
                                  "공통에 실제로 있는지 확인한다 — 없으면 공통 요청(CR)"))
    # 적지 않은 공통을 쓰고 있지 않은가 — 변경 파일의 import 를 본다
    prefixes = common_packages(proj)
    repo = meta.get("repo") if isinstance(meta.get("repo"), dict) else {}
    if prefixes and td and os.path.isdir(td):
        undeclared = {}
        for rel in (repo.get("changed_files") or []):
            if not isinstance(rel, str) or not rel.endswith(".java"):
                continue
            ap = os.path.join(td, rel.replace("/", os.sep))
            if not os.path.isfile(ap):
                continue
            try:
                text = open(ap, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            for m in re.finditer(r"^\s*import\s+(?:static\s+)?([\w.]+)\s*;", text, re.M):
                fqn = m.group(1)
                if not any(fqn == pre or fqn.startswith(pre + ".") for pre in prefixes):
                    continue
                cls = fqn.rsplit(".", 1)[0] if fqn.rsplit(".", 1)[-1][:1].islower() else fqn
                if cls in seen or fqn in seen:
                    continue
                undeclared.setdefault(cls, []).append(rel)
        for cls, files in sorted(undeclared.items())[:PRODUCTIZATION_SHOW]:
            f.append(warn("consumes", f"{sl} 가 공통 {cls} 를 쓰는데 consumes 에 없다 ({files[0]} 등 {len(files)}파일)",
                          "consumes 에 적는다 — 적지 않은 공통은 공통을 고칠 때 영향 slice 에서 빠진다"))
        if len(undeclared) > PRODUCTIZATION_SHOW:
            f.append(warn("consumes", f"외 {len(undeclared) - PRODUCTIZATION_SHOW}건"))
    return result_of("consumes-integrity", f, ev)


# ---------------------------------------------------------------- 화면 주소 (routes-match)

ROUTE_SRC_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".vue", ".svelte")
# 라우트 정의가 아닌 곳 - 의존성·빌드 산출물·시험 코드. 시험(잠긴 spec 포함)에만 주소가 있으면 라우트가 없는 것이다.
ROUTE_SKIP_DIRS = {"node_modules", "dist", "build", "target", "out", "coverage", ".git", ".next", ".nuxt",
                   "__spec__", "__tests__", "__mocks__", "e2e", "test", "tests"}
ROUTE_TEST_FILE_RE = re.compile(r"\.(?:test|spec|stories)\.[cm]?[jt]sx?$|\.min\.js$")
ROUTE_PARAM_SEG_RE = re.compile(r"^(?::\w+\??|\{\w+\}|\[\w+\]|\*)$")
ROUTE_AREAS = ("user", "admin")
MENU_URI_COLUMNS = ("menu_uri", "menu_url")
_ROUTE_SCAN_CACHE = {}
# 문자열은 그대로 두고 // · /* */ 주석만 지운다(블록 주석의 줄바꿈은 남겨 줄 번호를 지킨다).
# 실측: 라우트 모듈 주석의 "다음 회차에 /dashboard/trend 를 더한다" 를 라우트로 보고 화면 없는 주소를 통과시켰다.
_JS_COMMENT_RE = re.compile(r"""('(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`)|(//[^\n]*)|(/\*.*?\*/)""",
                            re.S)


def strip_js_comments(text):
    def _rep(m):
        if m.group(1):
            return m.group(1)
        if m.group(2):
            return ""
        return "\n" * m.group(3).count("\n")
    return _JS_COMMENT_RE.sub(_rep, text)


def route_key(path):
    """주소 비교용 정규화 - 앞뒤 공백·끝 '/' 를 뗀다. 경로 변수 표기(:id·{id}·[id])는 하나로 모은다."""
    p = str(path or "").strip()
    if len(p) > 1:
        p = p.rstrip("/")
    segs = [(":param" if ROUTE_PARAM_SEG_RE.match(s) else s) for s in p.split("/")]
    return "/".join(segs)


def route_regex(path):
    """라우트 주소가 소스의 문자열 리터럴로 있는지 찾는 정규식. 따옴표 경계로 /a/b 가 /a/bc 에 맞지 않게 한다.

    경로 변수는 표기가 프레임워크마다 달라(:id · {id} · [id] · ${id}) 어느 것이든 맞춘다. 앞의 '/' 는 없어도 된다.
    """
    segs = [s for s in str(path).strip().strip("/").split("/") if s != ""]
    parts = []
    for s in segs:
        if ROUTE_PARAM_SEG_RE.match(s):
            parts.append(r"(?::\w+\??|\{\w+\}|\[\w+\]|\$\{[^}]+\}|\*)")
        else:
            parts.append(re.escape(s))
    body = "/".join(parts)
    return re.compile(r"(?<=[\"'`])/?" + body + r"/?(?=[\"'`?#])")


def normalize_routes(raw):
    """slices.yaml 의 routes 를 [{screen, path, area, menu_path, replaces}] 로 맞추고 형식 오류를 돌려준다.

    목록(권장) 또는 {화면ID: 주소} 사전 둘 다 받는다.
    """
    errs, out = [], []
    if isinstance(raw, dict):
        raw = [{"screen": k, "path": v} for k, v in raw.items()]
    if not isinstance(raw, list):
        return [], ["routes 가 목록이 아니다 - routes: [{screen, path, area, menu_path}] 꼴로 적는다"]
    for i, it in enumerate(raw):
        if not isinstance(it, dict):
            errs.append(f"routes[{i}]: 항목이 사전(dict)이 아니다")
            continue
        screen = str(it.get("screen") or "").strip()
        path = str(it.get("path") or "").strip()
        if not screen:
            errs.append(f"routes[{i}]: screen(화면 ID)이 비었다")
        if not path:
            errs.append(f"routes[{i}]: path(TO-BE 화면 주소)가 비었다")
        elif not path.startswith("/"):
            errs.append(f"routes[{i}]: path 가 '/' 로 시작하지 않는다 ({path})")
        rep = it.get("replaces") or []
        if isinstance(rep, str):
            rep = [rep]
        out.append({"screen": screen, "path": path, "area": str(it.get("area") or "").strip(),
                    "menu_path": str(it.get("menu_path") or "").strip(),
                    "replaces": [str(x).strip() for x in rep if str(x).strip()]})
    return out, errs


def route_scan(td, roots=None):
    """target 의 프론트 소스(시험 제외)와 SQL 파일을 한 번 읽어 둔다. {'fe': [(rel, text)], 'sql': [(rel, text)]}."""
    key = (td, tuple(roots or ()))
    if key in _ROUTE_SCAN_CACHE:
        return _ROUTE_SCAN_CACHE[key]
    globs = ((config().get("conventions") or {}).get("route_globs") or [])
    fe, sql = [], []
    if globs:
        cands = set()
        for g in globs:
            cands.update(glob.glob(os.path.join(td, g), recursive=True))
        files = sorted(c for c in cands if os.path.isfile(c))
        walk = [(os.path.dirname(p), [], [os.path.basename(p)]) for p in files]
        sql_walk = os.walk(td)
    else:
        # 생성기를 미리 펼치지 않는다 - 펼치면 아래의 폴더 가지치기(node_modules 등)가 듣지 않는다
        bases = [os.path.join(td, r) if r else td for r in (roots or [""])]
        walk = itertools.chain.from_iterable(os.walk(b) for b in bases if os.path.isdir(b))
        sql_walk = os.walk(td)

    def _read(p):
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError:
            return None

    for dp, dns, fns in walk:
        if dns:
            dns[:] = [d for d in dns if d not in ROUTE_SKIP_DIRS]
        relp = safe_relpath(dp, td)
        if any(part in ROUTE_SKIP_DIRS for part in relp.split("/")):
            continue
        for fn in fns:
            if not fn.endswith(ROUTE_SRC_EXT) or ROUTE_TEST_FILE_RE.search(fn):
                continue
            t = _read(os.path.join(dp, fn))
            if t is not None:
                fe.append((fn if relp in (".", "") else relp + "/" + fn, strip_js_comments(t)))
    for dp, dns, fns in sql_walk:
        dns[:] = [d for d in dns if d not in ("node_modules", ".git", "dist", "build", "target", "out")]
        for fn in fns:
            if fn.lower().endswith(".sql"):
                t = _read(os.path.join(dp, fn))
                if t is not None and any(c in t.lower() for c in menu_uri_columns()):
                    sql.append((safe_relpath(os.path.join(dp, fn), td).replace("\\", "/"), t))
    res = {"fe": fe, "sql": sql}
    _ROUTE_SCAN_CACHE[key] = res
    return res


def menu_uri_columns():
    cols = (config().get("conventions") or {}).get("menu_uri_columns")
    if isinstance(cols, str):
        cols = [cols]
    return tuple(str(c).lower() for c in (cols or MENU_URI_COLUMNS))


def _sql_tuples(s):
    """VALUES 뒤의 (…), (…) 를 값 목록들로 쪼갠다. 따옴표 안의 쉼표·괄호는 값의 일부다."""
    rows, cur, val, depth, q, i = [], [], "", 0, False, 0
    while i < len(s):
        ch = s[i]
        if q:
            if ch == "'" and i + 1 < len(s) and s[i + 1] == "'":
                val += "'"
                i += 2
                continue
            if ch == "'":
                q = False
            else:
                val += ch
            i += 1
            continue
        if ch == "'":
            q = True
            val += "\x00"   # 따옴표 문자열 표시 (값이 문자열이었음을 남긴다)
        elif ch == "(":
            depth += 1
            if depth > 1:
                val += ch
        elif ch == ")":
            depth -= 1
            if depth == 0:
                cur.append(val.strip())
                rows.append(cur)
                cur, val = [], ""
            elif depth > 0:
                val += ch
        elif ch == "," and depth == 1:
            cur.append(val.strip())
            val = ""
        elif ch == ";" and depth == 0:
            break
        elif depth >= 1:
            val += ch
        elif depth == 0 and not ch.isspace() and ch != ",":
            break   # VALUES 목록이 끝났다
        i += 1
    return rows


def _select_list(s):
    """SELECT 뒤 값 목록을 맨 바깥 FROM·세미콜론 앞까지 잘라 준다. 따옴표·괄호 안의 FROM 은 끝으로 보지 않는다."""
    depth, q, i = 0, False, 0
    while i < len(s):
        ch = s[i]
        if q:
            if ch == "'" and i + 1 < len(s) and s[i + 1] == "'":
                i += 2
                continue
            if ch == "'":
                q = False
            i += 1
            continue
        if ch == "'":
            q = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and ch == ";":
            return s[:i]
        elif depth == 0 and s[i:i + 4].upper() == "FROM" and (i == 0 or not (s[i - 1].isalnum() or s[i - 1] == "_")) \
                and (i + 4 >= len(s) or not (s[i + 4].isalnum() or s[i + 4] == "_")):
            return s[:i]
        i += 1
    return s


def menu_seed_uris(text):
    """SQL 의 메뉴 시드에서 메뉴 주소 컬럼 값만 뽑는다 - INSERT (…cols…) VALUES (…) 와 UPDATE … SET col = '…'."""
    cols = menu_uri_columns()
    out = []
    for m in re.finditer(r"INSERT\s+(?:IGNORE\s+)?INTO\s+[`\"\w.]+\s*\(([^)]*)\)\s*VALUES\s*", text, re.I):
        names = [c.strip().strip('`"').lower() for c in m.group(1).split(",")]
        idx = [k for k, n in enumerate(names) if n in cols]
        if not idx:
            continue
        for row in _sql_tuples(text[m.end():]):
            for k in idx:
                if k < len(row) and row[k].startswith("\x00"):
                    v = row[k][1:].strip()
                    if v:
                        out.append(v)
    # INSERT (…cols…) SELECT 값, 값 … FROM … 모양(같은 주소 행이 없을 때만 넣는 멱등 시드)도 읽는다
    # (실측: 이 모양의 시드를 읽지 못해 맞는 메뉴 주소를 routes-match WARN 으로 오탐했다)
    for m in re.finditer(r"INSERT\s+(?:IGNORE\s+)?INTO\s+[`\"\w.]+\s*\(([^)]*)\)\s*SELECT\s+", text, re.I):
        names = [c.strip().strip('`"').lower() for c in m.group(1).split(",")]
        idx = [k for k, n in enumerate(names) if n in cols]
        if not idx:
            continue
        sel = _select_list(text[m.end():])
        rows = _sql_tuples("(" + sel + ")") if sel else []
        for k in idx:
            if rows and k < len(rows[0]) and rows[0][k].startswith("\x00"):
                v = rows[0][k][1:].strip()
                if v:
                    out.append(v)
    for c in cols:
        # 열 이름을 백틱·큰따옴표로 감싼 경우(`menu_uri` = …)도 읽는다 - 실측: 감싼 열을 놓쳐 맞는 시드를 오탐 WARN 했다
        # 단, WHERE·AND·OR·ON 바로 뒤의 비교는 찾는 조건이지 넣는 주소가 아니므로 뺀다 - 실측: SET 안 하위 SELECT 의
        # WHERE `menu_uri` = '<AS-IS 주소>' 를 시드 주소로 읽어 맞는 시드를 FAIL 했다
        for m in re.finditer(r"\b" + re.escape(c) + r"[`\"]?\s*=\s*'((?:[^']|'')*)'", text, re.I):
            before = re.sub(r"[`\"]?(?:\w+[`\"]?\.[`\"]?)?$", "", text[:m.start()]).rstrip()
            if re.search(r"\b(?:WHERE|AND|OR|ON)$", before, re.I):
                continue
            v = m.group(1).replace("''", "'").strip()
            if v:
                out.append(v)
    return out


def hook_routes_match(ctx):
    """4단계 - slice 의 화면 주소(slices.yaml routes)가 프론트 라우트 정의와 메뉴 시드(menu_uri)에 그대로 있는지 (pipeline-core §25).

    배경(실측): 화면 주소 규칙을 아무도 정하지 않아 4단계 developer 들이 프로필 기본값 `/<slice>/...` 를 그대로 써
    파이프라인 내부 이름(slice id)이 사용자 주소로 새어 나갔고, 메뉴 시드의 menu_uri 도 slice 마다 따로 만들었다.
    reviewer 도 gate 도 주소를 보지 않아 이미 반영된 화면을 RR 로 되돌려야 했다.
    판정:
      - routes 가 없으면 SKIPPED(화면이 있는 slice 면 경고) - 1단계가 0단계 주소 규칙으로 routes 를 정한다.
      - routes 의 형식 오류 FAIL, 주소가 프론트 소스(시험 제외)에 문자열로 없으면 FAIL.
      - 이번 변경 SQL 의 메뉴 시드 주소가 어느 slice 의 routes 에도 없으면 FAIL(repo.base 로 추가 줄을 가를 수 없으면 WARN).
      - menu_path 가 있는 화면이 메뉴 시드에 없으면 WARN, 종전 주소(replaces)의 흡수 라우트가 없으면 WARN,
        이번 변경 프론트 파일에 `/<slice id>` 로 시작하는 주소가 있는데 routes 가 그렇게 정하지 않았으면 WARN.
    """
    meta = ctx["meta"] or {}
    ev = [ctx["report"]]
    stage = meta.get("stage") if isinstance(meta.get("stage"), int) else ctx["stage"]
    if stage != 4:
        return result_of("routes-match", [], ev, skipped=True)
    sl = meta.get("slice") or ctx.get("slice")
    if not sl or str(sl).startswith("scaffold") or sl == "common-port":
        return result_of("routes-match", [], ev, skipped=True)
    entry, spath = slice_entry(sl)
    if not entry:
        return result_of("routes-match", [], ev, skipped=True)
    ev.append(spath)
    raw = entry.get("routes")
    if not raw:
        if entry.get("screens"):
            return result_of("routes-match", [warn(
                "routes", f"{sl} 에 화면이 있는데 slices.yaml routes 가 없어 화면 주소를 대조하지 못했다",
                "0단계 주소 규칙(brief §3-1)으로 slices.yaml 의 routes(screen·path·area·menu_path)를 정해 승인받는다 - "
                "주소를 slice id 로 지어내지 않는다")], ev, skipped=True)
        return result_of("routes-match", [], ev, skipped=True)
    routes, errs = normalize_routes(raw)
    f = [fail("routes", f"{sl}.{e}", "templates/slices.yaml 의 routes 예시대로 고친다") for e in errs]
    # unit 레포트면 그 unit 의 화면만 본다
    unit = meta.get("unit") or ctx.get("unit")
    if unit:
        for u in (entry.get("units") or []):
            if isinstance(u, dict) and u.get("id") == unit and u.get("screens"):
                ids = {str(s).split()[0] for s in u["screens"] if str(s).strip()}
                routes = [r for r in routes if r["screen"] in ids]
    areas = set(ROUTE_AREAS) | {str(m) for m in ((config().get("project") or {}).get("modules") or [])}
    for r in routes:
        if r["area"] and r["area"] not in areas:
            f.append(warn("routes", f"{sl}: {r['screen']} 의 area 가 {'·'.join(sorted(areas))} 중 하나가 아니다 ({r['area']})", ""))
    # 모든 slice 의 주소 - 메뉴 시드 역대조와 중복 선언에 쓴다
    data, _ = load_slices()
    known, owner = set(), {}
    for s in ((data or {}).get("slices") or []):
        if not isinstance(s, dict) or not s.get("routes"):
            continue
        rs, _e = normalize_routes(s.get("routes"))
        for r in rs:
            if not r["path"]:
                continue
            k = route_key(r["path"])
            known.add(k)
            known.update(route_key(x) for x in r["replaces"])
            if k in owner and owner[k] != s.get("id") and sl in (owner[k], s.get("id")):
                f.append(warn("routes", f"주소 {r['path']} 를 {owner[k]} 와 {s.get('id')} 가 함께 선언했다",
                              "화면 주소는 한 slice 만 소유한다"))
            owner.setdefault(k, s.get("id"))
    td = ctx["target_dir"]
    if not td or not os.path.isdir(td):
        f.append(warn("routes-match", "target_dir 이 없어 소스 대조를 하지 못했다", ""))
        return result_of("routes-match", f, ev)
    proj = config().get("project") or {}
    roots = None
    mp = proj.get("module_paths") or {}
    if entry.get("module") and isinstance(mp, dict) and mp.get(entry["module"]):
        own = mp[entry["module"]]
        roots = [str(x) for x in (own if isinstance(own, list) else [own])]
    scan = route_scan(td, roots)
    fe_text = [(rel, t) for rel, t in scan["fe"]]
    for r in routes:
        if not r["path"]:
            continue
        # 화면 영역(area)이 slice 모듈과 다르면 그 영역 모듈의 프론트도 찾는다.
        # 실측: 사용자 쪽 slice 의 관리자 화면(area admin)을 apps/user 에서만 찾아 정의가 있는데도 FAIL 이 났다.
        r_text = fe_text
        if roots is not None and r["area"] and isinstance(mp, dict) and mp.get(r["area"]) and r["area"] != entry.get("module"):
            extra = mp[r["area"]]
            r_text = fe_text + route_scan(td, [str(x) for x in (extra if isinstance(extra, list) else [extra])])["fe"]
        rx = route_regex(r["path"])
        if not any(rx.search(t) for _rel, t in r_text):
            f.append(fail(f"routes.{r['screen']}",
                          f"{sl} 의 화면 {r['screen']} 주소 {r['path']} 가 프론트 라우트 정의(시험 제외)에 문자열로 없다",
                          "라우트를 slices.yaml routes 의 주소 그대로(전체 주소 문자열) 정의한다. 주소를 바꿔야 하면 "
                          "routes 를 고쳐 다시 승인받는다 - 소스만 바꾸지 않는다"))
        for old in r["replaces"]:
            orx = route_regex(old)
            if not any(orx.search(t) for _rel, t in r_text):
                f.append(warn(f"routes.{r['screen']}",
                              f"종전 주소 {old} 를 받아 {r['path']} 로 넘기는 흡수 라우트(리다이렉트)가 프론트 소스에 없다",
                              "북마크·외부 링크가 깨지지 않게 흡수 라우트를 두거나, 서버(프록시)가 흡수하면 그 근거를 판단(JD)으로 남긴다"))
    # 메뉴 시드
    all_seed = set()
    for _rel, t in scan["sql"]:
        all_seed.update(route_key(u) for u in menu_seed_uris(t))
    menu_routes = [r for r in routes if r["menu_path"] and r["path"]]
    if all_seed:
        for r in menu_routes:
            if route_key(r["path"]) not in all_seed:
                f.append(warn(f"routes.{r['screen']}",
                              f"메뉴 위치({r['menu_path']})가 있는 화면 {r['screen']} 의 주소 {r['path']} 가 메뉴 시드 menu_uri 에 없다",
                              "메뉴 시드를 만들면 menu_uri 는 routes 의 path 와 같게 쓴다"))
    elif menu_routes:
        f.append(info("routes-match", "target 에 메뉴 시드(menu_uri 컬럼이 있는 SQL)가 없어 메뉴 주소 대조는 하지 않았다"))
    repo = meta.get("repo") if isinstance(meta.get("repo"), dict) else {}
    changed = [p.replace("\\", "/") for p in (repo.get("changed_files") or []) if isinstance(p, str)]
    base = str(repo.get("base") or "").strip()
    for rel in [p for p in changed if p.lower().endswith(".sql")]:
        ap = os.path.join(td, rel.replace("/", os.sep))
        if not os.path.isfile(ap):
            continue
        added = None
        if base:
            out, err = git(td, "diff", "-U0", f"{base}...HEAD", "--", rel)
            if out is not None:
                added = "\n".join(ln[1:] for ln in out.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
        try:
            text = added if added is not None else open(ap, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        for u in menu_seed_uris(text):
            if route_key(u) in known:
                continue
            msg = f"메뉴 시드 {rel} 의 menu_uri {u} 가 어느 slice 의 routes 에도 없다"
            act = "menu_uri 는 slices.yaml routes 의 path 와 같게 쓴다 - 다르면 routes 를 고쳐 승인받거나 시드를 고친다"
            if added is not None:
                f.append(fail("menu_uri", msg, act))
            else:
                f.append(warn("menu_uri", msg + " (repo.base 가 없어 기존 행과 이번 추가 행을 가르지 못했다)", act))
    # slice id 가 주소로 새었는가 - 이번 변경 프론트 파일만 본다 (기존 코드의 부채는 덮지 않는다, §24)
    declared_prefix = any(route_key(r["path"]).split("/")[1:2] == [str(sl)] for r in routes if r["path"])
    if not declared_prefix:
        leak = re.compile(r"(?<=[\"'`])/" + re.escape(str(sl)) + r"(?:/[^\"'`\s]*)?(?=[\"'`?#])")
        fe_changed = {rel: t for rel, t in fe_text if rel in changed}
        olds = {route_key(x) for r in routes for x in r["replaces"]}   # 흡수 라우트의 종전 주소는 새어 나간 것이 아니다
        for rel, t in sorted(fe_changed.items()):
            m = next((x for x in leak.finditer(t) if route_key(x.group(0)) not in olds), None)
            if m:
                f.append(warn("routes", f"{rel} 에 slice id 로 시작하는 주소 {m.group(0)} 가 있다 - routes 는 그렇게 정하지 않았다",
                              "slice id 는 파이프라인 내부 이름이다. 화면 주소는 slices.yaml routes 를 쓴다"))
    ev.append(f"routes {len(routes)}건, 프론트 소스 {len(fe_text)}파일, 메뉴 시드 {len(scan['sql'])}파일"
              + (f", 모듈 경로 {roots}" if roots else ""))
    return result_of("routes-match", f, ev)


def hook_contract_sync(ctx):
    """2·3·4단계 - 계약(OpenAPI)에서 만든 산출물(FE 타입 등)이 계약과 같은지 프로젝트가 정한 명령으로 확인한다.

    배경(실측): 계약 대조 시험이 응답 코드·본문 서술 회귀(401 서술 삭제)를 잡지 못했다. 계약에서 타입을 만드는
    도구에 비교 모드(--check)가 있으면 그것이 가장 싸고 넓은 검사다. 명령은 스택마다 달라 설정으로 받는다:
      pipeline.gate.contract_sync: {cmd: "<명령>", cwd: "<target_dir 기준 상대 경로>", timeout: 600}
    cmd 에 {slice} 를 쓰면 레포트의 slice 로 바꿔 그 slice 계약만 본다 - slice 가 없거나(3단계 공통 등)
    계약 파일(docs/api/<slice>.yaml)이 없으면 SKIPPED. 전체 대조는 다른 담당의 낡은 산출물까지 막으므로 slice 단위를 권한다.
    설정이 없으면 SKIPPED. 명령이 0 이 아니면 FAIL(출력 끝 몇 줄을 보인다).
    """
    meta = ctx["meta"] or {}
    ev = [ctx["report"]]
    stage = meta.get("stage") if isinstance(meta.get("stage"), int) else ctx["stage"]
    conf = ((config().get("pipeline") or {}).get("gate") or {}).get("contract_sync")
    if stage not in (2, 3, 4) or not conf:
        return result_of("contract-sync", [], ev, skipped=True)
    if isinstance(conf, str):
        conf = {"cmd": conf}
    td = ctx.get("target_dir") or target_dir() or ""
    cwd = os.path.join(td, conf.get("cwd") or "")
    cmd = str(conf.get("cmd") or "")
    if "{slice}" in cmd:
        sl = meta.get("slice") or ctx.get("slice")
        if not sl or not os.path.isfile(os.path.join(td, "docs", "api", f"{sl}.yaml")):
            return result_of("contract-sync", [], ev, skipped=True)
        cmd = cmd.replace("{slice}", str(sl))
    if not cmd or not os.path.isdir(cwd):
        return result_of("contract-sync", [warn("contract-sync", f"설정이 불완전하거나 폴더가 없다: {cwd}",
                                                "pipeline.gate.contract_sync 의 cmd·cwd 를 고친다")], ev)
    try:
        p = subprocess.run(cmd, cwd=cwd, shell=True, text=True, capture_output=True, check=False,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                           timeout=int(conf.get("timeout") or 600))
    except subprocess.TimeoutExpired:
        return result_of("contract-sync", [fail("contract-sync", f"시간 초과: {cmd}", "명령을 직접 돌려 원인을 본다")], ev)
    ev.append(f"{cmd} (cwd={cwd}) -> {p.returncode}")
    if p.returncode != 0:
        tail = " / ".join(((p.stdout or "") + (p.stderr or "")).strip().splitlines()[-5:])
        return result_of("contract-sync", [fail("contract-sync", f"계약과 생성 산출물이 다르다(종료 {p.returncode}): {tail}",
                                                "계약을 바꿨으면 생성 명령으로 산출물을 다시 만들고, 아니면 산출물을 계약에 맞춘다")], ev)
    return result_of("contract-sync", [], ev)


def hook_runtime_config(ctx):
    """(차세대) 2·3단계 - AS-IS 실행 자원 설정(스레드·연결 풀·시간 제한·업로드·세션)마다 TO-BE 대응이 판정됐는지 본다.

    배경(실측): AS-IS 스케줄러 pool-size 10 이 TO-BE 에서 키 없음 -> 프레임워크 기본값 1 로 조용히 바뀌어
    외부 DB 무응답 한 건이 모든 배치를 멈췄다. 키가 없는 차이는 diff·리뷰에 보이지 않으므로 AS-IS 쪽 전수표로 막는다.
    표: workspace/<project>/knowledge/ASIS_RUNTIME_CONFIG.yaml (tools/runtime_config.py scan·set).
    mode=migration 이 아니면 SKIPPED. 표가 없으면 WARN(0단계에서 만든다). 미판정·근거 누락이 있으면 FAIL.
    """
    ev = [ctx["report"]]
    meta = ctx["meta"] or {}
    stage = meta.get("stage") if isinstance(meta.get("stage"), int) else ctx["stage"]
    if stage not in (2, 3) or (config().get("project") or {}).get("mode") != "migration":
        return result_of("runtime-config", [], ev, skipped=True)
    import runtime_config as rcm
    path = rcm.default_out()
    if not os.path.isfile(path):
        return result_of("runtime-config", [warn("runtime-config", f"AS-IS 실행 자원 설정 인벤토리가 없다: {path}",
                                                 "python tools/runtime_config.py scan --asis <AS-IS> 로 만들고 항목마다 set 으로 판정한다")], ev)
    ev.append(path)
    bad = rcm.problems(rcm.load(path))
    if bad:
        head = ", ".join(f"{i}({why})" for i, why in bad[:5])
        return result_of("runtime-config", [fail("runtime-config", f"판정되지 않은 실행 자원 설정 {len(bad)}건: {head}",
                                                 "TO-BE 설정 키·프레임워크 기본값과 대조해 runtime_config.py set 으로 판정한다")], ev)
    return result_of("runtime-config", [], ev)


def hook_backend_lint(ctx):
    """2단계 - 대상 저장소에 백엔드 lint 설정(Checkstyle·Spotless·PMD·SpotBugs)이 있으면 그 실행 결과가 gates 에 있는지 본다.

    배경: 프론트엔드는 4단계가 eslint 를 늘 돌리지만, 백엔드는 대상 저장소에 lint 플러그인이 있어도 2단계가 돌리지 않았다.
    설정 감지는 tools/backend_lint.py. 설정이 없으면 SKIPPED(도구를 새로 넣는 것은 대상 저장소 소유자 결정).
    - gates 에 kind=lint 가 있으면 PASS(종료 코드는 gate-proof 가 본다)
    - 없고 not_executed 에 lint 사유가 있으면 WARN(기존 위반·도구 내려받기 불가 등 - 확인 필요 항목으로 올린다)
    - 둘 다 없으면 FAIL
    """
    ev = [ctx["report"]]
    meta = ctx["meta"] or {}
    stage = meta.get("stage") if isinstance(meta.get("stage"), int) else ctx["stage"]
    td = ctx.get("target_dir")
    if stage != 2 or not td or not os.path.isdir(td):
        return result_of("backend-lint", [], ev, skipped=True)
    import backend_lint
    found = backend_lint.detect(td)
    if not found:
        return result_of("backend-lint", [], ev, skipped=True)
    names = ", ".join(f"{x['tool']}({x['file']})" for x in found)
    ev.append(f"backend lint 설정: {names}")
    gates = meta.get("gates") if isinstance(meta.get("gates"), list) else []
    lint = [g for g in gates if isinstance(g, dict) and g.get("kind") == "lint"]
    if lint:
        return result_of("backend-lint", [info("gates", f"백엔드 lint 실행 기록 {len(lint)}건 - 설정 {names}")], ev)
    skipped_lint = [x for x in (meta.get("not_executed") or []) if "lint" in str(x).lower()]
    if skipped_lint:
        return result_of("backend-lint", [warn("not_executed", f"백엔드 lint 를 돌리지 않았다: {str(skipped_lint[0])[:120]}",
                                               "사유를 확인 필요 항목(gate.py oi new)으로 올린다")], ev)
    cmds = "; ".join(x["command"] for x in found)
    return result_of("backend-lint", [fail("gates", f"대상 저장소에 백엔드 lint 설정({names})이 있는데 gates 에 kind=lint 실행 기록이 없다",
                                           f"{cmds} 를 돌려 gates 에 적는다. 돌릴 수 없으면 not_executed 에 사유를 적는다")], ev)


HOOKS = {
    "report-meta": hook_report_meta,
    "gate-proof": hook_gate_proof,
    "repo-consistency": hook_repo_consistency,
    "coverage-axis": hook_coverage_axis,
    "traceability": hook_traceability,
    "open-items": hook_open_items,
    "judgments": hook_judgments,
    "state-consistency": hook_state_consistency,
    "cost-record": hook_cost_record,
    "secret-scan": hook_secret_scan,
    "productization": hook_productization,
    "test-evidence": hook_test_evidence,
    "no-emoji": hook_no_emoji,
    "common-integrity": hook_common_integrity,
    "spec-lock": hook_spec_lock,
    "visual": hook_visual,
    "unit-scope": hook_unit_scope,
    "slice-scope": hook_slice_scope,
    "consumes-integrity": hook_consumes,
    "datasource-ddl": hook_datasource_ddl,
    "asis-source": hook_asis_source,
    "asis-table-reuse": hook_asis_table_reuse,
    "routes-match": hook_routes_match,
    "contract-sync": hook_contract_sync,
    "runtime-config": hook_runtime_config,
    "backend-lint": hook_backend_lint,
}
PROFILES = {
    # 2·3·4단계: 빌드·테스트 증거와 git 실측까지
    "dev": ["report-meta", "gate-proof", "test-evidence", "repo-consistency", "coverage-axis", "traceability",
            "open-items", "judgments", "state-consistency", "cost-record", "secret-scan", "no-emoji", "productization",
            "common-integrity", "spec-lock", "visual", "unit-scope", "slice-scope", "consumes-integrity", "datasource-ddl", "asis-source", "asis-table-reuse",
            "routes-match", "contract-sync", "runtime-config", "backend-lint"],
    # 5·6·7단계: 검증 단계 — 결함은 RR, 미확인은 open item 으로 나갔는지
    "verify": ["report-meta", "gate-proof", "test-evidence", "coverage-axis", "open-items", "judgments",
               "state-consistency",
               "cost-record", "secret-scan", "no-emoji", "visual", "unit-scope", "datasource-ddl"],
    # 0·1단계 (datasource-ddl 은 지도 규격·비밀정보만 본다)
    "doc": ["report-meta", "open-items", "judgments", "state-consistency", "cost-record", "secret-scan", "no-emoji",
            "datasource-ddl", "asis-source"],
    # 8단계: 추적 체인이 끊기면 산출물이 비어 나온다 → 여기서는 차단
    "deliver": ["report-meta", "traceability", "open-items", "judgments", "state-consistency", "cost-record", "secret-scan",
                "no-emoji"],
    # 9단계: 납품 패키징 — 패키지 생성(코드 불변 검증)·패키지 빌드 실행 증거
    "package": ["report-meta", "gate-proof", "open-items", "judgments", "state-consistency", "cost-record", "secret-scan",
                "no-emoji"],
    "all": list(HOOKS),
}
STAGE_PROFILE = {0: "doc", 1: "doc", 2: "dev", 3: "dev", 4: "dev", 5: "verify", 6: "verify", 7: "verify", 8: "deliver",
                 9: "package"}


# ---------------------------------------------------------------- 명령

def check_target(args, meta):
    """검사할 작업 트리. --target > 레포트 pa-meta repo.dir(폴더가 있을 때) > 설정 target_dir.

    병렬 작업 트리에서 만든 레포트를 설정의 기본 트리로 검사하면 그 트리의 다른 상태(잠긴 spec 없음·
    정리 전 파일)로 거짓 FAIL 이 난다(실측). ingest_result 가 pa-meta repo.dir 에 실제 작업 트리를 적는다.
    """
    if getattr(args, "target", None):
        return os.path.abspath(args.target)
    repo = meta.get("repo") if isinstance(meta, dict) and isinstance(meta.get("repo"), dict) else {}
    d = str(repo.get("dir") or "").strip()
    # 절대 경로만 믿는다 - 상대 경로(예: "target")는 어디 기준인지 알 수 없어 설정 target_dir 을 쓴다
    if d and os.path.isabs(d) and os.path.isdir(d):
        return os.path.normpath(d)
    return target_dir()


def cmd_check(args):
    report, stage, profile, results, blocked = run_check(args)
    if args.format == "json":
        print(json.dumps({"schema": 1, "report": report, "stage": stage, "slice": args.slice, "unit": args.unit,
                          "profile": profile, "blocked": blocked, "results": results},
                         ensure_ascii=False, indent=2))
    else:
        print(f"레포트: {report}")
        print(f"프로파일: {profile} (stage {stage})")
        for r in results:
            print(f"[{r['result']}] {r['hook']}")
            for it in r["findings"]:
                print(f"    - {it['severity']} {it['field']}: {it['message']}")
                if it["action"]:
                    print(f"      → {it['action']}")
        # blocked·failed 레포트는 증거가 정합해도 완료 근거가 아니다 - "통과" 한 단어만 보고 완료로 읽는 일을 막는다
        # (실측: 시험 종료 코드 1 인 blocked 레포트에 "통과" 가 찍혀 developer 가 완료 근거로 오해할까 따로 경고했다)
        meta, _ = extract_meta(report)
        res = meta.get("result") if isinstance(meta, dict) else None
        if blocked:
            print("결과: 차단(FAIL)")
        elif res in ("blocked", "failed"):
            print(f"결과: 통과(기록 정합만) - result={res} 라 완료 근거가 아니다")
        else:
            print("결과: 통과")
    return 1 if blocked else 0


def resolve_report(args):
    report = getattr(args, "report", None)
    stage = args.stage
    if report and not os.path.isabs(report):
        report = os.path.normpath(os.path.join(ROOT, report))
    if not report:
        if stage is None:
            sys.exit("[gate] --report 또는 --stage 가 필요하다")
        report = find_report(stage, args.slice, args.unit)
        if not report:
            # 무엇이 있는지 보여 준다 — 파일명이 규약 형식을 벗어나면 자동 탐색이 못 찾는다(실측).
            # 종전에는 폴더 경로만 알려 줘서 "레포트를 안 썼나" 와 "이름이 다른가" 를 구분할 수 없었다.
            what = f"stage{stage} {args.slice or ''} {('unit ' + args.unit) if args.unit else ''}".strip()
            msg = [f"[gate] {what} 레포트를 찾지 못했다: {REPORTS}",
                   f"       찾은 이름 규칙: yymmddhhmm_stage{stage}_" +
                   (f"{args.slice}_unit-{args.unit}_*.md" if args.unit
                    else (f"{args.slice}_*.md" if args.slice else "*.md"))]
            try:
                near = sorted(os.path.basename(x) for x in glob.glob(os.path.join(REPORTS, "*.md")))
            except OSError:
                near = []
            if near:
                msg.append(f"       폴더의 레포트 {len(near)}개 (최근 5개):")
                msg += [f"         {n}" for n in near[-5:]]
                msg.append("       이름이 규칙과 다르면 --report <경로> 로 직접 준다")
            else:
                msg.append("       폴더에 .md 레포트가 없다 — 레포트를 먼저 쓴다")
            sys.exit(chr(10).join(msg))
    return report


def run_check(args):
    """검사를 돌려 (레포트, 단계, 프로파일, 결과 목록, 차단 여부) 를 돌려준다."""
    report = resolve_report(args)
    stage = args.stage
    meta, meta_error = extract_meta(report)
    if stage is None and meta and isinstance(meta.get("stage"), int):
        stage = meta["stage"]
    profile = args.profile or STAGE_PROFILE.get(stage, "all")
    ctx = {"report": report, "meta": meta, "meta_error": meta_error, "stage": args.stage,
           "slice": args.slice, "unit": args.unit, "target_dir": check_target(args, meta)}
    skip = set(args.skip or [])
    unknown = skip - set(HOOKS)
    if unknown:
        sys.exit(f"[gate] 알 수 없는 훅: {', '.join(sorted(unknown))}")
    results = [HOOKS[h](ctx) for h in PROFILES[profile] if h not in skip]
    blocked = any(r["result"] == "FAIL" for r in results)
    return report, stage, profile, results, blocked


def cmd_template(args):
    meta = {
        "schema": 1,
        "stage": args.stage,
        "slice": args.slice or "",
        **({"unit": args.unit, "asis_covered": []} if args.unit else {}),
        "iteration": 1,
        "agent": args.agent or "",
        "result": "done",
        "started_at": now_kst(),
        "finished_at": now_kst(),
        "repo": {"dir": target_dir() or "", "branch": "", "head": "", "base": "", "dirty": False,
                 "changed_files": []},
        "gates": [
            {"kind": "build", "command": "", "exit_code": 0, "executed_at": now_kst()},
            {"kind": "test", "command": "", "exit_code": 0, "executed_at": now_kst(),
             "axis": "unit", "test_count": 0, "failures": 0, "skipped": 0,
             "results": ["backend/build/test-results/test/*.xml"]},
        ],
        "open_items": [],
        "judgments": [],
        "rr_ids": [],
        "common_candidates": [],
        "not_executed": [],
        "risk_surface": [],
        # 빈 배열은 "벗어난 것이 없다" 는 선언이다 - 키 자체가 없으면 report-meta 가 FAIL 한다
        "deviations": [],
        "cost": {"duration_min": 0, "tool_calls": 0, "tokens_k": 0},
    }
    entry, _sp = slice_entry(args.slice)
    if entry and entry.get("units") and not args.unit and args.stage == 2:
        # unit 으로 나눈 slice 의 통합 레포트 — unit 을 가로지르는 흐름 테스트를 따로 적는다
        meta["gates"].append({"kind": "test", "suite": "flow", "command": "", "exit_code": 0, "executed_at": now_kst(),
                              "axis": "unit", "test_count": 0, "failures": 0, "skipped": 0, "results": []})
    print(META_START)
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    print(META_END)
    return 0


def cmd_finalize(args):
    """단계 마무리 검사: id 없는 확인 필요 항목이 있으면 일괄 채번 → 게이트 검사.
    출력은 문제만 짧게 — 오케스트레이터 문맥에 통과 훅 목록을 남기지 않는다 (pipeline-core §26)."""
    report = resolve_report(args)
    meta, err = extract_meta(report)
    if err:
        sys.exit(f"[gate] {err}")
    items = meta.get("open_items") or []
    if any(isinstance(it, dict) and not it.get("id") for it in items):
        import argparse as _ap
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_oi_import(_ap.Namespace(report=report, write=True))
        print(buf.getvalue().split("\n")[0])
    args.report = report
    args.skip = getattr(args, "skip", None)
    args.profile = None
    report, stage, profile, results, blocked = run_check(args)
    warns = 0
    for r in results:
        bad = [it for it in r["findings"] if it["severity"] in ("FAIL", "CRITICAL")]
        warns += sum(1 for it in r["findings"] if it["severity"] == "WARN")
        for it in bad:
            print(f"[FAIL] {r['hook']} {it['field']}: {it['message']}" + (f" → {it['action']}" if it["action"] else ""))
    if args.verbose:
        for r in results:
            for it in r["findings"]:
                if it["severity"] == "WARN":
                    print(f"[WARN] {r['hook']} {it['field']}: {it['message']}")
    print(f"게이트 {'차단(FAIL)' if blocked else '통과'} — {os.path.basename(report)} (훅 {len(results)}개, 경고 {warns}건"
          + ("" if args.verbose or not warns else ", 경고 내용은 --verbose") + ")")
    if not blocked:
        # state.py 는 --slice 를 slice 단위 단계(2·4·5)와 가짜 slice(단계 전체 항목)에만 받는다
        pseudo = args.slice in ("scaffold", "scaffold-fe", "common-port")
        with_slice = bool(args.slice) and (pseudo or stage in (2, 4, 5))
        print("다음: python tools/state.py set --stage " + str(stage)
              + (f" --slice {args.slice}" if with_slice else "")
              + (f" --unit {args.unit}" if args.unit and with_slice and not pseudo else "")
              + " --value done  (게이트를 다시 돌려 통과할 때만 기록한다)")
    return 1 if blocked else 0



def cmd_secrets(args):
    findings = []
    for target in args.paths:
        p = target if os.path.isabs(target) else os.path.normpath(os.path.join(ROOT, target))
        files = []
        if os.path.isdir(p):
            for ext in ("*.md", "*.txt", "*.json", "*.yaml", "*.yml", "*.log", "*.html"):
                files.extend(glob.glob(os.path.join(p, "**", ext), recursive=True))
        else:
            files.append(p)
        for fp in files:
            try:
                with open(fp, encoding="utf-8", errors="replace") as fh:
                    findings.extend(scan_secrets_text(fh.read(), safe_relpath(fp, ROOT)))
            except OSError as ex:
                print(f"[gate] 읽기 실패 {fp}: {ex}", file=sys.stderr)
    if args.format == "json":
        print(json.dumps({"findings": findings}, ensure_ascii=False, indent=2))
    else:
        for it in findings:
            print(f"- {it['field']}: {it['message']}")
        print(f"총 {len(findings)}건")
    return 1 if findings else 0


# ---------------------------------------------------------------- open item

def next_oi_id(items):
    nums = [int(m.group(1)) for i in items
            for m in [re.match(r"OI-(\d{4})$", str(i.get("id", "")))] if m]
    nxt = (max(nums) + 1) if nums else 1
    return f"OI-{max(nxt, numbering_start('OI')):04d}"


def cmd_oi(args):
    os.makedirs(WS, exist_ok=True)
    if args.oi_cmd == "import":
        return cmd_oi_import(args)
    if args.oi_cmd == "list":
        return oi_list(args, load_open_items()["items"])
    # new·set 은 open-items.yaml 을 읽고-고치고-쓴다. 병렬 에이전트가 서로의 기록을 덮어쓰지 않도록
    # 읽기부터 쓰기까지를 하나의 잠금 안에서 처리한다.
    with file_lock(OI_FILE):
        data = load_open_items()
        if args.oi_cmd == "new":
            return oi_new(args, data)
        if args.oi_cmd == "set":
            return oi_set(args, data)
    return 2


def oi_new(args, data):
    """확인 필요 항목 1건을 채번해 추가한다. (호출자가 OI_FILE 잠금을 잡고 있어야 한다)"""
    items = data["items"]
    if args.kind not in OI_KINDS:
        sys.exit(f"[gate] kind 는 {'|'.join(OI_KINDS)}")
    if args.severity not in SEVERITIES:
        sys.exit(f"[gate] severity 는 {'|'.join(SEVERITIES)}")
    if args.axis and args.axis not in AXES:
        sys.exit(f"[gate] axis 는 {'|'.join(AXES)}")
    oid = next_oi_id(items)
    rec = {"id": oid, "found_at": now_kst(), "stage": args.stage, "slice": args.slice or "",
           "kind": args.kind, "severity": args.severity, "summary": args.summary,
           "evidence": args.evidence, "target_stage": args.target, "axis": args.axis or "",
           "owner": args.owner or "", "rr_id": "", "status": "open",
           "approved_by": "", "expiry": "", "note": ""}
    items.append(rec)
    dump_yaml(OI_FILE, data)
    print(oid)
    print(OI_FILE)
    return 0


def oi_list(args, items):
    """확인 필요 항목을 조건으로 걸러 표로 출력한다. (읽기 전용이라 잠그지 않는다)"""
    rows = [i for i in items
            if (not args.status or i.get("status") == args.status)
            and (not args.slice or i.get("slice") == args.slice)
            and (args.target is None or str(i.get("target_stage")) == str(args.target))]
    if not rows:
        print("해당 항목 없음")
        return 0
    print(f"{'ID':<8} {'sev':<7} {'kind':<12} {'→단계':<6} {'상태':<10} slice / 요약")
    for i in rows:
        print(f"{i.get('id',''):<8} {i.get('severity',''):<7} {i.get('kind',''):<12} "
              f"{str(i.get('target_stage','')):<6} {i.get('status',''):<10} "
              f"{i.get('slice','')} / {str(i.get('summary',''))[:60]}")
    print(f"총 {len(rows)}건")
    return 0


def oi_set(args, data):
    """확인 필요 항목의 상태를 바꾼다. (호출자가 OI_FILE 잠금을 잡고 있어야 한다)"""
    if args.status not in OI_STATUSES:
        sys.exit(f"[gate] status 는 {'|'.join(OI_STATUSES)}")
    for i in data["items"]:
        if i.get("id") == args.id:
            i["status"] = args.status
            if args.rr:
                i["rr_id"] = args.rr
            if args.note:
                i["note"] = args.note
            # 본문 정정 - note 만으로는 summary·evidence 의 틀린 내용이 그대로 남는다.
            # 2026-09-26 실측: "9종 → 10종 정정 완료" 라고 보고했는데 note 만 붙어 summary 는 9종이었고
            # reviewer 가 파일을 열어 잡아냈다. 도구에 고칠 방법이 없으면 보고가 거짓이 된다.
            if args.summary:
                i["summary"] = args.summary
            if args.evidence:
                i["evidence"] = args.evidence
            if args.severity:
                i["severity"] = args.severity
            if args.axis:
                i["axis"] = args.axis
            if args.approved_by:
                i["approved_by"] = args.approved_by
            if args.expiry:
                i["expiry"] = args.expiry
            if args.target is not None:
                # 재예약: 닫을 단계를 옮긴다. 이전 값은 note 에 남겨 추적이 끊기지 않게 한다
                prev = i.get("target_stage")
                i["target_stage"] = args.target
                i["note"] = (f"{i.get('note', '')} " if i.get("note") else "") + f"[재예약 {prev}→{args.target}]"
            i["updated_at"] = now_kst()
            if args.status == "converted" and not i.get("rr_id"):
                sys.exit("[gate] converted 는 --rr RR-xxxx 가 필요하다")
            if args.jd:
                if args.jd not in {j.get("id") for j in judgment.load_judgments()["items"] if isinstance(j, dict)}:
                    sys.exit(f"[gate] {args.jd} 가 judgments.yaml 에 없다")
                i["jd_id"] = args.jd
            if args.status == "resolved" and i.get("kind") in ("decision", "contradiction") and not i.get("jd_id"):
                # 결정은 판단이다 — 무엇으로 정했는지가 재검증 대상으로 남아야 한다 (pipeline-core §21).
                # contradiction 도 같다: 문서 둘이 다를 때 어느 쪽을 택했는지가 가장 되돌아보기 쉬운 판단이다.
                sys.exit(f"[gate] {i.get('kind')} 항목의 resolved 는 --jd JD-xxxx 가 필요하다 "
                         "(python tools/judgment.py new … --oi " + str(i.get("id")) + " 로 먼저 채번)")
            if args.status == "accepted" and not (i.get("approved_by") and i.get("expiry")):
                sys.exit("[gate] accepted 는 --approved-by 와 --expiry(YYYY-MM-DD) 가 필요하다")
            dump_yaml(OI_FILE, data)
            print(f"{args.id} → {args.status}")
            return 0
    sys.exit(f"[gate] {args.id} 를 찾지 못했다")


def cmd_plan(args):
    """/run 의 진행 계획을 계산한다 — 선행조건·웨이브·축 요구·멈춤 조건.

    /run 이 이 계산을 매번 산문으로 재구현하면 어긋난다. 계획은 도구가 한 곳에서 만든다.
    """
    cfg = config()
    if not os.path.exists(STATE):
        sys.exit(f"[gate] state.yaml 이 없다: {STATE}")
    st = load_yaml(STATE)
    sl_data, spath = load_slices()
    if not sl_data:
        sys.exit(f"[gate] slices.yaml 을 읽지 못했다: {spath}")
    all_slices = {s["id"]: s for s in (sl_data.get("slices") or []) if isinstance(s, dict)}
    maxp = int(((cfg.get("pipeline") or {}).get("max_parallel") or 1))
    amap = trait_axis_map()

    # 착수 보류(hold): 근거 대기 slice 와 그것에 (전이적으로) 의존하는 slice 는 착수 대상에서 뺀다
    held_ids = {i for i, s in all_slices.items() if held(s)}
    blocked_by_hold = {}
    changed = True
    while changed:
        changed = False
        for i, s in all_slices.items():
            if i in held_ids or i in blocked_by_hold:
                continue
            deps = [d for d in (s.get("depends_on") or []) if d in held_ids or d in blocked_by_hold]
            if deps:
                blocked_by_hold[i] = deps
                changed = True
    hold_notes = [f"{i}: {hold_text(all_slices[i])}" for i in sorted(held_ids)]
    hold_notes += [f"{i}: 선행 slice {', '.join(d)} 가 근거 대기 hold" for i, d in sorted(blocked_by_hold.items())]
    slices = {i: s for i, s in all_slices.items() if i not in held_ids and i not in blocked_by_hold}

    # 웨이브 편성 (depends_on 위상 정렬)
    waves, done, remaining, cyc = [], set(), dict(slices), []
    while remaining:
        ready = sorted([i for i, s in remaining.items()
                        if all(d in done for d in (s.get("depends_on") or []))],
                       key=lambda i: slices[i].get("priority", 99))
        if not ready:
            cyc = sorted(remaining)
            break
        waves.append(ready)
        done |= set(ready)
        for i in ready:
            remaining.pop(i)

    # 열린 확인 필요 항목 / RR
    items = [i for i in load_open_items()["items"] if isinstance(i, dict) and i.get("status") == "open"]
    blocking = [i for i in items if i.get("severity") in BLOCKING_SEV]
    unreserved = [i for i in blocking if i.get("target_stage") in (None, "")]
    rr_open = int((st.get("refactor_requests") or {}).get("open") or 0)

    # 멈춤 조건 (run.md 의 표를 그대로 검사)
    stops = []
    if not sl_data.get("approved"):
        stops.append("slices.yaml approved=false — 1단계 승인은 사람 몫 (pipeline-core §10)")
    if unreserved:
        stops.append(f"blocker/high 확인 필요 항목 {len(unreserved)}건이 닫을 단계 예약 없이 열려 있다")
    if cyc:
        stops.append(f"depends_on 순환: {', '.join(cyc)}")

    # 큰 slice 의 unit 분할 (slice_units.py) — 구조 오류는 멈춤, 기준 초과인데 나누지 않은 slice 는 알림
    import slice_units as su
    th = su.thresholds(cfg)
    unit_plan, size_notes = {}, []
    sstate_all = st.get("slices") or {}
    for i, s in slices.items():
        v, reasons, _near = su.verdict(su.slice_metrics(s, None, th["chars_per_token"]), th)
        if su.units_of(s):
            bad = [x for x in su.validate_structure(s) if x["severity"] == "FAIL"]
            if bad:
                stops.append(f"{i} 의 unit 분할 구조 오류 {len(bad)}건 — python tools/slice_units.py validate --slice {i}")
            waves_u, _c = su.unit_waves(su.units_of(s))
            seq = [u for w in waves_u for u in w]
            un = ((sstate_all.get(i) or {}).get("units") or {})
            unit_plan[i] = {"sequence": seq,
                            "stage2_done": sum(1 for u in seq if (un.get(u) or {}).get("stage2_backend") == "done"),
                            "stage4_done": sum(1 for u in seq if (un.get(u) or {}).get("stage4_frontend") == "done"),
                            "flows": [fl.get("id") for fl in (s.get("flows") or []) if isinstance(fl, dict)]}
        elif v == "split":
            size_notes.append(f"{i}: {'; '.join(reasons)}")

    # 실행 가능한 단계 계산 (pipeline-core §4)
    stages = st.get("stages") or {}
    sstate = st.get("slices") or {}
    steps, notes = [], []
    if rr_open and (blocking or rr_open >= 5):
        steps.append(("/refactor", f"열린 RR {rr_open}건 — 다음 단계 전에 먼저 반영"))
    if stages.get("stage2_scaffold") != "done":
        steps.append(("/stage2 scaffold", "골격 1회 — 환경 점검 후 빌드·테스트 게이트"))
    # 차세대: 업무 변환 전에 공통 계약을 확정하고 공통을 먼저 변환한다 (공통 클래스의 업무별 분해 방지)
    if (cfg.get("project") or {}).get("mode") == "migration":
        st8, apath, an = asis_source_state(cfg)
        if st8 != "present":
            declared = str((st or {}).get("asis_source") or "").strip()
            if declared in ("absent", "partial"):
                notes.append(f"AS-IS 원본 {declared} (선언됨) — 이관 slice 는 시작할 수 없다. 신규 개발 slice 만 진행한다")
            else:
                stops.append(f"mode=migration 인데 AS-IS 원본이 없다 ({apath or 'config.asis.source_dir 미설정'}, "
                             f"파일 {an}개) — 반입하거나 state.yaml 에 asis_source: absent 를 선언한다 (pipeline-core §24)")
        import common_contract as ccm
        contract = ccm.load_contract()
        if not contract:
            stops.append("공통 계약이 없다 — tools/common_usage.py → tools/common_contract.py init → 사람 검토·승인")
        elif not contract.get("approved"):
            stops.append("공통 계약 approved=false — 승인은 사람 몫 (pipeline-core §17)")
        elif contract.get("status") == "external":
            # 공통 선행 변환이 파이프라인 밖에서 끝났다 -> 외부 확정 본문에 대해서는 common-port 를 넣지 않는다.
            notes.append(f"공통 계약: 외부 확정 ({contract.get('source')}) — 외부 확정 본문은 common-port 를 돌리지 않는다")
            opened = [it for it in (contract.get("additions") or []) if it.get("status") == "open"]
            if opened:
                # 우리가 더한 공통(CR 로 들어온 것)은 우리가 만들어야 한다 — 업무 slice 보다 먼저.
                steps.append(("/stage2 common-port",
                              "파이프라인이 더한 공통 "
                              + str(len(opened)) + "건 (" + ", ".join(str(it.get("cr")) for it in opened) + ")"))
        elif stages.get("stage2_common_port") != "done":
            steps.append(("/stage2 common-port", "공통 선행 변환 — 계약된 공통 전부를 common-porter 가 한 번에"))
    todo2 = [i for i in slices if (sstate.get(i) or {}).get("stage2_backend") != "done"]
    if todo2:
        steps.append(("/stage2 all", f"웨이브 {len(waves)}단 × 동시 {maxp}개, 대상 {len(todo2)} slice"))
    if any((sstate.get(i) or {}).get("stage2_backend") == "done" for i in slices) or todo2:
        steps.append(("/stage3", "공통화 — 공통 후보 흡수"))
    todo4 = [i for i in slices if (sstate.get(i) or {}).get("stage4_frontend") != "done"]
    if todo4:
        steps.append(("/stage4 all", f"프론트 골격 + 웨이브, 대상 {len(todo4)} slice"))
    todo5 = [i for i in slices if (sstate.get(i) or {}).get("stage5_integration") != "done"]
    if todo5 and args.to >= 5:
        steps.append(("/stage5 all", f"통합 테스트, 대상 {len(todo5)} slice"))
    if args.to >= 6 and stages.get("stage6_security") != "done":
        steps.append(("/stage6", "보안 점검"))
    if args.to >= 7 and stages.get("stage7_qa") != "done":
        steps.append(("/stage7", "QA 자동화"))
    if args.to >= 8 and stages.get("stage8_deliverables") != "done":
        steps.append(("/stage8", "산출물"))
    if args.to >= 9 and stages.get("stage9_packaging") != "done":
        steps.append(("/stage9", "납품 패키징"))
    planned, deferred_steps = steps[:args.max], steps[args.max:]

    # 축 요구 집계
    axis_slices = {}
    for i, s in slices.items():
        for t in (s.get("traits") or []):
            for a in amap.get(t, []):
                axis_slices.setdefault(a, []).append(i)
    for a in axis_slices:
        axis_slices[a] = sorted(set(axis_slices[a]))

    batches = sum(-(-len(w) // maxp) for w in waves)
    plan = {
        "project": (cfg.get("project") or {}).get("name"),
        "to": args.to, "max": args.max, "max_parallel": maxp,
        "slices": len(slices), "waves": waves, "batches": batches,
        "serial_waves": [w[0] for w in waves if len(w) == 1],
        "open_items": {"open": len(items), "blocking": len(blocking), "unreserved": len(unreserved)},
        "rr_open": rr_open,
        "axis_requirements": {a: {"slices": len(v), "closed_by": f"stage{AXIS_STAGE.get(a, 5)}"}
                              for a, v in sorted(axis_slices.items())},
        "steps": [{"command": c, "note": n} for c, n in planned],
        "deferred": [{"command": c, "note": n} for c, n in deferred_steps],
        "stops": stops,
        "runnable": not stops,
        "units": unit_plan,
        "split_candidates": size_notes,
        "held": hold_notes,
        "notes": notes,
    }
    if args.format == "json":
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    print(f"/run --to {args.to} --max {args.max} --dry   (project={plan['project']}, max_parallel={maxp})")
    print("\n[선행 확인]")
    print(f"  slices.yaml approved : {sl_data.get('approved')}")
    print(f"  열린 확인 필요 항목  : {len(items)}건 (blocker/high {len(blocking)}, 예약 없음 {len(unreserved)})")
    print(f"  열린 RR              : {rr_open}건")
    print(f"  stage2 골격          : {stages.get('stage2_scaffold')}")
    if (cfg.get("project") or {}).get("mode") == "migration":
        print(f"  stage2 공통 선행 변환: {stages.get('stage2_common_port')}")
    for n in notes:
        print(f"  참고: {n}")
    print(f"\n[웨이브] slice {len(slices)} / 동시 {maxp} → 배치 {batches}회")
    for n, w in enumerate(waves, 1):
        mark = "  <- slice 1개, 병렬 손실" if len(w) == 1 else ""
        print(f"  w{n} ({len(w)}) {', '.join(w)}{mark}")
    if unit_plan or size_notes:
        print("\n[unit 분할 — 큰 slice]")
        for i, u in unit_plan.items():
            print(f"  {i:<16} unit {len(u['sequence'])}개 순차: {' -> '.join(u['sequence'])}"
                  f"  (BE {u['stage2_done']}/{len(u['sequence'])}, FE {u['stage4_done']}/{len(u['sequence'])})"
                  f"  흐름 {', '.join(u['flows']) or '-'}")
        for n in size_notes:
            print(f"  분할 후보(units 없음) {n}")
    if hold_notes:
        print("\n[착수 보류 — 근거 대기 hold, 이번 계획에서 제외]")
        for n in hold_notes:
            print(f"  - {n}")
    print(f"\n[진행 계획] 최대 {args.max}단계")
    for n, (c, note) in enumerate(planned, 1):
        print(f"  {n}. {c:<18} {note}")
    for c, note in deferred_steps:
        print(f"  -  {c:<18} {note}  (--max 초과 → 다음 /run)")
    print("\n[검증 축 요구]")
    for a, v in plan["axis_requirements"].items():
        print(f"  {a:<16} {v['slices']:>2} slice   닫을 단계 {v['closed_by']}")
    print(f"\n[판정] {'실행 가능' if plan['runnable'] else '멈춤'}")
    for s in stops:
        print(f"  x {s}")
    if stops:
        print(f"\n  사람이 할 일: {stops[0]}")
        print(f"  이어갈 명령 : /run --to {args.to}")
    return 0


def write_meta_back(report, meta):
    """레포트의 pa-meta 블록을 갱신한 meta 로 교체한다."""
    with open(report, encoding="utf-8") as fh:
        text = fh.read()
    s, e = text.find(META_START), text.find(META_END)
    if s < 0 or e < 0:
        return False
    body = json.dumps(meta, ensure_ascii=False, indent=2)
    new = text[:s] + META_START + "\n" + body + "\n" + text[e:]
    with open(report, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(new)
    return True


def cmd_oi_import(args):
    """레포트 pa-meta 의 open_items 를 일괄 채번하고 레포트에 id 를 써넣는다.

    규모가 커지면 항목이 수십 건이 되므로 한 건씩 oi new 를 부르는 것은 현실적이지 않다.
    """
    report = args.report if os.path.isabs(args.report) else os.path.normpath(os.path.join(ROOT, args.report))
    meta, err = extract_meta(report)
    if err:
        sys.exit(f"[gate] {err}")
    items = meta.get("open_items")
    if not isinstance(items, list):
        sys.exit("[gate] pa-meta.open_items 가 배열이 아니다")
    os.makedirs(WS, exist_ok=True)
    # 채번과 저장을 한 잠금 안에서 해야 병렬 호출이 같은 번호를 받지 않는다
    with file_lock(OI_FILE):
        return _oi_import_locked(args, report, meta, items)


def _oi_import_locked(args, report, meta, items):
    data = load_open_items()
    store = data["items"]
    known = {i.get("id") for i in store if isinstance(i, dict)}
    # 채번 전에 새 항목 전부를 검사해 이유를 한 번에 알린다
    # (실측: axis 'contract'(허용 밖)가 두 번 그대로 채번돼, 축별 닫힘 판정에서 그 항목이 어느 축에도 잡히지 않았다)
    bad = []
    for n, it in enumerate(items):
        if not isinstance(it, dict) or (it.get("id") and it["id"] in known):
            continue
        why = []
        if it.get("kind") not in OI_KINDS:
            why.append(f"kind={it.get('kind')!r} ({'|'.join(OI_KINDS)})")
        if it.get("severity") not in SEVERITIES:
            why.append(f"severity={it.get('severity')!r} ({'|'.join(SEVERITIES)})")
        if it.get("axis") and it.get("axis") not in AXES:
            why.append(f"axis={it.get('axis')!r} ({'|'.join(AXES)})")
        if why:
            bad.append(f"open_items[{n}] {str(it.get('summary', ''))[:40]} - " + ", ".join(why))
    if bad:
        sys.exit("[gate] 채번하지 않았다 - 레포트 pa-meta 를 고친 뒤 다시 돌린다:\n  " + "\n  ".join(bad))
    added, skipped = [], 0
    for it in items:
        if not isinstance(it, dict):
            continue
        if it.get("id") and it["id"] in known:
            skipped += 1
            continue
        # 같은 결과 블록을 다시 수집하면 같은 확인 필요가 새 번호로 겹친다 - slice·요약이 같은 기록이 있으면 그 번호를 잇는다(judgment.py 와 같은 규칙)
        slice_key = it.get("slice") or meta.get("slice") or ""
        dup = next((i for i in store if isinstance(i, dict) and i.get("summary") == it.get("summary")
                    and (i.get("slice") or "") == slice_key), None)
        if dup is not None:
            it["id"] = dup.get("id")
            skipped += 1
            continue
        if it.get("kind") not in OI_KINDS or it.get("severity") not in SEVERITIES:
            sys.exit(f"[gate] kind/severity 가 유효하지 않다: {it.get('summary', '')[:40]}")
        oid = next_oi_id(store)
        rec = {"id": oid, "found_at": now_kst(), "stage": meta.get("stage"),
               "slice": it.get("slice") or meta.get("slice") or "",
               "kind": it["kind"], "severity": it["severity"],
               "summary": it.get("summary", ""), "evidence": it.get("evidence", ""),
               "target_stage": it.get("target_stage"), "axis": it.get("axis") or "",
               "owner": it.get("owner") or "", "rr_id": "", "status": "open",
               "approved_by": "", "expiry": "", "note": ""}
        store.append(rec)
        known.add(oid)
        it["id"] = oid
        added.append(rec)
    # --write 가 없으면 미리보기만 한다(judgment.py import 와 같다).
    # (실측: --write 없이 한 번 돌려 open-items.yaml 에만 채번되고 레포트에는 id 가 없어, 이어서 --write 로 돌리자 같은 항목이 다른 번호로 또 채번됐다)
    if args.write:
        dump_yaml(OI_FILE, data)
        write_meta_back(report, meta)
        print(f"채번 {len(added)}건 (기존 {skipped}건 건너뜀) → {OI_FILE}")
    else:
        print(f"미리보기(기록 안 함) {len(added)}건 (기존 {skipped}건 건너뜀) → {OI_FILE}")
    for rec in added:
        print(f"  {rec['id']} {rec['severity']:<7} {rec['kind']:<12} →stage{rec['target_stage']}  {str(rec['summary'])[:56]}")
    if args.write:
        print(f"레포트 pa-meta 갱신: {report}")
    else:
        print("open-items.yaml 에 채번하고 레포트에 id 를 써넣으려면 --write 를 붙인다")
    return 0


def cmd_trace(args):
    """요구사항 ID → 계약 → 테스트 추적 체인을 slice 별로 전수 대조."""
    data, spath = load_slices()
    if not data:
        sys.exit(f"[gate] slices.yaml 을 읽지 못했다: {spath}")
    td = target_dir()
    if not td or not os.path.isdir(td):
        sys.exit(f"[gate] target_dir 이 없다: {td}")
    rows, broken = [], 0
    for entry in (data.get("slices") or []):
        if not isinstance(entry, dict):
            continue
        if args.slice and entry.get("id") != args.slice:
            continue
        found, missing, contract_ok, contract = trace_slice(td, entry)
        broken += len(missing) + (0 if contract_ok else 1)
        rows.append((entry.get("id"), len(found), missing, contract_ok))
    if args.format == "json":
        print(json.dumps({"slices": [{"id": i, "traced": t, "missing": m, "contract": c}
                                     for i, t, m, c in rows], "broken": broken},
                         ensure_ascii=False, indent=2))
    else:
        print(f"{'slice':<18} {'추적됨':<7} {'계약':<6} 끊긴 요구사항")
        for i, t, m, c in rows:
            print(f"{i:<18} {t:<7} {'OK' if c else '없음':<6} {', '.join(m) if m else '-'}")
        print(f"끊긴 연결 총 {broken}건")
    return 1 if broken and args.strict else 0


def build_parser():
    p = argparse.ArgumentParser(description="단계 레포트 게이트 메타 검증")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="레포트 게이트 검사")
    c.add_argument("--report")
    c.add_argument("--stage", type=int)
    c.add_argument("--slice")
    c.add_argument("--unit", help="큰 slice 를 나눈 unit id (unit 레포트 검사)")
    c.add_argument("--target", help="검사할 작업 트리(기본: 레포트 pa-meta repo.dir, 없으면 설정 target_dir)")
    c.add_argument("--profile", choices=sorted(PROFILES))
    c.add_argument("--format", choices=["human", "json"], default="human")
    c.add_argument("--skip", action="append", metavar="HOOK",
                   help="이 훅은 건너뛴다 (반복 지정). 쓰기 훅이 state 전환 직전에 state-consistency 를 뺄 때 쓴다")
    c.set_defaults(fn=cmd_check)

    t = sub.add_parser("template", help="pa-meta 블록 골격 출력")
    t.add_argument("--stage", type=int, required=True)
    t.add_argument("--slice")
    t.add_argument("--unit")
    t.add_argument("--agent")
    t.set_defaults(fn=cmd_template)

    fz = sub.add_parser("finalize", help="단계 마무리 검사: 확인 필요 항목 일괄 채번 → 게이트 검사(문제만 출력)")
    fz.add_argument("--report")
    fz.add_argument("--stage", type=int)
    fz.add_argument("--slice")
    fz.add_argument("--unit")
    fz.add_argument("--target", help="검사할 작업 트리(check 와 같다)")
    fz.add_argument("--verbose", action="store_true", help="경고(WARN)도 출력")
    fz.set_defaults(fn=cmd_finalize)

    pl = sub.add_parser("plan", help="/run 의 진행 계획 계산 (선행조건·웨이브·축·멈춤 조건)")
    pl.add_argument("--to", type=int, default=5, help="여기까지 진행 (기본 5)")
    pl.add_argument("--max", type=int, default=4, help="한 번에 실행할 최대 단계 수 (기본 4)")
    pl.add_argument("--format", choices=["human", "json"], default="human")
    pl.set_defaults(fn=cmd_plan)

    tr = sub.add_parser("trace", help="요구사항 → 계약 → 테스트 추적 체인 대조")
    tr.add_argument("--slice")
    tr.add_argument("--format", choices=["human", "json"], default="human")
    tr.add_argument("--strict", action="store_true", help="끊긴 연결이 있으면 종료 코드 1")
    tr.set_defaults(fn=cmd_trace)

    s = sub.add_parser("secrets", help="자격증명·개인정보 스캔")
    s.add_argument("paths", nargs="+")
    s.add_argument("--format", choices=["human", "json"], default="human")
    s.set_defaults(fn=cmd_secrets)

    o = sub.add_parser("oi", help="확인 필요 항목(open item) 관리")
    osub = o.add_subparsers(dest="oi_cmd", required=True)
    on = osub.add_parser("new")
    on.add_argument("--stage", type=int, required=True)
    on.add_argument("--slice")
    on.add_argument("--kind", required=True, choices=OI_KINDS)
    on.add_argument("--severity", required=True, choices=SEVERITIES)
    on.add_argument("--summary", required=True)
    on.add_argument("--evidence", required=True)
    on.add_argument("--target", type=int, required=True, help="닫을 단계")
    on.add_argument("--axis", choices=AXES, help="이 항목이 기다리는 검증 축")
    on.add_argument("--owner")
    oim = osub.add_parser("import", help="레포트 pa-meta 의 open_items 를 일괄 채번")
    oim.add_argument("--report", required=True)
    oim.add_argument("--write", action="store_true", help="레포트 pa-meta 에 채번한 id 를 써넣는다")
    ol = osub.add_parser("list")
    ol.add_argument("--status", choices=OI_STATUSES)
    ol.add_argument("--slice")
    ol.add_argument("--target", type=int)
    os_ = osub.add_parser("set")
    os_.add_argument("id")
    os_.add_argument("status", choices=OI_STATUSES)
    os_.add_argument("--rr")
    os_.add_argument("--note")
    os_.add_argument("--summary", help="본문 정정 (note 는 이력, summary 는 정본이다)")
    os_.add_argument("--evidence", help="근거 정정 - 줄 번호가 밀렸으면 상수·메서드 이름으로 바꾼다")
    os_.add_argument("--severity", choices=SEVERITIES)
    os_.add_argument("--axis", choices=AXES)
    os_.add_argument("--approved-by", dest="approved_by")
    os_.add_argument("--expiry")
    os_.add_argument("--target", type=int, help="닫을 단계 재예약 (예: 1단계 예약 항목을 2단계로)")
    os_.add_argument("--jd", help="이 항목을 해소한 판단 기록 (decision 의 resolved 에 필수)")
    o.set_defaults(fn=cmd_oi)
    return p


def main():
    args = build_parser().parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
