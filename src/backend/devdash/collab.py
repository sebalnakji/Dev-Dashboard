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
CODER_ACCESS = {"branch": "가지 안에서만", "project": "프로젝트 폴더까지"}
"""코더가 고칠 수 있는 곳. 코더는 묻는 창이 없는 claude -p 라 권한 밖의 일은 바로 거절된다 —
git 에서 빠진 문서 폴더처럼 원래 폴더에 써야 하는 일은 project 로 연다 (--add-dir)."""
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
7. 이 회의는 프로젝트의 할 일 하나다. 사용자 메시지 끝의 [할 일] · [컨텍스트] 줄이 할 일 번호와
   역할마다 컨텍스트가 찬 정도 · 압축 횟수를 알려 준다. 사용자가 관리를 말하거나 어느 역할이
   80% 를 넘으면 답 끝에 관리 블록을 낸다. 한 줄에 하나, '새로 시작: 역할' 또는 '압축: 역할'.
   역할은 컨트롤러 · Fable · Codex · 코더. Codex 는 새로 시작만 된다. 새로 시작하면 그 역할은
   지금까지의 대화를 잊는다 (회의 기록은 남는다).
```관리
압축: Fable
```
8. [코더 권한] 줄이 코더가 고칠 수 있는 곳을 알려 준다. '가지 안에서만' 이면 코더는 작업용 복사본
   밖(원래 프로젝트 폴더, git 에서 빠진 폴더)을 읽거나 쓰지 못한다. 그런 일이면 작업 지시 전에
   사용자에게 작업 지시 카드의 '코더 권한' 을 '프로젝트 폴더까지' 로 바꾸라고 말한다.
9. 사용자가 붙인 이미지([첨부 이미지])는 그 뒤에 낸 질문안 · 작업 지시에 함께 붙어 두 모델과
   코더도 직접 본다. 이미지 내용을 글로 다시 옮겨 적지 말고 '첨부 이미지의 ○○' 처럼 가리킨다.
