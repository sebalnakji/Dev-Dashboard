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


def opened(calls, role) -> str:
    """그 역할의 첫 대화를 열 때 미리 정한 번호."""
    return next(c[5] for c in calls if c[0] == role and c[5])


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

    def claude(cwd, prompt, model, system, session, mode, new=None, dirs=()):
        role = {collab.CONTROLLER_PROMPT: "controller", collab.OPINION_PROMPT: "fable"}.get(
            system, "coder"
        )
        calls.append((role, prompt, session, mode, cwd, new, dirs))
        answer = answers.get(role, f"{role} 답")
        if callable(answer):
            answer = answer(cwd, prompt)
        if isinstance(answer, Exception):
            raise answer
        return answer, session or new or f"{role}-1"

    def codex(cwd, prompt, model, thread, images=()):
        calls.append(("codex", prompt, thread, model, cwd, images))
        answer = answers.get("codex", "codex 답")
        if isinstance(answer, Exception):
            raise answer
        return answer, thread or "codex-1", 54_000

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
    # 첫 대화는 번호를 미리 정해 열고, 둘째부터 그 번호를 이어 받는다
    assert [c[2] for c in calls] == [None, calls[0][5]] and calls[0][5]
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
        "fable": opened(calls, "fable"),
        "codex": "codex-1",
        "controller": opened(calls, "controller"),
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
    assert coder_calls[1][2] == coder_calls[0][5]  # 코더도 미리 정한 그 대화를 잇는다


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
        {"type": "turn.completed", "usage": {"input_tokens": 120, "output_tokens": 5}},
    ]

    def run(args, cwd, stdin=""):
        seen.append((args, stdin))
        return 0, "\n".join(json.dumps(e) for e in events), ""

    monkeypatch.setattr(collab.runner, "run", run)
    assert collab._codex("C:/p", "줄1\n줄2", "gpt-6.2-sol", None) == ("의견", "t-1", 120)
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
    assert "--resume" not in args and "--allowedTools" not in args and "--add-dir" not in args
    collab._claude("C:/w", "q", "opus", "s", None, "acceptEdits", dirs=("C:/p",))
    args = seen[1][0]
    assert args[args.index("--add-dir") + 1] == "C:/p"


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


def test_API_는_등록되지_않은_폴더를_그_자리에서_프로젝트로_등록한다(client, fake, tmp_path, repo):
    """회의는 프로젝트의 할 일이라 프로젝트가 있어야 한다."""
    c, key = client
    plain = tmp_path / "그냥 폴더"
    plain.mkdir()
    made = c.post("/api/collab", json={"name": "회의", "root": f'"{plain}"'}).json()["meeting"]
    assert made["project"] and records.project(made["project"])["root"]
    rows = {r["id"]: r for r in c.get("/api/collab").json()}
    assert rows[made["id"]]["projectName"] == "그냥 폴더" and rows[made["id"]]["task"] == 1
    # 등록된 프로젝트의 폴더를 고르면 그 프로젝트로 묶는다
    same = c.post("/api/collab", json={"name": "회의2", "root": str(repo)}).json()["meeting"]
    assert same["project"] == key
    for bad in ("", "상대/경로", str(tmp_path / "없음")):
        r = c.post("/api/collab", json={"name": "회의", "root": bad})
        assert r.status_code == 409 and "전체 경로" in r.json()["error"]


# --- 할 일 (회의 하나 = 할 일 하나) ---


def tasks_dir(key):
    return records.store.project_dir(key) / "tasks"


