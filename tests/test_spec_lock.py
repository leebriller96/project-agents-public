# spec_lock.py + 훅 + gate spec-lock — 기대 동작 테스트를 코드 작성자가 고쳐 통과시키지 못하게 하는 장치
import json
import os
import subprocess
import sys

from conftest import dev_meta

SPEC_REL = "backend/loan/src/test/java/com/ex/spec/loan/LoanSpecTest.java"
SPEC_BODY = """package com.ex.spec.loan;

/** 대출 기대 동작 (AS-IS 동작 계약 FC-LOAN-01~03) */
class LoanSpecTest {
    @org.junit.jupiter.api.Test
    void 금리_계산은_원단위_반올림() { }

    @org.junit.jupiter.api.ParameterizedTest
    void 휴일에는_목록이_비어있다() { }

    @org.junit.jupiter.api.Test
    void 페이지_오프셋() { }
}
"""


def write_spec(sandbox, rel=SPEC_REL, body=SPEC_BODY):
    p = os.path.join(sandbox.target, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(body)
    return p


def guard(sandbox, payload):
    return subprocess.run([sys.executable, os.path.join(sandbox.root, "tools", "hooks", "guard.py"), "pre-tool-use"],
                          input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True,
                          encoding="utf-8", cwd=sandbox.root, env=dict(os.environ, PYTHONIOENCODING="utf-8"))


def test_lock_discovers_slice_specs_and_counts_tests(sandbox):
    write_spec(sandbox)
    out = sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0).stdout
    assert "테스트 3건" in out
    m = json.load(open(os.path.join(sandbox.ws, "specs", "loan.lock.json"), encoding="utf-8"))
    assert list(m["files"]) == [SPEC_REL] and m["test_count"] == 3
    sandbox.run("spec_lock.py", "verify", "--slice", "loan", check=0)


def test_modification_is_detected_and_relock_is_append_only(sandbox):
    p = write_spec(sandbox)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    with open(p, "a", encoding="utf-8") as f:
        f.write("// 기대값 완화\n")
    assert sandbox.run("spec_lock.py", "verify", "--slice", "loan").returncode == 1
    r = sandbox.run("spec_lock.py", "lock", "--slice", "loan")
    assert r.returncode != 0 and "추가만 가능" in r.stderr


def test_relock_accepts_eol_only_difference(sandbox):
    # 같은 커밋을 다른 작업 트리로 꺼내면 autocrlf 로 줄바꿈만 달라진다 - verify 처럼 lock 도 같은 파일로 본다
    p = write_spec(sandbox)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    raw = open(p, "rb").read()
    with open(p, "wb") as f:
        f.write(raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert sandbox.run("spec_lock.py", "verify", "--slice", "loan").returncode == 0
    assert sandbox.run("spec_lock.py", "lock", "--slice", "loan").returncode == 0


def test_new_spec_files_can_be_added_to_lock(sandbox):
    write_spec(sandbox)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    write_spec(sandbox, SPEC_REL.replace("LoanSpecTest", "LoanRateSpecTest"),
               "class LoanRateSpecTest {\n    @org.junit.jupiter.api.Test\n    void a() { }\n}\n")
    out = sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0).stdout
    assert "신규 1" in out and "테스트 4건" in out


def test_unlock_moves_manifest_to_history(sandbox):
    write_spec(sandbox)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    sandbox.run("spec_lock.py", "unlock", "--slice", "loan", "--by", "홍길동", "--reason", "AS-IS 계약 오독", check=0)
    assert not os.path.exists(os.path.join(sandbox.ws, "specs", "loan.lock.json"))
    hist = os.listdir(os.path.join(sandbox.ws, "specs", "history"))
    assert len(hist) == 1 and hist[0].startswith("loan.")


def test_relock_after_unlock_refuses_to_drop_previously_locked_files(sandbox):
    # 다른 작업 트리로 재잠금하면 그 트리에 없는 잠긴 spec 이 소리 없이 빠졌다 - 직전 잠금과 대조해 막는다
    write_spec(sandbox)
    other = SPEC_REL.replace("LoanSpecTest", "LoanRateSpecTest")
    p2 = write_spec(sandbox, other, "class LoanRateSpecTest {\n    @org.junit.jupiter.api.Test\n    void a() { }\n}\n")
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    sandbox.run("spec_lock.py", "unlock", "--slice", "loan", "--by", "홍길동", "--reason", "개정", check=0)
    os.remove(p2)
    r = sandbox.run("spec_lock.py", "lock", "--slice", "loan")
    assert r.returncode != 0 and other in r.stderr
    assert not os.path.exists(os.path.join(sandbox.ws, "specs", "loan.lock.json"))
    out = sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--allow-drop", check=0).stdout
    assert "테스트 3건" in out


