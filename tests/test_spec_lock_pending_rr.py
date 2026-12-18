# 잠긴 spec 실패 면제 - 다른 열린 RR 의 구현 전 spec 만, 잠금 매니페스트의 RR 대응과 요구서 상태로 증명될 때 WARN 으로 넘긴다
#
# 배경(실측): 한 slice 에 여러 RR 의 spec 이 잠기면, 아직 구현되지 않은 다른 RR 의 spec 실패 때문에 다 끝난 RR 도
# 2단계 게이트를 닫지 못했다. 종전 spec-lock 은 기준선과 무관하게 실패가 하나라도 있으면 막았다.
import json
import os

from conftest import dev_meta
from test_spec_lock import guard

PKG = "com.ex.spec.loan"
OWN = "LoanSpecTest"          # 이번 RR(RR-0001) 의 spec
OTHER = "LoanRateSpecTest"    # 다른 열린 RR(RR-0002) 의 구현 전 spec
LEGACY = "LoanLegacySpecTest"  # RR 대응 없이 잠긴 spec


def java_rel(cls, module="backend/loan", pkg=PKG):
    return f"{module}/src/test/java/{pkg.replace('.', '/')}/{cls}.java"


def write_java(sandbox, cls, n=2, module="backend/loan", pkg=PKG):
    rel = java_rel(cls, module, pkg)
    p = os.path.join(sandbox.target, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    body = f"package {pkg};\n\nclass {cls} {{\n" + "".join(
        f"    @org.junit.jupiter.api.Test\n    void t{i}() {{ }}\n" for i in range(n)) + "}\n"
    with open(p, "w", encoding="utf-8") as f:
        f.write(body)
    return rel


def write_rr(sandbox, rid, status="open", slice_id="loan"):
    d = os.path.join(sandbox.ws, "refactor-requests")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f"{rid}.yaml"), "w", encoding="utf-8") as f:
        f.write(f"id: {rid}\ntitle: 시험용\nslice: {slice_id}\ntarget_stage: 2\nseverity: medium\nstatus: {status}\n")


def write_junit(sandbox, cases, name="spec"):
    """cases: [(classname, 메서드, None|'failure'|'error')] -> target 기준 결과 파일 glob"""
    d = os.path.join(sandbox.target, "build", "test-results", name)
    os.makedirs(d, exist_ok=True)
    rows = []
    for cls, m, kind in cases:
        inner = f'<{kind} message="x"/>' if kind else ""
        rows.append(f'<testcase classname="{cls}" name="{m}" time="0.01">{inner}</testcase>')
    with open(os.path.join(d, "TEST-spec.xml"), "w", encoding="utf-8") as f:
        f.write(f'<?xml version="1.0"?><testsuite name="s" tests="{len(cases)}">' + "".join(rows) + "</testsuite>")
    return f"build/test-results/{name}/*.xml"


def manifest(sandbox, sl="loan"):
    return json.load(open(os.path.join(sandbox.ws, "specs", f"{sl}.lock.json"), encoding="utf-8"))


def setup_three(sandbox):
    """이번 RR spec 2건 · 다른 열린 RR spec 2건 · 대응 없는 spec 1건을 잠근다."""
    write_rr(sandbox, "RR-0001", "in_progress")
    write_rr(sandbox, "RR-0002", "open")
    own, other, legacy = write_java(sandbox, OWN), write_java(sandbox, OTHER), write_java(sandbox, LEGACY, 1)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--files", own, "--rr", "RR-0001", check=0)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--files", other, "--rr", "RR-0002", check=0)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--files", legacy, check=0)
    return own, other, legacy


def all_cases(failing):
    """5건 전체 실행 결과. failing: {(클래스, 메서드): 종류}"""
    out = []
    for cls, n in ((OWN, 2), (OTHER, 2), (LEGACY, 1)):
        for i in range(n):
            out.append((f"{PKG}.{cls}", f"t{i}", failing.get((cls, f"t{i}"))))
    return out


