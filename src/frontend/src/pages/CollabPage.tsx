import { useCallback, useEffect, useState } from 'react'

import {
  collabAct,
  createMeeting,
  deleteMeeting,
  fetchMeetings,
  fetchProjects,
  fetchTasks,
  patchMeeting,
  pickFolder,
} from '../api/client'
import { Modal } from '../components/Modal'
import { BUTTON, INPUT, NOTICE, OFFLINE, WARNING, reasonOf } from '../components/styles'
import { MeetingView } from '../collab/MeetingView'
import { useAbilities } from '../hooks/useAbilities'
import { goToCollab, replaceCollab } from '../hooks/useHashRoute'
import { useTabActive } from '../hooks/useTabActive'
import { Menu } from '../projects/ProjectBar'
import { rememberMeeting } from '../projects/remember'
import type { CollabMeetingRow, ProjectRow, TaskRow } from '../types'

const LIST_MS = 10000

/**
 * 모델협업 탭: 프로젝트 하나를 두고 컨트롤러(Opus)와 이야기하며, 필요할 때만 두 모델(Fable · Codex)의
 * 의견을 받고, 정한 것은 코더(Opus)가 새 가지에서 고친다. 보내기 · 의견 받기 · 코딩 맡기기 ·
 * 합치기는 늘 사람이 누른다.
 *
 *   [회의 이름 · 프로젝트 ⋮] …                                           [+ 회의]
 *   ┌ Claude Fable ────┬ 컨트롤러 (나와 대화) ──────────┬ Codex ─────────┐
 */
export function CollabPage({ selectedId }: { selectedId: string | null }) {
  const [meetings, setMeetings] = useState<CollabMeetingRow[] | null>(null)
  const [offline, setOffline] = useState(false)
  const [adding, setAdding] = useState(false)
  const [menuFor, setMenuFor] = useState<string | null>(null)
  const [renaming, setRenaming] = useState<CollabMeetingRow | null>(null)
  const [removing, setRemoving] = useState<CollabMeetingRow | null>(null)

  const load = useCallback(() => {
    fetchMeetings()
      .then((list) => {
        setMeetings(list)
        setOffline(false)
      })
      .catch(() => setOffline(true))
  }, [])
  const active = useTabActive()
  useEffect(() => {
    if (!active) return
    const first = window.setTimeout(load, 0)
    const timer = window.setInterval(() => !document.hidden && load(), LIST_MS)
    return () => {
      window.clearTimeout(first)
      window.clearInterval(timer)
    }
  }, [active, load])

  const current = meetings?.find((m) => m.id === selectedId) ?? null
  useEffect(() => {
    if (active && meetings && meetings.length > 0 && !current) replaceCollab(meetings[0].id)
  }, [meetings, current, active])
  useEffect(() => {
    if (current) rememberMeeting(current.id)
  }, [current])

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="relative z-10 flex shrink-0 flex-wrap items-center gap-1 border-b border-edge px-4 py-2 min-[900px]:px-[30px]">
        {meetings?.map((m) => (
          <div
            key={m.id}
            className={`relative flex max-w-[320px] shrink-0 items-center rounded-md text-sm ${
              m.id === current?.id ? 'bg-btn text-gray-100' : 'text-gray-400 hover:bg-hover hover:text-gray-200'
            }`}
          >
            <button
              type="button"
              onClick={() => goToCollab(m.id)}
              className="flex min-w-0 cursor-pointer items-center gap-1.5 py-1 pr-1 pl-2.5"
            >
              {m.busy.length > 0 && <span className="h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-accent" />}
              <span className={`truncate ${m.closed ? 'text-gray-500' : ''}`}>{m.name}</span>
              <span className="shrink-0 truncate text-[11px] text-gray-500">
                {m.projectName}
                {m.task != null && ` · T-${m.task}`}
                {m.closed && ' · 끝남'}
              </span>
            </button>
            <button
              type="button"
              title="이름 바꾸기 · 지우기"
              onClick={() => setMenuFor(menuFor === m.id ? null : m.id)}
              className="cursor-pointer rounded px-1.5 py-1 text-gray-500 hover:text-gray-100"
            >
              ⋮
            </button>
            {menuFor === m.id && (
              <Menu
                onClose={() => setMenuFor(null)}
                items={[
                  m.closed
                    ? { label: '다시 열기', run: () => collabAct(m.id, 'reopen').then(load) }
                    : {
                        label: '끝내기 (할 일 완료)',
                        run: () =>
                          window.confirm(`'${m.name}' 회의를 끝내고 할 일을 완료로 닫을까요?`) &&
                          collabAct(m.id, 'close').then((r) => (r.error ? window.alert(r.error) : load())),
                      },
                  { label: '이름 바꾸기', run: () => setRenaming(m) },
                  { label: '지우기', danger: true, run: () => setRemoving(m) },
                ]}
              />
            )}
          </div>
        ))}
        <span className="flex-1" />
        <button type="button" className={`${BUTTON} shrink-0`} onClick={() => setAdding(true)}>
          + 회의
        </button>
      </div>

      {offline && <p className={`mx-4 mt-3 ${WARNING}`}>{OFFLINE}</p>}
      {meetings?.length === 0 && (
        <p className="m-6 text-sm text-gray-400">회의가 없습니다. [+ 회의] 로 프로젝트를 골라 시작하세요.</p>
      )}
      {current && <MeetingView key={current.id} meetingId={current.id} onChanged={load} />}

      {adding && (
        <NewMeetingDialog
          onClose={() => setAdding(false)}
          onMade={(id) => {
            setAdding(false)
            load()
            goToCollab(id)
          }}
        />
      )}
      {renaming && (
        <RenameDialog
          meeting={renaming}
          onClose={() => setRenaming(null)}
          onDone={() => {
            setRenaming(null)
            load()
          }}
        />
      )}
      {removing && (
        <RemoveDialog
          meeting={removing}
          onClose={() => setRemoving(null)}
          onDone={() => {
            setRemoving(null)
            load()
          }}
        />
      )}
    </div>
  )
}