def test_relock_after_unlock_keeps_files_locked_outside_discovery(sandbox):
    # 직전 잠금에 --files 로 넣은 자동 수집 위치 밖 spec(예: tests/e2e/...)이 재잠금에서 '빠진다' 로 막혔다 - 다시 잡는다
    write_spec(sandbox)
    extra = "tests/e2e/user/loan/loan-fit.spec.ts"
    write_spec(sandbox, extra, "test('a', async () => {});\n")
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--files", SPEC_REL, extra, check=0)
    sandbox.run("spec_lock.py", "unlock", "--slice", "loan", "--by", "홍길동", "--reason", "문구 개정", check=0)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    m = json.load(open(os.path.join(sandbox.ws, "specs", "loan.lock.json"), encoding="utf-8"))
    assert sorted(m["files"]) == sorted([SPEC_REL, extra])


def test_auto_discovery_skips_files_owned_by_another_lock(sandbox):
    # 같은 폴더 이름(spec/loan)으로 자동 수집하면 다른 잠금(loan-cr1)에 든 파일까지 잡혀 두 잠금에 겹쳐 들어갔다
    write_spec(sandbox)
    other = SPEC_REL.replace("LoanSpecTest", "LoanCrSpecTest")
    write_spec(sandbox, other, "class LoanCrSpecTest {\n    @org.junit.jupiter.api.Test\n    void a() { }\n}\n")
    sandbox.run("spec_lock.py", "lock", "--slice", "loan-cr1", "--files", other, check=0)
    out = sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0).stdout
    assert "다른 잠금에 이미 든 파일 1개" in out and "테스트 3건" in out
    m = json.load(open(os.path.join(sandbox.ws, "specs", "loan.lock.json"), encoding="utf-8"))
    assert list(m["files"]) == [SPEC_REL]


def test_hook_blocks_edits_to_locked_specs_and_manifest(sandbox):
    p = write_spec(sandbox)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    r = guard(sandbox, {"tool_name": "Edit", "tool_input": {"file_path": p, "old_string": "a", "new_string": "b"}})
    assert r.returncode == 2 and "잠긴 기대 동작 테스트" in r.stderr
    r = guard(sandbox, {"tool_name": "Write", "tool_input": {"file_path": os.path.join(sandbox.ws, "specs", "loan.lock.json"),
                                                               "content": "{}"}})
    assert r.returncode == 2
    for cmd in [f"sed -i 's/3/4/' {SPEC_REL}", "rm target/" + SPEC_REL, "git checkout -- LoanSpecTest.java"]:
        assert guard(sandbox, {"tool_name": "Bash", "tool_input": {"command": cmd}}).returncode == 2, cmd
    # 읽기·실행과 잠기지 않은 파일 편집은 허용
    assert guard(sandbox, {"tool_name": "Bash", "tool_input": {"command": f"cat {SPEC_REL}"}}).returncode == 0
    other = os.path.join(sandbox.target, "backend/loan/src/main/java/com/ex/loan/LoanService.java")
    assert guard(sandbox, {"tool_name": "Write", "tool_input": {"file_path": other, "content": "class A {}"}}).returncode == 0


def _spec_meta(test_count, failures=0):
    meta = dev_meta(slice="loan")
    meta["gates"].append({"kind": "test", "suite": "spec", "command": "./gradlew test --tests '*spec.loan*'",
                          "exit_code": 0, "executed_at": "2026-09-28 10:58", "axis": "module",
                          "test_count": test_count, "failures": failures, "skipped": 0})
    return meta


def _hook(out, name):
    return next(r for r in json.loads(out)["results"] if r["hook"] == name)


