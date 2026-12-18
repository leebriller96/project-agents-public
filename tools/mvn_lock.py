#!/usr/bin/env python3
"""같은 작업 트리에서 maven 을 한 번에 하나만 돌리게 하는 잠금.

여러 서브에이전트가 'maven 개수가 0 이 될 때까지 기다렸다 실행' 하면, 앞 maven 이 끝나는 순간
기다리던 에이전트가 모두 0 을 보고 동시에 실행한다(실측: 세 maven 이 18초 안에 함께 시작해
같은 모듈 target 을 함께 썼다). 개수 확인은 원자적이지 않으므로 디렉터리 만들기(os.mkdir)로 잡는다.

쓰는 법(서브에이전트·오케스트레이터) - maven 은 run 으로만 부른다(훅이 run 밖의 maven 실행을 막는다):
  python <project-agents>/tools/mvn_lock.py run --who "<에이전트·RR>" -- 'cd server && ./mvnw -o -B test ... > <로그> 2>&1'
      # 잡기 -> 명령 실행(Git Bash) -> 놓기를 한 번에 한다. 종료 코드는 명령의 것, 3 = 시간 안에 못 잡음(같은 명령을 다시 부른다)
  python tools/mvn_lock.py status
  (acquire·release 는 잠금만 다룬다 - 진단·수동 정리용)

실측: acquire 를 지시해도 잡지 않고 maven 을 띄운 에이전트가 있었다(남이 잡은 동안 같은 모듈 target 을 함께 씀).
잡기와 실행을 한 명령으로 묶어 훅이 확인할 수 있게 한다.

놓지 않고 끝난 잠금은 '잡은 지 stale-after 초가 지났고 maven 이 하나도 돌지 않으면' 낡은 것으로 보고 넘겨받는다.
max-age 초가 지난 잠금은 maven 이 돌아도 낡은 것으로 본다(놓는 것을 잊은 채 다른 maven 이 도는 경우).
단 run 감싸개가 살아서 명령을 돌리는 동안(살아 있음 기록이 5분 안)에는 max-age 로 넘겨받지 않고, 8시간을 넘길 때만 넘겨받는다.

대기 순번: 잠금 옆 대기 디렉터리(<잠금>.queue)에 대기자마다 '도착 시각_pid_이름' 표 파일을 두고,
잠금이 비면 살아 있는 표 가운데 가장 먼저 온 대기자만 잡는다(실측: 순서 없이 5초마다 다투자 나중에 온 쪽이
계속 먼저 잡아 한 에이전트가 50분 동안 못 잡았다). 순번은 공정성만 다루고, 둘이 함께 잡지 않게 하는 것은
여전히 os.mkdir 하나다 - 표를 못 읽거나 쓰지 못해도 겹치지 않는다. 표를 모르는 옛 대기자는 그냥 다툰다(교착 없음).
시간 안에 못 잡아 3 으로 끝나면 표를 '잠시 떠남' 으로 남겨, 같은 --who 로 다시 부르면 그 순번을 이어받는다.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import fix_console_encoding, workspace  # noqa: E402

OWNER = "owner.json"
KST = datetime.timezone(datetime.timedelta(hours=9))


def default_lock_dir():
    return os.path.join(workspace(), "logs", ".mvn-lock")


def count_maven():
    """돌고 있는 maven 본체(plexus classworlds 런처) 수. 셀 수 없으면 None."""
    try:
        if os.name == "nt":
            cmd = ["powershell", "-NoProfile", "-Command",
                   "@(Get-CimInstance Win32_Process -Filter \"Name='java.exe'\" | "
                   "Where-Object { $_.CommandLine -match 'classworlds' }).Count"]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            out = r.stdout.strip()
            # 셀 수 없을 때 0 으로 보면 돌고 있는 maven 의 잠금을 낡았다고 넘겨받는다 - None 으로 돌려 넘겨받지 않게 한다
            if r.returncode != 0 or not out.isdigit():
                return None
            return int(out)
        out = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True, timeout=30).stdout
        return sum(1 for line in out.splitlines() if "classworlds" in line and "java" in line)
    except Exception:
        return None


def read_owner(lock_dir):
    try:
        with open(os.path.join(lock_dir, OWNER), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def current_owner(lock_dir):
    """주인 기록. 디렉터리는 있는데 기록이 없으면(만든 직후이거나 쓰다 죽음) 디렉터리 시각으로 대신한다."""
    owner = read_owner(lock_dir)
    if owner is not None:
        return owner
    try:
        mtime = os.path.getmtime(lock_dir)
    except OSError:
        return None
    return {"who": None, "acquired_epoch": mtime, "token": f"dir-{mtime}"}


BEAT_TIMEOUT = 300.0  # run 감싸개의 살아 있음 기록이 이보다 오래되면 감싸개가 죽은 것으로 본다
HARD_MAX_AGE = 8 * 3600.0  # 감싸개가 살아 있어도 이보다 오래 잡으면(멈춘 maven) 넘겨받는다


def is_stale(owner, now, stale_after, max_age, maven_count, beat_timeout=BEAT_TIMEOUT, hard_max_age=HARD_MAX_AGE):
    """잠금이 낡았는지. owner 를 못 읽으면 만든 직후일 수 있어 나이를 0 으로 본다.

    run 감싸개가 명령을 돌리는 동안 살아 있음(beat_epoch)을 적는다. 그 기록이 새것이면 max-age 를 넘겨도
    넘겨받지 않는다(실측: 3시간 넘게 걸린 전체 회귀의 잠금을 max-age 로 넘겨받아 두 maven 이 12분 겹쳤고
    결과 파일 2개가 덮였다). 감싸개가 죽어 기록이 끊기면 종전 규칙(stale-after·max-age)으로 돌아간다.
    """
    if owner is None:
        return False
    age = now - float(owner.get("acquired_epoch") or now)
    beat = owner.get("beat_epoch")
    if beat is not None and now - float(beat) < beat_timeout:
        return age >= hard_max_age
    if age >= max_age:
        return True
    return age >= stale_after and maven_count == 0


def try_acquire(lock_dir, who, now):
    os.makedirs(os.path.dirname(lock_dir), exist_ok=True)
    try:
        os.mkdir(lock_dir)
    except FileExistsError:
        return False
    owner = {"who": who, "acquired_epoch": now, "token": uuid.uuid4().hex, "pid": os.getpid(),
             "acquired_at": datetime.datetime.fromtimestamp(now, KST).strftime("%Y-%m-%d %H:%M:%S KST")}
    with open(os.path.join(lock_dir, OWNER), "w", encoding="utf-8") as f:
        json.dump(owner, f, ensure_ascii=False)
    return True


def same_owner(a, b):
    if not a or not b:
        return False
    if a.get("token") or b.get("token"):
        return a.get("token") == b.get("token")
    return a.get("who") == b.get("who") and a.get("acquired_epoch") == b.get("acquired_epoch")


def break_stale(lock_dir, observed, now, stale_after, max_age, counter, breaker_max_age=60.0):
    """낡은 잠금을 지운다 - 본 주인이 그대로이고 여전히 낡았을 때만.

    실측: 두 대기자가 같은 낡은 주인을 함께 보고, 먼저 지우고 새로 잡은 쪽의 잠금을 늦게 지운 쪽이
    다시 지워 두 maven 이 함께 돌았다. 지우기를 별도 디렉터리(.break)로 한 번에 하나만 하고,
    그 안에서 주인을 다시 읽어 본 것과 같을 때만 지운다.
    """
    breaker = lock_dir + ".break"
    try:
        os.mkdir(breaker)
    except FileExistsError:
        try:
            if now - os.path.getmtime(breaker) > breaker_max_age:  # 지우다 죽은 흔적
                os.rmdir(breaker)
        except OSError:
            pass
        return False
    try:
        cur = current_owner(lock_dir)
        if same_owner(cur, observed) and is_stale(cur, now, stale_after, max_age, counter()):
            shutil.rmtree(lock_dir, ignore_errors=True)
            return True
        return False
    finally:
        try:
            os.rmdir(breaker)
        except OSError:
            pass


TICKET_TIMEOUT = 60.0  # 기다리는 대기자는 poll 마다 표에 살아 있음을 적는다 - 이보다 오래 끊기면 죽은 대기자
PARK_GRACE = 120.0  # 시간 안에 못 잡고 떠난 대기자의 표를 이 시간 동안 남겨 같은 이름이 다시 오면 순번을 잇는다


def queue_dir_of(lock_dir):
    # 잠금 디렉터리 안에 두면 놓을 때(rmtree) 함께 지워지므로 옆에 둔다
    return lock_dir + ".queue"


def pid_alive(pid):
    """프로세스가 살아 있으면 True, 없으면 False, 알 수 없으면 None.

    Windows 에서 os.kill(pid, 0) 은 확인이 아니라 TerminateProcess 라 쓰지 않는다.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                err = ctypes.get_last_error()
                if err == 87:  # ERROR_INVALID_PARAMETER - 그런 프로세스 없음
                    return False
                return True if err == 5 else None  # 5 = 접근 거부(있음)
            try:
                code = ctypes.c_ulong()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return None
                return code.value == 259  # STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except Exception:
            return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None