def test_회의를_만들면_프로젝트의_할_일_목록에_다음_번호로_만든다(repo):
    folder = tasks_dir("key-1")
    folder.mkdir(parents=True)
    (folder / "T-3-다른-세션.md").write_text("---\nstatus: doing\nsession: x\n---\n", "utf-8")
    m = collab.create("로그인 구조", "key-1", str(repo))
    assert m["task"] == {"number": 4, "file": "T-4-로그인-구조.md"}
    meta = records.tasks.read_meta(folder / "T-4-로그인-구조.md")
    assert meta["status"] == "doing" and meta["session"] == "모델협업 · 로그인 구조"
    assert "# T-4 로그인 구조" in (folder / "T-4-로그인-구조.md").read_text("utf-8")
    # 다른 세션의 할 일은 건드리지 않는다
    assert records.tasks.read_meta(folder / "T-3-다른-세션.md")["status"] == "doing"
    # 같은 번호가 이미 있으면(다른 세션이 막 만듦) 다음 번호
    (folder / "T-5-누군가.md").write_text("---\nstatus: todo\n---\n", "utf-8")
    assert collab.create("둘째", "key-1", str(repo))["task"]["number"] == 6


def test_아무도_잡지_않은_할_일을_이어받는다(repo):
    folder = tasks_dir("key-1")
    folder.mkdir(parents=True)
    (folder / "T-2-할-것.md").write_text(
        "---\nstatus: todo\nsession:\ncreated: 2026-12-01\n---\n\n# T-2 할 것\n", "utf-8"
    )
    (folder / "T-3-하는-중.md").write_text("---\nstatus: doing\nsession: x\n---\n", "utf-8")
    m = collab.create("이어받기", "key-1", str(repo), "T-2-할-것.md")
    assert m["task"] == {"number": 2, "file": "T-2-할-것.md"}
    assert records.tasks.read_meta(folder / "T-2-할-것.md")["status"] == "doing"
    with pytest.raises(ValueError, match="todo"):
        collab.create("뺏기", "key-1", str(repo), "T-3-하는-중.md")
    with pytest.raises(ValueError, match="없습니다"):
        collab.create("없음", "key-1", str(repo), "T-9-없음.md")


def test_코더_커밋에는_할_일_번호를_붙이고_합치면_한_일에_적는다(meeting, fake, repo):
    calls, answers = fake
    answers["coder"] = coder_writes("b.py")
    collab.code(meeting["id"], "b.py 를 만든다")
    settle(meeting["id"])
    number = meeting["task"]["number"]
    prompt = next(c for c in calls if c[0] == "coder")[1]
    assert f"[T-{number}]" in prompt and prompt.endswith("b.py 를 만든다")
    collab.merge(meeting["id"])
    text = (tasks_dir("key-1") / meeting["task"]["file"]).read_text("utf-8")
    done = text.split("## 한 일")[1].split("## 남은 일")[0]
    assert "모델협업 '설계 회의': b 추가" in done
    assert "coder" not in collab.load(meeting["id"])["sessions"]  # 작업 폴더가 없어져 놓는다


def test_끝내면_할_일을_완료로_닫고_다시_열면_진행_중으로(meeting, fake):
    collab.close(meeting["id"])
    path = tasks_dir("key-1") / meeting["task"]["file"]
    assert records.tasks.read_meta(path)["status"] == "done"
    assert "합친 변경 없음" in path.read_text("utf-8")  # 빈 '한 일' 로는 완료가 안 된다
    with pytest.raises(ValueError, match="끝난 회의"):
        collab.chat(meeting["id"], "안녕")
    collab.reopen(meeting["id"])
    assert records.tasks.read_meta(path)["status"] == "doing"
    assert not collab.load(meeting["id"])["closed"]


def test_회의를_지우면_진행_중이던_할_일을_놓아준다(meeting):
    collab.remove(meeting["id"])
    meta = records.tasks.read_meta(tasks_dir("key-1") / meeting["task"]["file"])
    assert meta["status"] == "todo" and meta["session"] == ""


# --- 컨텍스트 · 관리 ---