/** 목록에서 고르는 값 중 '다른 폴더' 를 뜻하는 것 (프로젝트 키와 겹치지 않는 글자) */
const OTHER = ':folder'

function NewMeetingDialog({ onClose, onMade }: { onClose: () => void; onMade: (id: string) => void }) {
  const [projects, setProjects] = useState<ProjectRow[] | null>(null)
  const [project, setProject] = useState('')
  const [folder, setFolder] = useState('')
  const [name, setName] = useState('')
  const [task, setTask] = useState('')
  const [todo, setTodo] = useState<{ project: string; list: TaskRow[] }>({ project: '', list: [] })
  const [message, setMessage] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [picking, setPicking] = useState(false)
  const { pickFolder: canPick } = useAbilities() // 윈도우가 아니면 [폴더 찾기] 를 숨긴다
  useEffect(() => {
    fetchProjects()
      .then((list) => {
        setProjects(list)
        setProject((p) => p || list[0]?.key || OTHER)
      })
      .catch((e) => setMessage(reasonOf(e)))
  }, [])

  const other = project === OTHER
  const ready = name.trim() && (other ? folder.trim() : project)
  // 그 프로젝트에서 아직 아무도 잡지 않은 할 일 — 고르면 이어받고, 아니면 새로 만든다
  useEffect(() => {
    if (!project || project === OTHER) return
    let alive = true
    fetchTasks(project)
      .then((list) => alive && setTodo({ project, list: list.filter((t) => t.status === 'todo') }))
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [project])

  async function pick() {
    setPicking(true)
    const r = await pickFolder().catch((e) => ({ path: null, error: reasonOf(e) }))
    setPicking(false)
    if (r.error) setMessage(r.error)
    else if (r.path) setFolder(r.path)
  }

  async function save() {
    setBusy(true)
    const where = other ? { root: folder } : { project }
    const r = await createMeeting(name, where, task || undefined).catch((e) => ({ error: reasonOf(e), meeting: null }))
    setBusy(false)
    if (r.error || !r.meeting) setMessage(r.error ?? '만들지 못했습니다')
    else onMade(r.meeting.id)
  }

  return (
    <Modal
      title="새 회의"
      onClose={onClose}
      footer={
        <>
          <button type="button" className={BUTTON} onClick={onClose}>
            취소
          </button>
          <button type="button" className={`${BUTTON} border-accent`} disabled={busy || !ready} onClick={save}>
            만들기
          </button>
        </>
      }
    >
      {message && <p className={`mb-3 ${NOTICE}`}>{message}</p>}
      <label className="mb-1 block text-xs text-gray-400">프로젝트</label>
      <select
        className={`${INPUT} mb-2`}
        value={project}
        onChange={(e) => {
          setProject(e.target.value)
          setTask('') // 고른 할 일은 그 프로젝트의 것이라 비운다
        }}
      >
        {projects?.map((p) => (
          <option key={p.key} value={p.key}>
            {p.name} — {p.root}
          </option>
        ))}
        <option value={OTHER}>다른 폴더…</option>
      </select>
      {other && (
        <div className="mb-2 flex gap-2">
          <input
            className={INPUT}
            value={folder}
            placeholder="폴더 전체 경로"
            onChange={(e) => setFolder(e.target.value)}
          />
          {canPick && (
            <button type="button" className={`${BUTTON} shrink-0`} disabled={picking} onClick={pick}>
              {picking ? '고르는 중…' : '폴더 찾기'}
            </button>
          )}
        </div>
      )}
      <label className="mt-1 mb-1 block text-xs text-gray-400">할 일</label>
      <select className={`${INPUT} mb-2`} value={task} onChange={(e) => setTask(e.target.value)}>
        <option value="">새 할 일 만들기</option>
        {(todo.project === project ? todo.list : []).map((t) => (
          <option key={t.file} value={t.file}>
            T-{t.number} {t.title} (이어받기)
          </option>
        ))}
      </select>
      <label className="mt-1 mb-1 block text-xs text-gray-400">회의 이름</label>
      <input
        autoFocus
        className={INPUT}
        value={name}
        maxLength={40}
        onChange={(e) => setName(e.target.value)}
        onKeyDown={(e) => e.key === 'Enter' && ready && !busy && save()}
      />
    </Modal>
  )
}

function RenameDialog({
  meeting,
  onClose,
  onDone,
}: {
  meeting: CollabMeetingRow
  onClose: () => void
  onDone: () => void
}) {
  const [name, setName] = useState(meeting.name)
  const [message, setMessage] = useState<string | null>(null)
  async function save() {
    const r = await patchMeeting(meeting.id, { name }).catch((e) => ({ error: reasonOf(e) }))
    if (r.error) setMessage(r.error)
    else onDone()
  }
  return (
    <Modal
      title="이름 바꾸기"
      onClose={onClose}
      footer={
        <>
          <button type="button" className={BUTTON} onClick={onClose}>
            취소
          </button>
          <button type="button" className={`${BUTTON} border-accent`} disabled={!name.trim()} onClick={save}>
            바꾸기
          </button>
        </>
      }
    >
      {message && <p className={`mb-3 ${NOTICE}`}>{message}</p>}
      <input
        autoFocus
        className={INPUT}
        value={name}
        maxLength={40}
        onChange={(e) => setName(e.target.value)}
        onKeyDown={(e) => e.key === 'Enter' && name.trim() && save()}
      />
    </Modal>
  )
}

function RemoveDialog({
  meeting,
  onClose,
  onDone,
}: {
  meeting: CollabMeetingRow
  onClose: () => void
  onDone: () => void
}) {
  const [message, setMessage] = useState<string | null>(null)
  async function remove() {
    const r = await deleteMeeting(meeting.id).catch((e) => ({ error: reasonOf(e) }))
    if (r.error) setMessage(r.error)
    else onDone()
  }
  return (
    <Modal
      title="회의 지우기"
      onClose={onClose}
      footer={
        <>
          <button type="button" className={BUTTON} onClick={onClose}>
            취소
          </button>
          <button type="button" className={`${BUTTON} border-danger`} onClick={remove}>
            지우기
          </button>
        </>
      }
    >
      {message && <p className={`mb-3 ${NOTICE}`}>{message}</p>}
      <p className="text-sm text-gray-100">'{meeting.name}' 회의를 지울까요?</p>
      <p className="mt-2 text-xs text-gray-400">
        대화 기록만 지워집니다. 프로젝트 파일은 그대로입니다. 코더의 가지가 남아 있으면 먼저 합치거나 버려야 합니다.
      </p>
    </Modal>
  )
}