def spec_meta(results, failures, rr_ids=("RR-0001",), test_count=5):
    meta = dev_meta(slice="loan", rr_ids=list(rr_ids), result="done_with_gaps")
    g = {"kind": "test", "suite": "spec", "command": "./gradlew test --tests '*spec.loan*'", "exit_code": 0,
         "executed_at": "2026-09-28 10:58", "axis": "module", "test_count": test_count, "failures": failures, "skipped": 0}
    if results:
        g["results"] = results
    meta["gates"].append(g)
    return meta


def spec_lock_result(sandbox, meta, name="2609281100_stage2_loan_backend.md"):
    rpt = sandbox.write_report(name, meta)
    out = sandbox.run("gate.py", "check", "--report", rpt, "--format", "json").stdout
    return next(r for r in json.loads(out)["results"] if r["hook"] == "spec-lock")


def messages(r):
    return " | ".join(f["severity"] + ":" + f["message"] for f in r["findings"])


# ---------- 잠금: RR 대응 기록 ----------

def test_lock_rr_records_mapping_per_file(sandbox):
    own, other, legacy = setup_three(sandbox)
    m = manifest(sandbox)
    assert m["rr"] == {own: "RR-0001", other: "RR-0002"}          # 대응 없이 잠근 파일은 비어 있다
    assert [e["rr"] for e in m["history"] if e["event"] == "lock-rr"] == ["RR-0001", "RR-0002"]
    out = sandbox.run("spec_lock.py", "list", check=0).stdout
    assert "RR-0001:1" in out and "RR-0002:1" in out


def test_lock_rr_needs_explicit_files_and_open_rr(sandbox):
    write_java(sandbox, OTHER)
    write_rr(sandbox, "RR-0002", "open")
    write_rr(sandbox, "RR-0009", "done")
    # 자동 수집은 같은 폴더에서 다른 RR 이 쓰는 중인 spec 까지 잡는다 - --files 를 요구한다
    r = sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--rr", "RR-0002")
    assert r.returncode != 0 and "--files" in r.stderr
    rel = java_rel(OTHER)
    for rid, why in (("RR-0009", "done"), ("RR-0404", "요구서 파일이 없다"), ("rr-2", "형식")):
        r = sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--files", rel, "--rr", rid)
        assert r.returncode != 0 and why in r.stderr, (rid, r.stderr)
    assert not os.path.exists(os.path.join(sandbox.ws, "specs", "loan.lock.json"))
    r = sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--previous", "--rr", "RR-0002")
    assert r.returncode != 0 and "--previous" in r.stderr


def test_lock_cannot_retag_already_locked_file(sandbox):
    own, other, legacy = setup_three(sandbox)
    for rel in (other, legacy):     # 다른 RR 로 바꾸기도, 비어 있던 것을 lock 으로 채우기도 막는다
        r = sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--files", rel, "--rr", "RR-0001")
        assert r.returncode != 0 and "tag-rr" in r.stderr
    assert manifest(sandbox)["rr"] == {own: "RR-0001", other: "RR-0002"}
    # 같은 RR 로 다시 주는 것과 --rr 없는 추가 잠금은 그대로 된다
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--files", other, "--rr", "RR-0002", check=0)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--files", other, check=0)


def test_relock_after_unlock_carries_rr_mapping(sandbox):
    own, other, legacy = setup_three(sandbox)
    sandbox.run("spec_lock.py", "unlock", "--slice", "loan", "--by", "홍길동", "--reason", "개정", check=0)
    # 해제 뒤 재잠금에서 다른 RR 로 바꾸려 하면 막는다(해제가 대응을 바꾸는 길이 되지 않게)
    r = sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--files", own, other, legacy, "--rr", "RR-0001")
    assert r.returncode != 0 and other in r.stderr
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--previous", check=0)
    assert manifest(sandbox)["rr"] == {own: "RR-0001", other: "RR-0002"}


