"""모델협업 탭: 회의 저장 · 컨트롤러 블록 읽기 · 의견 받기 · 코더의 가지 · 합치기 · 버리기 · API.

모델은 부르지 않는다 (_claude · _codex 를 가짜로). 코더의 가지는 실제 git 저장소로 본다.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from devdash import collab, records
from devdash.api.collab_routes import router


def git(*args, cwd):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def settle(meeting_id: str, limit: float = 10) -> None:
    """뒤에서 도는 역할이 모두 끝날 때까지."""
    end = time.time() + limit
    while collab.runner.busy(meeting_id):
        assert time.time() < end, f"끝나지 않음: {collab.runner.busy(meeting_id)}"
        time.sleep(0.02)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "a.py").write_text("a = 1\n", encoding="utf-8")
    git("init", "-q", "-b", "main", cwd=root)
    git("add", ".", cwd=root)
    git("commit", "-q", "-m", "처음", cwd=root)
    return root


@pytest.fixture
def fake(monkeypatch):
    """역할마다 돌려줄 답. calls 에 (역할, 질문, 이어 받은 번호) 를 적는다."""
    calls: list[tuple] = []
    answers: dict[str, object] = {}

    def claude(cwd, prompt, model, system, session, mode):
        role = {collab.CONTROLLER_PROMPT: "controller", collab.OPINION_PROMPT: "fable"}.get(
            system, "coder"
        )
        calls.append((role, prompt, session, mode, cwd))
        answer = answers.get(role, f"{role} 답")
        if callable(answer):
            answer = answer(cwd, prompt)
        if isinstance(answer, Exception):
            raise answer
        return answer, session or f"{role}-1"

    def codex(cwd, prompt, model, thread):
        calls.append(("codex", prompt, thread, model, cwd))
        answer = answers.get("codex", "codex 답")
        if isinstance(answer, Exception):
            raise answer
        return answer, thread or "codex-1"

    monkeypatch.setattr(collab, "_claude", claude)
    monkeypatch.setattr(collab, "_codex", codex)
    return calls, answers


@pytest.fixture
def meeting(repo):
    return collab.create("설계 회의", "key-1", str(repo))


def kinds(meeting_id):
    return [(e["role"], e["kind"]) for e in collab.log(meeting_id)]


# --- 저장 ---


def test_회의를_만들고_이름과_Codex_모델을_바꾸고_지운다(repo):
    m = collab.create("  설계   회의 ", "key-1", str(repo))
    assert m["name"] == "설계 회의" and m["codexModel"] == "gpt-6.2-sol"
    assert collab.rename(m["id"], "다른 이름")["name"] == "다른 이름"
    assert collab.set_codex_model(m["id"], "gpt-6.2-astra")["codexModel"] == "gpt-6.2-astra"
    with pytest.raises(ValueError):
        collab.set_codex_model(m["id"], "gpt-4")
    with pytest.raises(ValueError):
        collab.rename(m["id"], " ")
    assert [x["id"] for x in collab.meetings()] == [m["id"]]
    collab.remove(m["id"])
    assert collab.meetings() == []
    with pytest.raises(KeyError):
        collab.load(m["id"])
    with pytest.raises(KeyError):
        collab.load("../../etc")  # 폴더 밖을 가리키는 번호는 받지 않는다


def test_컨트롤러_답에서_질문안과_작업_지시를_떼어_낸다():
    text = "간단히 정리하면 이렇습니다.\n\n```의견요청\nA 와 B 중 무엇이 나은가?\n```\n\n```작업지시\nb.py 를 고친다\n```"
    body, found = collab.actions(text)
    assert body == "간단히 정리하면 이렇습니다."
    assert found == {"opinion": "A 와 B 중 무엇이 나은가?", "code": "b.py 를 고친다"}
    assert collab.actions("그냥 답") == ("그냥 답", {})


# --- 채팅 · 의견 ---


def test_채팅은_컨트롤러가_답하고_대화를_이어_기억한다(meeting, fake):
    calls, answers = fake
    answers["controller"] = "답입니다\n```의견요청\n질문\n```"
    collab.chat(meeting["id"], "어떻게 할까?")
    settle(meeting["id"])
    collab.chat(meeting["id"], "그다음은?")
    settle(meeting["id"])
    assert kinds(meeting["id"]) == [
        ("user", "chat"),
        ("controller", "reply"),
        ("user", "chat"),
        ("controller", "reply"),
    ]
    reply = collab.log(meeting["id"])[1]
    assert reply["text"] == "답입니다" and reply["actions"] == {"opinion": "질문"}
    assert [c[2] for c in calls] == [None, "controller-1"]  # 둘째부터 이어 받는다
    assert all(c[3] == "plan" for c in calls)  # 컨트롤러는 읽기만


def test_의견은_둘에게_따로_묻고_둘_다_오면_컨트롤러가_정리한다(meeting, fake):
    calls, answers = fake
    answers["fable"] = "Fable 의견"
    answers["codex"] = "Codex 의견"
    collab.ask_opinions(meeting["id"], "A 냐 B 냐?")
    settle(meeting["id"])
    log = collab.log(meeting["id"])
    assert {(e["role"], e["kind"]) for e in log} == {
        ("user", "opinion_request"),
        ("fable", "opinion"),
        ("codex", "opinion"),
        ("controller", "summary"),
    }
    summary = next(c for c in calls if c[0] == "controller")[1]
    assert "Fable 의견" in summary and "Codex 의견" in summary and "A 냐 B 냐?" in summary
    assert next(e for e in log if e["role"] == "codex")["model"] == "gpt-6.2-sol"
    assert collab.load(meeting["id"])["sessions"] == {
        "fable": "fable-1",
        "codex": "codex-1",
        "controller": "controller-1",
    }


def test_한쪽이_실패해도_이유를_남기고_정리는_한다(meeting, fake):
    calls, answers = fake
    answers["codex"] = RuntimeError("한도 초과")
    collab.ask_opinions(meeting["id"], "질문")
    settle(meeting["id"])
    log = collab.log(meeting["id"])
    assert any(
        e["role"] == "codex" and e["kind"] == "error" and "한도 초과" in e["text"] for e in log
    )
    summary = next(c for c in calls if c[0] == "controller")[1]
    assert "답하지 못함" in summary


def test_돌고_있는_역할에는_또_보내지_않는다(meeting, fake, monkeypatch):
    calls, answers = fake
    gate = []
    answers["controller"] = lambda cwd, prompt: (time.sleep(0.3), gate.append(1), "답")[2]
    collab.chat(meeting["id"], "첫째")
    with pytest.raises(ValueError, match="일하는 중"):
        collab.chat(meeting["id"], "둘째")
    settle(meeting["id"])


# --- 코더 ---


def coder_writes(path: str, content: str = "b = 2\n"):
    """코더 흉내: 작업용 복사본에 파일을 만들고 커밋한다."""

    def act(cwd, prompt):
        Path(cwd, "b.py").write_text(content, encoding="utf-8")
        git("add", ".", cwd=cwd)
        git("commit", "-q", "-m", "b 추가", cwd=cwd)
        return "b.py 를 만들었습니다"

    return act


def test_코더는_새_가지에서만_고치고_끝나면_컨트롤러가_검토한다(meeting, fake, repo):
    calls, answers = fake
    answers["coder"] = coder_writes("b.py")
    collab.code(meeting["id"], "b.py 를 만든다")
    settle(meeting["id"])
    job = collab.load(meeting["id"])["job"]
    assert job["branch"] == f"collab/{meeting['id']}-1"
    assert Path(job["path"], "b.py").exists() and not (repo / "b.py").exists()
    coder_call = next(c for c in calls if c[0] == "coder")
    assert coder_call[3] == "acceptEdits" and coder_call[4] == job["path"]
    review = next(c for c in calls if c[0] == "controller")[1]
    assert "b 추가" in review and "+b = 2" in review
    assert "b.py 를 만든다" in review and "b.py 를 만들었습니다" in review  # 지시 원문 · 코더 보고
    assert [k for k in kinds(meeting["id"]) if k[0] != "system"][-2:] == [
        ("coder", "report"),
        ("controller", "review"),
    ]
    with pytest.raises(ValueError, match="가지가 남아"):
        collab.remove(meeting["id"])


def test_합치면_프로젝트에_들어가고_가지를_치운다(meeting, fake, repo):
    calls, answers = fake
    answers["coder"] = coder_writes("b.py")
    collab.code(meeting["id"], "b.py 를 만든다")
    settle(meeting["id"])
    job = collab.load(meeting["id"])["job"]
    collab.merge(meeting["id"])
    assert (repo / "b.py").read_text(encoding="utf-8") == "b = 2\n"
    assert not Path(job["path"]).exists()
    assert collab.load(meeting["id"])["job"] is None
    branches = subprocess.run(["git", "branch"], cwd=repo, capture_output=True, text=True).stdout
    assert "collab/" not in branches


def test_그사이_프로젝트가_움직였으면_합치지_않는다(meeting, fake, repo):
    calls, answers = fake
    answers["coder"] = coder_writes("b.py")
    collab.code(meeting["id"], "b.py 를 만든다")
    settle(meeting["id"])
    (repo / "c.py").write_text("c\n", encoding="utf-8")
    git("add", ".", cwd=repo)
    git("commit", "-q", "-m", "다른 일", cwd=repo)
    with pytest.raises(ValueError, match="앞으로 감기"):
        collab.merge(meeting["id"])
    assert collab.load(meeting["id"])["job"]  # 가지는 그대로 남는다


def test_버리면_가지와_작업용_복사본을_지운다(meeting, fake, repo):
    calls, answers = fake
    answers["coder"] = coder_writes("b.py")
    collab.code(meeting["id"], "b.py 를 만든다")
    settle(meeting["id"])
    job = collab.load(meeting["id"])["job"]
    collab.discard(meeting["id"])
    assert not Path(job["path"]).exists() and not (repo / "b.py").exists()
    assert collab.load(meeting["id"])["job"] is None


def test_다시_지시하면_같은_가지에서_이어_한다(meeting, fake):
    calls, answers = fake
    answers["coder"] = coder_writes("b.py")
    collab.code(meeting["id"], "첫 지시")
    settle(meeting["id"])
    first = collab.load(meeting["id"])["job"]
    answers["coder"] = coder_writes("b.py", "b = 3\n")
    collab.code(meeting["id"], "고쳐 줘")
    settle(meeting["id"])
    assert collab.load(meeting["id"])["job"] == first
    coder_calls = [c for c in calls if c[0] == "coder"]
    assert coder_calls[1][2] == "coder-1"  # 코더도 이어 기억한다


def test_git_이_아닌_프로젝트는_코딩을_맡기지_않는다(tmp_path, fake):
    plain = tmp_path / "plain"
    plain.mkdir()
    m = collab.create("회의", "key-2", str(plain))
    with pytest.raises(ValueError, match="git 저장소가 아닌"):
        collab.code(m["id"], "고쳐")


# --- Codex 부르기 ---


def test_Codex_는_읽기_전용으로_질문은_표준_입력으로_이어_묻는다(monkeypatch):
    seen = []
    events = [
        {"type": "thread.started", "thread_id": "t-1"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "의견"}},
    ]

    def run(args, cwd, stdin=""):
        seen.append((args, stdin))
        return 0, "\n".join(json.dumps(e) for e in events), ""

    monkeypatch.setattr(collab.runner, "run", run)
    assert collab._codex("C:/p", "줄1\n줄2", "gpt-6.2-sol", None) == ("의견", "t-1")
    args, stdin = seen[0]
    assert "read-only" in args and args[-1] == "-" and stdin == "줄1\n줄2"
    assert 'model_reasoning_effort="high"' in args
    collab._codex("C:/p", "다음", "gpt-6.2-sol", "t-1")
    args, _ = seen[1]
    assert args[1:3] == ["exec", "resume"] and args[-2:] == ["t-1", "-"]
    assert 'sandbox_mode="read-only"' in args and 'model_reasoning_effort="high"' in args


def test_Codex_실패는_까닭을_돌려준다(monkeypatch):
    error = {
        "error": {"message": "The model is not supported when using Codex with a ChatGPT account."}
    }
    failed = {"type": "turn.failed", "error": {"message": json.dumps(error)}}
    monkeypatch.setattr(collab.runner, "run", lambda a, c, s="": (1, json.dumps(failed), ""))
    with pytest.raises(RuntimeError, match="not supported"):
        collab._codex("C:/p", "q", "gpt-6.2-sol", None)


def test_Claude_는_노력_high_로_지시문은_파일로_질문은_표준_입력으로(monkeypatch):
    seen = []

    def run(args, cwd, stdin=""):
        seen.append((args, stdin))
        return 0, json.dumps({"result": "답", "session_id": "s-1", "is_error": False}), ""

    monkeypatch.setattr(collab.runner, "run", run)
    assert collab._claude("C:/p", "줄1\n줄2", "opus", "지시\n둘째 줄", None, "plan") == (
        "답",
        "s-1",
    )
    args, stdin = seen[0]
    assert stdin == "줄1\n줄2" and "--effort" in args and args[args.index("--effort") + 1] == "high"
    prompt_file = Path(args[args.index("--append-system-prompt-file") + 1])
    assert prompt_file.read_text(encoding="utf-8") == "지시\n둘째 줄"
    assert "--resume" not in args and "--allowedTools" not in args


# --- API ---


@pytest.fixture
def client(repo):
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), records.add_project(str(repo))["key"]


def test_API_로_회의를_만들고_채팅하고_지운다(client, fake):
    c, key = client
    assert c.post("/api/collab", json={"name": "회의", "project": "없음"}).status_code == 409
    made = c.post("/api/collab", json={"name": "회의", "project": key}).json()
    mid = made["meeting"]["id"]
    assert c.get("/api/collab").json()[0]["projectName"] == "repo"
    c.post(f"/api/collab/{mid}/chat", json={"text": "안녕"})
    settle(mid)
    body = c.get(f"/api/collab/{mid}").json()
    assert [e["kind"] for e in body["log"]] == ["chat", "reply"] and body["busy"] == []
    patched = c.patch(f"/api/collab/{mid}", json={"codexModel": "gpt-6.2-astra"}).json()
    assert patched["meeting"]["codexModel"] == "gpt-6.2-astra"
    assert c.post(f"/api/collab/{mid}/merge").status_code == 409  # 가지가 없다
    assert c.get("/api/collab/ffffffff").status_code == 404
    assert c.delete(f"/api/collab/{mid}").json() == {"ok": True}


def test_코더가_아무것도_바꾸지_않았으면_합치지_않는다(meeting, fake):
    """코더가 막혀 멈춘 가지를 [합치기] 하면 '됨' 으로 끝나 헷갈렸다."""
    calls, answers = fake
    answers["coder"] = "막혀서 멈췄습니다"
    collab.code(meeting["id"], "고쳐")
    settle(meeting["id"])
    with pytest.raises(ValueError, match="합칠 커밋이 없습니다"):
        collab.merge(meeting["id"])
    assert collab.load(meeting["id"])["job"]


def test_API_는_등록되지_않은_폴더로도_회의를_연다(client, fake, tmp_path, repo):
    c, key = client
    plain = tmp_path / "그냥 폴더"
    plain.mkdir()
    made = c.post("/api/collab", json={"name": "회의", "root": f'"{plain}"'}).json()["meeting"]
    assert made["project"] == "" and Path(made["root"]) == plain
    rows = {r["id"]: r for r in c.get("/api/collab").json()}
    assert rows[made["id"]]["projectName"] == "그냥 폴더"
    # 등록된 프로젝트의 폴더를 고르면 그 프로젝트로 묶는다
    same = c.post("/api/collab", json={"name": "회의2", "root": str(repo)}).json()["meeting"]
    assert same["project"] == key
    for bad in ("", "상대/경로", str(tmp_path / "없음")):
        r = c.post("/api/collab", json={"name": "회의", "root": bad})
        assert r.status_code == 409 and "전체 경로" in r.json()["error"]
