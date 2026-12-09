"""모델협업 탭의 API — 회의 목록 · 만들기 · 이름 · Codex 모델 · 지우기,
채팅 · 의견 받기 · 코딩 맡기기 · 합치기 · 버리기 · 멈추기.

오래 걸리는 일(모델 부르기)은 뒤에서 돌고 곧바로 회의 화면 전체를 돌려준다. 화면은 몇 초마다
다시 읽어 답을 받는다. 실패는 {"error"} 를 409 (없는 회의는 404) 로.
"""

from __future__ import annotations

import base64
import binascii
import os
from collections.abc import Callable

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from devdash import collab, records

router = APIRouter(prefix="/api/collab")


def _answer(meeting_id: str | None, act: Callable[[], object]) -> JSONResponse:
    try:
        made = act()
        if meeting_id is None and isinstance(made, dict):
            meeting_id = made["id"]
        return JSONResponse(collab.view(meeting_id) if meeting_id else {"ok": True})
    except KeyError as exc:
        return JSONResponse({"error": exc.args[0]}, status_code=404)
    except (ValueError, RuntimeError, TimeoutError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)


@router.get("")
def list_meetings() -> list[dict]:
    """회의 목록 — 이름 · 프로젝트 · 돌고 있는 역할."""
    out = []
    for m in collab.meetings():
        info = records.project(m["project"]) if m["project"] else None
        out.append(
            {
                "id": m["id"],
                "name": m["name"],
                "project": m["project"],
                # 등록되지 않은 폴더로 연 회의는 폴더 이름
                "projectName": (info or {}).get("name")
                or os.path.basename(m["root"].rstrip("/\\")),
                "busy": collab.runner.busy(m["id"]),
                "task": (m.get("task") or {}).get("number"),
                "closed": bool(m.get("closed")),
            }
        )
    return out


class CreateBody(BaseModel):
    name: str
    project: str | None = None
    """등록된 프로젝트 키. 없으면 root 로."""
    root: str | None = None
    """아무 폴더 (폴더 고르기 창 · 직접 적기). 등록되지 않았으면 그 자리에서 프로젝트로 등록한다 —
    회의는 프로젝트의 할 일이라 프로젝트가 있어야 한다."""
    task: str | None = None
    """이어받을 할 일 파일 (아무도 잡지 않은 todo). 없으면 새로 만든다."""


def _registered(folder: str) -> str | None:
    """이 폴더가 등록된 프로젝트의 폴더면 그 키."""
    target = records.store.same(folder)
    for key in records.store.projects():
        info = records.project(key)
        if info and records.store.same(info["root"]) == target:
            return key
    return None


@router.post("")
def create(body: CreateBody) -> JSONResponse:
    if body.project:
        info = records.project(body.project)
        if not info:
            return JSONResponse({"error": "등록되지 않은 프로젝트입니다"}, status_code=409)
        key, root = body.project, info["root"]
    else:
        # 탐색기 '경로로 복사'는 따옴표를 붙인다
        root = (body.root or "").strip().strip('"').strip()
        if not root or not os.path.isabs(root) or not os.path.isdir(root):
            return JSONResponse({"error": "있는 폴더의 전체 경로를 골라 주세요"}, status_code=409)
        root = os.path.normpath(root)
        key = _registered(records.store.main_path(root)) or _registered(root)
        if not key:  # 프로젝트 추가와 같다 (작업용 복사본 · 하위 폴더는 원래 저장소로)
            try:
                key = records.add_project(root)["key"]
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)
        root = records.project(key)["root"]
    return _answer(None, lambda: collab.create(body.name, key, root, body.task))


@router.get("/{meeting_id}")
def view(meeting_id: str) -> JSONResponse:
    return _answer(meeting_id, lambda: None)


class PatchBody(BaseModel):
    name: str | None = None
    codexModel: str | None = None  # noqa: N815 — 화면과 같은 이름
    coderAccess: str | None = None  # noqa: N815


