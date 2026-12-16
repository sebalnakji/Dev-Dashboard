import { useCallback, useEffect, useLayoutEffect, useRef, useState, type DragEvent, type ReactNode } from 'react'

import {
  addGroup,
  deleteGroup,
  fetchCompat,
  fetchSessions,
  patchGroup,
  placeSession,
  postRestore,
  postRename,
  postSessionAction,
  type SessionAction,
} from '../api/client'
import { Column, ColumnTitle } from '../components/Column'
import { ContextMeter } from '../components/ContextMeter'
import { BUTTON, OFFLINE } from '../components/styles'
import { useAbilities } from '../hooks/useAbilities'
import { useTabActive } from '../hooks/useTabActive'
import { useNow } from '../hooks/useNow'
import type {
  ActionResult,
  CompatStatus,
  DeletedSession,
  SessionRow,
  SessionState,
  SessionsView,
} from '../types'
import { NameModal, NewSessionModal } from './SessionDialogs'

const REFRESH_MS = 3000
const NOTICE_MS = 4000
/** 실패는 이유가 길고 늦게 알게 되어 더 오래 보여준다. */
const FAIL_NOTICE_MS = 10000
/** 서버에 저장하지 않는 묶음(분류 안 됨 · 대화형 · 삭제한 세션)의 접힘. 이 브라우저만 기억한다 */
const CLOSED_KEY = 'closedSections'
/** 호환 상태: 파일만 읽어 가볍다. 시험이 끝나면 곧 안내가 바뀌게 30초마다 */
const COMPAT_MS = 30 * 1000

/** 화면 안에서 "분류 안 됨"을 가리키는 열쇠. 그룹 이름은 비어 있을 수 없어 겹치지 않는다 */
const UNGROUPED = ''

function loadClosed(): Set<string> {
  try {
    return new Set(JSON.parse(localStorage.getItem(CLOSED_KEY) ?? '[]') as string[])
  } catch {
    return new Set()
  }
}

type Dialog =
  | { kind: 'new'; group: string | null }
  | { kind: 'addGroup' }
  | { kind: 'renameGroup'; name: string }
  | { kind: 'renameSession'; row: SessionRow }

/** 끌어 놓을 자리: 그 그룹의 index 번째 (끄는 세션을 뺀 목록 기준) */
interface DropAt {
  group: string
  index: number
}

/**
 * 가운데 칸(메인): Claude 세션. 등록 없이 `claude agents --all` 의 세션이 모두 보이고,
 * 사람은 그룹 · 순서만 정한다. 필요 없는 세션은 [삭제] (Claude 목록에서도 빠지고 30일 동안 복원 가능).
 * 하나씩 연결/해제해 쓸 것만 켜 둔다.
 *
 * 버튼을 누르면 응답을 기다리는 동안 그 줄을 먼저 '연결 중/해제 중'으로 바꿔 둔다.
 * 그 사이 주기 갱신이 옛 상태로 덮어쓰지 않도록 요청 중에는 갱신을 건너뛴다.
 */