"""

OPINION_PROMPT = """너는 협업 회의에서 의견을 내는 역할이다. 한국어로 답한다.
이 폴더(프로젝트)의 파일은 읽을 수만 있고 아무것도 고치지 않는다.
질문에 코드 근거(파일 · 줄)를 들어 답하고, 추천과 그 까닭, 걱정되는 점을 밝힌다.
다른 모델도 같은 질문에 따로 답하니 네 판단을 솔직하게 적는다. 짧고 분명하게."""

CODER_PROMPT = """너는 협업 회의의 코더다. 한국어로 보고한다.
지금 폴더는 이 일만을 위해 만든 git 가지(작업용 복사본)이다.
받은 지시대로 고치고, 지시에 적힌 테스트를 돌리고, 끝나면 한 커밋으로 남긴다
(커밋 메시지는 무엇을 왜 바꿨는지 한국어로). 지시 밖의 일은 하지 않는다.
막히면 멈추고 까닭을 보고한다. 마지막 답에는 바꾼 것 · 테스트 결과 · 남은 걱정을 적는다.
할 일 기록 파일(T-번호-….md)은 대시보드가 관리하므로 만들거나 고치지 않는다 — '[devdash]' 로
시작하는 기록 알림이 와도 그렇다 (합칠 때 대시보드가 적는다)."""

_BLOCK = re.compile(r"```(의견요청|작업지시|관리)\s*\n(.*?)```", re.S)
_ROLE_NAMES = {
    "컨트롤러": "controller",
    "controller": "controller",
    "fable": "fable",
    "claude fable": "fable",
    "codex": "codex",
    "코덱스": "codex",
    "코더": "coder",
    "coder": "coder",
}
_MANAGE = {"새로 시작": "reset", "압축": "compact"}


# --- 저장 ---------------------------------------------------------------------


def root_dir() -> Path:
    return home() / "collab"


def _dir(meeting_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{8}", meeting_id or ""):
        raise KeyError("없는 회의입니다")
    return root_dir() / meeting_id


IMAGE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
IMAGE_LIMIT = 10 * 1024 * 1024
_IMAGE_NAME = re.compile(r"[0-9a-f]{32}\.(png|jpg|gif|webp)")


def save_image(meeting_id: str, data: bytes, kind: str) -> str:
    """붙인 이미지를 회의 폴더에 둔다. 돌려주는 이름으로 메시지에 붙인다."""
    load(meeting_id)
    ext = IMAGE_TYPES.get(kind)
    if not ext:
        raise ValueError("PNG · JPEG · GIF · WebP 이미지만 붙일 수 있습니다")
    if not data:
        raise ValueError("빈 이미지입니다")
    if len(data) > IMAGE_LIMIT:
        raise ValueError("이미지는 10MB 까지 붙일 수 있습니다")
    folder = _dir(meeting_id) / "images"
    folder.mkdir(exist_ok=True)
    name = f"{uuid.uuid4().hex}.{ext}"
    (folder / name).write_bytes(data)
    return name


def image_path(meeting_id: str, name: str) -> Path:
    """이름은 save_image 가 만든 모양만 받는다 — 경로를 넘어가지 못하게."""
    if not _IMAGE_NAME.fullmatch(name or ""):
        raise KeyError("없는 이미지입니다")
    path = _dir(meeting_id) / "images" / name
    if not path.is_file():
        raise KeyError("없는 이미지입니다")
    return path


def _image_paths(meeting_id: str, names: list[str] | tuple[str, ...]) -> list[str]:
    return [str(image_path(meeting_id, n)) for n in dict.fromkeys(names)]


def _with_images(text: str, paths: list[str]) -> str:
    """Claude 에게는 파일 경로를 적어 준다 — 직접 열어 본다 (claude -p 로 확인)."""
    if not paths:
        return text
    return text + "\n\n[첨부 이미지] 아래 파일을 열어 본다.\n" + "\n".join(f"- {p}" for p in paths)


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


def create(name: object, project_key: str, root: str, task_file: str | None = None) -> dict:
    """회의를 연다. 회의 하나 = 프로젝트의 할 일 하나: task_file(아무도 잡지 않은 할 일)을
    이어받거나, 없으면 그 프로젝트의 할 일 목록에 새로 만든다 (다른 세션과 같은 목록)."""
    clean = _name(name)
    meeting_id = uuid.uuid4().hex[:8]
    task = _open_task(project_key, clean, task_file)
    d = _dir(meeting_id)
    d.mkdir(parents=True)
    data = {
        "id": meeting_id,
        "name": clean,
        "project": project_key,
        "root": root,
        "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "codexModel": CODEX_MODELS[0],
        "sessions": {},
        "job": None,
        "jobs": 0,
        "task": task,
        "closed": False,
    }
    _write_json(d / "meeting.json", data)
    return data


def _tasks_dir(project_key: str) -> Path:
    from devdash import records

    folder = records.store.project_dir(project_key) / "tasks"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _session_name(name: str) -> str:
    return f"모델협업 · {name}"


def _owner_name(project_key: str, name: str) -> str:
    """할 일의 주인(세션 이름): '모델협업 · 회의 이름'. 같은 프로젝트에서 이미 쓰는 이름이면 뒤에
    ' 2' · ' 3' 을 붙인다. 훅은 세션 이름으로 진행 중 할 일을 찾아서, 이름이 같은 회의가 둘이면
    진행 중 할 일이 둘로 보여 변경을 어느 할 일에도 붙이지 못한다."""
    from devdash import records

    taken = {
        records.tasks.read_meta(p).get("session") for p in _tasks_dir(project_key).glob("T-*.md")
    }
    sessions = devdash_store.project_dir(project_key) / "sessions"
    if sessions.is_dir():
        taken |= {
            devdash_store.session_info(project_key, p.stem).get("name")
            for p in sessions.glob("*.json")
        }
    base = _session_name(name)
    owner, n = base, 1
    while owner in taken:
        n += 1
        owner = f"{base} {n}"
    return owner


def _open_task(project_key: str, name: str, task_file: str | None) -> dict:
    """회의의 할 일: 고른 할 일(todo)을 진행 중으로 잡거나, 다음 번호로 새로 만든다.
    번호는 할 일 기록 규칙대로 가장 큰 번호 + 1, 그 번호가 이미 있으면 다음 번호."""
    from devdash import records

    folder = _tasks_dir(project_key)
    if task_file:
        path = folder / Path(task_file).name
        m = records.tasks.FILE_NAME.match(path.name)
        if not m or not path.is_file():
            raise ValueError("고른 할 일이 없습니다")
        text = path.read_text(encoding="utf-8")
        if records.tasks.read_meta(path).get("status") != "todo":
            raise ValueError("아직 아무도 잡지 않은 할 일(todo)만 이어받을 수 있습니다")
        text = records.tasks.set_meta(text, "status", "doing")
        text = records.tasks.set_meta(text, "session", _owner_name(project_key, name))
        path.write_text(text, encoding="utf-8", newline="")
        return {"number": int(m.group(1)), "file": path.name}
    numbers = [
        int(m.group(1))
        for p in folder.glob("T-*.md")
        if (m := records.tasks.FILE_NAME.match(p.name))
    ]
    n = max(numbers, default=0) + 1
    slug = re.sub(r"[\\/:*?\"<>|\s]+", "-", name).strip("-")[:40] or "모델협업"
    owner = _owner_name(project_key, name)
    meta = f"status: doing\nsession: {owner}\ncreated: {time.strftime('%Y-%m-%d')}"
    while True:
        # 다른 세션이 같은 번호를 막 만들었을 수 있다 — 그 번호로 시작하는 파일이 있으면 다음 번호
        if not any(folder.glob(f"T-{n}-*.md")):
            body = (
                f"---\n{meta}\n---\n\n# T-{n} {name}\n\n## 목표\n\n"
                f"모델협업 회의 '{name}' 에서 정하고 고친다.\n\n## 한 일\n\n## 남은 일\n"
            )
            try:
                with (folder / f"T-{n}-{slug}.md").open("x", encoding="utf-8", newline="") as f:
                    f.write(body)
                return {"number": n, "file": f"T-{n}-{slug}.md"}
            except FileExistsError:
                pass
        n += 1


def _task_path(m: dict) -> Path | None:
    task = m.get("task")
    if not task or not m.get("project"):
        return None
    path = _tasks_dir(m["project"]) / task["file"]
    return path if path.is_file() else None


def _task_owner(m: dict) -> str | None:
    """할 일 파일에 적힌 주인(세션 이름). 할 일이 없거나 주인이 비었으면 None."""
    from devdash import records

    path = _task_path(m)
    return (records.tasks.read_meta(path).get("session") or None) if path else None


ROLE_SUFFIX = {"controller": " · 컨트롤러", "fable": " · Fable", "coder": ""}
"""역할 대화의 세션 이름 = 할 일 주인 이름 + 이것. 코더는 할 일의 주인 이름 그대로 —
훅이 그 이름으로 진행 중 할 일을 찾아 코더의 변경을 붙인다."""


def _new_session(m: dict, role: str) -> str | None:
    """새 역할 대화의 번호를 미리 정하고, 그 번호에 세션 이름을 먼저 적어 둔다.

    이름 없이 부르면 devdash 훅이 '<프로젝트>_00N' 을 붙였다: 코더의 변경은 '할 일 없이 고친
    변경' 이 됐고, 컨트롤러 · Fable 은 세션 목록에 알아볼 수 없는 이름으로 쌓였다.
    같은 이름을 쥔 다른 대화(이 역할의 지난 대화)는 이름을 바꿔 둔다 — 이름이 겹치면 기록이 섞인다.
    할 일이 없는 회의(옛 회의)는 이름 없이 부른다.
    """
    owner = _task_owner(m)
    if not owner:
        return None
    name = owner + ROLE_SUFFIX[role]
    sid = str(uuid.uuid4())
    key = m["project"]
    folder = devdash_store.project_dir(key) / "sessions"
    with devdash_store.locked(devdash_store.project_dir(key) / "names"):
        for path in folder.glob("*.json") if folder.is_dir() else ():
            if devdash_store.session_info(key, path.stem).get("name") == name:
                devdash_store.update_session(
                    key, path.stem, name=f"{name} · 지난 대화 {path.stem[:8]}"
                )
        # hinted: '작업 기록 폴더' 알림을 내지 않는다 — 할 일 파일은 대시보드가 쓴다
        devdash_store.update_session(key, sid, name=name, hinted=name)
    return sid


def _task_set(m: dict, **values: str) -> None:
    from devdash import records

    path = _task_path(m)
    if path:
        text = path.read_text(encoding="utf-8")
        for key, value in values.items():
            text = records.tasks.set_meta(text, key, value)
        path.write_text(text, encoding="utf-8", newline="")


def _task_done(m: dict, line: str) -> None:
    """할 일의 '## 한 일' 맨 위에 한 줄 (그날 날짜)."""
    path = _task_path(m)
    if not path:
        return
    text = path.read_text(encoding="utf-8")
    entry = f"- {time.strftime('%Y-%m-%d')} {line}\n"
    head = re.search(r"^## 한 일[ \t]*\r?\n(?:[ \t]*\r?\n)?", text, re.M)
    if head:
        text = text[: head.end()] + entry + text[head.end() :]
    else:
        text = text.rstrip("\n") + f"\n\n## 한 일\n\n{entry}"
    path.write_text(text, encoding="utf-8", newline="")


def close(meeting_id: str) -> dict:
    """[끝내기]: 할 일을 완료로 닫는다. '한 일' 이 비어 있으면 한 줄 남기고 닫는다 (규칙상 빈 채로는
    완료가 안 된다). 코더의 가지가 남아 있거나 돌고 있는 역할이 있으면 닫지 않는다."""
    from devdash import records

    m = load(meeting_id)
    if m.get("job"):
        raise ValueError("코더의 가지가 남아 있습니다. 먼저 합치거나 버려 주세요")
    if runner.busy(meeting_id):
        raise ValueError("돌고 있는 역할이 있습니다. 끝난 뒤 닫아 주세요")
    path = _task_path(m)
    if path:
        data = records.tasks.parse(path.read_text(encoding="utf-8"))
        if not records.tasks.is_filled(data["sections"].get("한 일")):
            _task_done(m, f"모델협업 회의를 끝냄: '{m['name']}' (합친 변경 없음)")
        _task_set(m, status="done")
    append(
        meeting_id,
        "system",
        "close",
        "회의를 끝냈습니다" + (f" (T-{m['task']['number']} 완료)" if path else ""),
    )
    return _edit(meeting_id, lambda x: x.update(closed=True))


def reopen(meeting_id: str) -> dict:
    """[다시 열기]: 할 일을 다시 진행 중으로. 주인 이름은 그대로 둔다 — 회의 이름을 바꿨어도
    코더 세션이 받은 이름과 어긋나지 않게."""
    m = load(meeting_id)
    _task_set(m, status="doing")
    append(meeting_id, "system", "reopen", "회의를 다시 열었습니다")
    return _edit(meeting_id, lambda x: x.update(closed=False))


def _open_only(m: dict) -> None:
    if m.get("closed"):
        raise ValueError("끝난 회의입니다. 다시 열어 주세요")


def rename(meeting_id: str, name: object) -> dict:
    clean = _name(name)
    return _edit(meeting_id, lambda m: m.update(name=clean))


def set_coder_access(meeting_id: str, access: str) -> dict:
    """코더 권한. 다음 작업 지시부터 적용된다 (지시마다 claude -p 를 새로 띄운다)."""
    if access not in CODER_ACCESS:
        raise ValueError("코더 권한은 " + " · ".join(CODER_ACCESS) + " 중 하나입니다")
    if "coder" in runner.busy(meeting_id):
        raise ValueError("코더가 일하는 동안에는 바꿀 수 없습니다")
    return _edit(meeting_id, lambda m: m.update(coderAccess=access))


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
    if not m.get("closed"):  # 진행 중이던 할 일은 놓아준다 (다른 세션이 이어받을 수 있게)
        _task_set(m, status="todo", session="")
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


def actions(text: str) -> tuple[str, dict]:
    """컨트롤러 답에서 질문안 · 작업 지시 · 관리 블록을 떼어 낸다.
    (남은 글, {"opinion"?: 글, "code"?: 글, "manage"?: [{"action", "role"}]})."""
    found: dict = {}
    for kind, body in _BLOCK.findall(text or ""):
        if kind == "관리":
            items = [x for x in map(_manage_line, body.splitlines()) if x]
            if items:
                found["manage"] = items
        else:
            found["opinion" if kind == "의견요청" else "code"] = body.strip()
    return _BLOCK.sub("", text or "").strip(), found


def _manage_line(line: str) -> dict | None:
    """'압축: Fable' → {"action": "compact", "role": "fable"}. 알아볼 수 없으면 None."""
    action, sep, role = line.strip().lstrip("-• ").partition(":")
    action, role = _MANAGE.get(action.strip()), _ROLE_NAMES.get(role.strip().lower())
    if not sep or not action or not role or (role == "codex" and action == "compact"):
        return None
    return {"action": action, "role": role}


# --- 부르기 ------------------------------------------------------------------


def _claude(
    cwd: str,
    prompt: str,
    model: str,
    system: str,
    session: str | None,
    mode: str,
    new: str | None = None,
    dirs: tuple[str, ...] = (),
) -> tuple[str, str | None]:
    """claude -p 한 번. (답, 대화 번호). 실패하면 RuntimeError. session 이 있으면 그 대화를 잇고,
    없으면 new(미리 정한 번호)나 새 번호로 연다.

    질문은 표준 입력으로, 역할 지시문은 파일로 넘긴다 — 윈도우의 claude.cmd 는 인자 안의 줄바꿈
    뒤를 잘라 여러 줄 질문이 첫 줄만 갔다."""
    args = [agents.claude_exe(), "-p", "--model", model, "--effort", EFFORT]
    args += ["--output-format", "json", "--permission-mode", mode]
    args += ["--append-system-prompt-file", str(_prompt_file(system))]
    for d in dirs:
        args += ["--add-dir", d]
    if mode == "acceptEdits":
        args += ["--allowedTools", "Bash"]  # 테스트 · 커밋 — 작업용 복사본 안에서만 돈다
    if session:
        args += ["--resume", session]
    elif new:
        args += ["--session-id", new]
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


def _codex(
    cwd: str, prompt: str, model: str, thread: str | None, images: list[str] | tuple = ()
) -> tuple[str, str | None, int | None]:
    """codex exec 한 번 (읽기 전용). (마지막 답, thread 번호, 마지막 차례의 입력 토큰 — 컨텍스트가
    찬 정도). 실패하면 RuntimeError."""
    exe = shutil.which("codex") or "codex"
    effort = ["-c", f'model_reasoning_effort="{EFFORT}"']
    if thread:
        args = [exe, "exec", "resume", "--json", "--skip-git-repo-check", "-m", model]
        args += ["-c", 'sandbox_mode="read-only"', *effort, thread, "-"]
    else:
        args = [exe, "exec", "--json", "--skip-git-repo-check", "-m", model, "-s", "read-only"]
        args += [*effort, "-C", cwd, "-"]
    # --image=경로 꼴로: '-i 경로 -' 는 여러 값을 받는 옵션이라 질문 자리 '-' 까지 이미지로 읽힌다
    args[-1:-1] = [f"--image={p}" for p in images]
    code, out, err = runner.run(
        args, cwd, prompt
    )  # '-': 질문은 표준 입력으로 (claude 와 같은 까닭)
    answer, failed, tokens = "", None, None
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
        elif e.get("type") == "turn.completed":
            tokens = (e.get("usage") or {}).get("input_tokens") or tokens
    if failed or not answer:
        raise RuntimeError(
            failed or (err.strip().splitlines() or [f"codex 가 실패했습니다 (코드 {code})"])[-1]
        )
    return answer, thread, tokens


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


def contexts(m: dict) -> dict[str, dict | None]:
    """역할마다 컨텍스트 {tokens, compactions}. 아직 대화가 없으면 None.
    Claude 세 역할은 대화 기록에서, Codex 는 마지막 차례의 입력 토큰 (압축 횟수는 모른다)."""
    from devdash.claude import chat as chat_log

    out: dict[str, dict | None] = {}
    for role in ("controller", "fable", "coder"):
        session = m["sessions"].get(role)
        ctx = chat_log.context(session) if session else None
        out[role] = (
            {"tokens": ctx.get("tokens"), "compactions": ctx.get("compactions", 0)} if ctx else None
        )
    tokens = m.get("codexTokens")
    out["codex"] = {"tokens": tokens, "compactions": None} if m["sessions"].get("codex") else None
    return out


def _footer(m: dict) -> str:
    """컨트롤러에게 매번 붙이는 할 일 · 컨텍스트 줄 (관리 블록을 언제 낼지 판단하게)."""
    parts = []
    for role, ctx in contexts(m).items():
        if not ctx or ctx.get("tokens") is None:
            parts.append(f"{LABEL[role]} 대화 없음")
            continue
        percent = round(ctx["tokens"] / 1_000_000 * 100)
        comp = "" if ctx.get("compactions") is None else f" · 압축 {ctx['compactions']}"
        parts.append(f"{LABEL[role]} {percent}%{comp}")
    task = m.get("task")
    head = f"[할 일] T-{task['number']}\n" if task else ""
    access = CODER_ACCESS[m.get("coderAccess", "branch")]
    return f"\n\n---\n{head}[코더 권한] {access}\n[컨텍스트] " + " / ".join(parts)


def _controller_turn(meeting_id: str, prompt: str, kind: str = "reply") -> None:
    m = load(meeting_id)
    resume = m["sessions"].get("controller")
    text, session = _claude(
        m["root"],
        prompt + _footer(m),
        CLAUDE_MODELS["controller"],
        CONTROLLER_PROMPT,
        resume,
        "plan",
        None if resume else _new_session(m, "controller"),
    )
    _session(meeting_id, "controller", session)
    body, found = actions(text)
    append(meeting_id, "controller", kind, body, actions=found)


def chat(meeting_id: str, text: str, images: list[str] | tuple[str, ...] = ()) -> None:
    """사용자 → 컨트롤러. 붙인 이미지는 컨트롤러가 파일로 열어 본다."""
    text = (text or "").strip()
    if not text and not images:
        raise ValueError("보낼 글을 적어 주세요")
    _open_only(load(meeting_id))
    paths = _image_paths(meeting_id, images)
    extra = {"images": list(dict.fromkeys(images))} if images else {}
    append(meeting_id, "user", "chat", text, **extra)
    prompt = _with_images(text or "(이미지만 보냄)", paths)
    runner.start(meeting_id, "controller", lambda: _controller_turn(meeting_id, prompt))


def ask_opinions(meeting_id: str, question: str, images: list[str] | tuple[str, ...] = ()) -> None:
    """[의견 받기]: 같은 질문을 Fable 과 Codex 에게. 둘 다 오면 컨트롤러가 정리한다.
    이미지는 Fable 에게 파일 경로로, Codex 에게 --image 로 붙인다."""
    if not question or not question.strip():
        raise ValueError("질문을 적어 주세요")
    _open_only(load(meeting_id))
    if {"fable", "codex"} & set(runner.busy(meeting_id)):
        raise ValueError("의견을 받는 중입니다. 끝난 뒤 다시 보내 주세요")
    question = question.strip()
    paths = _image_paths(meeting_id, images)
    extra = {"images": list(dict.fromkeys(images))} if images else {}
    request = append(meeting_id, "user", "opinion_request", question, **extra)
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
        resume = m["sessions"].get("fable")
        try:
            text, session = _claude(
                m["root"],
                _with_images(question, paths),
                CLAUDE_MODELS["fable"],
                OPINION_PROMPT,
                resume,
                "plan",
                None if resume else _new_session(m, "fable"),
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
            text, thread, tokens = _codex(
                m["root"], prompt, m["codexModel"], m["sessions"].get("codex"), paths
            )
        except Exception as exc:
            finished("codex", f"(답하지 못함: {exc})")
            raise
        _session(meeting_id, "codex", thread)
        if tokens:
            _edit(meeting_id, lambda x: x.update(codexTokens=tokens))
        append(meeting_id, "codex", "opinion", text, request=request["id"], model=m["codexModel"])
        finished("codex", text)

    runner.start(meeting_id, "fable", fable)
    runner.start(meeting_id, "codex", codex)


def _is_git(root: str) -> bool:
    try:
        return _git(root, "rev-parse", "--is-inside-work-tree").strip() == "true"
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return False


def code(meeting_id: str, instruction: str, images: list[str] | tuple[str, ...] = ()) -> None:
    """[코딩 맡기기]: 코더가 이 회의의 가지에서 일한다. 가지가 없으면 지금 커밋에서 새로 만들고,
    있으면 그 가지에서 이어 한다 ([다시 지시]). 끝나면 컨트롤러가 검토한다."""
    if not instruction or not instruction.strip():
        raise ValueError("작업 지시를 적어 주세요")
    m = load(meeting_id)
    _open_only(m)
    if not _is_git(m["root"]):
        raise ValueError("git 저장소가 아닌 프로젝트라 코딩을 맡길 수 없습니다")
    instruction = instruction.strip()
    paths = _image_paths(meeting_id, images)
    extra = {"images": list(dict.fromkeys(images))} if images else {}
    append(meeting_id, "user", "code_request", instruction, **extra)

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
        task = m.get("task")
        ref = f"T-{task['number']}" if task else ""
        note = (
            f"[할 일] 이 일은 할 일 {ref} 다. 커밋 메시지 첫 줄 끝에 [{ref}] 를 붙인다.\n\n"
            if task
            else ""
        )
        project = m.get("coderAccess") == "project"
        if project:
            note += (
                f"[코더 권한] 원래 프로젝트 폴더 {m['root']} 도 읽고 쓸 수 있다. 그 폴더에 쓴"
                " 변경은 이 가지에 들어가지 않는다.\n\n"
            )
        resume = m["sessions"].get("coder")
        text, session = _claude(
            job["path"],
            note + _with_images(instruction, paths),
            CLAUDE_MODELS["coder"],
            CODER_PROMPT,
            resume,
            "acceptEdits",
            None if resume else _new_session(m, "coder"),
            (m["root"],) if project else (),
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
    subjects = _git(m["root"], "log", "--format=%s", f"{job['base']}..HEAD").strip().splitlines()
    head = _git(m["root"], "rev-parse", "--short", "HEAD").strip()
    _cleanup(m["root"], job)
    # 작업용 복사본이 없어졌으니 코더의 대화도 놓는다 (그 폴더에서만 이어 열 수 있다)
    _edit(meeting_id, lambda x: (x.update(job=None), x["sessions"].pop("coder", None)))
    _task_done(m, f"모델협업 '{m['name']}': {' · '.join(reversed(subjects))} ({head})")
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
    _edit(meeting_id, lambda x: (x.update(job=None), x["sessions"].pop("coder", None)))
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


def manage(meeting_id: str, action: str, role: str) -> None:
    """컨트롤러의 관리 카드 [실행]: 역할 하나를 새로 시작(대화를 놓음)하거나 압축(/compact)한다."""
    m = load(meeting_id)
    if role not in ROLES or action not in ("reset", "compact"):
        raise ValueError("알 수 없는 관리입니다")
    if role in runner.busy(meeting_id):
        raise ValueError(f"{LABEL[role]} 이(가) 일하는 중입니다. 끝난 뒤 해 주세요")
    if action == "reset":
        _edit(
            meeting_id,
            lambda x: (
                x["sessions"].pop(role, None),
                role == "codex" and x.pop("codexTokens", None),
            ),
        )
        append(meeting_id, "system", "manage", f"{LABEL[role]} 의 대화를 새로 시작합니다")
        return
    if role == "codex":
        raise ValueError("Codex 는 압축이 안 됩니다. 새로 시작만 됩니다")
    session = m["sessions"].get(role)
    if not session:
        raise ValueError(f"{LABEL[role]} 은(는) 아직 대화가 없습니다")
    cwd = (m.get("job") or {}).get("path") if role == "coder" else m["root"]
    if not cwd:
        raise ValueError("코더의 작업 폴더가 없습니다")
    prompts = {"controller": CONTROLLER_PROMPT, "fable": OPINION_PROMPT, "coder": CODER_PROMPT}

    def work() -> None:
        from devdash.claude import chat as chat_log

        before = (chat_log.context(session) or {}).get("tokens")
        mode = "acceptEdits" if role == "coder" else "plan"
        _claude(cwd, "/compact", CLAUDE_MODELS[role], prompts[role], session, mode)
        after = (chat_log.context(session) or {}).get("tokens")
        size = lambda t: "?" if t is None else f"{round(t / 10_000)}%"  # noqa: E731
        append(
            meeting_id,
            "system",
            "manage",
            f"압축함: {LABEL[role]} ({size(before)} → {size(after)})",
        )

    runner.start(meeting_id, role, work)


def view(meeting_id: str) -> dict:
    """화면이 보는 것: 회의 · 기록 · 돌고 있는 역할 · 역할마다 컨텍스트."""
    m = load(meeting_id)
    return {
        "meeting": m,
        "log": log(meeting_id),
        "busy": runner.busy(meeting_id),
        "context": contexts(m),
    }