def _safe_name(who):
    s = re.sub(r"[^\w\-]+", "_", str(who or ""), flags=re.UNICODE).strip("_")
    return (s or "x")[:40]


def _stamp(epoch):
    return datetime.datetime.fromtimestamp(epoch, KST).strftime("%Y-%m-%d %H:%M:%S KST")


def _write_json(path, data, tries=3):
    tmp = f"{path}.{os.getpid()}.tmp"
    for _ in range(tries):
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, path)  # Windows 에서 다른 쪽이 읽는 중이면 잠깐 실패할 수 있다
            return True
        except OSError:
            time.sleep(0.05)
    try:
        os.remove(tmp)
    except OSError:
        pass
    return False


def read_ticket(path):
    """표 하나. 내용을 못 읽으면 이름(도착ms_pid_이름_꼬리)에서 도착 시각·pid 만 살린다."""
    name = os.path.basename(path)
    data = None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        data = None
    if not isinstance(data, dict):
        m = re.match(r"(\d+)_(\d+)_", name)
        if not m:
            return None
        data = {"arrived_epoch": int(m.group(1)) / 1000.0, "pid": int(m.group(2)), "unreadable": True}
    data["file"] = name
    return data


def list_tickets(qdir):
    try:
        names = [n for n in os.listdir(qdir) if n.endswith(".json")]
    except OSError:
        return []
    out = []
    for n in names:
        t = read_ticket(os.path.join(qdir, n))
        if t is not None:
            out.append(t)
    out.sort(key=lambda t: (float(t.get("arrived_epoch") or 0), t["file"]))
    return out