export function SessionPanel() {
  const [view, setView] = useState<SessionsView | null>(null)
  const [compat, setCompat] = useState<CompatStatus | null>(null)
  const [offline, setOffline] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [pending, setPending] = useState<Record<string, SessionState>>({})
  const [closed, setClosed] = useState(loadClosed)
  const [menu, setMenu] = useState<string | null>(null)
  // 메뉴가 스크롤 · 창 크기 변화를 감시할 때 매번 다시 걸지 않게 고정된 함수로 넘긴다
  const closeMenu = useCallback(() => setMenu(null), [])
  const [dialog, setDialog] = useState<Dialog | null>(null)
  const [dragId, setDragId] = useState<string | null>(null)
  const [dropAt, setDropAt] = useState<DropAt | null>(null)
  // 그룹 끌기: 끄는 그룹 이름과 놓을 자리 (그 그룹을 뺀 그룹 목록에서의 자리)
  const [dragGroup, setDragGroup] = useState<string | null>(null)
  const [groupDropAt, setGroupDropAt] = useState<number | null>(null)
  const busy = useRef(false)
  const shownFailures = useRef(new Set<string>())
  const noticeTimer = useRef<number | undefined>(undefined)

  const showNotice = useCallback((message: string, ms = NOTICE_MS) => {
    setNotice(message)
    window.clearTimeout(noticeTimer.current)
    noticeTimer.current = window.setTimeout(() => setNotice(null), ms)
  }, [])

  const refresh = useCallback(async () => {
    if (busy.current) return
    try {
      const next = await fetchSessions()
      setView(next)
      setPending({})
      setOffline(false)
      // 실패는 몇 초 뒤에야 알 수 있어 목록 갱신에 실려 온다.
      // 서버가 같은 실패를 1분 동안 계속 실어 보내므로 (내용, 시각)으로 한 번만 띄운다
      const all = [
        ...next.sessions.filter((r) => r.error).map((r) => ({ error: r.error!, errorAt: r.errorAt! })),
        ...next.failures,
      ]
      const fresh = all.filter((f) => !shownFailures.current.has(`${f.error}${f.errorAt}`))
      for (const f of fresh) shownFailures.current.add(`${f.error}${f.errorAt}`)
      if (fresh.length) showNotice(fresh.map((f) => f.error).join('\n'), FAIL_NOTICE_MS)
    } catch {
      setOffline(true)
    }
  }, [showNotice])

  const active = useTabActive()

  useEffect(() => {
    if (!active) return // 숨겨진 탭
    const check = () => {
      fetchCompat()
        .then(setCompat)
        .catch(() => setCompat(null))
    }
    const first = window.setTimeout(check, 0)
    const timer = window.setInterval(check, COMPAT_MS)
    return () => {
      window.clearTimeout(first)
      window.clearInterval(timer)
    }
  }, [active])

  useEffect(() => {
    if (!active) return // 숨겨진 탭 — 다시 보이면 곧바로 한 번 읽는다
    // 첫 읽기도 타이머로 미룬다 — 효과 안에서 곧바로 상태를 바꾸지 않게 (react 검사 규칙)
    const first = window.setTimeout(refresh, 0)
    const timer = window.setInterval(refresh, REFRESH_MS)
    return () => {
      window.clearTimeout(first)
      window.clearInterval(timer)
    }
  }, [refresh, active])

  /** 요청 하나를 보내고 결과를 알린 뒤 다시 읽는다. 확인 요청이면 물어보고 force 로 다시 보낸다 */
  async function run(send: (force: boolean) => Promise<ActionResult>) {
    busy.current = true
    try {
      let result = await send(false)
      if (result.confirm && window.confirm(result.confirm)) result = await send(true)
      if (result.error) showNotice(result.error)
    } catch {
      showNotice('요청이 실패했습니다.')
    }
    busy.current = false
    await refresh()
  }

  function act(row: SessionRow, action: SessionAction) {
    setMenu(null)
    if (action === 'delete') {
      let ask =
        `'${row.name}' 세션을 삭제할까요?\n` +
        'Claude 세션 목록과 앱에서도 빠집니다. 대화 기록은 남아 30일 동안 [삭제한 세션]에서 복원할 수 있습니다.'
      if (row.olderGenerations?.length) {
        // 옛 대시보드의 /clear 처리로 남은 같은 세션의 옛 줄 — 화면에는 숨겨 두었다
        ask += `\n\n같은 세션의 옛 세대 ${row.olderGenerations.length}개도 Claude 목록에서 함께 지웁니다.`
      }
      if (row.worktree) {
        // claude rm 은 이 세션이 주인인 작업용 복사본도 (변경이 없으면) 폴더째 지운다
        ask +=
          `\n\n⚠ 이 세션은 작업용 복사본(worktree)을 가지고 있습니다:\n${row.worktree}\n` +
          '커밋하지 않은 변경이 없으면 이 폴더도 함께 지워집니다 (가지 · 커밋은 남습니다).'
        if (row.worktreeShared?.length) {
          ask +=
            `\n같은 작업용 복사본을 다른 세션도 쓰고 있습니다: ${row.worktreeShared.join(', ')}\n` +
            '그 세션이 꺼져 있으면 지금 쓰는 작업 폴더가 지워질 수 있습니다.'
        }
      }
      if (!window.confirm(ask)) return
    }
    if (action !== 'foreground') {
      const shown: SessionState = action === 'start' ? 'starting' : action === 'stop' ? 'stopping' : 'deleting'
      setPending((p) => ({ ...p, [row.id]: shown }))
    }
    return run((force) => postSessionAction(row.id, action, force))
  }

  function toggleLocal(key: string) {
    setClosed((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      try {
        localStorage.setItem(CLOSED_KEY, JSON.stringify([...next]))
      } catch {
        // 저장이 막힌 브라우저면 이번 화면에서만 기억한다
      }
      return next
    })
  }

  function toggleGroup(name: string, collapsed: boolean) {
    // 바로 접어 보이고, 서버에 저장한다
    setView((v) => v && { ...v, groups: v.groups.map((g) => (g.name === name ? { ...g, collapsed } : g)) })
    return run(() => patchGroup(name, { collapsed }))
  }

  function removeGroup(name: string) {
    setMenu(null)
    if (!window.confirm(`'${name}' 그룹을 지울까요?\n안의 세션은 지우지 않고 "분류 안 됨"으로 옮깁니다.`)) return
    return run(() => deleteGroup(name))
  }

  const stateOf = (row: SessionRow) => pending[row.id] ?? row.state
  const groups = view?.groups ?? []
  const sessions = view?.sessions ?? []
  const rowsOf = (key: string) => sessions.filter((r) => (r.group ?? UNGROUPED) === key)
  // 같은 이름이 여럿인 세션 (옛 판이 남는 일이 흔하다) — 줄에 목록 번호를 붙여 가른다
  const nameCount = new Map<string, number>()
  for (const r of sessions) nameCount.set(r.name, (nameCount.get(r.name) ?? 0) + 1)

  function move(id: string, key: string, index: number) {
    setMenu(null)
    const order = rowsOf(key)
      .map((r) => r.id)
      .filter((x) => x !== id)
    order.splice(Math.max(0, Math.min(index, order.length)), 0, id)
    // 바로 옮겨 보이고, 서버에 저장한다
    setView(
      (v) =>
        v && {
          ...v,
          sessions: v.sessions.map((r) =>
            r.id === id ? { ...r, group: key === UNGROUPED ? null : key, order: order.indexOf(id) } : r,
          ),
        },
    )
    return run(() => placeSession(id, key === UNGROUPED ? null : key, order))
  }

  // --- 끌어 놓기 ---

  function dragOverRow(e: DragEvent, key: string, index: number) {
    if (!dragId) return
    e.preventDefault()
    e.stopPropagation()
    const box = e.currentTarget.getBoundingClientRect()
    const after = e.clientY > box.top + box.height / 2
    const without = rowsOf(key).filter((r) => r.id !== dragId)
    const at = Math.min(index + (after ? 1 : 0), without.length)
    if (dropAt?.group !== key || dropAt.index !== at) setDropAt({ group: key, index: at })
  }

  function dragOverSection(e: DragEvent, key: string) {
    if (!dragId) return
    e.preventDefault()
    const end = rowsOf(key).filter((r) => r.id !== dragId).length
    if (dropAt?.group !== key || dropAt.index !== end) setDropAt({ group: key, index: end })
  }

  function drop(e: DragEvent) {
    e.preventDefault()
    const id = dragId
    const at = dropAt
    setDragId(null)
    setDropAt(null)
    if (id && at) void move(id, at.group, at.index)
  }

  function endDrag() {
    setDragId(null)
    setDropAt(null)
  }

  // --- 그룹 끌어 놓기: 그룹 머리를 눌러 끌면 그룹째 자리를 바꾼다 ---

  const otherGroups = groups.map((g) => g.name).filter((n) => n !== dragGroup)

  function dragOverGroup(e: DragEvent, key: string, grouped: boolean) {
    e.preventDefault()
    let at = otherGroups.length // '분류 안 됨' 위로 끌면 맨 끝
    if (grouped && key !== dragGroup) {
      const box = e.currentTarget.getBoundingClientRect()
      const after = e.clientY > box.top + box.height / 2
      at = otherGroups.indexOf(key) + (after ? 1 : 0)
    } else if (key === dragGroup) {
      at = groups.findIndex((g) => g.name === key) // 제자리
    }
    if (groupDropAt !== at) setGroupDropAt(at)
  }

  function dropGroup(e: DragEvent) {
    e.preventDefault()
    const name = dragGroup
    const at = groupDropAt
    endGroupDrag()
    if (!name || at == null || groups[at]?.name === name) return
    // 바로 옮겨 보이고, 서버에 저장한다
    setView((v) => {
      if (!v) return v
      const moved = v.groups.find((g) => g.name === name)
      if (!moved) return v
      const rest = v.groups.filter((g) => g.name !== name)
      rest.splice(Math.min(at, rest.length), 0, moved)
      return { ...v, groups: rest }
    })
    void run(() => patchGroup(name, { index: at }))
  }

  function endGroupDrag() {
    setDragGroup(null)
    setGroupDropAt(null)
  }

  const interactive = view?.interactive ?? []
  const connected = sessions.filter((r) => stateOf(r) === 'on').length + interactive.length
  const total = sessions.length + interactive.length
  const sections: { key: string; title: string; collapsed: boolean; grouped: boolean }[] = [
    ...groups.map((g) => ({ key: g.name, title: g.name, collapsed: g.collapsed, grouped: true })),
  ]
  // "분류 안 됨"은 세션이 있거나 끌고 있을 때만 (거기로 옮길 수 있게)
  if (rowsOf(UNGROUPED).length || dragId) {
    sections.push({ key: UNGROUPED, title: '분류 안 됨', collapsed: closed.has('ungrouped'), grouped: false })
  }

  return (
    <Column
      title={
        <>
          <ColumnTitle>Claude 세션</ColumnTitle>
          {view && (
            <span className="text-xs text-gray-400">
              연결 {connected} / 전체 {total}
            </span>
          )}
        </>
      }
      side={
        <span className="flex items-center gap-1.5">
          <button
            type="button"
            className={BUTTON}
            title="세션을 묶을 그룹을 만듭니다. 그룹 이름을 눌러 끌면 순서를 바꿀 수 있습니다"
            disabled={!view}
            onClick={() => setDialog({ kind: 'addGroup' })}
          >
            + 새 그룹
          </button>
          <button
            type="button"
            className={BUTTON}
            title="새 백그라운드 세션을 만듭니다"
            disabled={!view}
            onClick={() => setDialog({ kind: 'new', group: null })}
          >
            + 세션
          </button>
        </span>
      }
    >
      {offline && <p className="mb-3.5 rounded-md bg-[#3a2621] px-2.5 py-2 text-xs text-[#f0b8a4]">{OFFLINE}</p>}
      <CompatNotice status={compat} />
      {notice && (
        <p className="mb-3.5 whitespace-pre-line rounded-md bg-btn px-2.5 py-2 text-xs text-gray-100">{notice}</p>
      )}
      {view == null && !offline && <p className="px-1.5 text-sm text-gray-500">불러오는 중…</p>}
      {view && total === 0 && (
        <p className="px-1.5 text-sm text-gray-500">Claude 백그라운드 세션이 없습니다. [+ 세션]으로 만듭니다.</p>
      )}

      {/* 메뉴가 열려 있으면 바깥을 눌러 닫는다 */}
      {menu && <div className="fixed inset-0 z-10" onMouseDown={() => setMenu(null)} />}

      {sections.map((s) => {
        const rows = rowsOf(s.key)
        const isClosed = s.collapsed
        return (
          <section
            key={`g:${s.key}`}
            className={`mb-[18px] ${dragGroup === s.key ? 'opacity-40' : ''}`}
            onDragOver={(e) => (dragGroup ? dragOverGroup(e, s.key, s.grouped) : dragOverSection(e, s.key))}
            onDrop={(e) => (dragGroup ? dropGroup(e) : drop(e))}
          >
            {/* 그룹을 끌 때 놓을 자리 (이 그룹 위) */}
            {dragGroup && s.grouped && groupDropAt === otherGroups.indexOf(s.key) && s.key !== dragGroup && (
              <div className="mx-1.5 mb-1 h-0.5 rounded bg-accent" />
            )}
            {dragGroup && !s.grouped && groupDropAt === otherGroups.length && (
              <div className="mx-1.5 mb-1 h-0.5 rounded bg-accent" />
            )}
            <div
              draggable={s.grouped}
              onDragStart={(e) => {
                if (!s.grouped) return
                e.dataTransfer.effectAllowed = 'move'
                e.dataTransfer.setData('text/plain', `group:${s.key}`)
                setMenu(null)
                setDragGroup(s.key)
              }}
              onDragEnd={endGroupDrag}
              className={s.grouped ? 'cursor-grab' : ''}
              title={s.grouped ? '눌러서 끌면 그룹 순서를 바꿉니다' : undefined}
            >
            <SectionHeader
              title={s.title}
              count={isClosed ? rows.length : undefined}
              closed={isClosed}
              onToggle={() => (s.grouped ? toggleGroup(s.key, !isClosed) : toggleLocal('ungrouped'))}
            >
              {s.grouped && (
                <>
                  <IconButton title={`'${s.title}' 그룹에 새 세션`} onClick={() => setDialog({ kind: 'new', group: s.key })}>
                    +
                  </IconButton>
                  <Menu
                    open={menu === `group:${s.key}`}
                    onOpen={() => setMenu(`group:${s.key}`)}
                    onClose={closeMenu}
                    items={[
                      { label: '이름 바꾸기', onClick: () => (setMenu(null), setDialog({ kind: 'renameGroup', name: s.key })) },
                      { label: '그룹 지우기', danger: true, onClick: () => removeGroup(s.key) },
                    ]}
                  />
                </>
              )}
            </SectionHeader>
            </div>
            {!isClosed &&
              rows.map((row) => (
                <SessionLine
                  key={row.id}
                  row={row}
                  state={stateOf(row)}
                  dropBefore={dropAt?.group === s.key && dropAt.index === rows.filter((r) => r.id !== dragId).indexOf(row)}
                  dragging={dragId === row.id}
                  duplicate={(nameCount.get(row.name) ?? 0) > 1}
                  onDragStart={() => (setMenu(null), setDragId(row.id))}
                  onDragEnd={endDrag}
                  onDragOver={(e) => dragOverRow(e, s.key, rows.filter((r) => r.id !== dragId).indexOf(row))}
                  onAct={act}
                  menu={
                    <Menu
                      open={menu === row.id}
                      onOpen={() => setMenu(row.id)}
                      onClose={closeMenu}
                      items={[
                        ...[...groups.map((g) => g.name), UNGROUPED]
                          .filter((g) => g !== s.key)
                          .map((g) => ({
                            label: `→ ${g || '분류 안 됨'}`,
                            onClick: () => move(row.id, g, rowsOf(g).length),
                          })),
                        { label: '이름 바꾸기', onClick: () => (setMenu(null), setDialog({ kind: 'renameSession', row })) },
                        { label: '삭제', danger: true, onClick: () => act(row, 'delete') },
                      ]}
                    />
                  }
                />
              ))}
            {/* 끝에 놓을 자리 표시 (빈 그룹 · 접힌 그룹 포함) */}
            {dropAt?.group === s.key && dropAt.index === rows.filter((r) => r.id !== dragId).length && (
              <div className="mx-1.5 h-0.5 rounded bg-accent" />
            )}
            {!isClosed && rows.length === 0 && !dragId && (
              <p className="px-1.5 py-1 text-xs text-gray-600">세션을 여기로 끌어 놓습니다</p>
            )}
          </section>
        )
      })}

      {interactive.length > 0 && (
        <section className="mb-[18px]">
          <SectionHeader
            title="대화형"
            count={closed.has('interactive') ? interactive.length : undefined}
            closed={closed.has('interactive')}
            onToggle={() => toggleLocal('interactive')}
          />
          {!closed.has('interactive') &&
            interactive.map((s) => (
              <div
                key={s.sessionId}
                className="flex items-center gap-2.5 rounded-md px-1.5 py-[7px] hover:bg-hover"
                title={`터미널에서 연 세션입니다. 그 터미널을 닫아야 꺼집니다.\n${s.cwd}`}
              >
                <span className="min-w-0 flex-1 truncate text-gray-100">{s.name}</span>
                <ContextMeter tokens={s.tokens} compactions={s.compactions} />
                <MonitorIcon state="terminal" />
                <span className="w-[78px] shrink-0 text-right">
                  <TerminalBadge />
                </span>
                <span className="w-6 shrink-0" />
              </div>
            ))}
        </section>
      )}

      {(view?.deleted.length ?? 0) > 0 && (
        <section className="mb-[18px]">
          <SectionHeader
            title="삭제한 세션"
            closed={closed.has('deleted')}
            onToggle={() => toggleLocal('deleted')}
            note={`${view!.deleted.length}개 · 30일 동안 복원할 수 있습니다`}
          />
          {!closed.has('deleted') &&
            view!.deleted.map((d) => (
              <DeletedLine key={d.id} item={d} onRestore={() => run(() => postRestore(d.id))} />
            ))}
        </section>
      )}

      {dialog?.kind === 'new' && (
        <NewSessionModal groups={groups} presetGroup={dialog.group} onClose={() => setDialog(null)} onCreated={refresh} />
      )}
      {dialog?.kind === 'addGroup' && (
        <NameModal
          title="새 그룹"
          initial=""
          onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            const result = await addGroup(name)
            if (result.ok) await refresh()
            return result
          }}
        />
      )}
      {dialog?.kind === 'renameSession' && (
        <NameModal
          title="세션 이름 바꾸기"
          initial={dialog.row.name}
          note={dialog.row.state === 'on' ? '켜진 세션이라 해제한 뒤 이름을 바꾸고 다시 연결합니다.' : undefined}
          button={dialog.row.state === 'on' ? '해제 후 바꾸기' : '저장'}
          onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            const row = dialog.row
            let result = await postRename(row.id, name)
            if (result.confirm && window.confirm(result.confirm)) result = await postRename(row.id, name, true)
            if (result.confirm) return { error: '취소했습니다.' }
            if (!result.error && row.state === 'on') setPending((p) => ({ ...p, [row.id]: 'stopping' }))
            await refresh()
            return result.error ? result : { ok: true }
          }}
        />
      )}
      {dialog?.kind === 'renameGroup' && (
        <NameModal
          title="그룹 이름 바꾸기"
          initial={dialog.name}
          onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            const result = await patchGroup(dialog.name, { name })
            if (result.ok) await refresh()
            return result
          }}
        />
      )}
    </Column>
  )
}

