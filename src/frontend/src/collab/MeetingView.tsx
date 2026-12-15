import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import { collabAct, fetchMeeting, manageMeeting, patchMeeting } from '../api/client'
import { ContextMeter } from '../components/ContextMeter'
import { Thumbs } from './Attachments'
import { useImageAttach } from './useImageAttach'
import { BUTTON, INPUT, WARNING, reasonOf } from '../components/styles'
import { useTabActive } from '../hooks/useTabActive'
import { MarkdownView } from '../projects/MarkdownView'
import type { CollabContext, CollabEntry, CollabManage, CollabRole, CollabView } from '../types'

/** 누가 일하는 동안은 자주, 쉴 때는 드물게 다시 읽는다 */
const BUSY_MS = 2000
/**
 * 화면 밖의 대화 항목은 배치 · 그리기를 건너뛴다. 기록이 긴 회의(항목 100여 개)에서 글자 하나 칠 때마다
 * 세 칸 전체를 다시 배치 · 그려 한 글자에 0.2초씩 걸렸다. 높이는 한 번 그린 값을 기억한다 (auto).
 */
const OFFSCREEN = '[content-visibility:auto] [contain-intrinsic-size:auto_240px]'
const IDLE_MS = 6000
const NO_FILES: string[] = []
const NO_OPEN = () => {}
const CODEX_MODELS = [
  { id: 'gpt-6.2-sol', label: 'Sol' },
  { id: 'gpt-6.2-astra', label: 'Astra' },
]

/** 시각 "14:05" */
const clock = (iso: string) => iso.slice(11, 16)

/**
 * 회의 하나: 왼쪽 Claude Fable 의견 · 가운데 컨트롤러와의 대화(코더 진행 포함) · 오른쪽 Codex 의견.
 * 칸마다 따로 스크롤하고, 새 답이 오면 맨 아래였던 칸만 따라 내려간다. 좁은 창에서는 가운데가 위로 온다.
 */