def ticket_alive(t, now, alive=pid_alive, ticket_timeout=TICKET_TIMEOUT, park_grace=PARK_GRACE):
    """표의 주인이 아직 순번을 쥐고 있는지."""
    if t.get("parked_epoch") is not None:  # 시간 안에 못 잡고 떠남 - 같은 이름이 곧 다시 온다
        return now - float(t["parked_epoch"]) < park_grace
    if alive(t.get("pid")) is False:
        return False
    if t.get("unreadable"):
        return True  # 쓰는 중에 읽었을 수 있다 - pid 가 살아 있으면 둔다
    beat = t.get("beat_epoch") or t.get("arrived_epoch")
    return now - float(beat or now) < ticket_timeout


def live_queue(qdir, now, alive=pid_alive, keep=None, **kw):
    """살아 있는 표를 도착 순으로. 죽은 표는 지운다(keep 은 자기 표라 지우지 않는다)."""
    out = []
    for t in list_tickets(qdir):
        if t["file"] == keep or ticket_alive(t, now, alive, **kw):
            out.append(t)
            continue
        try:
            os.remove(os.path.join(qdir, t["file"]))
        except OSError:
            pass
    return out


class Ticket:
    """대기자 한 명의 표. 쓰지 못하면 file 이 None 이고 순번 없이 다툰다(옛 동작)."""

    def __init__(self, lock_dir, who, now, pid=None, alive=pid_alive):
        self.qdir = queue_dir_of(lock_dir)
        self.who = who
        self.pid = os.getpid() if pid is None else pid
        self.file = None
        self.data = None
        try:
            os.makedirs(self.qdir, exist_ok=True)
        except OSError:
            return
        # 같은 이름이 떠나며 남긴 표(또는 주인이 죽은 표·자기 표)가 있으면 그 순번을 잇는다
        for t in list_tickets(self.qdir):
            if t.get("who") != who or t.get("unreadable"):
                continue
            if t.get("parked_epoch") is not None or t.get("pid") == self.pid or alive(t.get("pid")) is False:
                self.file = t["file"]
                self.data = {k: v for k, v in t.items() if k not in ("file", "parked_epoch", "parked_at")}
                break
        if self.file is None:
            self.file = f"{int(now * 1000):016d}_{self.pid}_{_safe_name(who)}_{uuid.uuid4().hex[:6]}.json"
            self.data = {"who": who, "arrived_epoch": now, "arrived_at": _stamp(now)}
        self.data["pid"] = self.pid
        if not self.beat(now):
            self.file = None

    @property
    def path(self):
        return os.path.join(self.qdir, self.file)

    def beat(self, now):
        """살아 있음을 적는다. 남이 죽은 표로 보고 지웠어도 같은 이름(같은 도착 시각)으로 다시 만든다."""
        if self.file is None:
            return False
        self.data["beat_epoch"] = now
        return _write_json(self.path, self.data)

    def park(self, now):
        if self.file is None:
            return
        self.data["parked_epoch"] = now
        self.data["parked_at"] = _stamp(now)
        _write_json(self.path, self.data)

    def remove(self):
        if self.file is None:
            return
        try:
            os.remove(self.path)
        except OSError:
            pass