def test_gate_requires_full_passing_spec_run(sandbox):
    write_spec(sandbox)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    ok = sandbox.write_report("2609281100_stage2_loan_backend.md", _spec_meta(3))
    assert _hook(sandbox.run("gate.py", "check", "--report", ok, "--format", "json").stdout, "spec-lock")["result"] == "PASS"
    partial = sandbox.write_report("2609281101_stage2_loan_backend.md", _spec_meta(2))
    r = _hook(sandbox.run("gate.py", "check", "--report", partial, "--format", "json").stdout, "spec-lock")
    assert r["result"] == "FAIL" and any("3건 중 2건" in f["message"] for f in r["findings"])
    failing = sandbox.write_report("2609281102_stage2_loan_backend.md", _spec_meta(3, failures=1))
    assert _hook(sandbox.run("gate.py", "check", "--report", failing, "--format", "json").stdout, "spec-lock")["result"] == "FAIL"
    missing = sandbox.write_report("2609281103_stage2_loan_backend.md", dev_meta(slice="loan"))
    assert _hook(sandbox.run("gate.py", "check", "--report", missing, "--format", "json").stdout, "spec-lock")["result"] == "FAIL"


def test_gate_detects_tampered_spec(sandbox):
    p = write_spec(sandbox)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    with open(p, "w", encoding="utf-8") as f:
        f.write(SPEC_BODY.replace("원단위_반올림", "아무_값"))
    rpt = sandbox.write_report("2609281100_stage2_loan_backend.md", _spec_meta(3))
    r = _hook(sandbox.run("gate.py", "check", "--report", rpt, "--format", "json").stdout, "spec-lock")
    assert r["result"] == "FAIL" and any("수정됐다" in f["message"] for f in r["findings"])


def test_required_policy_blocks_unlocked_completion(sandbox):
    rpt = sandbox.write_report("2609281100_stage2_loan_backend.md", dev_meta(slice="loan"))
    assert _hook(sandbox.run("gate.py", "check", "--report", rpt, "--format", "json").stdout, "spec-lock")["result"] == "SKIPPED"
    sandbox.write_config("verification:\n  locked_spec: required\n")
    assert _hook(sandbox.run("gate.py", "check", "--report", rpt, "--format", "json").stdout, "spec-lock")["result"] == "FAIL"


def test_line_ending_only_difference_is_not_a_violation(sandbox):
    # 실측: CRLF 로 잠근 파일을 eol=lf 로 꺼낸 검증 작업 트리에서 verify 가 '수정됨' 으로 실패했다 - 내용은 같다
    p = write_spec(sandbox)
    with open(p, "wb") as f:
        f.write(SPEC_BODY.replace("\n", "\r\n").encode("utf-8"))
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    with open(p, "wb") as f:
        f.write(SPEC_BODY.encode("utf-8"))
    sandbox.run("spec_lock.py", "verify", "--slice", "loan", check=0)
    with open(p, "wb") as f:
        f.write(SPEC_BODY.replace("원단위", "십원단위").encode("utf-8"))
    assert sandbox.run("spec_lock.py", "verify", "--slice", "loan").returncode == 1


def test_gate_tells_absent_manifest_from_never_locked(sandbox):
    """"잠기지 않았다" 와 "이 환경에 매니페스트가 없어 검사할 수 없다" 는 다른 주장이다.

    실측(2026-10-06): 공통 선행 변환을 다른 PC 에서 끝낸 slice 에 "잠기지 않은 채 완료됐다" 가 나왔다.
    spec 파일은 target 에 있었으므로 그 문구는 **사실이 아니었다** — 원인을 다시 조사해야 했다.
    매니페스트는 workspace/ 에 있어 git 에 올라가지 않는다(기준선과 같은 공백).
    """
    sandbox.write_config("verification:\n  locked_spec: required\n")
    meta = dev_meta(slice="loan", result="done")
    rpt = sandbox.write_report("2610061400_stage2_loan_backend.md", meta)

    # (1) spec 파일조차 없으면 종전 문구 — 정말 잠기지 않은 것이다
    r = _hook(sandbox.run("gate.py", "check", "--report", rpt, "--format", "json").stdout, "spec-lock")
    assert r["result"] == "FAIL"
    assert any("잠기지 않은 채 완료됐다" in f["message"] for f in r["findings"]), r["findings"]

    # (2) spec 파일은 있는데 매니페스트가 없으면 — 다른 환경에서 잠근 것이므로 다르게 말한다
    write_spec(sandbox)
    assert not os.path.exists(os.path.join(sandbox.ws, "specs", "loan.lock.json"))
    r = _hook(sandbox.run("gate.py", "check", "--report", rpt, "--format", "json").stdout, "spec-lock")
    assert r["result"] == "FAIL"                      # 통과시키지는 않는다
    msgs = " ".join(f["message"] for f in r["findings"])
    assert "검사할 수 없다" in msgs and "1개가 target 에 있는데" in msgs, r["findings"]
    assert "잠기지 않은 채" not in msgs, r["findings"]

    # (3) 잠그면 종전대로 통과한다 (뒤로 호환)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    meta2 = dev_meta(slice="loan", result="done")
    meta2["gates"].append({"kind": "test", "suite": "spec", "command": "mvn -Dtest=LoanSpecTest test",
                           "exit_code": 0, "executed_at": "2026-10-06 14:00", "axis": "unit",
                           "test_count": 3, "failures": 0,
                           "results": ["backend/loan/target/surefire-reports/TEST-LoanSpecTest.xml"]})
    rpt2 = sandbox.write_report("2610061401_stage2_loan_backend.md", meta2)
    r = _hook(sandbox.run("gate.py", "check", "--report", rpt2, "--format", "json").stdout, "spec-lock")
    assert r["result"] == "PASS", r["findings"]


