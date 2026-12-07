"""모델협업 탭 — 프로젝트 하나를 두고 네 역할이 일한다. 사용자가 과정을 쥔다.

    컨트롤러  Claude Code · Opus     사용자와 대화. 간단한 것은 바로 답하고, 의견이 필요하면
                                     질문안을, 고칠 것이 정해지면 작업 지시를 낸다.
                                     코더의 결과를 검토한다
    의견      Claude Code · Fable    읽기만. 질문에 코드 근거로 답한다
    의견      Codex · GPT-6.2 Sol    읽기만 (회의마다 Astra 로 바꿀 수 있다)
    코더      Claude Code · Opus     따로 만든 가지(작업용 복사본)에서만 고친다. 뒤에서 돈다

사용자가 누르는 것: 채팅 보내기 · [의견 받기](질문안) · [코딩 맡기기](작업 지시) ·
[합치기] · [버리기].
의견이 둘 다 오면 컨트롤러가 정리하고, 코더가 끝나면 컨트롤러가 바뀐 코드를 검토한다 (자동).

넷 다 공식 CLI 를 그 프로젝트 폴더에서 부른다 (`claude -p`, `codex exec`). 역할마다 대화를 이어
기억한다 (claude --resume · codex exec resume). 기록은 ~/.devdash/collab/<회의>/ 에 둔다:

    meeting.json   {"id", "name", "project", "root", "createdAt", "codexModel",
                    "sessions": {"controller", "fable", "codex", "coder"},
                    "job": {"branch", "path", "base"} | null, "jobs": 지금까지 만든 가지 수}
    work-<번호>/   코더의 작업용 복사본 (git worktree). 프로젝트 밖에 둔다
    log.jsonl      한 줄에 하나: {"id", "at", "role", "kind", "text", ...}
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from devdash.claude import agents
from devdash.home import home

# isort: split
import devdash_store

logger = logging.getLogger(__name__)

ROLES = ("controller", "fable", "codex", "coder")
CLAUDE_MODELS = {"controller": "opus", "fable": "claude-fable-5-2", "coder": "opus"}
CODEX_MODELS = ("gpt-6.2-sol", "gpt-6.2-astra")
EFFORT = "high"
"""네 역할 모두 같은 추론 수준 (사용자 결정). 각 CLI 의 기본 설정과 상관없이 직접 붙인다."""
NAME_MAX = 40
RUN_TIMEOUT = 30 * 60
"""초. 한 번 부른 것이 이 안에 끝나지 않으면 끊는다 (코더가 길게 일할 수 있어 넉넉히)."""
DIFF_LIMIT = 60_000
"""글자. 컨트롤러에게 보내는 코더 변경(diff)의 상한. 넘으면 잘랐다고 알린다."""

CONTROLLER_PROMPT = """너는 협업 회의의 컨트롤러다. 한국어로 답한다.
이 폴더(프로젝트)의 파일은 읽을 수만 있다.
사용자와 대화하며 일을 정한다. 다른 세 역할은 대시보드가 사용자 확인을 받아 부른다:
- 의견: Claude Fable 과 Codex(GPT) 두 모델이 같은 질문에 따로 답한다 (읽기 전용)
- 코더: Claude Opus 가 새 가지에서 코드를 고치고 커밋한다

규칙:
1. 간단한 것(사실 확인, 작은 판단, 설명)은 의견을 구하지 말고 직접 답한다.
2. 설계 선택처럼 판단이 갈리거나 두 번째 시각이 값진 것만 의견을 구한다. 그때는 답 끝에
   아래 블록 하나로 질문안을 낸다. 두 모델은 지금 대화를 모르므로 필요한 배경을 질문에 담는다.
```의견요청
(두 모델에게 보낼 질문)
```
3. 고칠 것이 정해지면 답 끝에 작업 지시를 낸다. 목표 · 바꿀 곳 · 하지 말 것 · 끝났다고 볼 조건 ·
   돌릴 테스트를 적는다.