def test_tag_rr_fills_empty_mapping_and_replaces_only_with_flag(sandbox):
    own, other, legacy = setup_three(sandbox)
    out = sandbox.run("spec_lock.py", "tag-rr", "--slice", "loan", "--rr", "RR-0002", "--files",
                      "backend/loan/src/test/java/com/ex/spec/loan/LoanLegacy*.java",
                      "--by", "홍길동", "--reason", "구현 전 spec 대응 보충", check=0).stdout
    assert "대응 1개 파일 적음" in out
    m = manifest(sandbox)
    assert m["rr"][legacy] == "RR-0002"
    assert m["history"][-1]["event"] == "tag-rr" and m["history"][-1]["by"] == "홍길동"
    r = sandbox.run("spec_lock.py", "tag-rr", "--slice", "loan", "--rr", "RR-0002", "--files", own,
                    "--by", "홍길동", "--reason", "x")
    assert r.returncode != 0 and "--replace" in r.stderr
    sandbox.run("spec_lock.py", "tag-rr", "--slice", "loan", "--rr", "RR-0002", "--files", own,
                "--by", "홍길동", "--reason", "잘못 적은 대응 정정", "--replace", check=0)
    assert manifest(sandbox)["history"][-1]["replaced"] == {own: "RR-0001"}


def test_tag_rr_refuses_unlocked_or_modified_files(sandbox):
    own, other, legacy = setup_three(sandbox)
    stray = write_java(sandbox, "LoanStraySpecTest")
    with open(os.path.join(sandbox.target, legacy), "a", encoding="utf-8") as f:
        f.write("// 바뀜\n")
    r = sandbox.run("spec_lock.py", "tag-rr", "--slice", "loan", "--rr", "RR-0002", "--files", stray, legacy,
                    "--by", "홍길동", "--reason", "x")
    assert r.returncode != 0 and "이 잠금에 든 파일이 아니다" in r.stderr and "잠근 뒤 바뀌었다" in r.stderr
    assert legacy not in manifest(sandbox)["rr"]


def test_hook_blocks_agent_tag_rr_unless_delegated(sandbox):
    cmd = "python tools/spec_lock.py " + "tag-rr --slice loan --rr RR-0002 --files a.java --by 에이전트 --reason x"
    r = guard(sandbox, {"tool_name": "Bash", "tool_input": {"command": cmd}})
    assert r.returncode == 2 and "RR 대응" in r.stderr
    sandbox.write_config("approvals:\n  delegate_to_agent: true\n  delegated_by: 사용자\n")
    assert guard(sandbox, {"tool_name": "Bash", "tool_input": {"command": cmd}}).returncode == 0
    # lock --rr 는 오케스트레이터 몫이라 막지 않는다
    sandbox.write_config("approvals:\n  delegate_to_agent: false\n")
    lock = "python tools/spec_lock.py " + "lock --slice loan --files a.java --rr RR-0002"
    assert guard(sandbox, {"tool_name": "Bash", "tool_input": {"command": lock}}).returncode == 0


# ---------- 게이트: 면제 조건 ----------

def test_gate_warns_when_all_failures_are_other_open_rr_pending_specs(sandbox):
    setup_three(sandbox)
    res = write_junit(sandbox, all_cases({(OTHER, "t0"): "failure", (OTHER, "t1"): "error"}))
    r = spec_lock_result(sandbox, spec_meta(res, 2))
    assert r["result"] == "WARN", messages(r)
    msg = messages(r)
    assert "2건" in msg and "RR-0002" in msg and "오류 1건" in msg
    assert any("spec 면제 RR-0002(open) 2건" in e for e in r["evidence"])


def test_gate_never_exempts_this_rr_own_spec(sandbox):
    setup_three(sandbox)
    res = write_junit(sandbox, all_cases({(OWN, "t0"): "failure", (OTHER, "t0"): "failure"}))
    r = spec_lock_result(sandbox, spec_meta(res, 2))
    assert r["result"] == "FAIL"
    msg = messages(r)
    assert "이번 RR(RR-0001)" in msg and "면제하지 못한 1건" in msg and "확인된 1건" in msg