def queue_position(lock_dir, who, now=None, alive=pid_alive):
    """(순번, 대기 수). 표가 없으면 순번 None."""
    now = time.time() if now is None else now
    q = live_queue(queue_dir_of(lock_dir), now, alive)
    for i, t in enumerate(q, 1):
        if t.get("who") == who:
            return i, len(q)
    return None, len(q)


def acquire(lock_dir, who, wait, stale_after, max_age, counter=count_maven, clock=time.time, sleep=time.sleep,
            poll=5.0, pid=None, alive=pid_alive):
    """잡으면 (True, None), 시간 안에 못 잡으면 (False, 지금 주인 - 비어 있으면 None).

    대기 표를 두고 살아 있는 표 가운데 맨 앞일 때만 잡으려 한다. 못 잡고 끝나면 표를 '떠남' 으로 남긴다.
    """
    now = clock()
    deadline = now + wait
    if try_lock_reentrant(lock_dir, who):
        return True, None
    ticket = Ticket(lock_dir, who, now, pid=pid, alive=alive)
    try:
        while True:
            now = clock()
            ticket.beat(now)
            head = True
            if ticket.file is not None:
                q = live_queue(ticket.qdir, now, alive, keep=ticket.file)
                head = not q or q[0]["file"] == ticket.file
            if head and try_acquire(lock_dir, who, now):
                return True, None
            owner = current_owner(lock_dir)
            if owner and owner.get("who") == who:
                return True, None  # 같은 이름이 다시 잡으려 하면 이미 잡은 것으로 본다
            # 비어 있는데 순번이 아니면 maven 개수를 세지 않는다(낡은 잠금 판정이 필요 없다)
            if owner is not None and is_stale(owner, now, stale_after, max_age, counter()):
                if break_stale(lock_dir, owner, now, stale_after, max_age, counter):
                    continue
            if now >= deadline:
                ticket.park(now)
                return False, owner
            sleep(min(poll, max(0.0, deadline - now)) or poll)
    finally:
        if ticket.data is None or ticket.data.get("parked_epoch") is None:
            ticket.remove()  # 잡았거나 예외로 끝남 - 순번을 놓는다(떠남 표만 남긴다)


def try_lock_reentrant(lock_dir, who):
    """같은 이름이 이미 쥔 잠금이면 줄 서지 않고 잡은 것으로 본다(종전 동작)."""
    if not os.path.isdir(lock_dir):
        return False
    owner = read_owner(lock_dir)
    return bool(owner and owner.get("who") == who)