def test_컨트롤러에게는_할_일과_역할마다_컨텍스트를_알려_준다(meeting, fake, monkeypatch):
    from devdash.claude import chat

    calls, answers = fake
    monkeypatch.setattr(
        chat,
        "context",
        lambda s: {"tokens": 540_000, "compactions": 2} if s == opened(calls, "fable") else None,
    )
    collab.ask_opinions(meeting["id"], "질문")
    settle(meeting["id"])
    summary = next(c for c in calls if c[0] == "controller")[1]
    assert f"[할 일] T-{meeting['task']['number']}" in summary
    assert "Claude Fable 54% · 압축 2" in summary and "Codex 5%" in summary
    assert "코더 대화 없음" in summary
    ctx = collab.view(meeting["id"])["context"]
    assert ctx["fable"] == {"tokens": 540_000, "compactions": 2}
    assert ctx["codex"] == {"tokens": 54_000, "compactions": None} and ctx["coder"] is None


def test_컨트롤러의_관리_블록을_읽는다():
    text = "Fable 이 꽉 찼습니다.\n```관리\n압축: Fable\n- 새로 시작: 코더\n압축: Codex\n엉뚱한 줄\n```"
    body, found = collab.actions(text)
    assert body == "Fable 이 꽉 찼습니다."
    # Codex 는 압축이 안 되니 그 줄은 버린다
    assert found["manage"] == [
        {"action": "compact", "role": "fable"},
        {"action": "reset", "role": "coder"},
    ]


def test_새로_시작하면_그_역할의_대화만_놓는다(meeting, fake):
    calls, answers = fake
    collab.ask_opinions(meeting["id"], "질문")
    settle(meeting["id"])
    collab.manage(meeting["id"], "reset", "codex")
    m = collab.load(meeting["id"])
    assert "codex" not in m["sessions"] and "codexTokens" not in m
    assert m["sessions"]["fable"] == opened(calls, "fable")
    with pytest.raises(ValueError, match="압축이 안 됩니다"):
        collab.manage(meeting["id"], "compact", "codex")


def test_압축은_그_대화에_compact_를_보낸다(meeting, fake):
    calls, answers = fake
    collab.ask_opinions(meeting["id"], "질문")
    settle(meeting["id"])
    collab.manage(meeting["id"], "compact", "fable")
    settle(meeting["id"])
    last = [c for c in calls if c[0] == "fable"][-1]
    assert last[1] == "/compact" and last[2] == opened(calls, "fable")
    assert any(e["kind"] == "manage" and "압축함" in e["text"] for e in collab.log(meeting["id"]))
    with pytest.raises(ValueError, match="아직 대화가 없습니다"):
        collab.manage(meeting["id"], "compact", "coder")


def test_새_코더_대화는_할_일_주인_이름으로_먼저_적어_훅이_변경을_할_일에_붙인다(meeting, fake):
    """훅은 세션 이름으로 진행 중 할 일을 찾는다 — 이름 없이 부르면 '할 일 없이 고친 변경' 이 된다."""
    calls, answers = fake
    store = collab.devdash_store
    answers["coder"] = coder_writes("b.py")
    collab.code(meeting["id"], "b.py 를 만든다")
    settle(meeting["id"])
    first = next(c for c in calls if c[0] == "coder")
    assert first[2] is None and first[5]  # 새 대화: 번호를 미리 정해 연다
    owner = records.tasks.read_meta(tasks_dir("key-1") / meeting["task"]["file"])["session"]
    info = store.session_info("key-1", first[5])
    assert info["name"] == owner == "모델협업 · 설계 회의" and info["hinted"] == owner
    # 같은 가지에서 다시 시키면 그 대화를 잇는다 (번호를 새로 정하지 않는다)
    collab.code(meeting["id"], "고친다")
    settle(meeting["id"])
    again = [c for c in calls if c[0] == "coder"][-1]
    assert again[2] == first[5] and again[5] is None
    # 합친 뒤 새 코더는 새 번호로 이름을 넘겨받고, 지난 코더는 이름을 내려놓는다
    collab.merge(meeting["id"])
    collab.code(meeting["id"], "c.py 를 만든다")
    settle(meeting["id"])
    third = [c for c in calls if c[0] == "coder"][-1]
    assert third[5] and third[5] != first[5]
    assert store.session_info("key-1", third[5])["name"] == owner
    assert store.session_info("key-1", first[5])["name"].startswith(f"{owner} · 지난 대화")