/**
 * 대시보드가 기대는 Claude Code 동작(목록 모양 · 이어 열기 규칙 · 대화 기록 형식)은 공식 계약이 아니라
 * 버전마다 바뀔 수 있다. 지금 버전이 마지막으로 호환 시험을 통과한 버전과 다르면 알린다.
 */
function CompatNotice({ status }: { status: CompatStatus | null }) {
  if (!status?.version || status.version === status.passedVersion) return null
  const failedNow = status.lastRun?.version === status.version && !status.lastRun.passed
  // 작게 — 세션 목록을 보는 데 방해되지 않게. 버전은 마우스를 올리면
  const versions = `지금 ${status.version}` + (status.passedVersion ? ` · 마지막으로 통과한 버전 ${status.passedVersion}` : '')
  const box = 'mb-3 rounded-md px-2.5 py-1.5 text-[11px] leading-snug'
  const rerun = (
    <>
      다시 시험: 대시보드 폴더의 <Code>check-claude</Code> (.bat · .sh)
    </>
  )

  // 시험하는 중 — 자동(버전이 바뀜)이든 손으로든. 끝나면 통과는 사라지고 실패는 아래처럼
  if (status.running || (status.auto && !failedNow && !status.autoError)) {
    return (
      <p
        title={status.unfinished ? `${versions}\n${status.unfinished}` : versions}
        className={`${box} flex items-center gap-2 bg-btn text-gray-300`}
      >
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent" />
        {status.unfinished && !status.running
          ? '시험을 마치지 못해 잠시 뒤 다시 합니다'
          : '새 Claude Code 버전을 시험하는 중…'}
      </p>
    )
  }
  if (failedNow) {
    const failures = status.failures ?? []
    return (
      <div title={versions} className={`${box} bg-[#3a2621] text-[#f0b8a4]`}>
        <p className="font-semibold text-[#f6cbb9]">Claude Code 호환 시험에서 실패한 항목이 있습니다</p>
        <ul className="mt-0.5">
          {failures.map((f) => (
            <li key={f.num}>
              {f.num}. {f.title}
              {f.reason && <span className="text-[#d9a08c]"> — {f.reason}</span>}
            </li>
          ))}
        </ul>
        <p className="mt-0.5 text-[#d9a08c]">
          결과: <Code>~/.devdash/compat.json</Code> · {rerun}
        </p>
      </div>
    )
  }
  if (status.autoError) {
    return (
      <div title={versions} className={`${box} bg-[#3a2621] text-[#f0b8a4]`}>
        <p className="font-semibold text-[#f6cbb9]">새 Claude Code 버전을 자동으로 시험하지 못했습니다</p>
        <p className="whitespace-pre-line">{status.autoError}</p>
        <p className="text-[#d9a08c]">{rerun}</p>
      </div>
    )
  }
  if (status.unfinished) {
    return (
      <div title={versions} className={`${box} bg-[#3a2621] text-[#f0b8a4]`}>
        <p className="font-semibold text-[#f6cbb9]">Claude Code 호환 시험을 마치지 못했습니다</p>
        <p>{status.unfinished}</p>
        <p className="text-[#d9a08c]">{rerun}</p>
      </div>
    )
  }
  // 자동 시험을 끈 경우 — 안내만 (두 줄)
  return (
    <div title={versions} className={`${box} bg-[#3a2621] text-[#f0b8a4]`}>
      <p className="font-semibold text-[#f6cbb9]">시험하지 않은 Claude Code 버전입니다</p>
      <p>
        대시보드 폴더의 <Code>check-claude</Code> 실행 (.bat · .sh, 몇 분 걸림)
      </p>
    </div>
  )
}

