import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import { collabAct, fetchMeeting, patchMeeting } from '../api/client'
import { BUTTON, INPUT, WARNING, reasonOf } from '../components/styles'
import { useTabActive } from '../hooks/useTabActive'
import { MarkdownView } from '../projects/MarkdownView'
import type { CollabEntry, CollabRole, CollabView } from '../types'

/** 누가 일하는 동안은 자주, 쉴 때는 드물게 다시 읽는다 */
const BUSY_MS = 2000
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
  const codexLabel = CODEX_MODELS.find((x) => x.id === m.codexModel)?.label ?? m.codexModel

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {error && <p className={`mx-4 mt-3 shrink-0 ${WARNING}`}>{error}</p>}
      <div className="grid min-h-0 flex-1 grid-cols-1 overflow-auto min-[1100px]:grid-cols-[minmax(0,1fr)_minmax(0,1.35fr)_minmax(0,1fr)] min-[1100px]:overflow-hidden">
        <Pane
          className="max-[1099px]:order-2 max-[1099px]:h-[70vh]"
          title="Claude Fable"
          note="의견 · 읽기만"
          working={busy.includes('fable')}
        >
          <Opinions entries={side('fable')} questions={questions} empty="의견을 받으면 여기에 옵니다." />
        </Pane>

        <Pane
          className="border-divider max-[1099px]:order-1 max-[1099px]:h-[85vh] min-[1100px]:border-x"
          title="컨트롤러"
          note="Claude Opus"
          working={busy.includes('controller')}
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
              <Composer
                disabled={busy.includes('controller')}
                onSend={(text) => act(collabAct(meetingId, 'chat', text))}
              />
            </>
          }
        >
          <Conversation entries={main} log={log} busy={busy} meetingId={meetingId} onAct={act} />
        </Pane>

        <Pane
          className="max-[1099px]:order-3 max-[1099px]:h-[70vh]"
          title="Codex"
          note="의견 · 읽기만"
          working={busy.includes('codex')}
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
          <Opinions
            entries={side('codex')}
            questions={questions}
            empty={`의견을 받으면 여기에 옵니다 (GPT-6.2 ${codexLabel}).`}
          />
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
  extra,
  footer,
  className = '',
  children,
}: {
  title: string
  note: string
  working: boolean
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
        {extra}
      </header>
      <div
        ref={box}
        onScroll={(e) => {
          const el = e.currentTarget
          atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
        }}
        className="min-h-0 flex-1 overflow-auto px-5 py-4"
      >
        {children}
      </div>
      {footer && <div className="shrink-0 border-t border-edge px-4 py-3">{footer}</div>}
    </section>
  )
}

function Opinions({
  entries,
  questions,
  empty,
}: {
  entries: CollabEntry[]
  questions: Map<string, CollabEntry>
  empty: string
}) {
  if (entries.length === 0) return <p className="text-sm text-gray-500">{empty}</p>
  return (
    <>
      {entries.map((e, i) => (
        <article key={e.id} className={`py-5 ${i > 0 ? 'border-t border-edge' : 'pt-0'}`}>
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
  onAct,
}: {
  entries: CollabEntry[]
  log: CollabEntry[]
  busy: CollabRole[]
  meetingId: string
  onAct: (r: Promise<CollabView & { error?: string }>) => Promise<boolean>
}) {
  if (entries.length === 0) {
    return (
      <p className="text-sm leading-relaxed text-gray-500">
        아래에 적어 컨트롤러에게 말을 거세요. 간단한 것은 바로 답하고, 의견이 필요하면 질문안을 내놓습니다 — [의견
        받기] 를 눌러야 두 모델에게 갑니다.
      </p>
    )
  }
  // 질문안 · 작업 지시를 이미 보냈나: 그 답 뒤에 사람이 보낸 요청이 있으면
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
          <article key={e.id} className="mb-5">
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
                <p className="text-[15px] whitespace-pre-wrap text-gray-100">{e.text}</p>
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
                disabled={busy.includes('fable') || busy.includes('codex')}
                onSend={(text) => onAct(collabAct(meetingId, 'opinions', text))}
              />
            )}
            {e.actions?.code && (
              <Proposal
                title="작업 지시 — 코더가 새 가지에서 고칩니다"
                button="코딩 맡기기"
                initial={e.actions.code}
                sent={sentAfter(e, 'code_request')}
                disabled={busy.includes('coder')}
                onSend={(text) => onAct(collabAct(meetingId, 'code', text))}
              />
            )}
          </article>
        )
      })}
    </>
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
}: {
  title: string
  button: string
  initial: string
  sent: boolean
  disabled: boolean
  onSend: (text: string) => Promise<boolean>
}) {
  const [text, setText] = useState(initial)
  const [sending, setSending] = useState(false)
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
      <textarea
        className={`${INPUT} min-h-24 resize-y text-[13px] leading-relaxed`}
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <div className="mt-2 flex justify-end">
        <button
          type="button"
          className={`${BUTTON} border-accent`}
          disabled={disabled || sending || !text.trim()}
          onClick={async () => {
            setSending(true)
            await onSend(text)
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

/** 컨트롤러에게 보내는 입력. Ctrl+Enter 로 보낸다 */
function Composer({ disabled, onSend }: { disabled: boolean; onSend: (text: string) => Promise<boolean> }) {
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)
  async function send() {
    if (!text.trim() || disabled || sending) return
    setSending(true)
    const ok = await onSend(text)
    setSending(false)
    if (ok) setText('')
  }
  return (
    <div className="flex items-end gap-2">
      <textarea
        className={`${INPUT} max-h-48 min-h-[60px] resize-y text-[14px] leading-relaxed`}
        placeholder={disabled ? '컨트롤러가 답하는 중…' : '컨트롤러에게 (Ctrl+Enter 로 보내기)'}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
            e.preventDefault()
            send()
          }
        }}
      />
      <button type="button" className={`${BUTTON} border-accent`} disabled={disabled || sending || !text.trim()} onClick={send}>
        보내기
      </button>
    </div>
  )
}