export function MeetingView({ meetingId, onChanged }: { meetingId: string; onChanged: () => void }) {
  const [view, setView] = useState<CollabView | null>(null)
  const [error, setError] = useState<string | null>(null)
  const last = useRef('')

  const load = useCallback(() => {
    fetchMeeting(meetingId)
      .then((v) => {
        setError(null)
        const text = JSON.stringify(v)
        if (text === last.current) return
        last.current = text
        setView(v)
      })
      .catch((e) => setError(reasonOf(e)))
  }, [meetingId])

  const active = useTabActive()
  const busy = view?.busy ?? []
  const every = busy.length ? BUSY_MS : IDLE_MS
  useEffect(() => {
    if (!active) return
    const first = window.setTimeout(load, 0)
    const timer = window.setInterval(() => !document.hidden && load(), every)
    return () => {
      window.clearTimeout(first)
      window.clearInterval(timer)
    }
  }, [active, load, every])

  /** 버튼 하나 — 응답(회의 전체)으로 바로 다시 그린다. 실패는 위에 띄운다 */
  const act = useCallback(
    async (request: Promise<CollabView & { error?: string }>) => {
      const r = await request.catch((e) => ({ error: reasonOf(e) }) as CollabView & { error?: string })
      if (r.error) {
        setError(r.error)
        return false
      }
      setError(null)
      last.current = JSON.stringify(r)
      setView(r)
      onChanged()
      return true
    },
    [onChanged],
  )

  const log = useMemo(() => view?.log ?? [], [view])
  const questions = useMemo(() => new Map(log.filter((e) => e.kind === 'opinion_request').map((e) => [e.id, e])), [log])
  const main = log.filter((e) => ['user', 'system', 'controller', 'coder'].includes(e.role) && e.kind !== 'opinion_request')
  const side = (role: CollabRole) => log.filter((e) => e.role === role)

  if (!view) {
    return <p className="m-6 text-sm text-gray-500">{error ?? '불러오는 중…'}</p>
  }
  const m = view.meeting

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {error && <p className={`mx-4 mt-3 shrink-0 ${WARNING}`}>{error}</p>}
      <div className="grid min-h-0 flex-1 grid-cols-1 overflow-auto min-[1100px]:grid-cols-[minmax(0,1fr)_minmax(0,1.35fr)_minmax(0,1fr)] min-[1100px]:overflow-hidden">
        <Pane
          className="max-[1099px]:order-2 max-[1099px]:h-[70vh]"
          title="Claude Fable"
          note="의견 · 읽기만"
          working={busy.includes('fable')}
          context={view.context.fable}
        >
          <Opinions entries={side('fable')} questions={questions} />
        </Pane>

        <Pane
          className="border-divider max-[1099px]:order-1 max-[1099px]:h-[85vh] min-[1100px]:border-x"
          title="컨트롤러"
          note="Claude Opus"
          working={busy.includes('controller')}
          context={view.context.controller}
          extra={
            busy.length > 0 && (
              <button type="button" className={BUTTON} onClick={() => act(collabAct(meetingId, 'stop'))}>
                멈추기
              </button>
            )
          }
          footer={
            <>
              {m.job && <CoderCard view={view} onAct={act} />}
              {m.closed ? (
                <div className="flex items-center justify-between gap-2 text-sm text-gray-500">
                  <span>끝난 회의입니다{m.task ? ` (T-${m.task.number} 완료)` : ''}.</span>
                  <button type="button" className={BUTTON} onClick={() => act(collabAct(meetingId, 'reopen'))}>
                    다시 열기
                  </button>
                </div>
              ) : (
                <Composer
                  meetingId={meetingId}
                  disabled={busy.includes('controller')}
                  onSend={(text, images) => act(collabAct(meetingId, 'chat', text, images))}
                />
              )}
            </>
          }
        >
          <Conversation
            entries={main}
            log={log}
            busy={busy}
            meetingId={meetingId}
            access={m.coderAccess ?? 'branch'}
            onAct={act}
          />
        </Pane>

        <Pane
          className="max-[1099px]:order-3 max-[1099px]:h-[70vh]"
          title="Codex"
          note="의견 · 읽기만"
          working={busy.includes('codex')}
          context={view.context.codex}
          extra={
            <select
              title="Codex 모델 — Astra 는 더 뛰어나지만 사용량이 약 3배"
              value={m.codexModel}
              disabled={busy.includes('codex')}
              onChange={(e) => act(patchMeeting(meetingId, { codexModel: e.target.value }))}
              className="cursor-pointer rounded-[5px] border border-edge bg-btn px-1.5 py-[2px] text-xs text-gray-200"
            >
              {CODEX_MODELS.map((x) => (
                <option key={x.id} value={x.id}>
                  {x.label}
                </option>
              ))}
            </select>
          }
        >
          <Opinions entries={side('codex')} questions={questions} />
        </Pane>
      </div>
    </div>
  )
}

/** 칸 하나: 머리줄 · 따로 스크롤하는 몸통 · (가운데만) 아래 입력 */
function Pane({
  title,
  note,
  working,
  context,
  extra,
  footer,
  className = '',
  children,
}: {
  title: string
  note: string
  working: boolean
  /** 이 역할의 컨텍스트 (대화가 없으면 null) */
  context?: CollabContext | null
  extra?: ReactNode
  footer?: ReactNode
  className?: string
  children: ReactNode
}) {
  const box = useRef<HTMLDivElement>(null)
  const atBottom = useRef(true)
  // 새 글이 붙으면, 맨 아래에 있던 칸만 따라 내려간다 (위를 읽던 사람을 끌어내리지 않게)
  useLayoutEffect(() => {
    const el = box.current
    if (el && atBottom.current) el.scrollTop = el.scrollHeight
  })
  return (
    <section className={`flex min-h-0 min-w-0 flex-col max-[1099px]:border-t max-[1099px]:border-divider ${className}`}>
      <header className="flex h-10 shrink-0 items-center gap-2 border-b border-edge px-4">
        <span className="text-sm font-semibold text-gray-100">{title}</span>
        <span className="text-xs text-gray-500">{note}</span>
        {working && (
          <span className="flex items-center gap-1.5 text-xs text-accent">
            <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent" />
            일하는 중
          </span>
        )}
        <span className="flex-1" />
        <Meter context={context} />
        {extra}
      </header>
      <div
        ref={box}
        onScroll={(e) => {
          const el = e.currentTarget
          atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
        }}
        // 크기는 바깥(칸)이 정한다: 입력창에서 글자를 칠 때 이 안의 긴 대화를 다시 배치하지 않게 가둔다
        className="min-h-0 flex-1 overflow-auto px-5 py-4 [contain:strict]"
      >
        {children}
      </div>
      {footer && <div className="shrink-0 border-t border-edge px-4 py-3 [contain:layout_paint]">{footer}</div>}
    </section>
  )
}