def test_회의_이름을_바꾸고_다시_열어도_할_일_주인은_그대로(meeting):
    collab.rename(meeting["id"], "새 이름")
    collab.close(meeting["id"])
    collab.reopen(meeting["id"])
    meta = records.tasks.read_meta(tasks_dir("key-1") / meeting["task"]["file"])
    assert meta["status"] == "doing" and meta["session"] == "모델협업 · 설계 회의"


def test_컨트롤러와_Fable_도_알아볼_수_있는_이름으로_연다(meeting, fake):
    calls, answers = fake
    store = collab.devdash_store
    collab.ask_opinions(meeting["id"], "질문")
    settle(meeting["id"])
    names = {
        c[0]: store.session_info("key-1", c[5])["name"]
        for c in calls
        if c[0] in ("controller", "fable") and c[5]
    }
    assert names == {
        "fable": "모델협업 · 설계 회의 · Fable",
        "controller": "모델협업 · 설계 회의 · 컨트롤러",
    }
    # 이어 부를 때는 새 번호를 정하지 않는다
    collab.chat(meeting["id"], "더")
    settle(meeting["id"])
    assert [c for c in calls if c[0] == "controller"][-1][5] is None


def test_같은_이름의_회의가_둘이면_할_일_주인_이름을_가른다(repo):
    """주인 이름이 같으면 훅이 진행 중 할 일을 둘로 보고 변경을 어디에도 붙이지 못한다."""
    a = collab.create("같은 이름", "key-1", str(repo))
    b = collab.create("같은 이름", "key-1", str(repo))
    owner = lambda m: records.tasks.read_meta(tasks_dir("key-1") / m["task"]["file"])["session"]  # noqa: E731
    assert owner(a) == "모델협업 · 같은 이름"
    assert owner(b) == "모델협업 · 같은 이름 2"


# --- 코더 권한 ---


def test_코더_권한은_기본이_가지_안이고_프로젝트_폴더까지_열면_다음_지시부터_그_폴더를_더한다(
    meeting, fake, repo
):
    """코더는 묻는 창이 없는 claude -p 라, git 에서 빠진 폴더처럼 원래 폴더에 쓸 일은 미리 열어야 한다."""
    calls, answers = fake
    answers["coder"] = coder_writes("b.py")
    collab.code(meeting["id"], "b.py 를 만든다")
    settle(meeting["id"])
    first = [c for c in calls if c[0] == "coder"][-1]
    assert first[6] == () and "[코더 권한]" not in first[1]
    collab.set_coder_access(meeting["id"], "project")
    collab.code(meeting["id"], "docs 를 고친다")
    settle(meeting["id"])
    again = [c for c in calls if c[0] == "coder"][-1]
    assert again[6] == (meeting["root"],) and again[2] == first[5]  # 같은 대화를 잇는다
    assert f"원래 프로젝트 폴더 {meeting['root']}" in again[1]
    with pytest.raises(ValueError, match="중 하나"):
        collab.set_coder_access(meeting["id"], "all")


def test_코더가_일하는_동안에는_권한을_바꾸지_않는다(meeting, monkeypatch):
    monkeypatch.setattr(collab.runner, "busy", lambda mid: ["coder"])
    with pytest.raises(ValueError, match="일하는 동안"):
        collab.set_coder_access(meeting["id"], "project")


def test_컨트롤러에게_코더_권한을_알려_준다(meeting, fake):
    calls, answers = fake
    collab.chat(meeting["id"], "안녕")
    settle(meeting["id"])
    assert "[코더 권한] 가지 안에서만" in calls[-1][1]
    collab.set_coder_access(meeting["id"], "project")
    collab.chat(meeting["id"], "다시")
    settle(meeting["id"])
    assert "[코더 권한] 프로젝트 폴더까지" in calls[-1][1]


