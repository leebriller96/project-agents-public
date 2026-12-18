# mvn_lock.py — maven 을 한 번에 하나로 잡는 잠금이 원자적으로 동작하는지
import os
import sys

TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
sys.path.insert(0, TOOLS)

from mvn_lock import acquire, break_stale, command_string, is_stale, read_owner, release, run, write_beat  # noqa: E402


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_first_acquire_wins_and_second_waits_then_times_out(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    ok, _ = acquire(lock, "A", 0, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    assert ok and read_owner(lock)["who"] == "A"
    ok2, owner = acquire(lock, "B", 30, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    assert not ok2 and owner["who"] == "A"


def test_release_then_other_acquires(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    acquire(lock, "A", 0, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    assert release(lock, "B") == 1  # 남의 잠금은 놓지 않는다
    assert release(lock, "A") == 0
    ok, _ = acquire(lock, "B", 0, 120, 10800, counter=lambda: 0, clock=c, sleep=c.sleep)
    assert ok and read_owner(lock)["who"] == "B"


def test_stale_lock_taken_over_only_when_no_maven_runs(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    acquire(lock, "A", 0, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    c.t += 300  # 놓지 않고 5분
    ok, owner = acquire(lock, "B", 0, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    assert not ok and owner["who"] == "A"  # maven 이 돌고 있으면 넘겨받지 않는다
    ok, _ = acquire(lock, "B", 0, 120, 10800, counter=lambda: 0, clock=c, sleep=c.sleep)
    assert ok and read_owner(lock)["who"] == "B"


def test_fresh_lock_not_stale_even_without_maven(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    acquire(lock, "A", 0, 120, 10800, counter=lambda: 0, clock=c, sleep=c.sleep)
    c.t += 30  # 잡고 maven 을 띄우기 전 틈
    ok, owner = acquire(lock, "B", 0, 120, 10800, counter=lambda: 0, clock=c, sleep=c.sleep)
    assert not ok and owner["who"] == "A"


def test_unknown_maven_count_is_not_stale(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    acquire(lock, "A", 0, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    c.t += 300
    ok, owner = acquire(lock, "B", 0, 120, 10800, counter=lambda: None, clock=c, sleep=c.sleep)
    assert not ok and owner["who"] == "A"  # 셀 수 없으면 넘겨받지 않는다


def test_max_age_lock_taken_over_even_with_maven(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    acquire(lock, "A", 0, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    c.t += 10800
    ok, _ = acquire(lock, "B", 0, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    assert ok and read_owner(lock)["who"] == "B"


def test_run_holds_lock_while_running_and_releases_after(tmp_path):
    lock = str(tmp_path / "lk")
    seen = {}

    def runner(cmd, cwd):
        seen["owner"] = read_owner(lock)["who"]
        seen["cmd"] = cmd
        return 7

    rc = run(lock, "A", 0, 120, 10800, "cd server && ./mvnw test", counter=lambda: 0, runner=runner)
    assert rc == 7 and seen == {"owner": "A", "cmd": "cd server && ./mvnw test"}
    assert not os.path.isdir(lock)  # 실패로 끝나도 놓는다


def test_run_does_not_execute_when_lock_held_by_other(tmp_path):
    lock = str(tmp_path / "lk")
    acquire(lock, "A", 0, 120, 10800, counter=lambda: 1)
    called = []
    rc = run(lock, "B", 0, 120, 10800, "./mvnw test", counter=lambda: 1, runner=lambda c, d: called.append(c) or 0)
    assert rc == 3 and called == [] and read_owner(lock)["who"] == "A"


def test_run_releases_even_when_runner_raises(tmp_path):
    lock = str(tmp_path / "lk")

    def boom(cmd, cwd):
        raise RuntimeError("x")

    try:
        run(lock, "A", 0, 120, 10800, "./mvnw test", counter=lambda: 0, runner=boom)
    except RuntimeError:
        pass
    assert not os.path.isdir(lock)


def test_command_string_joins_parts():
    assert command_string(["--", "cd server && ./mvnw test"]) == "cd server && ./mvnw test"
    assert command_string(["./mvnw", "-Dtest=A B"]) == "./mvnw '-Dtest=A B'"
    assert command_string(["--"]) == ""


def test_late_breaker_does_not_remove_new_owner_lock(tmp_path):
    # 실측: 두 대기자가 같은 낡은 주인을 보고, 늦게 지운 쪽이 먼저 새로 잡은 쪽의 잠금을 지워 두 maven 이 함께 돌았다
    lock = str(tmp_path / "lk")
    c = Clock()
    acquire(lock, "OLD", 0, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    c.t += 300
    seen_by_b = read_owner(lock)  # B 가 낡은 주인을 본 순간
    ok, _ = acquire(lock, "A", 0, 120, 10800, counter=lambda: 0, clock=c, sleep=c.sleep)  # A 가 먼저 넘겨받음
    assert ok and read_owner(lock)["who"] == "A"
    assert not break_stale(lock, seen_by_b, c.t, 120, 10800, lambda: 0)  # B 의 늦은 지우기
    assert read_owner(lock)["who"] == "A"
    ok, owner = acquire(lock, "B", 0, 120, 10800, counter=lambda: 0, clock=c, sleep=c.sleep)
    assert not ok and owner["who"] == "A"


def test_breaker_in_progress_blocks_second_breaker(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    acquire(lock, "OLD", 0, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    c.t += 300
    os.mkdir(lock + ".break")  # 다른 대기자가 지우는 중
    assert not break_stale(lock, read_owner(lock), c.t, 120, 10800, lambda: 0, breaker_max_age=1e12)
    assert read_owner(lock)["who"] == "OLD"


def test_lock_without_owner_record_is_kept_fresh_then_taken_over(tmp_path):
    lock = str(tmp_path / "lk")
    os.mkdir(lock)  # 만든 직후(주인 기록 전) 또는 쓰다 죽은 잠금
    assert release(lock, "B") == 1  # 주인 기록 전에는 남이 놓지 않는다
    mtime = os.path.getmtime(lock)
    c = Clock(mtime + 30)
    ok, _ = acquire(lock, "B", 0, 120, 10800, counter=lambda: 0, clock=c, sleep=c.sleep)
    assert not ok  # 아직 새것
    c.t = mtime + 300
    ok, _ = acquire(lock, "B", 0, 120, 10800, counter=lambda: 0, clock=c, sleep=c.sleep)
    assert ok and read_owner(lock)["who"] == "B"


def test_running_wrapper_beat_blocks_max_age_takeover():
    # 실측: 3시간 넘는 전체 회귀의 잠금을 max-age 로 넘겨받아 두 maven 이 12분 겹쳤다
    t0 = 1000.0  # 0 은 '기록 없음' 으로 읽히므로 쓰지 않는다
    owner = {"who": "A", "acquired_epoch": t0, "token": "t", "beat_epoch": t0 + 4 * 3600.0 - 30}
    now = t0 + 4 * 3600.0
    assert not is_stale(owner, now, 120, 3 * 3600, 1)  # 감싸개가 살아 있으면 max-age 를 넘겨도 낡지 않다
    assert not is_stale(owner, now, 120, 3 * 3600, 0)
    dead = dict(owner, beat_epoch=now - 600)  # 감싸개가 죽어 기록이 끊김
    assert is_stale(dead, now, 120, 3 * 3600, 1)
    assert is_stale(owner, t0 + 9 * 3600.0, 120, 3 * 3600, 1)  # 기록이 5시간 전 것이면 끊긴 것 - 종전 max-age 규칙
    hung = dict(owner, beat_epoch=t0 + 9 * 3600.0 - 10)
    assert is_stale(hung, t0 + 9 * 3600.0, 120, 3 * 3600, 1)  # 살아 있어도 8시간을 넘기면 넘겨받는다


def test_run_writes_beat_while_running_and_stops_before_release(tmp_path):
    import time as _t
    lock = str(tmp_path / "lk")
    seen = {}

    def runner(cmd, cwd):
        _t.sleep(0.3)
        seen["owner"] = read_owner(lock)
        return 0

    assert run(lock, "A", 0, 120, 10800, "x", counter=lambda: 0, runner=runner, beat_interval=0.05) == 0
    assert seen["owner"].get("beat_epoch") is not None
    assert not os.path.isdir(lock)  # 살아 있음 쓰기가 놓기 뒤에 잠금을 다시 만들지 않는다


def test_write_beat_ignores_other_owner(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    acquire(lock, "A", 0, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    assert not write_beat(lock, "other-token", 2000.0)
    assert read_owner(lock).get("beat_epoch") is None
    assert write_beat(lock, read_owner(lock)["token"], 2000.0)
    assert read_owner(lock)["beat_epoch"] == 2000.0
    release(lock, "A")
    assert not write_beat(lock, "t", 2001.0) and not os.path.isdir(lock)


def test_same_who_reacquire_is_ok(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    acquire(lock, "A", 0, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    ok, _ = acquire(lock, "A", 0, 120, 10800, counter=lambda: 1, clock=c, sleep=c.sleep)
    assert ok


def test_reentrant_run_does_not_release_outer_lock(tmp_path):
    """같은 이름으로 다시 부른 run 이 끝나도 먼저 잡은 실행의 잠금을 놓지 않는다(실측 사고 재현)."""
    lock = str(tmp_path / "lock")
    ok, _ = acquire(lock, "A", 0, 120, 10800, counter=lambda: 1)
    assert ok
    outer = read_owner(lock)
    rc = run(lock, "A", 0, 120, 10800, "x", counter=lambda: 1, runner=lambda c, d: 0)
    assert rc == 0
    assert os.path.isdir(lock)
    assert read_owner(lock)["token"] == outer["token"]
    assert release(lock, "A") == 0
    assert not os.path.isdir(lock)


# ---- 대기 순번(공정한 순서) ----
# 실측: 순서 없이 5초마다 다투자 나중에 온 대기자가 계속 먼저 잡아 한 에이전트가 50분 동안 잠금을 못 잡았다.
import mvn_lock  # noqa: E402
from mvn_lock import Ticket, list_tickets, pid_alive, queue_dir_of, queue_lines  # noqa: E402


def _acq(lock, who, c, pid, alive=lambda p: True, wait=0, counter=lambda: 1):
    return acquire(lock, who, wait, 120, 10800, counter=counter, clock=c, sleep=c.sleep, pid=pid, alive=alive)


def test_waiters_acquire_in_arrival_order(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    assert _acq(lock, "A", c, 100)[0]
    assert not _acq(lock, "B", c, 101)[0]  # B 가 먼저 와서 기다리다 떠남(순번 유지)
    c.t += 1
    assert not _acq(lock, "C", c, 102)[0]
    assert [t["who"] for t in list_tickets(queue_dir_of(lock))] == ["B", "C"]
    assert release(lock, "A") == 0
    c.t += 1
    ok, owner = _acq(lock, "C", c, 103)  # 나중에 온 C 는 비어 있어도 잡지 않는다
    assert not ok and owner is None and not os.path.isdir(lock)
    assert _acq(lock, "B", c, 104)[0]  # 같은 이름으로 다시 부른 B 가 순번을 이어 잡는다
    assert [t["who"] for t in list_tickets(queue_dir_of(lock))] == ["C"]
    assert release(lock, "B") == 0
    assert _acq(lock, "C", c, 105)[0]
    assert list_tickets(queue_dir_of(lock)) == []


def test_dead_waiter_is_skipped_and_cleaned(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    Ticket(lock, "DEAD", c(), pid=201)  # 표만 남기고 죽은 대기자(떠남 기록 없음)
    c.t += 1
    ok, _ = _acq(lock, "C", c, 202, alive=lambda p: p != 201, counter=lambda: 0)
    assert ok and read_owner(lock)["who"] == "C"
    assert list_tickets(queue_dir_of(lock)) == []


def test_waiter_with_stale_beat_is_skipped(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    Ticket(lock, "FROZEN", c(), pid=301)  # pid 는 살아 있어도(재사용 등) 살아 있음 기록이 끊긴 표
    c.t += mvn_lock.TICKET_TIMEOUT + 1
    ok, _ = _acq(lock, "C", c, 302, counter=lambda: 0)
    assert ok and read_owner(lock)["who"] == "C"


def test_parked_ticket_keeps_place_only_for_grace(tmp_path):
    lock = str(tmp_path / "lk")
    c = Clock()
    assert _acq(lock, "A", c, 100)[0]
    assert not _acq(lock, "B", c, 101, alive=lambda p: p != 101)[0]  # B 는 떠난 뒤 프로세스도 끝남
    release(lock, "A")
    c.t += 10
    assert not _acq(lock, "C", c, 102)[0]  # 떠난 B 가 돌아올 시간 동안은 양보
    c.t += mvn_lock.PARK_GRACE
    assert _acq(lock, "C", c, 103, alive=lambda p: p != 101)[0]  # 유예가 지나면 건너뛴다
    assert [t["who"] for t in list_tickets(queue_dir_of(lock))] == []


def test_old_style_waiter_and_lock_coexist(tmp_path):
    # 옛 코드: 표 없이 os.mkdir 로만 다투고 잠금 기록에 beat·pid 가 없을 수 있다
    import json
    lock = str(tmp_path / "lk")
    c = Clock()
    os.mkdir(lock)
    with open(os.path.join(lock, "owner.json"), "w", encoding="utf-8") as f:
        json.dump({"who": "OLD", "acquired_epoch": c(), "token": "old", "acquired_at": "x"}, f)
    c.t += 300
    ok, owner = _acq(lock, "B", c, 101, counter=lambda: 1)
    assert not ok and owner["who"] == "OLD"  # 옛 프로세스의 잠금을 maven 이 도는 동안 넘겨받지 않는다
    assert release(lock, "OLD") == 0  # 옛 프로세스가 놓음
    assert mvn_lock.try_acquire(lock, "OLD2", c())  # 표를 모르는 옛 대기자가 맨 앞 B 보다 먼저 잡음
    ok, owner = _acq(lock, "B", c, 101)
    assert not ok and owner["who"] == "OLD2"  # B 는 기다릴 뿐(교착·지움 없음)
    assert release(lock, "OLD2") == 0
    assert _acq(lock, "B", c, 101)[0]
    assert not os.path.exists(os.path.join(lock, "queue"))  # 잠금 디렉터리 안에는 아무것도 더하지 않는다


def test_run_reentrant_does_not_queue(tmp_path):
    lock = str(tmp_path / "lk")
    assert acquire(lock, "A", 0, 120, 10800, counter=lambda: 1)[0]
    Ticket(lock, "B", 1.0)  # 앞선 대기자가 있어도 같은 이름 재진입은 줄 서지 않는다(종전 동작)
    assert run(lock, "A", 0, 120, 10800, "x", counter=lambda: 1, runner=lambda c, d: 0) == 0
    assert read_owner(lock)["who"] == "A"


def test_status_shows_queue_order(tmp_path, monkeypatch, capsys):
    lock = str(tmp_path / "lk")
    c = Clock(__import__("time").time())
    Ticket(lock, "B", c())
    c.t += 1
    t = Ticket(lock, "C", c())
    t.park(c())
    monkeypatch.setattr(mvn_lock, "count_maven", lambda: 0)
    assert mvn_lock.main(["status", "--lock-dir", lock]) == 0
    out = capsys.readouterr().out
    assert "[mvn-lock] 비어 있음" in out
    assert "1. B" in out and "2. C" in out and "잠시 떠남" in out
    assert queue_lines(str(tmp_path / "none")) == []  # 대기자가 없으면 종전 출력 그대로


def test_threads_acquire_in_arrival_order(tmp_path):
    import threading
    import time as _t
    lock = str(tmp_path / "lk")
    assert acquire(lock, "A", 0, 120, 10800, counter=lambda: 1)[0]
    got = []

    def waiter(who):
        ok, _ = acquire(lock, who, 20, 120, 10800, counter=lambda: 1, poll=0.02)
        got.append((who, ok))
        _t.sleep(0.05)
        release(lock, who)

    ths = []
    for who in ("W1", "W2", "W3"):
        th = threading.Thread(target=waiter, args=(who,))
        th.start()
        ths.append(th)
        _t.sleep(0.15)  # 도착 순서를 분명히
    q = [t["who"] for t in list_tickets(queue_dir_of(lock))]
    for _ in range(40):  # 고부하에서 주인 기록 읽기가 잠깐 막힐 수 있다(백신 검사 등)
        if release(lock, "A") == 0:
            break
        _t.sleep(0.05)
    for th in ths:
        th.join(30)
    assert got == [("W1", True), ("W2", True), ("W3", True)], (q, list_tickets(queue_dir_of(lock)))


def test_pid_alive_on_this_platform():
    assert pid_alive(os.getpid()) is True
    assert pid_alive(None) is None
    assert pid_alive(2 ** 22 + 12345) in (False, None)  # 없는 pid