function Code({ children }: { children: ReactNode }) {
  return <code className="rounded bg-black/25 px-1 font-mono text-[10.5px] text-[#f6cbb9]">{children}</code>
}

function SectionHeader({
  title,
  closed,
  count,
  note,
  onToggle,
  children,
}: {
  title: string
  closed: boolean
  /** 접혀 있을 때 안의 세션 수 */
  count?: number
  note?: string
  onToggle: () => void
  /** 오른쪽 버튼들 ([+] · ⋯). 늘 보인다 — 마우스를 올려야 보이면 있는 줄 모른다 */
  children?: ReactNode
}) {
  return (
    <div className="flex items-center gap-1.5 px-1.5 py-1">
      <button
        type="button"
        onClick={onToggle}
        className="flex cursor-pointer items-center gap-1.5 text-xs tracking-wide text-gray-400 hover:text-gray-100"
      >
        {title}
        <span className={`text-[9px] transition-transform ${closed ? '-rotate-90' : ''}`}>▼</span>
        {count != null && <span className="text-gray-600">{count}</span>}
      </button>
      {note && <span className="text-[11px] text-gray-600">{note}</span>}
      <span className="ml-auto flex items-center gap-1">
        {children}
      </span>
    </div>
  )
}

function IconButton({ title, onClick, children }: { title: string; onClick: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      title={title}
      onClick={onClick}
      className="h-6 w-6 cursor-pointer rounded-[5px] text-sm leading-none text-gray-400 hover:bg-btn hover:text-gray-100"
    >
      {children}
    </button>
  )
}