@router.patch("/{meeting_id}")
def patch(meeting_id: str, body: PatchBody) -> JSONResponse:
    def change() -> None:
        if body.name is not None:
            collab.rename(meeting_id, body.name)
        if body.codexModel is not None:
            collab.set_codex_model(meeting_id, body.codexModel)
        if body.coderAccess is not None:
            collab.set_coder_access(meeting_id, body.coderAccess)

    return _answer(meeting_id, change)


@router.delete("/{meeting_id}")
def remove(meeting_id: str) -> JSONResponse:
    try:
        collab.remove(meeting_id)
    except KeyError as exc:
        return JSONResponse({"error": exc.args[0]}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    return JSONResponse({"ok": True})


class TextBody(BaseModel):
    text: str
    images: list[str] = []


@router.post("/{meeting_id}/chat")
def chat(meeting_id: str, body: TextBody) -> JSONResponse:
    return _answer(meeting_id, lambda: collab.chat(meeting_id, body.text, body.images))


@router.post("/{meeting_id}/opinions")
def opinions(meeting_id: str, body: TextBody) -> JSONResponse:
    return _answer(meeting_id, lambda: collab.ask_opinions(meeting_id, body.text, body.images))


@router.post("/{meeting_id}/code")
def code(meeting_id: str, body: TextBody) -> JSONResponse:
    return _answer(meeting_id, lambda: collab.code(meeting_id, body.text, body.images))


class ImageBody(BaseModel):
    type: str
    data: str  # base64


@router.post("/{meeting_id}/images")
def add_image(meeting_id: str, body: ImageBody) -> JSONResponse:
    """붙여넣기 · 끌어다 놓기 한 이미지. 돌려주는 이름을 보낼 때 images 에 넣는다."""
    try:
        data = base64.b64decode(body.data, validate=True)
        return JSONResponse({"name": collab.save_image(meeting_id, data, body.type)})
    except KeyError as exc:
        return JSONResponse({"error": exc.args[0]}, status_code=404)
    except (ValueError, binascii.Error) as exc:
        return JSONResponse({"error": str(exc) or "이미지를 읽지 못했습니다"}, status_code=409)


@router.get("/{meeting_id}/images/{name}", response_model=None)
def image(meeting_id: str, name: str) -> FileResponse | JSONResponse:
    try:
        return FileResponse(collab.image_path(meeting_id, name))
    except KeyError as exc:
        return JSONResponse({"error": exc.args[0]}, status_code=404)


@router.post("/{meeting_id}/merge")
def merge(meeting_id: str) -> JSONResponse:
    return _answer(meeting_id, lambda: collab.merge(meeting_id))


@router.post("/{meeting_id}/discard")
def discard(meeting_id: str) -> JSONResponse:
    return _answer(meeting_id, lambda: collab.discard(meeting_id))


class ManageBody(BaseModel):
    action: str
    role: str


@router.post("/{meeting_id}/manage")
def manage(meeting_id: str, body: ManageBody) -> JSONResponse:
    """관리 카드 [실행]: 새로 시작(reset) · 압축(compact)."""
    return _answer(meeting_id, lambda: collab.manage(meeting_id, body.action, body.role))


@router.post("/{meeting_id}/close")
def close(meeting_id: str) -> JSONResponse:
    """[끝내기]: 할 일을 완료로."""
    return _answer(meeting_id, lambda: collab.close(meeting_id))


@router.post("/{meeting_id}/reopen")
def reopen(meeting_id: str) -> JSONResponse:
    return _answer(meeting_id, lambda: collab.reopen(meeting_id))


@router.post("/{meeting_id}/stop")
def stop(meeting_id: str) -> JSONResponse:
    """돌고 있는 역할을 모두 끊는다 (각 역할의 기록에 '멈춤' 이 남는다)."""
    return _answer(meeting_id, lambda: collab.runner.stop(meeting_id))