def test_API_로_코더_권한을_바꾼다(client, fake):
    c, key = client
    mid = c.post("/api/collab", json={"name": "회의", "project": key}).json()["meeting"]["id"]
    body = c.patch(f"/api/collab/{mid}", json={"coderAccess": "project"}).json()
    assert body["meeting"]["coderAccess"] == "project"
    assert c.patch(f"/api/collab/{mid}", json={"coderAccess": "x"}).status_code == 409


# --- 이미지 ---

PNG = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489")


def test_붙인_이미지는_회의_폴더에_두고_이름만_받는다(meeting):
    name = collab.save_image(meeting["id"], PNG, "image/png")
    assert collab.image_path(meeting["id"], name).read_bytes() == PNG
    for bad in ("../meeting.json", "x.png", name.replace(".png", ".exe")):
        with pytest.raises(KeyError):
            collab.image_path(meeting["id"], bad)
    with pytest.raises(ValueError, match="이미지만"):
        collab.save_image(meeting["id"], b"<svg/>", "image/svg+xml")
    with pytest.raises(ValueError, match="10MB"):
        collab.save_image(meeting["id"], b"0" * (collab.IMAGE_LIMIT + 1), "image/png")


def test_컨트롤러_의견_코더_모두_붙인_이미지를_본다(meeting, fake):
    calls, answers = fake
    name = collab.save_image(meeting["id"], PNG, "image/png")
    path = str(collab.image_path(meeting["id"], name))
    collab.chat(meeting["id"], "", [name])  # 이미지만 보내도 된다
    settle(meeting["id"])
    assert path in calls[-1][1]
    assert collab.log(meeting["id"])[0]["images"] == [name]
    collab.ask_opinions(meeting["id"], "이 화면 어때?", [name])
    settle(meeting["id"])
    assert path in next(c for c in calls if c[0] == "fable")[1]
    codex = next(c for c in calls if c[0] == "codex")
    assert codex[5] == [path] and path not in codex[1]  # Codex 는 --image 로
    answers["coder"] = coder_writes("b.py")
    collab.code(meeting["id"], "고친다", [name])
    settle(meeting["id"])
    assert path in next(c for c in calls if c[0] == "coder")[1]
    with pytest.raises(KeyError):
        collab.chat(meeting["id"], "없는 이미지", ["0" * 32 + ".png"])


def test_Codex_는_이미지를_질문_자리_앞에_붙인다(monkeypatch):
    seen = []
    done = {"type": "item.completed", "item": {"type": "agent_message", "text": "의견"}}

    def run(args, cwd, stdin=""):
        seen.append(args)
        return 0, json.dumps(done), ""

    monkeypatch.setattr(collab.runner, "run", run)
    collab._codex("C:/p", "q", "gpt-6.2-sol", None, ["C:/a.png"])
    collab._codex("C:/p", "q", "gpt-6.2-sol", "t-1", ["C:/a.png"])
    for args in seen:
        assert args[-2:] in (["--image=C:/a.png", "-"],) and args[-1] == "-"


def test_API_로_이미지를_올리고_받아_보고_붙여_보낸다(client, fake):
    import base64

    c, key = client
    mid = c.post("/api/collab", json={"name": "회의", "project": key}).json()["meeting"]["id"]
    data = base64.b64encode(PNG).decode()
    name = c.post(f"/api/collab/{mid}/images", json={"type": "image/png", "data": data}).json()[
        "name"
    ]
    assert c.get(f"/api/collab/{mid}/images/{name}").content == PNG
    assert c.get(f"/api/collab/{mid}/images/..%2Fmeeting.json").status_code == 404
    bad = c.post(f"/api/collab/{mid}/images", json={"type": "image/png", "data": "@@"})
    assert bad.status_code == 409
    c.post(f"/api/collab/{mid}/chat", json={"text": "봐 줘", "images": [name]})
    settle(mid)
    assert c.get(f"/api/collab/{mid}").json()["log"][0]["images"] == [name]