/** 메뉴와 ⋯ 사이 · 화면 끝과의 여백 (px) */
const MENU_GAP = 4
const MENU_EDGE = 8

/**
 * ⋯ 메뉴. ⋯ 오른쪽 옆으로 펼친다 (메뉴 위쪽 = ⋯ 위쪽). 화면 오른쪽 끝에 닿으면 ⋯ 왼쪽으로.
 *
 * ⋯ 가 줄 맨 오른쪽이라 세션 칸 안에는 펼칠 자리가 없다 — 칸에 잘리지 않게 화면 기준(fixed)으로 그린다.
 * 그래서 스크롤 · 창 크기가 바뀌면 ⋯ 와 어긋나므로 닫는다. 바깥 누르기 처리는 칸이 맡는다 (열린 메뉴 하나만).
 */
function Menu({
  open,
  onOpen,
  onClose,
  items,
}: {
  open: boolean
  onOpen: () => void
  onClose: () => void
  items: { label: string; danger?: boolean; onClick: () => void }[]
}) {
  const anchor = useRef<HTMLSpanElement>(null)
  const panel = useRef<HTMLSpanElement>(null)

  // 그리기 전에 자리를 잡는다 — 메뉴 너비 · 높이를 알아야 오른쪽 · 아래 끝에 닿는지 안다
  useLayoutEffect(() => {
    const box = anchor.current?.getBoundingClientRect()
    const menu = panel.current
    if (!open || !box || !menu) return
    let left = box.right + MENU_GAP
    if (left + menu.offsetWidth > window.innerWidth - MENU_EDGE) {
      left = Math.max(MENU_EDGE, box.left - MENU_GAP - menu.offsetWidth)
    }
    const top = Math.max(MENU_EDGE, Math.min(box.top, window.innerHeight - MENU_EDGE - menu.offsetHeight))
    menu.style.left = `${left}px`
    menu.style.top = `${top}px`
    menu.style.visibility = 'visible'
  }, [open])

  useEffect(() => {
    if (!open) return
    window.addEventListener('scroll', onClose, true)
    window.addEventListener('resize', onClose)
    return () => {
      window.removeEventListener('scroll', onClose, true)
      window.removeEventListener('resize', onClose)
    }
  }, [open, onClose])

  return (
    <span ref={anchor} className="inline-block">
      <IconButton title="메뉴" onClick={onOpen}>
        ⋯
      </IconButton>
      {open && (
        <span
          ref={panel}
          // 자리를 잡기 전 첫 그림에는 보이지 않게 둔다
          style={{ visibility: 'hidden', left: 0, top: 0 }}
          className="fixed z-20 flex min-w-24 flex-col rounded-md border border-edge bg-panel py-1 shadow-lg"
        >
          {items.map((item) => (
            <button
              key={item.label}
              type="button"
              onClick={item.onClick}
              className={`cursor-pointer px-3 py-1.5 text-center text-xs hover:bg-hover ${
                item.danger ? 'text-[#f0b8a4]' : 'text-gray-100'
              }`}
            >
              {item.label}
            </button>
          ))}
        </span>
      )}
    </span>
  )
}

