"""claude 명령을 다룬다 — 세션 목록 · 이어 띄우기 · 새로 만들기 · 지우기 · 관리자 명단 확인.

세션은 **목록 번호**(`claude agents` 의 id, 8자리)로 가리킨다. 이름은 겹칠 수 있고(같은 이름의
옛 판이 여럿 남는다), 대화 번호(sessionId)는 /clear 마다 바뀐다. 목록 번호만 그대로다.

여기 있는 주의점은 모두 실제로 겪은 것이다.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from devdash.home import claude_dir

CLAUDE_HOME = claude_dir()
ROSTER = CLAUDE_HOME / "daemon" / "roster.json"
JOBS = CLAUDE_HOME / "jobs"

_MARKERS = ("CLAUDECODE", "CLAUDE_PID")
_MARKER_PREFIXES = ("CLAUDE_CODE_", "CLAUDE_JOB", "CLAUDE_BG_")


def clean_env(env: dict | None = None) -> dict:
    """Claude 세션 안에서 실행됐다는 표시(환경 변수)를 뺀 환경.

    이 프로그램을 Claude 세션 안에서 띄우면 그 표시를 물려받고, 여기서 띄우는 claude 까지
    그대로 물려받는다. 그러면 새 claude 가 자기를 '하위 세션'으로 여겨 대화 기록 저장을 끄고
    세션 목록에도 등록하지 않는다 ('Transcript saving is off — inherited
    CLAUDE_CODE_CHILD_SESSION marker'). CLAUDE_CONFIG_DIR 처럼 사용자가 둔 설정은 남긴다.
    """
    env = dict(os.environ if env is None else env)
    return {
        k: v for k, v in env.items() if k not in _MARKERS and not k.startswith(_MARKER_PREFIXES)
    }


def drop_claude_markers() -> None:
    """이 프로세스의 환경에서 표시를 지운다 (serve 가 시작할 때). clean_env 참고."""
    keep = clean_env()
    for k in list(os.environ):
        if k not in keep:
            del os.environ[k]


_CLAUDE: str | None = None


def claude_exe() -> str:
    global _CLAUDE
    if _CLAUDE is None:
        _CLAUDE = shutil.which("claude") or shutil.which("claude.cmd")
        if not _CLAUDE:
            raise FileNotFoundError("claude 를 PATH 에서 찾지 못했습니다.")
    return _CLAUDE


def _run(args: list[str], cwd: str | None = None, timeout: float = 120) -> tuple[int, str]:
    """claude 를 실행해 (종료 코드, 표준 출력 + 표준 오류). 표시를 지운 환경으로 띄운다."""
    try:
        r = subprocess.run(
            [claude_exe(), *args],
            cwd=cwd,
            env=clean_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return -1, f"claude 가 {timeout:.0f}초 안에 끝나지 않았습니다"
    except OSError as exc:
        return -1, f"claude 를 실행하지 못했습니다: {exc}"
    return r.returncode, f"{r.stdout or ''}\n{r.stderr or ''}".strip()


def run_json(args: list[str]) -> list:
    """claude 하위 명령을 실행해 JSON 배열을 읽는다. 실패하면 빈 목록."""
    _, txt = _run(args)
    # 표준 오류의 경고가 뒤에 붙을 수 있어 대괄호 범위만 읽는다
    s, e = txt.find("["), txt.rfind("]")
    if 0 <= s < e:
        try:
            data = json.loads(txt[s : e + 1])
        except json.JSONDecodeError:
            return []
        return data if isinstance(data, list) else []
    return []


def live_sessions() -> list:
    """켜진 세션 · 최근에 끊긴 세션 · 대화형(터미널) 세션."""
    return run_json(["agents", "--json"])


def all_sessions() -> list:
    """백그라운드 세션 전부. 오래 꺼진 세션은 여기에만 `state: done` 으로 남는다.
    꺼진 행의 sessionId 는 **처음 대화 번호**지만, 켜진 세션을 /clear 하면 이 목록에서도 새 대화
    번호로 바뀐다 (2.1.331 확인). 처음 대화가 필요하면 first_conversation 을 쓴다."""
    return run_json(["agents", "--all", "--json"])


def first_conversation(session_id: str) -> str | None:
    """이 세션의 처음 대화 번호 (jobs/<목록 번호>/state.json 의 sessionId). 못 읽으면 None.

    켜진 채 /clear 해도 그대로다. 이어 열기(--resume)는 처음 번호를 쓴다."""
    try:
        state = json.loads((JOBS / session_id / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = state.get("sessionId") if isinstance(state, dict) else None
    return value if isinstance(value, str) and value else None


def last_conversation(session_id: str) -> str | None:
    """이 세션의 마지막 대화 번호 (내부 파일 jobs/<목록 번호>/state.json 의 resumeSessionId).
    꺼진 세션의 대화 · 토큰을 보이고, 삭제 뒤 복원할 대화를 고를 때 쓴다. 못 읽으면 None.

    /clear 하면 resumeSessionId 만 새 번호로 바뀌고 sessionId 는 처음 번호로 남는다
    (2.1.327 에서 확인). 그래서 sessionId 를 읽으면 /clear 전 대화를 보게 된다."""
    try:
        state = json.loads((JOBS / session_id / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    for key in ("resumeSessionId", "sessionId"):
        value = state.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def explain(returncode: int, output: str) -> str | None:
    """claude --bg 의 결과를 실패 이유로 바꾼다. 성공이면 None."""
    if "Workspace not trusted" in output:
        # 폴더 이름을 바꾸면 Claude 에겐 처음 보는 폴더라 다시 승인해야 한다
        return (
            "이 폴더를 아직 신뢰하지 않았습니다. 그 폴더에서 claude 를 한 번 실행해 "
            "신뢰를 승인한 뒤 다시 해 주세요"
        )
    if returncode != 0:
        first = next((ln.strip() for ln in output.splitlines() if ln.strip()), "")
        return first or f"claude 가 실패했습니다 (코드 {returncode})"
    return None


def login_status() -> dict:
    """이 PC 의 Claude CLI 로그인 (`claude auth status`).

    대시보드가 띄우는 백그라운드 세션은 데스크톱 앱이 아니라 CLI 의 로그인을 쓴다. 이 로그인이
    기간 만료로 풀리면 세션 프로세스는 떠도 원격 제어로 Claude 앱에 붙지 못해, 대시보드에선 켜져
    있는데 앱 사이드바에선 연결 안 됨으로 보인다 (실제로 겪었다). 그래서 화면에 늘 보인다."""
    return parse_login(_run(["auth", "status", "--json"], timeout=20)[1])


def parse_login(output: str) -> dict:
    """claude auth status 의 JSON 에서 화면에 보일 것만 추린다. 못 읽으면 loggedIn 이 None.
    로그아웃 상태에서는 종료 코드가 0 이 아닐 수 있어 코드는 보지 않고 내용만 읽는다."""
    s, e = output.find("{"), output.rfind("}")
    try:
        data = json.loads(output[s : e + 1]) if 0 <= s < e else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("loggedIn"), bool):
        return {"loggedIn": None, "method": None, "expiresAt": None}
    return {
        "loggedIn": data["loggedIn"],
        "method": data.get("authMethod") or None,
        "expiresAt": data.get("loginExpiresAt") or None,
    }


def resume(cwd: str, conversation: str) -> str | None:
    """대화를 백그라운드로 이어 띄운다. 실패하면 이유를 돌려준다.

    꺼진 세션은 **처음 대화 번호**로 이어야 같은 목록 번호 · 이름 · 옵션으로 되살아난다.
    /clear 뒤의 새 대화 번호로 이으면 대화는 맞게 잇지만 새 목록 번호가 생기고 이름을 잃는다.
    플래그(--name 등)를 붙이거나 번호를 8자리로 줄여도 복사본이 생긴다.
    그래서 전체 번호에 --resume 만 쓰고, 항상 세션의 작업 폴더에서 실행한다.
    """
    return explain(*_run(["--bg", "--resume", conversation], cwd=cwd))


def respawn_flags(session_id: str) -> list[str]:
    """관리자 기록에 저장된 실행 옵션 (--name · --model · --remote-control · --permission-mode …).
    못 읽으면 빈 목록."""
    try:
        state = json.loads((JOBS / session_id / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    flags = state.get("respawnFlags") if isinstance(state, dict) else None
    return [f for f in flags if isinstance(f, str)] if isinstance(flags, list) else []


def _edit_state(session_id: str, change) -> bool:
    """관리자 기록(state.json)을 고쳐 다시 쓴다. change(state) 가 True 를 돌려줄 때만 쓴다."""
    path = JOBS / session_id / "state.json"
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(state, dict) or not change(state):
        return False
    tmp = path.with_name(f"state.json.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return True


def rename_saved(session_id: str, name: str) -> bool:
    """꺼진 세션의 저장된 이름(관리자 기록의 name 과 실행 옵션의 --name)을 바꾼다. 바꿨으면 True.

    /rename 은 지금 대화의 이름만 바꿔, 다시 켜지면 저장된 --name 으로 돌아간다. 저장된 이름을
    바꾸고 이으면 같은 목록 번호로 새 이름이 뜨고 다시 켜도 유지됨을 시험 세션으로 확인했다
    (2.1.347). 켜진 세션에는 쓰지 않는다 — 관리자가 이 파일을 계속 고친다."""

    def change(state: dict) -> bool:
        flags = state.get("respawnFlags")
        flags = list(flags) if isinstance(flags, list) else []
        if "--name" in flags and flags.index("--name") + 1 < len(flags):
            flags[flags.index("--name") + 1] = name
        else:
            flags = [f for f in flags if f != "--name"] + ["--name", name]
        state.update(respawnFlags=flags, name=name, nameSource="user")
        return True

    return _edit_state(session_id, change)


def ensure_remote(session_id: str) -> bool:
    """꺼진 세션의 저장된 실행 옵션(관리자 기록 state.json 의 respawnFlags)에 원격 제어가 없으면
    넣는다. 넣었으면 True.

    앱이나 터미널에서 만들고 실행 중에 원격 제어를 켠 세션은 그 옵션이 저장되지 않는다. 그런
    세션은 다시 켜지면(연결 · 업데이트 뒤 다시 띄움) 앱과 끊긴 채 뜬다. 이어 띄우는 명령에 옵션을
    붙이면 복사본이 생기므로(resume), 저장된 옵션에 넣어 둔다 — 관리자가 그 옵션으로 띄우고
    정상 옵션으로 다시 저장한다. 목록 번호 그대로 새 앱 연결이 생김을 시험 세션으로 확인했다
    (2.1.347). 켜진 세션에는 쓰지 않는다 — 관리자가 이 파일을 계속 고친다."""

    def change(state: dict) -> bool:
        flags = state.get("respawnFlags")
        if not isinstance(flags, list) or "--remote-control" in flags:
            return False
        state["respawnFlags"] = [*flags, "--remote-control"]
        return True

    return _edit_state(session_id, change)


def restore(
    cwd: str, conversation: str, flags: list[str], name: str | None, remote: bool = True
) -> str | None:
    """삭제(claude rm)한 세션을 그 대화로 다시 띄운다. 실패하면 이유를 돌려준다.

    지우면 관리자 기록과 함께 실행 옵션도 사라진다. 그냥 이으면:
    - 원격 제어 없이 깨어나 앱 사이드바에서 빠진다
    - --name 이 없어, Claude 가 나중에 스스로 다시 띄울 때 이름이 목록 번호로 바뀐다
      (관리자는 대화 기록의 이름을 읽지 않는다)
    그래서 지울 때 적어 둔 실행 옵션을 다시 붙이고, 원격 제어 · 이름이 빠져 있으면 더한다.
    원본이 이미 없어 옵션을 붙여도 복사본이 생기지 않고 같은 목록 번호로 돌아온다
    (2.1.327 시험 세션으로 확인).
    remote=False 면 원격 제어를 더하지 않는다 — 호환 시험의 세션이 앱 목록에 남지 않게."""
    args = ["--bg", "--resume", conversation, *flags]
    if remote and "--remote-control" not in flags:
        args.append("--remote-control")
    if name and "--name" not in flags:
        args += ["--name", name]
    return explain(*_run(args, cwd=cwd))


def create(cwd: str, name: str) -> str | None:
    """새 백그라운드 세션을 만든다. 질문은 보내지 않는다. 실패하면 이유를 돌려준다.

    원격 제어(--remote-control)를 붙인다 — 붙이지 않으면 Claude 앱 사이드바에 보이지 않는다
    (2.1.327 에서 확인: 앱에 보이는 세션은 모두 원격 연결이 있다). 실행 옵션으로 저장되어
    해제 뒤 다시 연결해도 이어진다."""
    return explain(*_run(["--bg", "--name", name, "--remote-control"], cwd=cwd))


def worktree_of(session_id: str) -> str | None:
    """이 세션 기록이 주인인 작업용 복사본(worktree) 경로 (관리자 기록 jobs/<번호>/state.json 의
    worktreePath). 폴더가 아직 있을 때만. claude rm 은 변경이 없으면 이 폴더까지 지운다."""
    try:
        state = json.loads((JOBS / session_id / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    path = state.get("worktreePath") if isinstance(state, dict) else None
    return path if isinstance(path, str) and path and Path(path).is_dir() else None


_CLAIMED = re.compile(r"session \(([0-9a-f]{6,})\) claims this worktree", re.IGNORECASE)


def remove_reason(code: int, output: str) -> str | None:
    """claude rm 의 결과를 이유로. 지웠으면 None.
    'kept <번호> — …' 는 지우지 않고 남겼다는 뜻이다 (종료 코드와 상관없이)."""
    text = output.lower()
    if code == 0 and "kept" not in text:
        return None
    if m := _CLAIMED.search(output):
        other = m.group(1)[:8]
        return f"다른 세션({other})이 이 작업용 복사본(worktree)을 쓰고 있어 지우지 않았습니다"
    if "unpushed" in text:
        return "올리지 않은 커밋이 있는 작업용 복사본(worktree)이 있어 지우지 않았습니다"
    if "uncommitted" in text:
        return "커밋하지 않은 변경이 있는 작업용 복사본(worktree)이 있어 지우지 않았습니다"
    first = next((ln.strip() for ln in output.splitlines() if ln.strip()), "")
    return first or f"claude rm 이 실패했습니다 (코드 {code})"


def remove(session_id: str) -> str | None:
    """목록에서 지운다 (claude rm). 대화 기록 파일은 남는다. 실패하면 이유를 돌려준다."""
    return remove_reason(*_run(["rm", session_id]))


def wait_for(match, limit: float = 25, interval: float = 2, *, live: bool = False) -> dict | None:
    """목록에서 match(행) 가 참인 행이 나타날 때까지 기다린다. limit 초 안에 없으면 None."""
    end = time.time() + limit
    while True:
        rows = live_sessions() if live else all_sessions()
        hit = next((r for r in rows if match(r)), None)
        if hit or time.time() > end:
            return hit
        time.sleep(interval)


def confirm_started(session_id: str, limit: float = 25) -> str | None:
    """이어 띄운 세션이 실제로 떴는지 확인한다. 실패면 이유를 돌려준다.

    대화 기록이 없으면 claude --bg --resume 은 성공(0)으로 끝나고, 세션이 십여 초 뒤
    'failed' 로 바뀐다. 그래서 명령 결과만으론 알 수 없어 상태를 본다. 예전 실패가 남긴
    'failed' 기록과 헷갈리지 않게, 프로세스가 생기면 바로 성공으로 보고 끝까지 안 생기고
    'failed' 일 때만 실패로 본다.
    """
    row = wait_for(lambda r: r.get("id") == session_id and r.get("pid"), limit)
    if row:
        return None
    rows = [r for r in all_sessions() if r.get("id") == session_id]
    if any(r.get("state") == "failed" for r in rows):
        return "세션이 뜨자마자 실패했습니다. 대화 기록을 찾지 못했을 수 있습니다"
    return None  # 판단할 수 없으면 '연결 중' 표시의 제한 시간에 맡긴다


RELEASE_GRACE = 3.0
"""초. 명단에서 빠진 것을 본 뒤 이어 열기까지 더 기다리는 시간. 빠진 직후에는 관리자가 옛 프로세스를
아직 정리하는 중이라 이어 열면 대화를 갈라(fork) 복사본을 만든다
(2.1.337, 호환 시험도 같은 간격)."""


def in_roster(session_id: str) -> bool:
    """백그라운드 관리자가 아직 이 세션(목록 번호)을 '실행 중'으로 쥐고 있는가.

    프로세스를 끊으면 claude agents 에선 곧바로 pid 가 빠지지만, 관리자 명단에선 몇 초 뒤에
    빠진다. 그 사이 --resume 하면 '이미 실행 중'으로 보고 대화를 갈라 복사본을 만든다.

    명단의 키(목록 번호)로 본다. 대화 번호로 찾으면 둘 다 틀렸다 (2.1.337 에서 겪음):
    - 항목의 sessionId 는 사람이 띄우면 처음 대화, 관리자가 다시 띄우면 마지막 대화다 — 처음
      번호로만 보면 이미 빠진 것으로 보여 [해제] 직후 [연결] 을 막지 못했다
    - 다른 세션(복사본)의 항목에도 '어느 대화를 이어 열었나' 로 원래 대화 번호가 들어 있다 —
      그 번호를 찾으면 복사본이 켜져 있는 동안 원래 세션은 영영 '정리 중' 이었다
    """
    if not session_id:
        return False
    try:
        workers = json.loads(ROSTER.read_text(encoding="utf-8")).get("workers", {})
    except (OSError, ValueError):
        return False
    return isinstance(workers, dict) and session_id in workers


def wait_roster_clear(session_id: str, limit: float = 20) -> bool:
    """관리자 명단에서 빠질 때까지 기다린다. limit 초 안에 빠지면 True.
    명단에 있던 것을 보았으면 빠진 뒤 RELEASE_GRACE 만큼 더 기다린다."""
    end = time.time() + limit
    seen = False
    while in_roster(session_id):
        seen = True
        if time.time() > end:
            return False
        time.sleep(1)
    if seen:
        time.sleep(RELEASE_GRACE)
    return True


def job_state(session_id: str) -> str | None:
    """관리자 기록(jobs/<목록 번호>/state.json)의 상태. 목록의 state 와 다를 수 있다.
    못 읽으면 None.

    대화가 한 번도 없는 세션은 이 값이 계속 'working' 이다. 그래서 프로세스를 끊으면 관리자가 하던
    일이 끊긴 줄 알고 15초 안에 다시 띄운다 (2.1.327 시험 세션으로 확인,
    원격 제어 세션은 첫 입력 /clear 로도 풀리지 않는다). 한 번 대화하면 풀린다."""
    try:
        state = json.loads((JOBS / session_id / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = state.get("state") if isinstance(state, dict) else None
    return value if isinstance(value, str) else None


def bg_task_count(session_id: str) -> int | None:
    """세션이 띄워 둔 백그라운드 작업(서버 등) 수. 내부 파일이라 못 읽으면 None."""
    try:
        state = json.loads((JOBS / session_id / "state.json").read_text(encoding="utf-8"))
        return int(state["inFlight"]["tasks"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


# --- 폴더 ---


def claude_json() -> Path:
    """Claude 의 사용자 상태 파일. CLAUDE_CONFIG_DIR 이 있으면 그 안, 없으면 홈의 .claude.json."""
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        return claude_dir() / ".claude.json"
    return Path.home() / ".claude.json"


def trusted_folders() -> list[str]:
    """Claude 가 신뢰를 승인한 폴더들. 새 세션의 폴더 후보로 보인다. 지금 없는 폴더는 뺀다."""
    try:
        projects = json.loads(claude_json().read_text(encoding="utf-8")).get("projects") or {}
    except (OSError, ValueError, AttributeError):
        return []
    return [
        path
        for path, info in projects.items()
        if isinstance(info, dict) and info.get("hasTrustDialogAccepted") and os.path.isdir(path)
    ]


def folder_label(cwd: str) -> str:
    """세션의 작업 폴더 이름 (마지막 칸). 이름 없는 세션을 가리킬 때 쓴다."""
    return Path(cwd).name if cwd else ""