function Opinions({ entries, questions }: { entries: CollabEntry[]; questions: Map<string, CollabEntry> }) {
  if (entries.length === 0) return null
  return (
    <>
      {entries.map((e, i) => (
        <article key={e.id} className={`py-5 ${OFFSCREEN} ${i > 0 ? 'border-t border-edge' : 'pt-0'}`}>
          {e.request && questions.get(e.request) && (
            <p className="mb-2 line-clamp-3 text-xs text-gray-500" title={questions.get(e.request)!.text}>
              질문 · {questions.get(e.request)!.text}
            </p>
          )}
          <p className="mb-1.5 text-xs text-gray-500">
            {clock(e.at)}
            {e.model && ` · ${e.model}`}
          </p>
          {e.kind === 'error' ? (
            <p className={WARNING}>{e.text}</p>
          ) : (
            <MarkdownView text={e.text} path="" mdFiles={NO_FILES} onOpen={NO_OPEN} compact />
          )}
        </article>
      ))}
    </>
  )
}

const WHO: Record<string, string> = { user: '나', controller: '컨트롤러', coder: '코더', system: '' }

/** 가운데: 나 ↔ 컨트롤러 대화, 보낸 질문 · 작업 지시, 코더 보고, 가지 알림. 질문안 · 작업 지시 카드는 고쳐서 보낸다 */
function Conversation({
  entries,
  log,
  busy,
  meetingId,
  access,
  onAct,
}: {
  entries: CollabEntry[]
  log: CollabEntry[]
  busy: CollabRole[]
  meetingId: string
  access: 'branch' | 'project'
  onAct: (r: Promise<CollabView & { error?: string }>) => Promise<boolean>
}) {
  if (entries.length === 0) return null
  // 질문안 · 작업 지시를 이미 보냈나: 그 답 뒤에 사람이 보낸 요청이 있으면
  // 카드에 이어 붙일 이미지: 같은 종류의 요청을 마지막으로 보낸 뒤로 내가 붙인 이미지들
  const imagesBefore = (entry: CollabEntry, kind: string) => {
    const at = log.indexOf(entry)
    let from = 0
    for (let i = at - 1; i >= 0; i--) {
      if (log[i].role === 'user' && log[i].kind === kind) {
        from = i + 1
        break
      }
    }
    return log.slice(from, at).flatMap((x) => (x.role === 'user' && x.kind === 'chat' ? (x.images ?? []) : []))
  }
  const sentAfter = (entry: CollabEntry, kind: string) => {
    const at = log.indexOf(entry)
    return log.slice(at + 1).some((e) => e.role === 'user' && e.kind === kind)
  }
  return (
    <>
      {entries.map((e) => {
        if (e.role === 'system') {
          return (
            <p key={e.id} className="my-3 text-center text-xs text-gray-500">
              {clock(e.at)} · {e.text}
            </p>
          )
        }
        const mine = e.role === 'user'
        const label =
          e.kind === 'code_request' ? '작업 지시를 보냄' : e.kind === 'summary' ? '의견 정리' : e.kind === 'review' ? '코더 결과 검토' : e.kind === 'report' ? '보고' : ''
        return (
          <article key={e.id} className={`mb-5 ${OFFSCREEN}`}>
            <p className="mb-1.5 text-xs text-gray-500">
              <span className={mine ? 'text-accent' : e.role === 'coder' ? 'text-violet-300' : 'text-on'}>{WHO[e.role]}</span>
              {label && ` · ${label}`} · {clock(e.at)}
            </p>
            <div
              className={`rounded-md border-l-2 px-4 py-3 ${
                e.kind === 'error'
                  ? 'border-danger bg-[#3a2621]'
                  : mine
                    ? 'border-accent bg-[#252c36]'
                    : e.role === 'coder'
                      ? 'border-violet-400 bg-[#2b2838]'
                      : 'border-on bg-[#262f29]'
              }`}
            >
              {e.kind === 'error' ? (
                <p className="text-sm text-[#f0b8a4]">{e.text}</p>
              ) : mine ? (
                <>
                  <Thumbs meetingId={meetingId} names={e.images ?? []} />
                  {e.text && <p className="text-[15px] whitespace-pre-wrap text-gray-100">{e.text}</p>}
                </>
              ) : (
                <MarkdownView text={e.text || '(글 없음)'} path="" mdFiles={NO_FILES} onOpen={NO_OPEN} compact />
              )}
            </div>
            {e.actions?.opinion && (
              <Proposal
                title="질문안 — 두 모델에게 보낼 질문"
                button="의견 받기"
                initial={e.actions.opinion}
                sent={sentAfter(e, 'opinion_request')}
                meetingId={meetingId}
                images={imagesBefore(e, 'opinion_request')}
                disabled={busy.includes('fable') || busy.includes('codex')}
                onSend={(text, images) => onAct(collabAct(meetingId, 'opinions', text, images))}
              />
            )}
            {e.actions?.manage && (
              <ManageCard
                items={e.actions.manage}
                busy={busy}
                onRun={(x) => onAct(manageMeeting(meetingId, x.action, x.role))}
              />
            )}
            {e.actions?.code && (
              <Proposal
                title="작업 지시"
                button="코딩 맡기기"
                initial={e.actions.code}
                sent={sentAfter(e, 'code_request')}
                meetingId={meetingId}
                images={imagesBefore(e, 'code_request')}
                disabled={busy.includes('coder')}
                onSend={(text, images) => onAct(collabAct(meetingId, 'code', text, images))}
                extra={
                  <select
                    title="프로젝트 폴더에 쓴 변경은 가지에 들어가지 않아 합치기 · 버리기로 되돌릴 수 없습니다"
                    value={access}
                    disabled={busy.includes('coder')}
                    onChange={(ev) => onAct(patchMeeting(meetingId, { coderAccess: ev.target.value }))}
                    className="cursor-pointer rounded-[5px] border border-edge bg-btn px-1.5 py-[3px] text-xs text-gray-200"
                  >
                    <option value="branch">코더 권한: 가지 안에서만</option>
                    <option value="project">코더 권한: 프로젝트 폴더까지</option>
                  </select>
                }
              />
            )}
          </article>
        )
      })}
      {busy.includes('controller') && <Generating />}
    </>
  )
}