def test_gate_fails_failure_without_rr_mapping_until_human_tags_it(sandbox):
    own, other, legacy = setup_three(sandbox)
    res = write_junit(sandbox, all_cases({(LEGACY, "t0"): "failure"}))
    r = spec_lock_result(sandbox, spec_meta(res, 1))
    assert r["result"] == "FAIL" and "RR 대응이 없다" in messages(r)
    sandbox.run("spec_lock.py", "tag-rr", "--slice", "loan", "--rr", "RR-0002", "--files", legacy,
                "--by", "홍길동", "--reason", "RR-0002 구현 전 spec", check=0)
    r = spec_lock_result(sandbox, spec_meta(res, 1), "2609281101_stage2_loan_backend.md")
    assert r["result"] == "WARN", messages(r)


def test_gate_fails_when_other_rr_is_closed(sandbox):
    setup_three(sandbox)
    write_rr(sandbox, "RR-0002", "done")     # 구현이 끝났다고 닫았는데 그 spec 이 실패한다
    res = write_junit(sandbox, all_cases({(OTHER, "t0"): "failure"}))
    r = spec_lock_result(sandbox, spec_meta(res, 1))
    assert r["result"] == "FAIL" and "닫힌 RR" in messages(r)


def test_gate_does_not_exempt_without_rr_ids_or_results(sandbox):
    setup_three(sandbox)
    res = write_junit(sandbox, all_cases({(OTHER, "t0"): "failure"}))
    r = spec_lock_result(sandbox, spec_meta(res, 1, rr_ids=()))
    assert r["result"] == "FAIL" and "rr_ids 가 비어" in messages(r)
    r = spec_lock_result(sandbox, spec_meta(None, 1), "2609281101_stage2_loan_backend.md")
    assert r["result"] == "FAIL" and "결과 파일" in messages(r)
    # 기재 실패가 결과 파일보다 많으면 이름 없는 실패는 면제하지 않는다
    r = spec_lock_result(sandbox, spec_meta(res, 3), "2609281102_stage2_loan_backend.md")
    assert r["result"] == "FAIL" and "이름 없는 실패 2건" in messages(r)


def test_gate_fails_unlocked_or_ambiguous_test_names(sandbox):
    setup_three(sandbox)
    # 같은 패키지·클래스가 두 모듈에 잠겨 있으면 어느 파일인지 가를 수 없다
    dup = write_java(sandbox, OTHER, module="backend/loan2")
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--files", dup, "--rr", "RR-0002", check=0)
    cases = all_cases({(OTHER, "t0"): "failure"}) + [("com.ex.other.NotLockedTest", "x", "failure")]
    res = write_junit(sandbox, cases)
    r = spec_lock_result(sandbox, spec_meta(res, 2, test_count=8))
    msg = messages(r)
    assert r["result"] == "FAIL" and "겹쳐 가를 수 없다" in msg and "잠긴 spec 파일과 대응하지 않는다" in msg


def test_gate_maps_vitest_path_classnames(sandbox):
    write_rr(sandbox, "RR-0001", "in_progress")
    write_rr(sandbox, "RR-0002", "open")
    fe = "frontend/src/pages/__spec__/loan/LoanList.spec.tsx"
    p = os.path.join(sandbox.target, fe)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write("it('목록', () => {});\nit('빈 목록', () => {});\n")
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--files", fe, "--rr", "RR-0002", check=0)
    res = write_junit(sandbox, [("src/pages/__spec__/loan/LoanList.spec.tsx", "목록", "failure"),
                                ("src/pages/__spec__/loan/LoanList.spec.tsx", "빈 목록", None)])
    meta = spec_meta(res, 1, test_count=2)
    meta["stage"] = 4
    meta["agent"] = "frontend-developer"
    r = spec_lock_result(sandbox, meta, "2609281100_stage4_loan_frontend.md")
    assert r["result"] == "WARN", messages(r)


def test_policy_fail_keeps_previous_behavior(sandbox):
    setup_three(sandbox)
    sandbox.write_config("verification:\n  spec_pending_rr: fail\n")
    res = write_junit(sandbox, all_cases({(OTHER, "t0"): "failure"}))
    r = spec_lock_result(sandbox, spec_meta(res, 1))
    assert r["result"] == "FAIL" and "완료로 기록됐다" in messages(r) and "면제" not in messages(r)
