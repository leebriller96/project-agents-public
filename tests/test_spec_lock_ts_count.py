# spec_lock.count_ts_tests — TS/JS spec 의 테스트 수를 문자열·주석·괄호에 흔들리지 않고 세는지
# 실측: 종전 정규식은 it.each 테이블 문자열 안의 ')' 에서 멈춰 그 it.each 를 세지 않았다(31건을 30건으로).
# 잠금 매니페스트의 '테스트 N건' 과 gate spec-lock 의 '이 단계 몫' 하한이 이 수다.
import json
import os
import re
import sys

from conftest import REPO

sys.path.insert(0, os.path.join(REPO, "tools"))
import spec_lock  # noqa: E402

# 종전 정규식 - 회귀 대조용(바르게 세던 꼴은 결과가 같아야 한다)
OLD_TS_TEST_RE = re.compile(r"(?<![\w.])(?:it|test)(?:\.each\s*\([^)]*\)\s*)?\s*\(\s*['\"`]")


def test_each_table_with_parens_is_counted():
    src = """
describe("목록", () => {
  it.each([
    ["갈래 (가)", 1],
    ["닫는 괄호만 )", 2],
    [fmt("a"), 3],
  ])("이름 %s", (name, n) => {
    expect(n).toBeGreaterThan(0);
  });
  test.each([["a)", ")b"], ['(', "'"]])("t %s", () => {});
});
"""
    assert spec_lock.count_ts_tests(src) == 2
    assert len(OLD_TS_TEST_RE.findall(src)) == 0  # 종전 정규식은 둘 다 놓쳤다


def test_template_literals_are_skipped_and_tagged_each_is_counted():
    src = """
it(`템플릿 이름 ${fmt("a)")} 끝`, () => {
  const s = `안에 it("가짜") 와 ${`중첩 ${"it('x')"} )`} 그리고 )`;
  const o = { k: `${{ a: 1 }.a}` };
});
it.each`
  a    | b
  ${1} | ${")"}
`("tagged $a", ({ a }) => {});
test("뒤", () => {});
"""
    assert spec_lock.count_ts_tests(src) == 3


def test_it_inside_comments_strings_and_regex_is_not_counted():
    src = """
// it("주석 한 줄", () => {});
/* test("주석 묶음", () => {});
   it.each([1])("x", () => {}); */
it("진짜", () => {
  const s = "it('문자열 안')";
  const t = 'test("작은따옴표 안")';
  const r = /it\\("/;
  expect(r.test(s)).toBe(true);
  expect(/a/.test("it(")).toBe(false);
});
"""
    assert spec_lock.count_ts_tests(src) == 1


def test_nested_describe_and_describe_each_count_inner_tests_only():
    src = """
describe("밖", () => {
  describe("안 (1)", () => {
    it("a", () => {});
    describe.each([["x)", 1], ["y(", 2]])("each 묶음 %s", (k) => {
      it("b", () => {});
      test.each([[1, 2]])("c %i", () => {});
    });
  });
  test("d", () => {});
});
"""
    assert spec_lock.count_ts_tests(src) == 4


def test_existing_forms_keep_their_counts():
    src = """
import { describe, it, test, expect } from "vitest";
it("하나", () => {});
test('둘', () => {});
it(`셋`, () => {});
it(
  "넷 - 여러 줄",
  () => {},
);
it.each([1, 2])("다섯 %i", () => {});
it.each(CASES)("여섯 %s", () => {});
test.each([[1, 2], [3, 4]])('일곱', () => {});
it.skip("세지 않음", () => {});
it.only("세지 않음", () => {});
it.todo("세지 않음");
submit("세지 않음");
it(name, () => {});
expect(/x/.test("y")).toBe(false);
"""
    assert spec_lock.count_ts_tests(src) == len(OLD_TS_TEST_RE.findall(src)) == 7


def test_generic_each_and_jsx_text_apostrophe():
    src = """
it.each<[string, () => void]>([["a)", () => {}]])("g %s", () => {});
it("JSX 글자", () => {
  render(<p>Don't stop</p>);
  const half = total / 2;
});
it("다음", () => {});
"""
    assert spec_lock.count_ts_tests(src) == 3


def test_count_tests_routes_ts_spec_files(tmp_path):
    p = tmp_path / "list.test.tsx"
    p.write_text('it.each([["(", 1]])("x %s", () => {});\nit("y", () => {});\n', encoding="utf-8")
    assert spec_lock.count_tests(str(p)) == 2


def test_lock_records_ts_count_with_parens_in_each_table(sandbox):
    rel = "apps/web/src/__spec__/notice/list.test.tsx"
    p = os.path.join(sandbox.target, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write('it("하나", () => {});\n'
                'it.each([["갈래 (가)", 1]])("둘 %s", () => {});\n')
    out = sandbox.run("spec_lock.py", "lock", "--slice", "notice", check=0).stdout
    assert "테스트 2건" in out
    m = json.load(open(os.path.join(sandbox.ws, "specs", "notice.lock.json"), encoding="utf-8"))
    assert m["tests"] == {rel: 2} and m["test_count"] == 2