def release(lock_dir, who, force=False):
    """놓으면 0, 잠금이 없으면 0(이미 놓음), 남의 잠금이면 1."""
    if not os.path.isdir(lock_dir):
        return 0
    owner = read_owner(lock_dir)
    if not force and (owner is None or owner.get("who") != who):
        return 1  # 남의 잠금이거나 막 만들어져 주인 기록 전인 잠금은 놓지 않는다
    shutil.rmtree(lock_dir, ignore_errors=True)
    return 0


def find_bash():
    """명령을 돌릴 bash. Windows 에서 PATH 의 bash 는 WSL(System32)일 수 있어 Git Bash 전체 경로를 먼저 본다."""
    env = os.environ.get("PA_BASH")
    if env and os.path.isfile(env):
        return env
    if os.name == "nt":
        for p in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files (x86)\Git\bin\bash.exe"):
            if os.path.isfile(p):
                return p
        found = shutil.which("bash")
        if found and "system32" not in found.lower():
            return found
        return None
    return shutil.which("bash") or "/bin/bash"


def command_string(parts):
    """run 뒤 인자를 셸 명령 한 줄로. 한 덩어리면 그대로, 여럿이면 각각 따옴표로 감싸 잇는다."""
    if parts and parts[0] == "--":
        parts = parts[1:]
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    import shlex
    return " ".join(shlex.quote(p) for p in parts)