const ACTION: Partial<Record<SessionState, { label: string; action?: SessionAction }>> = {
  on: { label: '해제', action: 'stop' },
  off: { label: '연결', action: 'start' },
  starting: { label: '연결 중…' },
  stopping: { label: '해제 중…' },
  deleting: { label: '삭제 중…' },
}

function SessionLine({
  row,
  state,
  dropBefore,
  dragging,
  duplicate,
  onDragStart,
  onDragEnd,
  onDragOver,
  onAct,
  menu,
}: {
  row: SessionRow
  state: SessionState
  /** 이 줄 위에 놓을 자리 표시 */
  dropBefore: boolean
  dragging: boolean
  /** 같은 이름의 세션이 또 있다 */
  duplicate: boolean
  onDragStart: () => void
  onDragEnd: () => void
  onDragOver: (e: DragEvent) => void
  onAct: (row: SessionRow, action: SessionAction) => void
  menu: ReactNode
}) {
  const action = ACTION[state]
  const { terminal } = useAbilities() // 윈도우가 아니면 터미널 창 열기(>_)를 숨긴다
  // 포그라운드: 꺼졌으면 터미널 창에서 이어 열고, 켜졌으면 붙는다
  const fgTitle =
    state === 'on'
      ? '터미널 창에서 이 세션에 붙습니다 (창을 닫아도 세션은 백그라운드에서 계속 돕니다)'
      : '터미널 창에서 이 세션을 엽니다 (창을 닫으면 세션도 꺼집니다)'

  return (
    <>
      {dropBefore && <div className="mx-1.5 h-0.5 rounded bg-accent" />}
      <div
        draggable={state !== 'deleting'}
        onDragStart={(e) => {
          e.dataTransfer.effectAllowed = 'move'
          e.dataTransfer.setData('text/plain', row.id)
          onDragStart()
        }}
        onDragEnd={onDragEnd}
        onDragOver={onDragOver}
        className={`flex cursor-grab items-center gap-2.5 rounded-md px-1.5 py-[7px] hover:bg-hover ${
          dragging ? 'opacity-40' : ''
        }`}
      >
        <span
          title={
            row.lostName
              ? `Claude 목록에서 이름을 잃은 세션입니다 (대화 기록에 남은 이름을 보입니다).\n` +
                `앱에서 이 세션을 열어 /rename 하면 되돌아옵니다.\n${row.cwd}`
              : row.cwd
          }
          className={`min-w-0 flex-1 truncate ${state === 'off' ? 'text-gray-400' : 'text-gray-100'} ${
            row.named && !row.lostName ? '' : 'italic'
          }`}
        >
          {row.name}
          {/* 같은 이름이 여럿이면 목록 번호로 가른다 (이름 없는 세션은 이미 번호가 붙어 있다) */}
          {duplicate && row.named && <span className="ml-1.5 text-[11px] text-gray-600">{row.id.slice(0, 8)}</span>}
        </span>
        <ContextMeter tokens={row.tokens} compactions={row.compactions} />
        {/* 다른 상태엔 자리만 비워 둬서 아이콘 · 버튼 열이 흐트러지지 않게 한다 */}
        <span className="w-[30px] shrink-0 text-right">
          {terminal && (state === 'on' || state === 'off') && (
            <button
              type="button"
              title={fgTitle}
              onClick={() => onAct(row, 'foreground')}
              className="w-7 cursor-pointer rounded-[5px] border border-edge bg-btn py-0.5 font-mono text-[11px] font-semibold text-gray-400 hover:border-accent hover:text-accent"
            >
              &gt;_
            </button>
          )}
        </span>
        <MonitorIcon state={state} />
        <span className="w-[78px] shrink-0 text-right">
          {action && (
            <button
              type="button"
              disabled={!action.action}
              onClick={() => action.action && onAct(row, action.action)}
              className={`${BUTTON} ${state === 'on' ? 'hover:border-danger' : ''}`}
            >
              {action.label}
            </button>
          )}
        </span>
        <span className="w-6 shrink-0">{state !== 'deleting' && menu}</span>
      </div>
    </>
  )
}