/** 컨트롤러가 답하는 동안 답이 올 자리에 둔다. 머리줄의 작은 표시만으로는 진행 중인지 알기 어려웠다 */
function Generating() {
  return (
    <article className="mb-5" aria-live="polite">
      <p className="mb-1.5 text-xs text-on">{WHO.controller}</p>
      <div className="flex items-center gap-2 rounded-md border-l-2 border-on bg-[#262f29] px-4 py-3 text-sm text-gray-300">
        답변 생성 중입니다
        <span className="flex gap-1" aria-hidden>
          {[0, 200, 400].map((delay) => (
            <span
              key={delay}
              className="h-1.5 w-1.5 rounded-full bg-on motion-safe:animate-pulse"
              style={{ animationDelay: `${delay}ms` }}
            />
          ))}
        </span>
      </div>
    </article>
  )
}

/** 컨트롤러의 제안(질문안 · 작업 지시). 고쳐서 보낸다. 보낸 뒤에는 접어 둔다 */
function Proposal({
  title,
  button,
  initial,
  sent,
  disabled,
  onSend,
  extra,
  meetingId,
  images,
}: {
  title: string
  button: string
  initial: string
  sent: boolean
  disabled: boolean
  onSend: (text: string, images: string[]) => Promise<boolean>
  meetingId: string
  /** 이어 붙일 이미지 (뺄 수 있다) */
  images: string[]
  /** 보내기 버튼 왼쪽에 둘 것 (작업 지시: 코더 권한) */
  extra?: ReactNode
}) {
  const [text, setText] = useState(initial)
  const [sending, setSending] = useState(false)
  const [removed, setRemoved] = useState<string[]>([])
  const kept = images.filter((n) => !removed.includes(n))
  if (sent) {
    return (
      <details className="mt-2 rounded-md border border-edge px-3 py-2 text-xs text-gray-500">
        <summary className="cursor-pointer">{title} · 보냄</summary>
        <p className="mt-2 whitespace-pre-wrap text-gray-400">{initial}</p>
      </details>
    )
  }
  return (
    <div className="mt-2 rounded-md border border-accent/50 bg-[#1f242b] px-3 py-2.5">
      <p className="mb-1.5 text-xs text-gray-400">{title}</p>
      <Thumbs meetingId={meetingId} names={kept} onRemove={(n) => setRemoved((x) => [...x, n])} />
      <textarea
        className={`${INPUT} max-h-[60vh] min-h-40 resize-y field-sizing-content text-[14px] leading-relaxed`}
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <div className="mt-2 flex items-center justify-end gap-2">
        {extra}
        <button
          type="button"
          className={`${BUTTON} border-accent`}
          disabled={disabled || sending || !text.trim()}
          onClick={async () => {
            setSending(true)
            await onSend(text, kept)
            setSending(false)
          }}
        >
          {button}
        </button>
      </div>
    </div>
  )
}