```작업지시
(코더에게 줄 지시)
```
4. 블록은 제안일 뿐이다. 사용자가 고치거나 버릴 수 있고, 눌러야 보내진다.
5. 두 의견이 오면 같은 점 · 다른 점 · 네 추천과 까닭으로 짧게 정리한다.
6. 코더의 결과(커밋과 바뀐 코드)가 오면 검토한다: 지시를 지켰나, 문제 · 위험, 합쳐도 되는가.
"""

OPINION_PROMPT = """너는 협업 회의에서 의견을 내는 역할이다. 한국어로 답한다.
이 폴더(프로젝트)의 파일은 읽을 수만 있고 아무것도 고치지 않는다.
질문에 코드 근거(파일 · 줄)를 들어 답하고, 추천과 그 까닭, 걱정되는 점을 밝힌다.
다른 모델도 같은 질문에 따로 답하니 네 판단을 솔직하게 적는다. 짧고 분명하게."""

CODER_PROMPT = """너는 협업 회의의 코더다. 한국어로 보고한다.
지금 폴더는 이 일만을 위해 만든 git 가지(작업용 복사본)이다.
받은 지시대로 고치고, 지시에 적힌 테스트를 돌리고, 끝나면 한 커밋으로 남긴다
(커밋 메시지는 무엇을 왜 바꿨는지 한국어로). 지시 밖의 일은 하지 않는다. 막히면 멈추고 까닭을
보고한다. 마지막 답에는 바꾼 것 · 테스트 결과 · 남은 걱정을 적는다."""

_BLOCK = re.compile(r"```(의견요청|작업지시)\s*\n(.*?)```", re.S)


# --- 저장 ---------------------------------------------------------------------


def root_dir() -> Path:
    return home() / "collab"


def _dir(meeting_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{8}", meeting_id or ""):
        raise KeyError("없는 회의입니다")
    return root_dir() / meeting_id


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.05)
    finally:
        tmp.unlink(missing_ok=True)


def load(meeting_id: str) -> dict:
    try:
        data = json.loads((_dir(meeting_id) / "meeting.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise KeyError("없는 회의입니다") from None
    if not isinstance(data, dict) or data.get("id") != meeting_id:
        raise KeyError("없는 회의입니다")
    data.setdefault("sessions", {})
    data.setdefault("job", None)
    data.setdefault("jobs", 0)
    data.setdefault("codexModel", CODEX_MODELS[0])
    return data


def _edit(meeting_id: str, change: Callable[[dict], object]) -> dict:
    """잠그고 읽어 고친 뒤 저장한다 (두 역할의 답이 동시에 와도 한쪽이 사라지지 않게)."""
    path = _dir(meeting_id) / "meeting.json"
    with devdash_store.locked(path, wait=5.0, busy="회의 기록을 다른 곳에서 고치고 있습니다"):
        data = load(meeting_id)
        change(data)
        _write_json(path, data)
    return data


def meetings() -> list[dict]:
    """회의 목록 (만든 순)."""
    out = []
    if root_dir().is_dir():
        for d in root_dir().iterdir():
            try:
                out.append(load(d.name))
            except KeyError:
                continue
    return sorted(out, key=lambda m: m.get("createdAt") or "")


def _name(name: object) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("회의 이름을 적어 주세요")
    name = " ".join(name.split())
    if len(name) > NAME_MAX:
        raise ValueError(f"회의 이름은 {NAME_MAX}자까지입니다")
    return name


def create(name: object, project_key: str, root: str) -> dict:
    meeting_id = uuid.uuid4().hex[:8]
    d = _dir(meeting_id)
    d.mkdir(parents=True)
    data = {
        "id": meeting_id,
        "name": _name(name),
        "project": project_key,
        "root": root,
        "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "codexModel": CODEX_MODELS[0],
        "sessions": {},
        "job": None,
        "jobs": 0,
    }
    _write_json(d / "meeting.json", data)
    return data


def rename(meeting_id: str, name: object) -> dict:
    clean = _name(name)
    return _edit(meeting_id, lambda m: m.update(name=clean))


def set_codex_model(meeting_id: str, model: str) -> dict:
    if model not in CODEX_MODELS:
        raise ValueError("Codex 모델은 " + " · ".join(CODEX_MODELS) + " 중 하나입니다")
    return _edit(meeting_id, lambda m: m.update(codexModel=model))


def remove(meeting_id: str) -> None:
    """회의 기록만 지운다. 코더의 가지가 남아 있으면 먼저 [버리기] 나 [합치기] 를 해야 한다."""
    m = load(meeting_id)
    if m.get("job"):
        raise ValueError("코더의 가지가 남아 있습니다. 먼저 합치거나 버려 주세요")
    if runner.busy(meeting_id):
        raise ValueError("돌고 있는 역할이 있습니다. 끝난 뒤 지워 주세요")
    shutil.rmtree(_dir(meeting_id))


def append(meeting_id: str, role: str, kind: str, text: str, **extra) -> dict:
    entry = {
        "id": uuid.uuid4().hex[:12],
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "role": role,
        "kind": kind,
        "text": text,
        **extra,
    }
    path = _dir(meeting_id) / "log.jsonl"
    with devdash_store.locked(path, wait=5.0), path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def log(meeting_id: str) -> list[dict]:
    try:
        lines = (_dir(meeting_id) / "log.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


def actions(text: str) -> tuple[str, dict[str, str]]:
    """컨트롤러 답에서 질문안 · 작업 지시 블록을 떼어 낸다. (남은 글, {"opinion"?, "code"?})."""
    found: dict[str, str] = {}
    for kind, body in _BLOCK.findall(text or ""):
        found["opinion" if kind == "의견요청" else "code"] = body.strip()
    return _BLOCK.sub("", text or "").strip(), found


# --- 부르기 ------------------------------------------------------------------


def _claude(
    cwd: str, prompt: str, model: str, system: str, session: str | None, mode: str
) -> tuple[str, str | None]:
    """claude -p 한 번. (답, 대화 번호). 실패하면 RuntimeError.

    질문은 표준 입력으로, 역할 지시문은 파일로 넘긴다 — 윈도우의 claude.cmd 는 인자 안의 줄바꿈
    뒤를 잘라 여러 줄 질문이 첫 줄만 갔다."""
    args = [agents.claude_exe(), "-p", "--model", model, "--effort", EFFORT]
    args += ["--output-format", "json", "--permission-mode", mode]
    args += ["--append-system-prompt-file", str(_prompt_file(system))]
    if mode == "acceptEdits":
        args += ["--allowedTools", "Bash"]  # 테스트 · 커밋 — 작업용 복사본 안에서만 돈다
    if session:
        args += ["--resume", session]
    code, out, err = runner.run(args, cwd, prompt)
    s = out.find("{")
    try:
        data = json.loads(out[s:]) if s >= 0 else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict) or not data.get("result") and data.get("is_error") is not False:
        first = (err or out).strip().splitlines()
        raise RuntimeError(first[-1] if first else f"claude 가 실패했습니다 (코드 {code})")
    if data.get("is_error"):
        raise RuntimeError(str(data.get("result") or "claude 가 오류를 알렸습니다"))
    return str(data.get("result") or ""), data.get("session_id") or session


def _codex(cwd: str, prompt: str, model: str, thread: str | None) -> tuple[str, str | None]:
    """codex exec 한 번 (읽기 전용). (마지막 답, thread 번호). 실패하면 RuntimeError."""
    exe = shutil.which("codex") or "codex"
    effort = ["-c", f'model_reasoning_effort="{EFFORT}"']
    if thread:
        args = [exe, "exec", "resume", "--json", "--skip-git-repo-check", "-m", model]
        args += ["-c", 'sandbox_mode="read-only"', *effort, thread, "-"]
    else:
        args = [exe, "exec", "--json", "--skip-git-repo-check", "-m", model, "-s", "read-only"]
        args += [*effort, "-C", cwd, "-"]
    code, out, err = runner.run(
        args, cwd, prompt
    )  # '-': 질문은 표준 입력으로 (claude 와 같은 까닭)
    answer, failed = "", None
    for line in out.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        if e.get("type") == "thread.started":
            thread = e.get("thread_id") or thread
        elif (
            e.get("type") == "item.completed"
            and (e.get("item") or {}).get("type") == "agent_message"
        ):
            answer = e["item"].get("text") or answer
        elif e.get("type") == "turn.failed":
            failed = _codex_error(e.get("error"))
    if failed or not answer:
        raise RuntimeError(
            failed or (err.strip().splitlines() or [f"codex 가 실패했습니다 (코드 {code})"])[-1]
        )
    return answer, thread


def _prompt_file(text: str) -> Path:
    """역할 지시문을 담은 파일 (내용이 같으면 같은 파일)."""
    import hashlib

    folder = root_dir() / "prompts"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{hashlib.sha1(text.encode('utf-8')).hexdigest()[:12]}.txt"
    if not path.exists():
        _write_text(path, text)
    return path


def _write_text(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _codex_error(error: object) -> str:
    message = (error or {}).get("message") if isinstance(error, dict) else str(error)
    try:
        return json.loads(message)["error"]["message"]
    except (ValueError, TypeError, KeyError):
        return str(message or "codex 가 실패했습니다")


def _git(cwd: str, *args: str) -> str:
    r = subprocess.run(
        ["git", "-C", cwd, *args],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace").strip() or "git 이 실패했습니다")
    return r.stdout.decode("utf-8", "replace")


class Runner:
    """역할마다 한 번에 하나씩 뒤에서 돌린다. 돌고 있는 역할 · 프로세스를 들고 있어 멈출 수 있다."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._busy: dict[tuple[str, str], subprocess.Popen | None] = {}
        self._local = threading.local()

    def busy(self, meeting_id: str) -> list[str]:
        with self._lock:
            return [role for (m, role) in self._busy if m == meeting_id]

    def start(self, meeting_id: str, role: str, work: Callable[[], None]) -> None:
        with self._lock:
            if (meeting_id, role) in self._busy:
                raise ValueError(f"{LABEL[role]} 이(가) 아직 일하는 중입니다")
            self._busy[(meeting_id, role)] = None

        def go() -> None:
            self._local.key = (meeting_id, role)
            try:
                work()
            except Exception as exc:  # 실패는 기록에 남겨 화면에 보인다
                logger.exception("협업 %s %s 실패", meeting_id, role)
                append(meeting_id, role, "error", str(exc) or type(exc).__name__)
            finally:
                with self._lock:
                    self._busy.pop((meeting_id, role), None)

        threading.Thread(target=go, daemon=True).start()

    def run(self, args: list[str], cwd: str, stdin: str = "") -> tuple[int, str, str]:
        """프로세스 하나를 돌려 (코드, 표준 출력, 표준 오류). 멈추기(stop)로 끊을 수 있다."""
        proc = subprocess.Popen(
            args,
            cwd=cwd,
            env=agents.clean_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        key = getattr(self._local, "key", None)
        if key:
            with self._lock:
                if key in self._busy:
                    self._busy[key] = proc
        try:
            out, err = proc.communicate(stdin.encode("utf-8"), timeout=RUN_TIMEOUT)
        except subprocess.TimeoutExpired:
            from devdash.local import kill_tree

            kill_tree(proc.pid)
            proc.communicate()
            raise RuntimeError(f"{RUN_TIMEOUT // 60}분 안에 끝나지 않아 멈췄습니다") from None
        return (
            proc.returncode,
            out.decode("utf-8", "replace"),
            err.decode("utf-8", "replace"),
        )

    def stop(self, meeting_id: str) -> list[str]:
        """이 회의에서 돌고 있는 프로세스를 끊는다. 끊은 역할들."""
        from devdash.local import kill_tree

        with self._lock:
            procs = [(role, p) for (m, role), p in self._busy.items() if m == meeting_id and p]
        for _, proc in procs:
            kill_tree(proc.pid)
        return [role for role, _ in procs]


runner = Runner()

LABEL = {"controller": "컨트롤러", "fable": "Claude Fable", "codex": "Codex", "coder": "코더"}


# --- 차례 --------------------------------------------------------------------


def _session(meeting_id: str, role: str, value: str | None) -> None:
    if value:
        _edit(meeting_id, lambda m: m["sessions"].__setitem__(role, value))


def _controller_turn(meeting_id: str, prompt: str, kind: str = "reply") -> None:
    m = load(meeting_id)
    text, session = _claude(
        m["root"],
        prompt,
        CLAUDE_MODELS["controller"],
        CONTROLLER_PROMPT,
        m["sessions"].get("controller"),
        "plan",
    )
    _session(meeting_id, "controller", session)
    body, found = actions(text)
    append(meeting_id, "controller", kind, body, actions=found)


def chat(meeting_id: str, text: str) -> None:
    """사용자 → 컨트롤러."""
    if not text or not text.strip():
        raise ValueError("보낼 글을 적어 주세요")
    load(meeting_id)
    append(meeting_id, "user", "chat", text.strip())
    runner.start(meeting_id, "controller", lambda: _controller_turn(meeting_id, text.strip()))


def ask_opinions(meeting_id: str, question: str) -> None:
    """[의견 받기]: 같은 질문을 Fable 과 Codex 에게. 둘 다 오면 컨트롤러가 정리한다."""
    if not question or not question.strip():
        raise ValueError("질문을 적어 주세요")
    if {"fable", "codex"} & set(runner.busy(meeting_id)):
        raise ValueError("의견을 받는 중입니다. 끝난 뒤 다시 보내 주세요")
    question = question.strip()
    request = append(meeting_id, "user", "opinion_request", question)
    done: dict[str, str] = {}
    gate = threading.Lock()

    def finished(role: str, answer: str) -> None:
        with gate:
            done[role] = answer
            both = len(done) == 2
        if both:
            summary = (
                "두 모델의 의견이 왔다. 같은 점 · 다른 점 · 네 추천과 까닭으로 정리해 줘.\n\n"
                f"[질문]\n{question}\n\n[Claude Fable]\n{done['fable']}\n\n[Codex]\n{done['codex']}"
            )
            runner.start(
                meeting_id, "controller", lambda: _controller_turn(meeting_id, summary, "summary")
            )

    def fable() -> None:
        m = load(meeting_id)
        try:
            text, session = _claude(
                m["root"],
                question,
                CLAUDE_MODELS["fable"],
                OPINION_PROMPT,
                m["sessions"].get("fable"),
                "plan",
            )
        except Exception as exc:
            finished("fable", f"(답하지 못함: {exc})")
            raise
        _session(meeting_id, "fable", session)
        append(meeting_id, "fable", "opinion", text, request=request["id"])
        finished("fable", text)

    def codex() -> None:
        m = load(meeting_id)
        first = not m["sessions"].get("codex")
        prompt = f"{OPINION_PROMPT}\n\n[질문]\n{question}" if first else question
        try:
            text, thread = _codex(m["root"], prompt, m["codexModel"], m["sessions"].get("codex"))
        except Exception as exc:
            finished("codex", f"(답하지 못함: {exc})")
            raise
        _session(meeting_id, "codex", thread)
        append(meeting_id, "codex", "opinion", text, request=request["id"], model=m["codexModel"])
        finished("codex", text)

    runner.start(meeting_id, "fable", fable)
    runner.start(meeting_id, "codex", codex)


def _is_git(root: str) -> bool:
    try:
        return _git(root, "rev-parse", "--is-inside-work-tree").strip() == "true"
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return False


def code(meeting_id: str, instruction: str) -> None:
    """[코딩 맡기기]: 코더가 이 회의의 가지에서 일한다. 가지가 없으면 지금 커밋에서 새로 만들고,
    있으면 그 가지에서 이어 한다 ([다시 지시]). 끝나면 컨트롤러가 검토한다."""
    if not instruction or not instruction.strip():
        raise ValueError("작업 지시를 적어 주세요")
    m = load(meeting_id)
    if not _is_git(m["root"]):
        raise ValueError("git 저장소가 아닌 프로젝트라 코딩을 맡길 수 없습니다")
    instruction = instruction.strip()
    append(meeting_id, "user", "code_request", instruction)

    def work() -> None:
        m = load(meeting_id)
        job = m.get("job")
        if not job:
            n = m["jobs"] + 1
            branch = f"collab/{meeting_id}-{n}"
            # 프로젝트 밖에 둔다 — 프로젝트의 .claude/ 아래에 두면 Claude Code 가 그 안의 파일을
            # '민감한 파일' 로 보고 고치기를 거절했다 (2.1.337, 시험으로 확인)
            path = str(_dir(meeting_id) / f"work-{n}")
            base = _git(m["root"], "rev-parse", "HEAD").strip()
            _git(m["root"], "worktree", "add", "-b", branch, path, base)
            job = {"branch": branch, "path": path, "base": base}
            _edit(meeting_id, lambda x: x.update(job=job, jobs=n))
            _edit(meeting_id, lambda x: x["sessions"].pop("coder", None))
            append(meeting_id, "system", "branch", f"코더용 가지 {branch} 를 만들었습니다", **job)
        m = load(meeting_id)
        text, session = _claude(
            job["path"],
            instruction,
            CLAUDE_MODELS["coder"],
            CODER_PROMPT,
            m["sessions"].get("coder"),
            "acceptEdits",
        )
        _session(meeting_id, "coder", session)
        append(meeting_id, "coder", "report", text, branch=job["branch"])
        runner.start(meeting_id, "controller", lambda: _review(meeting_id, instruction, text))

    runner.start(meeting_id, "coder", work)


def _changes(job: dict) -> tuple[str, str]:
    """(커밋 목록, 바뀐 코드). 커밋하지 않은 변경도 함께."""
    commits = _git(job["path"], "log", "--oneline", f"{job['base']}..HEAD")
    diff = _git(job["path"], "diff", job["base"])
    return commits.strip(), diff


def _review(meeting_id: str, instruction: str = "", report: str = "") -> None:
    """코더가 끝나면 컨트롤러가 검토한다. 작업 지시 원문과 코더의 보고를 함께 넘긴다 — 지시를
    채팅 없이 바로 보냈거나 대화가 길어지면 컨트롤러가 원문을 모른 채 검토했다."""
    m = load(meeting_id)
    job = m.get("job")
    if not job:
        return
    commits, diff = _changes(job)
    cut = len(diff) > DIFF_LIMIT
    prompt = (
        "코더가 일을 마쳤다. 지시를 지켰는지, 문제 · 위험, 합쳐도 되는지 검토해 줘. 짧게.\n\n"
        f"[작업 지시]\n{instruction or '(없음)'}\n\n[코더의 보고]\n{report or '(없음)'}\n\n"
        f"[커밋]\n{commits or '(커밋 없음)'}\n\n[바뀐 코드{' — 앞부분만' if cut else ''}]\n"
        f"{diff[:DIFF_LIMIT] or '(바뀐 것 없음)'}"
    )
    _controller_turn(meeting_id, prompt, "review")


def merge(meeting_id: str) -> str:
    """[합치기]: 코더의 가지를 프로젝트의 지금 가지에 앞으로 감기(--ff-only)로 합치고, 가지 ·
    작업용 복사본을 치운다. 그사이 프로젝트가 움직였으면 합치지 않고 까닭을 돌려준다."""
    m = load(meeting_id)
    job = m.get("job")
    if not job:
        raise ValueError("합칠 코더의 가지가 없습니다")
    if "coder" in runner.busy(meeting_id):
        raise ValueError("코더가 아직 일하는 중입니다")
    if _git(job["path"], "status", "--porcelain").strip():
        raise ValueError(
            "코더의 가지에 커밋하지 않은 변경이 있습니다. [다시 지시] 로 커밋하게 해 주세요"
        )
    if not _git(job["path"], "log", "--oneline", f"{job['base']}..HEAD").strip():
        raise ValueError(
            "합칠 커밋이 없습니다. 코더가 아무것도 바꾸지 않았다면 [버리기] 를 눌러 주세요"
        )
    if _git(m["root"], "status", "--porcelain", "--untracked-files=no").strip():
        raise ValueError("프로젝트 폴더에 커밋하지 않은 변경이 있어 합치지 않았습니다")
    try:
        _git(m["root"], "merge", "--ff-only", job["branch"])
    except RuntimeError as exc:
        raise ValueError(
            f"앞으로 감기로 합칠 수 없습니다 (그사이 프로젝트에 새 커밋이 있음): {exc}"
        ) from None
    head = _git(m["root"], "rev-parse", "--short", "HEAD").strip()
    _cleanup(m["root"], job)
    _edit(meeting_id, lambda x: x.update(job=None))
    append(meeting_id, "system", "merge", f"{job['branch']} 를 합쳤습니다 ({head})")
    return head


def discard(meeting_id: str) -> None:
    """[버리기]: 코더의 가지와 작업용 복사본을 지운다."""
    m = load(meeting_id)
    job = m.get("job")
    if not job:
        raise ValueError("버릴 코더의 가지가 없습니다")
    if "coder" in runner.busy(meeting_id):
        raise ValueError("코더가 아직 일하는 중입니다")
    _cleanup(m["root"], job, force=True)
    _edit(meeting_id, lambda x: x.update(job=None))
    append(meeting_id, "system", "discard", f"{job['branch']} 를 버렸습니다")


def _cleanup(root: str, job: dict, force: bool = False) -> None:
    args = ["worktree", "remove", *(["--force"] if force else []), job["path"]]
    try:
        _git(root, *args)
    except RuntimeError:
        logger.warning("작업용 복사본을 지우지 못했다: %s", job["path"])
    try:
        _git(root, "branch", "-D" if force else "-d", job["branch"])
    except RuntimeError:
        logger.warning("가지를 지우지 못했다: %s", job["branch"])


def view(meeting_id: str) -> dict:
    """화면이 보는 것: 회의 · 기록 · 돌고 있는 역할."""
    m = load(meeting_id)
    return {"meeting": m, "log": log(meeting_id), "busy": runner.busy(meeting_id)}