def write_beat(lock_dir, token, now):
    """주인이 그대로(token 같음)일 때만 살아 있음 시각을 적는다. 잠금이 사라졌으면 다시 만들지 않는다."""
    owner = read_owner(lock_dir)
    if not owner or owner.get("token") != token:
        return False
    owner["beat_epoch"] = now
    owner["beat_at"] = datetime.datetime.fromtimestamp(now, KST).strftime("%Y-%m-%d %H:%M:%S KST")
    tmp = os.path.join(lock_dir, OWNER + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(owner, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(lock_dir, OWNER))
        return True
    except OSError:
        return False


def run(lock_dir, who, wait, stale_after, max_age, cmd, cwd=None, counter=count_maven, runner=None,
        beat_interval=60.0):
    """잠금을 잡고 cmd 를 bash 로 실행한 뒤 놓는다. 명령 종료 코드, 못 잡으면 3.

    실행하는 동안 beat_interval 초마다 살아 있음을 적어, 오래 걸리는 회귀를 max-age 로 넘겨받지 않게 한다.
    """
    import threading
    # 같은 이름이 이미 잡고 있는 잠금을 다시 잡은 경우(재진입)에는 끝나도 놓지 않는다 - 먼저 잡은 실행이 아직 돌고 있다.
    # 실측: 같은 --who 로 띄운 짧은 컴파일 확인이 끝나며 놓아, 돌고 있던 긴 회귀의 잠금이 풀리고 다른 maven 이 끼어들었다.
    pre = read_owner(lock_dir) if os.path.isdir(lock_dir) else None
    reentrant = bool(pre and pre.get("who") == who)
    ok, owner = acquire(lock_dir, who, wait, stale_after, max_age, counter=counter)
    if not ok:
        print(f"[mvn-lock] 아직 잡혀 있음: {(owner or {}).get('who')} ({(owner or {}).get('acquired_at')}) "
              f"- 명령을 실행하지 않았다, 같은 명령을 다시 부른다{position_note(lock_dir, who)}", flush=True)
        return 3
    print(f"[mvn-lock] 잡음: {who}", flush=True)
    token = (read_owner(lock_dir) or {}).get("token")
    stop = threading.Event()

    def beat():
        while not stop.wait(beat_interval):
            write_beat(lock_dir, token, time.time())

    write_beat(lock_dir, token, time.time())
    t = threading.Thread(target=beat, daemon=True)
    if not reentrant:
        t.start()
    try:
        if runner is not None:
            return runner(cmd, cwd)
        bash = find_bash()
        if not bash:
            print("[mvn-lock] bash 를 찾지 못함(PA_BASH 로 Git Bash 경로를 준다)", flush=True)
            return 2
        return subprocess.run([bash, "-c", cmd], cwd=cwd).returncode
    finally:
        stop.set()
        if t.is_alive():
            t.join(timeout=10)  # 놓기 전에 살아 있음 쓰기를 멈춘다 - 지우는 중에 다시 쓰지 않게
        if reentrant:
            print(f"[mvn-lock] 재진입이라 놓지 않음: {who} - 먼저 잡은 실행이 놓는다", flush=True)
        else:
            release(lock_dir, who)
            print(f"[mvn-lock] 놓음: {who}", flush=True)


def main(argv=None):
    fix_console_encoding()
    ap = argparse.ArgumentParser(description="같은 작업 트리의 maven 을 한 번에 하나로 잠근다")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("acquire")
    a.add_argument("--who", required=True)
    a.add_argument("--wait", type=float, default=540, help="이 호출에서 기다릴 초(전경 한 번 570초 이내)")
    r = sub.add_parser("release")
    r.add_argument("--who", required=True)
    r.add_argument("--force", action="store_true")
    sub.add_parser("status")
    x = sub.add_parser("run", help="잠금을 잡고 명령을 Git Bash 로 실행한 뒤 놓는다")
    x.add_argument("--who", required=True)
    x.add_argument("--wait", type=float, default=540, help="잠금을 기다릴 초(전경 한 번 570초 이내)")
    x.add_argument("--cwd", default=None)
    x.add_argument("command", nargs=argparse.REMAINDER)
    for p in (a, r, sub.choices["status"], x):
        p.add_argument("--lock-dir", default=None)
        p.add_argument("--stale-after", type=float, default=120)
        p.add_argument("--max-age", type=float, default=3 * 3600)
    args = ap.parse_args(argv)
    lock_dir = args.lock_dir or default_lock_dir()

    if args.cmd == "run":
        cmd = command_string(args.command)
        if not cmd:
            print("[mvn-lock] 실행할 명령이 없다: run --who X -- '<명령>'")
            return 2
        return run(lock_dir, args.who, args.wait, args.stale_after, args.max_age, cmd, args.cwd)
    if args.cmd == "acquire":
        ok, owner = acquire(lock_dir, args.who, args.wait, args.stale_after, args.max_age)
        if ok:
            print(f"[mvn-lock] 잡음: {args.who}")
            return 0
        print(f"[mvn-lock] 아직 잡혀 있음: {(owner or {}).get('who')} ({(owner or {}).get('acquired_at')}) "
              f"- 같은 명령을 다시 부른다{position_note(lock_dir, args.who)}")
        return 3
    if args.cmd == "release":
        rc = release(lock_dir, args.who, args.force)
        owner = read_owner(lock_dir)
        print("[mvn-lock] 놓음" if rc == 0 else f"[mvn-lock] 남의 잠금이라 놓지 않음: {(owner or {}).get('who')}")
        return rc
    owner = read_owner(lock_dir)
    if not os.path.isdir(lock_dir):
        print("[mvn-lock] 비어 있음")
    else:
        print(f"[mvn-lock] 주인: {(owner or {}).get('who')} ({(owner or {}).get('acquired_at')}), maven {count_maven()}개")
    for line in queue_lines(lock_dir):
        print(line)
    return 0


def position_note(lock_dir, who):
    pos, n = queue_position(lock_dir, who)
    if pos is None:
        return ""
    return f" (대기 순번 {pos}/{n} - {PARK_GRACE:.0f}초 안에 같은 --who 로 다시 부르면 순번을 잇는다)"


def queue_lines(lock_dir, now=None, alive=pid_alive):
    """status 의 대기 줄. 대기자가 없으면 아무것도 내지 않는다(종전 출력 그대로)."""
    now = time.time() if now is None else now
    q = live_queue(queue_dir_of(lock_dir), now, alive)
    if not q:
        return []
    out = [f"[mvn-lock] 대기 {len(q)}명(도착 순, 맨 앞만 잡는다 - 표를 모르는 옛 대기자는 순번 밖에서 다툰다)"]
    for i, t in enumerate(q, 1):
        state = "잠시 떠남(다시 부르면 순번 유지)" if t.get("parked_epoch") is not None else "대기 중"
        out.append(f"[mvn-lock]   {i}. {t.get('who')} (도착 {t.get('arrived_at') or '-'}, pid {t.get('pid')}, {state})")
    return out


if __name__ == "__main__":
    sys.exit(main())