/** 코더의 가지 — 일하는 중 · 끝나면 [합치기] [버리기] */
function CoderCard({
  view,
  onAct,
}: {
  view: CollabView
  onAct: (r: Promise<CollabView & { error?: string }>) => Promise<boolean>
}) {
  const job = view.meeting.job!
  const working = view.busy.includes('coder')
  const reviewing = view.busy.includes('controller')
  return (
    <div className="mb-3 flex flex-wrap items-center gap-2 rounded-md border border-violet-400/50 bg-[#2b2838] px-3 py-2 text-xs">
      <span className="text-violet-300">코더의 가지</span>
      <code className="text-gray-200">{job.branch}</code>
      <Meter context={view.context.coder} />
      <span className="text-gray-500">{working ? '· 고치는 중…' : reviewing ? '· 검토 중…' : '· 검토가 끝나면 합치거나 버리세요'}</span>
      <span className="flex-1" />
      <button
        type="button"
        className={BUTTON}
        disabled={working}
        onClick={() => window.confirm('코더의 가지와 고친 것을 버릴까요?') && onAct(collabAct(view.meeting.id, 'discard'))}
      >
        버리기
      </button>
      <button
        type="button"
        className={`${BUTTON} border-accent`}
        disabled={working}
        onClick={() =>
          window.confirm(`${job.branch} 를 프로젝트의 지금 가지에 합칠까요?`) && onAct(collabAct(view.meeting.id, 'merge'))
        }
      >
        합치기
      </button>
    </div>
  )
}