function DeletedLine({ item, onRestore }: { item: DeletedSession; onRestore: () => void }) {
  const now = useNow()
  const days = Math.floor((now / 1000 - item.deletedAt) / 86400)
  const when = days < 1 ? '오늘' : `${days}일 전`
  return (
    <div className="flex items-center gap-2.5 rounded-md px-1.5 py-[7px] hover:bg-hover" title={item.cwd}>
      <span className="min-w-0 flex-1 truncate text-gray-500">{item.name}</span>
      <span className="shrink-0 text-[11px] text-gray-600">
        {item.group ? `${item.group} · ` : ''}
        {when} 삭제
      </span>
      <span className="w-[78px] shrink-0 text-right">
        <button
          type="button"
          className={BUTTON}
          disabled={!item.restorable || item.restoring}
          title={item.restorable ? '마지막 대화로 다시 띄우고 그룹을 되돌립니다' : '대화가 정리돼 복원할 수 없습니다'}
          onClick={onRestore}
        >
          {item.restoring ? '복원 중…' : '복원'}
        </button>
      </span>
      <span className="w-6 shrink-0" />
    </div>
  )
}

/** 누를 수 없는 표시라 버튼과 다르게 — 배경 없음 · 점선 · 파란 글자 */
function TerminalBadge() {
  return (
    <span className="inline-block min-w-16 select-none rounded-[5px] border border-dashed border-accent px-2.5 py-[3px] text-center text-xs text-accent">
      터미널
    </span>
  )
}

/** 연결됨: 밝은 모니터 + 초록 점 · 꺼짐: 흐린 회색 · 바뀌는 중: 깜빡임 · 터미널: 화면에 >_ */
function MonitorIcon({ state }: { state: SessionState }) {
  const color = {
    on: 'text-gray-100',
    terminal: 'text-gray-100',
    off: 'text-gray-600',
    starting: 'animate-pulse text-gray-400',
    stopping: 'animate-pulse text-gray-400',
    deleting: 'animate-pulse text-gray-600',
  }[state]
  return (
    <span className={`relative h-[18px] w-[22px] shrink-0 ${color}`}>
      <svg viewBox="0 0 22 18" fill="none" stroke="currentColor" strokeWidth="1.5" className="block h-[18px] w-[22px]">
        <rect x="1.5" y="1.5" width="19" height="11.5" rx="1.5" />
        <path d="M8 16.5h6M11 13v3.5" />
        {state === 'terminal' && <path d="M6 5.5l2 1.75L6 9M10 9h3" strokeWidth="1.3" />}
      </svg>
      {state === 'on' && (
        <span className="absolute right-[-2px] bottom-px h-[7px] w-[7px] rounded-full border-[1.5px] border-ground bg-on" />
      )}
    </span>
  )
}