def test_verify_without_target_hints_when_locked_in_another_tree(sandbox):
    # 병렬 작업 트리에서 잠근 spec 을 --target 없이 확인하면 기본 target_dir(다른 트리)과 비교해 '수정됐다' 로 보인다 - 그 사실을 알린다
    other = os.path.join(sandbox.root, "target-wt")
    p = os.path.join(other, SPEC_REL)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(SPEC_BODY + "// 다른 트리에서 개정\n")
    write_spec(sandbox)
    sandbox.run("spec_lock.py", "--target", other, "lock", "--slice", "loan", check=0)
    r = sandbox.run("spec_lock.py", "verify", "--slice", "loan")
    assert r.returncode == 1 and "다른 작업 트리" in r.stdout and "--target" in r.stdout
    assert sandbox.run("spec_lock.py", "--target", other, "verify", "--slice", "loan").returncode == 0


def test_relock_previous_keeps_only_files_of_last_lock(sandbox):
    # 실측: spec 보정 뒤 재잠금하려니 같은 slice 의 다른 RR 이 쓰는 중인 spec 이 자동 수집에 섞였다 - 알리고, --previous 로 피한다
    write_spec(sandbox)
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    sandbox.run("spec_lock.py", "unlock", "--slice", "loan", "--by", "홍길동", "--reason", "보정", check=0)
    wip = SPEC_REL.replace("LoanSpecTest", "LoanTrendSpecTest")
    write_spec(sandbox, wip, "class LoanTrendSpecTest {\n    @org.junit.jupiter.api.Test\n    void a() { }\n}\n")
    assert sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--previous", "--files", SPEC_REL).returncode != 0
    out = sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--previous", check=0).stdout
    assert "테스트 3건" in out
    m = json.load(open(os.path.join(sandbox.ws, "specs", "loan.lock.json"), encoding="utf-8"))
    assert list(m["files"]) == [SPEC_REL]
    assert sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--previous").returncode != 0   # 이미 잠김
    sandbox.run("spec_lock.py", "unlock", "--slice", "loan", "--by", "홍길동", "--reason", "추가", check=0)
    out = sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0).stdout
    assert "직전 잠금에 없던 파일 1개" in out and wip in out


def test_relock_previous_skips_deleted_file_only_with_allow_drop(sandbox):
    # 실측: 개정으로 spec 파일 하나를 지운 뒤 --previous --allow-drop 재잠금이 없는 파일을 열다 멈췄다
    write_spec(sandbox)
    other = SPEC_REL.replace("LoanSpecTest", "LoanRateSpecTest")
    p2 = write_spec(sandbox, other, "class LoanRateSpecTest {\n    @org.junit.jupiter.api.Test\n    void a() { }\n}\n")
    sandbox.run("spec_lock.py", "lock", "--slice", "loan", check=0)
    sandbox.run("spec_lock.py", "unlock", "--slice", "loan", "--by", "홍길동", "--reason", "개정", check=0)
    os.remove(p2)
    r = sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--previous")
    assert r.returncode != 0 and other in r.stderr and "--allow-drop" in r.stderr
    out = sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--previous", "--allow-drop", check=0).stdout
    assert "없어진 파일 1개" in out and "테스트 3건" in out
    m = json.load(open(os.path.join(sandbox.ws, "specs", "loan.lock.json"), encoding="utf-8"))
    assert list(m["files"]) == [SPEC_REL]


def test_relock_previous_needs_history(sandbox):
    write_spec(sandbox)
    r = sandbox.run("spec_lock.py", "lock", "--slice", "loan", "--previous")
    assert r.returncode != 0 and "해제 이력이 없다" in r.stderr