/** 컨트롤러에게 보내는 입력. Enter 로 보내고 Shift+Enter 로 줄을 바꾼다 */
function Composer({
  meetingId,
  disabled,
  onSend,
}: {
  meetingId: string
  disabled: boolean
  onSend: (text: string, images: string[]) => Promise<boolean>
}) {
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)
  const attach = useImageAttach(meetingId)
  const empty = !text.trim() && attach.names.length === 0
  async function send() {
    if (empty || attach.uploading || disabled || sending) return
    setSending(true)
    const ok = await onSend(text, attach.names)
    setSending(false)
    if (ok) {
      setText('')
      attach.clear()
    }
  }
  return (
    <div onDragOver={(e) => e.preventDefault()} onDrop={attach.drop}>
      <Thumbs meetingId={meetingId} names={attach.names} onRemove={attach.remove} />
      {(attach.uploading || attach.error) && (
        <p className={`mb-1.5 text-xs ${attach.error ? 'text-danger' : 'text-gray-500'}`}>
          {attach.error ?? '이미지를 올리는 중…'}
        </p>
      )}
      <div className="flex items-end gap-2">
        <textarea
          className={`${INPUT} max-h-48 min-h-[60px] resize-y text-[14px] leading-relaxed`}
          placeholder={
            disabled ? '컨트롤러가 답하는 중…' : '컨트롤러에게 (Enter 보내기 · Shift+Enter 줄 바꿈 · 이미지 붙여넣기)'
          }
          value={text}
          onChange={(e) => setText(e.target.value)}
          onPaste={attach.paste}
          onKeyDown={(e) => {
            // 한글 조합 중의 Enter 는 글자를 끝내는 것이라 보내지 않는다
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault()
              send()
            }
          }}
        />
        <button
          type="button"
          className={`${BUTTON} border-accent`}
          disabled={disabled || sending || empty || attach.uploading}
          onClick={send}
        >
          보내기
        </button>
      </div>
    </div>
  )
}

const ROLE_NAME: Record<CollabRole, string> = {
  controller: '컨트롤러',
  fable: 'Claude Fable',
  codex: 'Codex',
  coder: '코더',
}

/** 머리줄의 컨텍스트: 세션 칸과 같은 게이지. Codex 는 압축 횟수를 몰라 %만 */
function Meter({ context }: { context?: CollabContext | null }) {
  if (!context || context.tokens == null) return null
  if (context.compactions == null) {
    const percent = Math.min(100, Math.round((context.tokens / 1_000_000) * 100))
    const color = percent >= 90 ? 'text-[#f06368]' : percent >= 80 ? 'text-[#e3b75f]' : 'text-gray-500'
    return (
      <span title={`컨텍스트 ${context.tokens.toLocaleString()} / 1,000,000 토큰`} className={`shrink-0 text-xs tabular-nums ${color}`}>
        {percent}%
      </span>
    )
  }
  return <ContextMeter tokens={context.tokens} compactions={context.compactions} />
}

/** 컨트롤러가 낸 관리 제안: 역할마다 새로 시작 · 압축. 하나씩 [실행] */
function ManageCard({
  items,
  busy,
  onRun,
}: {
  items: CollabManage[]
  busy: CollabRole[]
  onRun: (item: CollabManage) => Promise<boolean>
}) {
  const [done, setDone] = useState<Set<number>>(new Set())
  return (
    <div className="mt-2 rounded-md border border-edge bg-[#1f242b] px-3 py-2.5">
      <p className="mb-1.5 text-xs text-gray-400">관리 — 컨텍스트 정리</p>
      {items.map((x, i) => (
        <div key={i} className="flex items-center justify-between gap-2 py-1 text-sm text-gray-200">
          <span>
            {ROLE_NAME[x.role]} · {x.action === 'compact' ? '압축' : '새로 시작 (대화를 잊음)'}
          </span>
          <button
            type="button"
            className={BUTTON}
            disabled={done.has(i) || busy.includes(x.role)}
            onClick={async () => {
              if (await onRun(x)) setDone((s) => new Set(s).add(i))
            }}
          >
            {done.has(i) ? '실행함' : '실행'}
          </button>
        </div>
      ))}
    </div>
  )
}
