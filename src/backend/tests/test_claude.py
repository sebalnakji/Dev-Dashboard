"""Claude 세션 관리 테스트.

실제 claude 명령 · 프로세스 종료 · 터미널 열기는 부르지 않는다. 모두 이 PC 의 실제 세션을
건드리기 때문이다. 대신 `claude agents` 목록과 명령 결과를 흉내 내 판단 로직만 확인한다.
여기 시험하는 판단은 모두 실제로 겪은 문제에서 나왔다 (복사본 · /clear 뒤 이름을 잃음 · 하위 세션 오인 등).
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from devdash.api import claude_routes
from devdash.claude import agents, chat, registry, service
from devdash.claude.service import SessionService

ID_A, ID_B, ID_C = "aaaaaaaa", "bbbbbbbb", "cccccccc"
FIRST_A = "aaaaaaaa-1111-2222-3333-444444444444"
"""A 의 처음 대화 번호 (--all 의 sessionId)."""
AFTER_CLEAR_A = "dddddddd-1111-2222-3333-444444444444"
"""A 가 /clear 한 뒤의 대화 번호 (켜진 목록의 sessionId)."""
FIRST_B = "bbbbbbbb-1111-2222-3333-444444444444"
FIRST_C = "cccccccc-1111-2222-3333-444444444444"


def bg(sid, conversation, name, cwd, **kw) -> dict:
    """claude agents 의 백그라운드 행."""
    return {
        "id": sid,
        "sessionId": conversation,
        "name": name,
        "cwd": cwd,
        "kind": "background",
        **kw,
    }


# --- 배치 파일 (registry) ---


def test_배치는_없거나_옛_형식이면_비어_있다(tmp_path):
    path = tmp_path / "sessions.json"
    assert registry.load(path) == registry.empty()
    path.write_text('{"sessions": [{"id": "x", "name": "옛 등록"}]}', encoding="utf-8")
    assert registry.load(path) == registry.empty()


def test_그룹_만들기_이름_바꾸기_지우기():
    data = registry.empty()
    registry.add_group(data, " 업무 ")
    with pytest.raises(ValueError):
        registry.add_group(data, "업무")
    registry.place(data, ID_A, "업무", [ID_A])
    registry.rename_group(data, "업무", "회사")
    assert registry.group_of(data, ID_A) == "회사"
    registry.remove_group(data, "회사")
    # 세션은 지우지 않고 "분류 안 됨"으로
    assert registry.group_of(data, ID_A) is None and ID_A in data["sessions"]


def test_옮기면_그_그룹의_순서를_다시_매긴다():
    data = registry.empty()
    registry.add_group(data, "G")
    registry.place(data, ID_A, "G", [ID_A, ID_B])
    registry.place(data, ID_C, "G", [ID_C, ID_A, ID_B])
    assert [registry.order_of(data, s) for s in (ID_C, ID_A, ID_B)] == [0, 1, 2]
    with pytest.raises(ValueError):
        registry.place(data, ID_A, "없는 그룹", [ID_A])


def test_삭제_복원_정보는_30일_뒤에_지운다():
    data = registry.empty()
    now = time.time()
    data["deleted"] = [
        {"id": "old", "deletedAt": now - registry.KEEP_DELETED - 1},
        {"id": "new", "deletedAt": now - 3600},
    ]
    registry.prune_deleted(data, now)
    assert [d["id"] for d in data["deleted"]] == ["new"]


def test_배치는_잠근_채_고치고_통째로_바꿔_끼운다(tmp_path):
    """잠그지 않으면 화면의 두 요청이 동시에 고칠 때 한쪽 갱신이 사라진다."""
    path = tmp_path / "sessions.json"
    registry.save(registry.empty(), path)
    errors: list[Exception] = []

    def add(prefix: str) -> None:
        try:
            for i in range(30):
                with registry.editing(path) as data:
                    data["sessions"][f"{prefix}{i}"] = {"order": i}
        except Exception as exc:  # pragma: no cover - 실패할 때만 본다
            errors.append(exc)

    threads = [threading.Thread(target=add, args=(p,)) for p in "xy"]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert len(registry.load(path)["sessions"]) == 60


def test_블록에서_예외가_나면_저장하지_않는다(tmp_path):
    path = tmp_path / "sessions.json"
    registry.save(registry.empty(), path)
    with pytest.raises(RuntimeError), registry.editing(path) as data:
        registry.add_group(data, "G")
        raise RuntimeError
    assert registry.load(path)["groups"] == []


# --- claude 명령 결과 해석 ---


def test_신뢰하지_않은_폴더는_승인_방법을_알려준다():
    assert "신뢰" in agents.explain(1, "Error: Workspace not trusted")


def test_그_밖의_실패는_첫_줄을_돌려주고_성공은_None():
    assert agents.explain(2, "\n  boom\nmore") == "boom"
    assert agents.explain(0, "ok") is None


def test_Claude_세션_표시를_지우고_사용자_설정은_남긴다():
    env = {
        "CLAUDECODE": "1",
        "CLAUDE_CODE_CHILD_SESSION": "1",
        "CLAUDE_JOB_DIR": "x",
        "CLAUDE_PID": "1",
        "CLAUDE_CONFIG_DIR": "C:/cfg",
        "PATH": "p",
    }
    assert agents.clean_env(env) == {"CLAUDE_CONFIG_DIR": "C:/cfg", "PATH": "p"}


@pytest.fixture
def ran(monkeypatch):
    """subprocess.run 을 흉내 내 claude 에 넘긴 인자 · 폴더 · 환경을 적는다."""
    calls: list[dict] = []

    def fake_run(args, **kw):
        calls.append({"args": args[1:], "cwd": kw.get("cwd"), "env": kw.get("env")})
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(agents, "claude_exe", lambda: "claude")
    monkeypatch.setattr(agents.subprocess, "run", fake_run)
    monkeypatch.setenv("CLAUDE_CODE_CHILD_SESSION", "1")
    return calls


def test_새_세션은_그_폴더에서_이름과_원격_제어를_붙여_백그라운드로_띄운다(ran):
    """원격 제어 없이 만든 세션은 Claude 앱 사이드바에 보이지 않는다."""
    assert agents.create("C:/proj", "새 세션") is None
    call = ran[0]
    assert call["args"] == ["--bg", "--name", "새 세션", "--remote-control"]
    assert call["cwd"] == "C:/proj"
    # 표시를 물려받으면 새 claude 가 하위 세션으로 여겨 기록을 남기지 않는다
    assert "CLAUDE_CODE_CHILD_SESSION" not in call["env"]


def test_복원은_원격_제어를_더하고_호환_시험에서는_더하지_않는다(ran):
    """시험 세션에 원격 제어를 붙이면 Claude 앱의 '최근 항목' 에 시험할 때마다 하나씩 남는다."""
    agents.restore("C:/proj", FIRST_A, ["--name", "a"], None)
    agents.restore("C:/proj", FIRST_A, ["--name", "a"], None, remote=False)
    assert ran[0]["args"] == ["--bg", "--resume", FIRST_A, "--name", "a", "--remote-control"]
    assert ran[1]["args"] == ["--bg", "--resume", FIRST_A, "--name", "a"]


def test_이어_열기는_전체_번호에_resume_만_붙인다(ran):
    """--name 같은 플래그를 붙이거나 번호를 줄이면 원본 대신 복사본이 생긴다."""
    agents.resume("C:/proj", FIRST_A)
    assert ran[0]["args"] == ["--bg", "--resume", FIRST_A] and ran[0]["cwd"] == "C:/proj"


def test_로그인_상태는_로그인_여부_방식_만료_시각만_추린다():
    # 실제 출력에는 이메일 · 조직 같은 값도 있지만 화면에는 내보내지 않는다
    out = json.dumps(
        {
            "loggedIn": True,
            "authMethod": "claude.ai",
            "loginExpiresAt": "2027-01-04T23:11:20.923Z",
            "email": "someone@example.com",
        }
    )
    assert agents.parse_login("경고 한 줄\n" + out) == {
        "loggedIn": True,
        "method": "claude.ai",
        "expiresAt": "2027-01-04T23:11:20.923Z",
    }


def test_기간이_끝나_로그인이_풀리면_loggedIn_이_거짓():
    out = '{"loggedIn": false, "authMethod": "none", "loginExpiresAt": null}'
    assert agents.parse_login(out) == {"loggedIn": False, "method": "none", "expiresAt": None}


def test_로그인_상태를_못_읽으면_알_수_없음():
    unknown = {"loggedIn": None, "method": None, "expiresAt": None}
    assert agents.parse_login("claude 를 실행하지 못했습니다") == unknown
    assert agents.parse_login("{깨진 json}") == unknown
    assert agents.parse_login('{"authMethod": "claude.ai"}') == unknown


def test_로그인_상태는_auth_status_를_JSON_으로_묻는다(ran):
    agents.login_status()
    assert ran[0]["args"] == ["auth", "status", "--json"]


def test_로그인_API_는_로그아웃도_200_으로_준다(monkeypatch):
    # 로그아웃 상태에서 claude 가 0 이 아닌 코드로 끝나도 화면에는 '풀림'으로 보여야 한다
    monkeypatch.setattr(agents, "_run", lambda *a, **k: (1, '{"loggedIn": false}'))
    app = FastAPI()
    app.include_router(claude_routes.router)
    r = TestClient(app).get("/api/claude/login")
    assert r.status_code == 200 and r.json()["loggedIn"] is False


def test_마지막_대화_번호는_clear_뒤에_바뀌는_resumeSessionId_에서(tmp_path, monkeypatch):
    """/clear 하면 sessionId 는 처음 번호로 남고 resumeSessionId 만 새 번호가 된다."""
    monkeypatch.setattr(agents, "JOBS", tmp_path)
    (tmp_path / ID_A).mkdir()
    state = {"sessionId": FIRST_A, "resumeSessionId": AFTER_CLEAR_A}
    (tmp_path / ID_A / "state.json").write_text(json.dumps(state), encoding="utf-8")
    assert agents.last_conversation(ID_A) == AFTER_CLEAR_A
    (tmp_path / ID_A / "state.json").write_text(json.dumps({"sessionId": FIRST_A}), "utf-8")
    assert agents.last_conversation(ID_A) == FIRST_A
    assert agents.last_conversation("없음") is None


def test_복원은_지울_때_적어_둔_실행_옵션을_다시_붙인다(ran):
    """지운 뒤라 원본이 없어 옵션을 붙여도 복사본이 생기지 않는다.
    --name 이 빠지면 Claude 가 스스로 다시 띄울 때 이름이 번호로 바뀐다."""
    agents.restore("C:/proj", AFTER_CLEAR_A, ["--name", "alpha", "--model", "haiku"], "alpha")
    assert ran[0]["args"] == [
        "--bg",
        "--resume",
        AFTER_CLEAR_A,
        "--name",
        "alpha",
        "--model",
        "haiku",
        "--remote-control",
    ]


def test_옛_복원_정보는_원격_제어와_이름을_더한다(ran):
    agents.restore("C:/proj", AFTER_CLEAR_A, [], "alpha")
    assert ran[0]["args"] == [
        "--bg",
        "--resume",
        AFTER_CLEAR_A,
        "--remote-control",
        "--name",
        "alpha",
    ]
    agents.restore("C:/proj", AFTER_CLEAR_A, [], None)
    assert ran[1]["args"] == ["--bg", "--resume", AFTER_CLEAR_A, "--remote-control"]


def test_신뢰_폴더는_승인한_것만_있는_폴더만(tmp_path, monkeypatch):
    ok, no = tmp_path / "ok", tmp_path / "no"
    ok.mkdir()
    no.mkdir()
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    projects = {
        str(ok): {"hasTrustDialogAccepted": True},
        str(no): {},
        "Z:/없음": {"hasTrustDialogAccepted": True},
    }
    (cfg / ".claude.json").write_text(json.dumps({"projects": projects}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    assert agents.trusted_folders() == [str(ok)]


# --- PC 메모리 ---


def test_앱별_메모리는_이름으로_합치고_못_읽는_프로세스는_건너뛴다(monkeypatch):
    from types import SimpleNamespace

    from devdash.local import system

    def proc(name, rss):
        mem = SimpleNamespace(rss=rss) if rss is not None else None
        return SimpleNamespace(info={"name": name, "memory_info": mem})

    procs = [proc("chrome.exe", 100), proc("chrome.exe", 50), proc("node", 7), proc("x", None)]
    monkeypatch.setattr(system.psutil, "process_iter", lambda attrs: procs)
    assert system.app_memory() == {"chrome": 150, "node": 7}


def test_이_PC_메모리와_프로세스_트리_끄기는_어느_OS_에서나_된다():
    import subprocess
    import sys
    import time

    from devdash.local import kill_tree, memory_status

    total, avail = memory_status()
    assert total > 0 and 0 < avail <= total
    # 자식이 손자를 띄운 채 기다린다 — 트리째 끈다
    code = (
        "import subprocess, sys, time; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)"
    )
    proc = subprocess.Popen([sys.executable, "-c", code])
    time.sleep(1.5)
    kill_tree(proc.pid)
    assert proc.wait(timeout=10) is not None
    kill_tree(proc.pid)  # 이미 없어도 조용히 끝난다


# --- 세션 칸 (서비스) ---


@pytest.fixture
def svc(tmp_path, monkeypatch):
    """실제 claude · 프로세스 · 터미널을 부르지 않는 서비스.

    every = `agents --all` 행, live = `agents --json` 행. 시험이 고치면 다음 조회에 반영된다."""
    project = tmp_path / "proj"
    project.mkdir()
    cwd = str(project)
    every = [
        bg(ID_A, FIRST_A, "alpha", cwd, state="done"),
        bg(ID_B, FIRST_B, "beta", cwd, state="done"),
        bg(ID_C, FIRST_C, None, cwd, state="done"),  # Claude 쪽 이름이 빈 세션
    ]
    live: list[dict] = []
    calls: list[tuple] = []
    monkeypatch.setattr(chat, "PROJECTS", tmp_path / "claude-projects")
    _fresh_chat_cache(monkeypatch)
    monkeypatch.setattr(agents, "all_sessions", lambda: every)
    monkeypatch.setattr(agents, "live_sessions", lambda: live)
    monkeypatch.setattr(agents, "in_roster", lambda conversation: False)
    monkeypatch.setattr(agents, "bg_task_count", lambda sid: 1)
    monkeypatch.setattr(agents, "last_conversation", lambda sid: None)
    monkeypatch.setattr(agents, "first_conversation", lambda sid: None, raising=False)
    monkeypatch.setattr(agents, "job_state", lambda sid: None)
    monkeypatch.setattr(agents, "respawn_flags", lambda sid: [])
    monkeypatch.setattr(service, "end_session", lambda pid: calls.append(("kill", pid)))
    monkeypatch.setattr(
        service, "open_terminal", lambda cwd, title, args: calls.append(("term", args))
    )
    monkeypatch.setattr(
        agents, "resume", lambda cwd, conv: calls.append(("resume", cwd, conv)) or None
    )
    monkeypatch.setattr(agents, "confirm_started", lambda sid, limit=25: None)
    monkeypatch.setattr(agents, "ensure_remote", lambda sid: calls.append(("remote", sid)))
    s = SessionService(tmp_path / "sessions.json")
    # 오래 걸리는 일은 뒤에서 도는 일이라, 시험에서는 돌리지 않고 무엇을 돌릴지만 적는다
    s._background = lambda fn, *args: calls.append(("bg", fn, args))
    # 목록을 2초 기억하면 시험이 고친 목록이 안 보인다
    monkeypatch.setattr(service, "LIST_CACHE_SECONDS", -1)
    monkeypatch.setattr(service, "STALE_SECONDS", -1)  # 뒤에서 받지 않고 그 자리에서
    s.every, s.live, s.calls, s.cwd = every, live, calls, cwd
    return s


def _fresh_chat_cache(monkeypatch) -> None:
    """chat 은 기록 파일 위치 · 결과를 대화 번호로 기억한다 — 앞 시험의 파일을 들고 있지 않게 비운다."""
    for name in ("_context_paths", "_context_cache", "_title_cache"):
        monkeypatch.setattr(chat, name, {})


def run_background(svc) -> None:
    """적어 둔 뒤의 일을 지금 돌린다."""
    pending = [c for c in svc.calls if c[0] == "bg"]
    svc.calls[:] = [c for c in svc.calls if c[0] != "bg"]
    for _, fn, args in pending:
        fn(*args)


def names(svc) -> dict:
    return {r["name"]: r for r in svc.rows()}


def test_등록하지_않아도_all_의_세션이_모두_보인다(svc):
    rows = names(svc)
    # 오래 꺼진 세션은 --all 에만 state done 으로 있다. 상태로 거르지 않는다
    assert set(rows) == {"alpha", "beta", "proj · cccccccc"}
    assert all(r["state"] == "off" and r["group"] is None for r in rows.values())
    assert rows["proj · cccccccc"]["named"] is False


def test_대화형_세션은_따로_보이고_그룹이_없다(svc):
    svc.live.append(
        {"sessionId": "eeee-1", "name": "터미널", "cwd": svc.cwd, "kind": "interactive"}
    )
    view = svc.view()
    assert [r["name"] for r in view["interactive"]] == ["터미널"]
    assert view["interactive"][0]["state"] == "terminal"
    assert "터미널" not in {r["name"] for r in view["sessions"]}


def test_clear_로_대화_번호가_바뀌어도_목록_번호로_그룹을_지킨다(svc):
    assert svc.edit(lambda d: registry.add_group(d, "G")) is None
    assert svc.place(ID_A, "G", [ID_A]) is None
    # /clear: 목록 번호 · 이름은 그대로, 켜진 목록의 대화 번호만 바뀐다
    svc.live.append(bg(ID_A, AFTER_CLEAR_A, "alpha", svc.cwd, pid=9, state="done"))
    row = names(svc)["alpha"]
    assert row["group"] == "G" and row["state"] == "on"
    assert row["conversation"] == AFTER_CLEAR_A


def test_이어_열기는_all_의_처음_대화_번호로(svc):
    """/clear 뒤의 새 번호로 이으면 새 목록 번호가 생기고 이름 · 옵션을 잃는다."""
    svc.live.append(bg(ID_A, AFTER_CLEAR_A, "alpha", svc.cwd, state="blocked"))  # 연결 끊김
    row = svc.entry(ID_A)
    assert row["resumeId"] == FIRST_A
    assert svc.start(row) is None
    assert names(svc)["alpha"]["state"] == "starting"
    assert svc.start(row) == "이미 처리 중입니다"
    run_background(svc)
    assert ("resume", svc.cwd, FIRST_A) in svc.calls
    # 원격 제어를 먼저 넣고 띄운다 — 앱과 끊긴 채 뜨지 않게
    assert svc.calls.index(("remote", ID_A)) < svc.calls.index(("resume", svc.cwd, FIRST_A))


def test_원격_제어가_저장되지_않은_세션은_옵션에_넣는다(tmp_path, monkeypatch):
    """실행 중에 켠 원격 제어는 저장되지 않아, 다시 켜지면 앱과 끊긴 채 떴다."""
    monkeypatch.setattr(agents, "JOBS", tmp_path)
    job = tmp_path / "abcd1234"
    job.mkdir()
    state = {"state": "blocked", "respawnFlags": ["--name", "a", "--model", "opus"], "keep": 1}
    (job / "state.json").write_text(json.dumps(state), encoding="utf-8")
    assert agents.ensure_remote("abcd1234") is True
    saved = json.loads((job / "state.json").read_text(encoding="utf-8"))
    assert saved["respawnFlags"] == ["--name", "a", "--model", "opus", "--remote-control"]
    assert saved["keep"] == 1  # 다른 내용은 그대로
    assert agents.ensure_remote("abcd1234") is False  # 이미 있으면 그대로
    assert agents.ensure_remote("없음") is False  # 기록이 없으면 건드리지 않는다
    (job / "state.json").write_text(json.dumps({"state": "done"}), encoding="utf-8")
    assert agents.ensure_remote("abcd1234") is False  # 옵션 목록이 없으면 건드리지 않는다


def test_꺼진_세션의_대화는_관리자가_기억하는_마지막_번호로(svc, monkeypatch):
    monkeypatch.setattr(agents, "last_conversation", lambda sid: AFTER_CLEAR_A)
    assert names(svc)["alpha"]["conversation"] == AFTER_CLEAR_A


def test_대화가_없는_세션은_해제_연결_이어_열기를_막는다(svc, monkeypatch):
    """관리자 기록이 계속 working 이라, 끊으면 Claude 가 다시 띄우고 그 사이 이어 열면 복사본이 생긴다.
    종료 코드 0 으로 끝낼 수 없는 OS(윈도우가 아닌 곳)에서만 그렇다."""
    monkeypatch.setattr(service, "CLEAN_EXIT", False)
    monkeypatch.setattr(agents, "job_state", lambda sid: "working")
    svc.live.append(bg(ID_A, FIRST_A, "alpha", svc.cwd, pid=9, state="blocked", status="idle"))
    assert "대화가 없는" in svc.stop(svc.entry(ID_A))
    assert ("kill", 9) not in svc.calls
    assert "대화가 없는" in svc.start(svc.entry(ID_B))  # 꺼져 보이는 사이
    assert "대화가 없는" in svc.foreground(svc.entry(ID_B))
    assert not any(c[0] in ("bg", "term") for c in svc.calls)


def test_대화가_있는_세션은_관리자_기록이_done_이면_그대로_끈다(svc, monkeypatch):
    monkeypatch.setattr(agents, "job_state", lambda sid: "done")
    svc.live.append(bg(ID_A, FIRST_A, "alpha", svc.cwd, pid=9, state="done", status="idle"))
    assert svc.stop(svc.entry(ID_A)) is None
    assert ("kill", 9) in svc.calls


def test_관리자_기록_상태를_읽는다(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "JOBS", tmp_path)
    (tmp_path / ID_A).mkdir()
    (tmp_path / ID_A / "state.json").write_text('{"state": "working"}', encoding="utf-8")
    assert agents.job_state(ID_A) == "working"
    assert agents.job_state("없음") is None


def test_답을_만드는_중이면_해제를_거절한다(svc):
    svc.live.append(bg(ID_A, FIRST_A, "alpha", svc.cwd, pid=9, state="working", status="busy"))
    assert "작업 중" in svc.stop(svc.entry(ID_A))
    assert ("kill", 9) not in svc.calls


def test_백그라운드_작업만_돌면_확인을_받고_끈다(svc):
    """서버를 띄워 둔 세션은 채팅이 멈춰 있어도 busy 다."""
    svc.live.append(bg(ID_A, FIRST_A, "alpha", svc.cwd, pid=9, state="done", status="busy"))
    row = svc.entry(ID_A)
    assert "confirm" in svc.stop(row)
    assert svc.stop(row, force=True) is None
    assert ("kill", 9) in svc.calls


def test_포그라운드는_꺼졌으면_처음_번호로_이어_열고_켜졌으면_붙는다(svc):
    """켜진 대화를 포그라운드로 또 열면 복사본이 생겨 붙기만 한다."""
    assert svc.foreground(svc.entry(ID_A)) is None
    assert ("term", ["claude", "--resume", FIRST_A]) in svc.calls
    svc.live.append(bg(ID_B, FIRST_B, "beta", svc.cwd, pid=9))
    assert svc.foreground(svc.entry(ID_B)) is None
    assert ("term", ["claude", "attach", ID_B]) in svc.calls


# --- 삭제 · 복원 ---


def test_삭제하면_claude_rm_하고_복원_정보를_남긴다(svc, monkeypatch):
    removed: list[str] = []
    monkeypatch.setattr(agents, "remove", lambda sid: removed.append(sid) or None)
    monkeypatch.setattr(agents, "last_conversation", lambda sid: AFTER_CLEAR_A)
    monkeypatch.setattr(agents, "respawn_flags", lambda sid: ["--name", "alpha"])
    svc.edit(lambda d: registry.add_group(d, "G"))
    svc.place(ID_A, "G", [ID_A])
    assert svc.delete(svc.entry(ID_A)) is None
    assert names(svc)["alpha"]["state"] == "deleting"
    run_background(svc)
    assert removed == [ID_A]
    data = registry.load(svc.path)
    assert ID_A not in data["sessions"]
    record = data["deleted"][0]
    # 지우면 관리자 기록이 사라지므로 마지막 대화 번호를 먼저 읽어 둔다
    assert record["sessionId"] == AFTER_CLEAR_A and record["group"] == "G"
    assert record["cwd"] == svc.cwd and record["name"] == "alpha"
    assert record["flags"] == [
        "--name",
        "alpha",
    ]  # 지우면 관리자 기록과 함께 사라지므로 먼저 적어 둔다


def test_켜진_세션은_끄고_지운다_작업_중이면_거절(svc, monkeypatch):
    monkeypatch.setattr(agents, "remove", lambda sid: None)
    monkeypatch.setattr(agents, "wait_roster_clear", lambda c, limit=20: True)
    svc.live.append(bg(ID_A, FIRST_A, "alpha", svc.cwd, pid=9, state="working"))
    assert "작업 중" in svc.delete(svc.entry(ID_A))
    svc.live[0]["state"] = "done"
    assert svc.delete(svc.entry(ID_A)) is None
    run_background(svc)
    assert ("kill", 9) in svc.calls


def test_삭제가_실패하면_이유를_줄에_싣는다(svc, monkeypatch):
    monkeypatch.setattr(agents, "remove", lambda sid: "작업용 복사본이 있어 지우지 않았습니다")
    svc.delete(svc.entry(ID_A))
    run_background(svc)
    row = names(svc)["alpha"]
    assert "작업용 복사본" in row["error"] and row["state"] == "off"
    assert registry.load(svc.path)["deleted"] == []


def _deleted(svc, conversation=AFTER_CLEAR_A, group="G") -> None:
    def change(d):
        if group not in registry.group_names(d):
            registry.add_group(d, group)
        d["deleted"].append(
            {
                "id": ID_A,
                "name": "alpha",
                "group": group,
                "cwd": svc.cwd,
                "sessionId": conversation,
                "deletedAt": time.time(),
            }
        )

    svc.edit(change)


def _transcript(svc, conversation: str, *titles: str) -> None:
    """시험용 대화 기록. titles 는 /rename · --name 이 남기는 custom-title 줄들 (나중 것이 마지막)."""
    folder = svc.path.parent / "claude-projects" / "C--proj"
    folder.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "user", "message": {"content": "안녕"}})]
    lines += [json.dumps({"type": "custom-title", "customTitle": t}) for t in titles]
    (folder / f"{conversation}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_목록에서_이름을_잃은_세션은_대화_기록의_마지막_이름으로_보인다(svc):
    """Claude 가 스스로 다시 띄우면 --name 없이 붙인 이름은 목록 번호가 된다."""
    svc.every[0]["name"] = ID_A  # 목록 이름이 번호로 나온다
    _transcript(svc, FIRST_A, "옛 이름", "alpha")
    row = names(svc)["alpha"]
    assert row["lostName"] and row["named"] and row["id"] == ID_A


def test_이름도_대화_기록의_이름도_없으면_폴더와_번호로(svc):
    svc.every[0]["name"] = ID_A  # 켜진 세션은 이름이 없으면 번호를 이름 자리에 넣어 준다
    _transcript(svc, FIRST_A)
    row = names(svc)["proj · aaaaaaaa"]
    assert not row["lostName"] and not row["named"]


def test_이름을_잃은_세션을_지우면_대화_기록의_이름으로_복원_정보를_남긴다(svc, monkeypatch):
    """복원 때 --name 으로 되살리게 — 번호를 이름으로 적지 않는다."""
    monkeypatch.setattr(agents, "remove", lambda sid: None)
    svc.every[0]["name"] = ID_A
    _transcript(svc, FIRST_A, "alpha")
    svc.delete(svc.entry(ID_A))
    run_background(svc)
    assert registry.load(svc.path)["deleted"][0]["name"] == "alpha"


def test_대화_기록의_마지막_이름을_읽는다(tmp_path, monkeypatch):
    monkeypatch.setattr(chat, "PROJECTS", tmp_path)
    _fresh_chat_cache(monkeypatch)
    (tmp_path / "C--p").mkdir()
    lines = [
        {"type": "custom-title", "customTitle": "처음"},
        {"type": "user", "message": {"content": "custom-title 이라는 글자가 든 질문"}},
        {"type": "custom-title", "customTitle": "dev-dashboard"},
        {"type": "assistant", "message": {"content": "답"}},
    ]
    path = tmp_path / "C--p" / f"{FIRST_A}.jsonl"
    path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")
    assert chat.title(FIRST_A) == "dev-dashboard"
    assert chat.title(FIRST_B) is None


def test_대화_파일이_없으면_복원을_막는다(svc):
    _deleted(svc)
    assert svc.view()["deleted"][0]["restorable"] is False
    assert "정리" in svc.restore(ID_A)


def test_복원하면_마지막_대화로_띄우고_그룹을_되돌린다(svc, monkeypatch, tmp_path):
    folder = tmp_path / "claude-projects" / "C--proj"
    folder.mkdir(parents=True)
    (folder / f"{AFTER_CLEAR_A}.jsonl").write_text("{}\n", encoding="utf-8")
    _deleted(svc)
    svc.every[:] = [r for r in svc.every if r["id"] != ID_A]
    assert svc.view()["deleted"][0]["restorable"] is True

    def resumed(cwd, conv, flags, name):
        svc.calls.append(("resume", cwd, conv, tuple(flags), name))
        svc.every.append(bg("ffffffff", conv, "alpha", cwd, pid=7))

    monkeypatch.setattr(agents, "restore", resumed)
    assert svc.restore(ID_A) is None
    run_background(svc)
    assert ("resume", svc.cwd, AFTER_CLEAR_A, (), "alpha") in svc.calls
    data = registry.load(svc.path)
    assert data["deleted"] == [] and registry.group_of(data, "ffffffff") == "G"


# --- 새로 만들기 ---


def test_새_세션을_만들어_고른_그룹_끝에_넣는다(svc, monkeypatch):
    svc.edit(lambda d: registry.add_group(d, "G"))
    svc.place(ID_B, "G", [ID_B])

    def created(cwd, name):
        svc.every.append(bg("12345678", "1234-x", name, cwd, pid=5))

    monkeypatch.setattr(agents, "create", created)
    assert svc.create(svc.cwd, "gamma", "G") is None
    data = registry.load(svc.path)
    assert registry.group_of(data, "12345678") == "G"
    assert registry.order_of(data, "12345678") > registry.order_of(data, ID_B)


def test_같은_이름이_있으면_만들기_전에_묻는다(svc, monkeypatch):
    made: list[str] = []
    monkeypatch.setattr(agents, "create", lambda cwd, name: made.append(name) or "중단")
    answer = svc.create(svc.cwd, "alpha", None)
    assert "confirm" in answer and made == []
    assert svc.create(svc.cwd, "alpha", None, force=True) == "중단"
    assert made == ["alpha"]


def test_신뢰_안_된_폴더면_안내를_돌려준다(svc, monkeypatch):
    monkeypatch.setattr(
        agents, "create", lambda cwd, name: agents.explain(1, "Workspace not trusted")
    )
    assert "신뢰" in svc.create(svc.cwd, "새것", None)


def test_새_세션의_폴더와_이름을_확인한다(svc):
    assert svc.create(svc.cwd, "  ", None) == "이름을 적어 주세요"
    assert "폴더가 없습니다" in svc.create(os.path.join(svc.cwd, "없음"), "x", None)
    assert "없는 그룹" in svc.create(svc.cwd, "x", "없는 그룹")


# --- API ---


def test_API_는_세션_칸_전체를_주고_실패는_409_에_담는다(svc):
    app = FastAPI()
    app.state.claude = svc
    app.include_router(claude_routes.router)
    client = TestClient(app)

    assert client.post("/api/claude/groups", json={"name": "G"}).json() == {"ok": True}
    assert client.post("/api/claude/groups", json={"name": "G"}).status_code == 409
    body = {"group": "G", "order": [ID_B, ID_A]}
    assert client.put(f"/api/claude/sessions/{ID_A}/place", json=body).json() == {"ok": True}
    assert client.patch("/api/claude/groups/G", json={"collapsed": True}).json() == {"ok": True}

    view = client.get("/api/claude/sessions").json()
    assert view["groups"] == [{"name": "G", "collapsed": True}]
    assert [r["name"] for r in view["sessions"]] == ["beta", "alpha", "proj · cccccccc"]

    assert client.post(f"/api/claude/sessions/{ID_A}/start").json() == {"ok": True}
    r = client.post(f"/api/claude/sessions/{ID_A}/start")
    assert r.status_code == 409 and r.json() == {"error": "이미 처리 중입니다"}

    svc.live.append(bg(ID_B, FIRST_B, "beta", svc.cwd, pid=9, state="done", status="busy"))
    r = client.post(f"/api/claude/sessions/{ID_B}/stop", json={})
    assert r.status_code == 409 and "confirm" in r.json()
    assert client.post(f"/api/claude/sessions/{ID_B}/stop", json={"force": True}).json() == {
        "ok": True
    }
    assert client.post("/api/claude/sessions/nope/start").status_code == 404

    assert client.delete("/api/claude/groups/G").json() == {"ok": True}
    assert all(r["group"] is None for r in client.get("/api/claude/sessions").json()["sessions"])


def test_대화는_목록에_보이는_세션만_준다(svc):
    app = FastAPI()
    app.state.claude = svc
    app.include_router(claude_routes.router)
    client = TestClient(app)
    assert client.get(f"/api/claude/sessions/{ID_A}/chat").json() == {"messages": [], "more": False}
    assert client.get("/api/claude/sessions/99999999/chat").status_code == 404


# --- 작업용 복사본(worktree)을 가진 줄 · 삭제 거절 이유 · 삭제 뒤 복원 정보 ---

CLAIMED = (
    "kept 4a78cb37 — its worktree is still at C:\\p\\.claude\\worktrees\\table-prefix\n"
    "Another running background session (062e23a2) claims this worktree, "
    "so it isn't this session's to remove."
)


@pytest.mark.parametrize(
    ("code", "output", "expected"),
    [
        (0, "", None),
        (0, "removed 4a78cb37", None),
        (0, CLAIMED, "다른 세션(062e23a2)이 이 작업용 복사본(worktree)을 쓰고 있어"),
        (1, CLAIMED, "다른 세션(062e23a2)이"),
        (1, "kept x — the worktree has uncommitted changes", "커밋하지 않은 변경이"),
        (
            1,
            "kept x — the worktree has unpushed commits; pass --discard-unpushed",
            "올리지 않은 커밋이",
        ),
        (1, "No session matching 'x'", "No session matching 'x'"),
        (1, "", "claude rm 이 실패했습니다 (코드 1)"),
    ],
)
def test_삭제_거절_이유는_claude_rm_출력에_맞게(code, output, expected):
    """출력에 worktree 만 있으면 '커밋하지 않은 변경' 이라고 했는데, 다른 세션이 쓰는 경우도 있다."""
    reason = agents.remove_reason(code, output)
    assert reason is None if expected is None else expected in reason


def test_작업용_복사본을_가진_줄에는_경로와_같이_쓰는_줄이_붙는다(svc, monkeypatch, tmp_path):
    jobs = tmp_path / "jobs"
    wt = tmp_path / "proj" / ".claude" / "worktrees" / "table-prefix"
    wt.mkdir(parents=True)
    for sid in (ID_A, ID_B):
        (jobs / sid).mkdir(parents=True)
        (jobs / sid / "state.json").write_text(json.dumps({"worktreePath": str(wt)}), "utf-8")
    (jobs / ID_C).mkdir()
    gone = json.dumps({"worktreePath": str(tmp_path / "지워진")})
    (jobs / ID_C / "state.json").write_text(gone, "utf-8")
    monkeypatch.setattr(agents, "JOBS", jobs)
    rows = names(svc)
    assert rows["alpha"]["worktree"] == str(wt) and rows["alpha"]["worktreeShared"] == ["beta"]
    assert rows["beta"]["worktreeShared"] == ["alpha"]
    # 폴더가 이미 없으면 지울 것도 없다 — 경고하지 않는다
    assert "worktree" not in rows["proj · cccccccc"]


def test_삭제를_실패했는데_줄이_목록에서_빠졌으면_복원_정보를_남기고_실패를_삭제_칸에(
    svc, monkeypatch
):
    """복원 정보 없이 목록에서만 빠진 일이 있었다 — 줄에만 붙인 실패는 줄이 빠지면 안 보인다."""
    monkeypatch.setattr(agents, "last_conversation", lambda sid: AFTER_CLEAR_A)

    def fail_but_gone(sid):
        svc.every[:] = [r for r in svc.every if r["id"] != sid]
        return "무언가 실패"

    monkeypatch.setattr(agents, "remove", fail_but_gone)
    svc.delete(svc.entry(ID_A))
    run_background(svc)
    view = svc.view()
    assert [d["id"] for d in view["deleted"]] == [ID_A]
    assert view["deleted"][0]["sessionId"] == AFTER_CLEAR_A
    assert any("무언가 실패" in f["error"] for f in view["failures"])


def test_claude_rm_을_부르다_예외가_나도_줄에_실패를_싣는다(svc, monkeypatch):
    def broken(sid):
        raise TimeoutError("시간 초과")

    monkeypatch.setattr(agents, "remove", broken)
    svc.delete(svc.entry(ID_A))
    run_background(svc)
    assert "시간 초과" in names(svc)["alpha"]["error"]
    assert registry.load(svc.path)["deleted"] == []


def test_뒤에서_돈_일의_예외는_로그에_남는다(caplog):
    def boom():
        raise RuntimeError("터짐")

    with caplog.at_level("ERROR"):
        SessionService._logged(boom)
    assert "터짐" in caplog.text


# --- 같은 세션의 옛 세대 (옛 대시보드의 /clear 처리로 줄이 여럿 남은 것) ---


@pytest.fixture
def chain(svc, monkeypatch):
    """C(가장 옛) → A → B(최근 세대): 각 줄의 마지막 대화가 다음 줄의 처음 대화."""
    last = {ID_C: FIRST_A, ID_A: FIRST_B, ID_B: FIRST_B}
    monkeypatch.setattr(agents, "last_conversation", lambda sid: last.get(sid))
    for r in svc.every:
        r["name"] = "head"
    return svc


def test_옛_세대_사슬을_따라가_최근_세대를_찾는다(chain):
    sessions, _ = chain.collect()
    assert service.generations(sessions) == {ID_B: [ID_A, ID_C]}  # 새 것부터


def test_사슬이_없거나_고리면_숨기지_않는다(svc, monkeypatch):
    sessions, _ = svc.collect()
    assert service.generations(sessions) == {}
    ring = {ID_A: FIRST_B, ID_B: FIRST_A}  # 서로를 가리킨다
    monkeypatch.setattr(agents, "last_conversation", lambda sid: ring.get(sid))
    assert service.generations(svc.collect()[0]) == {}


def test_화면에는_최근_세대_줄만_보이고_그룹은_최근_세대_것(chain):
    chain.edit(lambda d: (registry.add_group(d, "옛 그룹"), registry.add_group(d, "새 그룹")))
    chain.place(ID_C, "옛 그룹", [ID_C])
    chain.place(ID_B, "새 그룹", [ID_B])
    rows = chain.rows()
    assert [r["id"] for r in rows] == [ID_B]
    assert rows[0]["group"] == "새 그룹" and rows[0]["olderGenerations"] == [ID_A, ID_C]


def test_옛_세대와_작업용_복사본을_같이_가져도_다른_세션으로_세지_않는다(
    chain, monkeypatch, tmp_path
):
    wt = tmp_path / "wt"
    wt.mkdir()
    monkeypatch.setattr(agents, "worktree_of", lambda sid: str(wt))
    (row,) = chain.rows()
    assert row["worktree"] == str(wt) and "worktreeShared" not in row


def test_최근_세대를_삭제하면_옛_세대도_함께_지운다(chain, monkeypatch):
    removed: list[str] = []
    monkeypatch.setattr(agents, "remove", lambda sid: removed.append(sid) or None)
    assert chain.delete(chain.entry(ID_B)) is None
    run_background(chain)
    assert removed == [ID_B, ID_A, ID_C]  # 최근 세대 먼저, 옛 세대는 새 것부터
    deleted = registry.load(chain.path)["deleted"]
    assert [d["id"] for d in deleted] == [ID_B]  # 복원 정보는 최근 세대 것만


def test_옛_세대가_거절되면_이유를_삭제한_세션_칸에(chain, monkeypatch):
    def remove(sid):
        if sid == ID_A:
            return "다른 세션(062e23a2)이 이 작업용 복사본(worktree)을 쓰고 있어 지우지 않았습니다"
        return None

    monkeypatch.setattr(agents, "remove", remove)
    chain.delete(chain.entry(ID_B))
    run_background(chain)
    errors = [f["error"] for f in chain.view()["failures"]]
    assert any(ID_A in e and "다른 세션(062e23a2)" in e for e in errors)


def test_최근_세대_삭제가_실패하면_옛_세대는_건드리지_않는다(chain, monkeypatch):
    removed: list[str] = []
    monkeypatch.setattr(agents, "remove", lambda sid: removed.append(sid) or "실패")
    chain.delete(chain.entry(ID_B))
    run_background(chain)
    assert removed == [ID_B]


def test_켜진_옛_세대는_숨기지_않고_삭제할_때도_따로_둔다(chain, monkeypatch):
    """앱 사이드바에서 옛 세대를 깨우면 다시 켜진다 — 숨기면 돌고 있는 세션을 보지도 끄지도 못한다."""
    chain.live.append(bg(ID_A, FIRST_A, "head", chain.cwd, pid=9, state="done"))
    rows = {r["id"]: r for r in chain.rows()}
    assert set(rows) == {ID_A, ID_B}  # 꺼진 C 만 숨는다
    assert rows[ID_B]["olderGenerations"] == [ID_C]
    removed: list[str] = []
    monkeypatch.setattr(agents, "remove", lambda sid: removed.append(sid) or None)
    chain.delete(chain.entry(ID_B))
    run_background(chain)
    assert removed == [ID_B, ID_C] and ("kill", 9) not in chain.calls


# --- 성능: 세션 목록은 조금 지난 것을 바로 주고 뒤에서 새로 받는다 ---


def test_세션_목록은_조금_지났으면_바로_주고_뒤에서_새로_받는다(tmp_path, monkeypatch):
    fetched = []

    def fake_all():
        fetched.append("all")
        return [bg(ID_A, FIRST_A, f"이름{len(fetched)}", str(tmp_path))]

    monkeypatch.setattr(agents, "all_sessions", fake_all)
    monkeypatch.setattr(agents, "live_sessions", lambda: [])
    s = SessionService(tmp_path / "sessions.json")
    started = []
    s._start_refresh = lambda gen: started.append(lambda: s._refresh_lists(gen))
    assert s.collect()[0][ID_A]["name"] == "이름1"  # 처음은 그 자리에서
    s._lists = (s._lists[0] - 5, *s._lists[1:])  # 5초 지남 — 2초 넘고 15초 안
    assert s.collect()[0][ID_A]["name"] == "이름1" and len(started) == 1  # 바로 주고 뒤에서
    assert (
        s.collect()[0][ID_A]["name"] == "이름1" and len(started) == 1
    )  # 받는 중이면 또 띄우지 않는다
    started[0]()  # 뒤의 일을 돌린다
    assert s.collect()[0][ID_A]["name"] == "이름2"
    s._drop_cache()  # 연결 · 삭제 뒤에는 그 자리에서
    assert s.collect()[0][ID_A]["name"] == "이름3"


def test_연결_삭제로_비운_뒤에는_그_전에_출발한_뒤_받기를_쓰지_않는다(tmp_path, monkeypatch):
    """_drop_cache 가 목록 시각을 0 으로 돌린 뒤 늦게 끝난 뒤 받기가 덮어쓰면, [삭제] 직후 몇 초 동안
    지운 세션이 다시 보였다."""
    state = {"name": "지우기 전"}
    monkeypatch.setattr(
        agents, "all_sessions", lambda: [bg(ID_A, FIRST_A, state["name"], str(tmp_path))]
    )
    monkeypatch.setattr(agents, "live_sessions", lambda: [])
    s = SessionService(tmp_path / "sessions.json")
    started = []
    s._start_refresh = lambda gen: started.append(lambda: s._refresh_lists(gen))
    s.collect()
    s._lists = (s._lists[0] - 5, *s._lists[1:])  # 조금 지남 → 뒤에서 받기가 출발
    s.collect()
    assert len(started) == 1
    s._drop_cache()  # [삭제] · [연결] 뒤
    state["name"] = "지운 뒤"
    assert s.collect()[0][ID_A]["name"] == "지운 뒤"  # 그 자리에서 새로 받는다
    state["name"] = "지우기 전"  # 늦게 끝난 뒤 받기는 그 일 전의 목록을 들고 온다
    started[0]()
    assert s.collect()[0][ID_A]["name"] == "지운 뒤"  # 덮어쓰지 않는다


# --- 메모리 칸: 앱별 메모리는 별도 프로세스가 뒤에서 센 마지막 값 ---


def test_앱별_메모리는_뒤에서_센_마지막_값을_바로_주고_안_보면_멈춘다(monkeypatch):
    from devdash.local import memsnap

    monkeypatch.setattr(memsnap, "INTERVAL", 0.05)
    monkeypatch.setattr(memsnap, "IDLE_STOP", 0.3)
    runs = []

    def runner(top):
        runs.append(top)
        return [{"name": "chrome", "bytes": len(runs)}]

    w = memsnap.MemoryWatcher(3, runner=runner)
    assert w.apps() is None  # 처음엔 아직 못 셌다 — 기다리지 않는다
    deadline = time.time() + 5
    while w.apps() is None and time.time() < deadline:
        time.sleep(0.02)
    assert w.apps()[0]["name"] == "chrome" and runs[0] == 3
    time.sleep(0.6)  # 아무도 안 물으면 멈춘다
    count = len(runs)
    time.sleep(0.3)
    assert len(runs) == count and not w._thread.is_alive()


def test_앱별_메모리_프로세스는_JSON_으로_순위를_낸다():
    import subprocess
    import sys

    out = subprocess.run(
        [sys.executable, "-m", "devdash.local.memsnap", "3"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    apps = json.loads(out.stdout)
    assert len(apps) == 3 and apps[0]["bytes"] >= apps[1]["bytes"] >= apps[2]["bytes"]


# --- 켜진 세션은 /clear 하면 목록의 sessionId 가 새 대화로 바뀐다 (처음 대화는 관리자 기록에) ---


def test_처음_대화는_관리자_기록의_sessionId_다(tmp_path, monkeypatch):
    monkeypatch.setattr(agents, "JOBS", tmp_path)
    (tmp_path / ID_A).mkdir()
    (tmp_path / ID_A / "state.json").write_text(
        json.dumps({"sessionId": FIRST_A, "resumeSessionId": AFTER_CLEAR_A}), encoding="utf-8"
    )
    assert agents.first_conversation(ID_A) == FIRST_A
    assert agents.last_conversation(ID_A) == AFTER_CLEAR_A
    assert agents.first_conversation("없음") is None


@pytest.fixture
def cleared(svc, monkeypatch):
    """ID_A 를 /clear 한 뒤: 목록(--all · --json)의 sessionId 는 새 대화, 관리자 기록의 처음 대화는 그대로.
    관리자 명단에는 처음 대화 번호만 적힌다 (2.1.331 확인)."""
    monkeypatch.setattr(agents, "first_conversation", lambda sid: {ID_A: FIRST_A}.get(sid))
    monkeypatch.setattr(agents, "last_conversation", lambda sid: {ID_A: AFTER_CLEAR_A}.get(sid))
    svc.every[0]["sessionId"] = AFTER_CLEAR_A
    svc.waited = []
    monkeypatch.setattr(
        agents, "wait_roster_clear", lambda sid, limit=20: svc.waited.append(sid) or True
    )
    return svc


def test_켜진_최근_세대를_clear_해도_옛_세대는_계속_숨는다(svc, monkeypatch):
    """C → A → B(켜짐). B 를 /clear 하면 목록의 번호가 바뀌어, A 의 마지막 대화와 맞지 않게 됐다."""
    first = {ID_A: FIRST_A, ID_B: FIRST_B, ID_C: FIRST_C}
    last = {ID_C: FIRST_A, ID_A: FIRST_B, ID_B: AFTER_CLEAR_A}
    monkeypatch.setattr(agents, "first_conversation", lambda sid: first.get(sid))
    monkeypatch.setattr(agents, "last_conversation", lambda sid: last.get(sid))
    svc.every[1]["sessionId"] = AFTER_CLEAR_A  # --all 도 새 번호로 바뀐다
    svc.live.append(bg(ID_B, AFTER_CLEAR_A, "beta", svc.cwd, pid=9, state="done"))
    (row,) = svc.rows()
    assert row["id"] == ID_B and row["olderGenerations"] == [ID_A, ID_C]
    assert row["conversation"] == AFTER_CLEAR_A  # 대화 · 토큰은 지금 대화를 읽는다


def test_clear_한_세션도_해제하면_명단에서_빠질_때까지_기다린다(cleared):
    """명단에는 처음 번호만 있다 — 지금 번호로 확인하면 곧바로 빠진 것으로 보고, 그 사이 이어 열면
    복사본이 생긴다."""
    cleared.live.append(bg(ID_A, AFTER_CLEAR_A, "alpha", cleared.cwd, pid=9, state="done"))
    assert cleared.stop(cleared.entry(ID_A)) is None
    run_background(cleared)
    assert ID_A in cleared.waited


def test_clear_한_세션을_삭제할_때도_처음_번호로_기다리고_복원은_마지막_대화로(
    cleared, monkeypatch
):
    monkeypatch.setattr(agents, "remove", lambda sid: None)
    cleared.live.append(bg(ID_A, AFTER_CLEAR_A, "alpha", cleared.cwd, pid=9, state="done"))
    assert cleared.delete(cleared.entry(ID_A)) is None
    run_background(cleared)
    assert ID_A in cleared.waited
    assert registry.load(cleared.path)["deleted"][0]["sessionId"] == AFTER_CLEAR_A


def test_끈_직후_목록이_아직_새_번호여도_처음_대화로_이어_연다(cleared, monkeypatch):
    assert cleared.start(cleared.entry(ID_A)) is None
    run_background(cleared)
    assert ("resume", cleared.cwd, FIRST_A) in cleared.calls and ID_A in cleared.waited
    cleared._ops.clear()
    assert cleared.foreground(cleared.entry(ID_A)) is None
    assert ("term", ["claude", "--resume", FIRST_A]) in cleared.calls


def test_포그라운드는_명단에_목록_번호가_있으면_기다리게_한다(cleared, monkeypatch):
    monkeypatch.setattr(agents, "in_roster", lambda sid: sid == ID_A)
    assert "정리 중" in cleared.foreground(cleared.entry(ID_A))


# --- 관리자 명단은 목록 번호(키)로 본다 (2.1.337: 연결하면 복사본이 생기던 버그) ---


def roster(tmp_path, monkeypatch, workers: dict) -> None:
    path = tmp_path / "roster.json"
    path.write_text(json.dumps({"proto": 1, "workers": workers}), encoding="utf-8")
    monkeypatch.setattr(agents, "ROSTER", path)


def test_명단은_대화_번호가_아니라_목록_번호로_본다(tmp_path, monkeypatch):
    """관리자가 다시 띄운 세션은 항목의 sessionId 가 마지막 대화다 — 처음 번호로 보면 이미 빠진
    것으로 보였다. 복사본의 항목에는 이어 연 원래 대화 번호가 들어 있다 — 그 번호를 찾으면 원래
    세션이 영영 '정리 중' 이었다."""
    roster(
        tmp_path,
        monkeypatch,
        {
            ID_A: {"pid": "1", "sessionId": AFTER_CLEAR_A, "attempt": "2"},
            "cccccccc": {
                "pid": "2",
                "dispatch": {"launch": {"mode": "resume", "sessionId": FIRST_B}},
            },
        },
    )
    assert agents.in_roster(ID_A) is True
    assert agents.in_roster(ID_B) is False  # 복사본 항목에 대화 번호가 있어도
    assert agents.in_roster("") is False


def test_명단에서_빠진_것을_보면_조금_더_기다린다(tmp_path, monkeypatch):
    """빠진 직후 이어 열면 관리자가 옛 프로세스를 정리하기 전이라 대화를 갈라 복사본을 만든다."""
    slept = []
    states = iter([True, True, False])
    monkeypatch.setattr(agents, "in_roster", lambda sid: next(states))
    monkeypatch.setattr(agents.time, "sleep", slept.append)
    assert agents.wait_roster_clear(ID_A) is True
    assert slept == [1, 1, agents.RELEASE_GRACE]
    slept.clear()
    monkeypatch.setattr(agents, "in_roster", lambda sid: False)
    assert agents.wait_roster_clear(ID_A) is True and slept == []  # 처음부터 없으면 바로


def test_해제_삭제_연결은_목록_번호로_명단을_기다린다(cleared, monkeypatch):
    monkeypatch.setattr(agents, "remove", lambda sid: None)
    cleared.live.append(bg(ID_A, AFTER_CLEAR_A, "alpha", cleared.cwd, pid=9, state="done"))
    cleared.stop(cleared.entry(ID_A))
    run_background(cleared)
    assert cleared.waited == [ID_A]


# --- 세션은 종료 코드 0 으로 끝낸다 (윈도우: 답을 기다리는 세션도 다시 켜지지 않게) ---


@pytest.mark.parametrize("activity", ["blocked", "done"])
def test_답을_기다리는_세션과_대화_없는_세션도_해제한다(svc, monkeypatch, activity):
    """종료 코드 0 으로 끝내면 관리자가 다시 띄우지 않는다 — 막지 않고 끈다 (2.1.337 확인)."""
    monkeypatch.setattr(service, "CLEAN_EXIT", True)
    monkeypatch.setattr(
        agents, "job_state", lambda sid: "working" if activity == "done" else "blocked"
    )
    svc.live.append(bg(ID_A, FIRST_A, "alpha", svc.cwd, pid=9, state=activity, status="idle"))
    assert svc.stop(svc.entry(ID_A)) is None
    assert ("kill", 9) in svc.calls
    assert svc.start(svc.entry(ID_B)) is None  # 대화 없는 세션도 이어 열 수 있다


CHILD = """
import subprocess, sys, time
kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
print(kid.pid, flush=True)
time.sleep(60)
"""


def test_세션은_종료_코드_0_으로_끝나고_하위도_끊긴다():
    """윈도우에서 종료 코드가 0 이 아니면 Claude 관리자가 하던 일이 끊긴 것으로 보고 다시 띄운다."""
    import subprocess
    import sys

    import psutil

    from devdash.local import CLEAN_EXIT, end_session

    proc = subprocess.Popen(
        [sys.executable, "-c", CHILD], stdout=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL
    )
    kid = int(proc.stdout.readline())
    end_session(proc.pid)
    code = proc.wait(timeout=10)
    assert not psutil.pid_exists(kid) or psutil.Process(kid).status() == psutil.STATUS_ZOMBIE
    if CLEAN_EXIT:
        assert code == 0
    end_session(proc.pid)  # 이미 없어도 조용히 끝난다


# --- 이름 바꾸기 ---


def test_저장된_이름을_바꾸면_실행_옵션과_기록의_이름이_함께_바뀐다(tmp_path, monkeypatch):
    """/rename 만으로는 다시 켜질 때 저장된 --name 으로 돌아간다."""
    monkeypatch.setattr(agents, "JOBS", tmp_path)
    job = tmp_path / "abcd1234"
    job.mkdir()
    flags = ["--name", "옛 이름", "--model", "opus"]
    (job / "state.json").write_text(
        json.dumps({"name": "옛 이름", "respawnFlags": flags, "keep": 1}), encoding="utf-8"
    )
    assert agents.rename_saved("abcd1234", "새 이름") is True
    saved = json.loads((job / "state.json").read_text(encoding="utf-8"))
    assert saved["respawnFlags"] == ["--name", "새 이름", "--model", "opus"]
    assert saved["name"] == "새 이름" and saved["nameSource"] == "user" and saved["keep"] == 1
    # --name 이 없던 세션(앱에서 만듦)은 붙인다
    (job / "state.json").write_text(
        json.dumps({"respawnFlags": ["--model", "opus"]}), encoding="utf-8"
    )
    agents.rename_saved("abcd1234", "이름")
    assert json.loads((job / "state.json").read_text(encoding="utf-8"))["respawnFlags"] == [
        "--model", "opus", "--name", "이름",
    ]  # fmt: skip
    assert agents.rename_saved("없음", "x") is False


def test_꺼진_세션은_바로_이름을_바꾼다(svc, monkeypatch):
    renamed = []
    monkeypatch.setattr(
        agents, "rename_saved", lambda sid, name: renamed.append((sid, name)) or True
    )
    svc.every.append(bg(ID_A, FIRST_A, "alpha", svc.cwd, state="done"))
    row = svc.entry(ID_A)
    assert not row.get("pid")
    assert svc.rename(row, "  베타  ") is None
    assert renamed == [(ID_A, "베타")]
    assert svc.rename(row, "") and svc.rename(row, "두\n줄") and svc.rename(row, "x" * 61)
    assert svc.rename(row, "alpha") is None and len(renamed) == 1  # 같은 이름이면 그대로


def test_켜진_세션은_해제하고_바꾼_뒤_다시_연결한다(svc, monkeypatch):
    order = []
    monkeypatch.setattr(
        agents, "rename_saved", lambda sid, name: order.append(("rename", name)) or True
    )
    monkeypatch.setattr(
        agents, "wait_roster_clear", lambda sid, limit=0: order.append("cleared") or True
    )
    monkeypatch.setattr(agents, "ensure_remote", lambda sid: None)
    monkeypatch.setattr(agents, "resume", lambda cwd, conv: order.append(("resume", conv)) or None)
    svc.live.append(bg(ID_A, FIRST_A, "alpha", svc.cwd, pid=9, state="blocked", status="idle"))
    row = svc.entry(ID_A)
    assert svc.rename(row, "베타") is None
    assert ("kill", row["pid"]) in svc.calls
    run_background(svc)
    assert order == ["cleared", ("rename", "베타"), "cleared", ("resume", FIRST_A)]


def test_작업_중인_세션은_이름을_바꾸려고_끄지_않는다(svc):
    svc.live.append(bg(ID_A, FIRST_A, "alpha", svc.cwd, pid=9, state="working", status="busy"))
    assert "작업 중" in svc.rename(svc.entry(ID_A), "베타")
    assert ("kill", 9) not in svc.calls
