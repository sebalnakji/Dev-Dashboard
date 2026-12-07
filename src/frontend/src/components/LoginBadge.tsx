import { useEffect, useState } from 'react'

import { fetchLogin } from '../api/client'
import type { LoginStatus } from '../types'

const REFRESH_MS = 60_000
const DAY_MS = 24 * 60 * 60 * 1000
/** 남은 날이 이만큼 이하면 노란색으로 미리 알린다 */
const WARN_DAYS = 3

const WHY =
  '대시보드가 켜는 세션은 이 PC 의 Claude CLI 로그인을 씁니다.\n' +
  '로그인이 풀리면 세션은 켜져도 Claude 앱에는 연결되지 않습니다.'
/** 마우스를 올리면 늘 보인다 — 아직 남아 있어도 미리 다시 로그인해 둘 수 있게 */
const HOW = '로그인: 터미널에서 claude auth login'

/**
 * 탭 줄 맨 오른쪽의 CLI 로그인 표시. 어느 탭에서든 늘 보인다.
 * 1분마다, 그리고 창으로 돌아올 때(터미널에서 로그인하고 온 직후) 다시 묻는다.
 */
export function LoginBadge({ now }: { now: number }) {
  // undefined: 아직 묻는 중 (아무것도 안 그린다), null: 대시보드 서버에 묻지 못함
  const [status, setStatus] = useState<LoginStatus | null | undefined>(undefined)

  useEffect(() => {
    const check = () => {
      if (document.hidden) return
      fetchLogin()
        .then(setStatus)
        .catch(() => setStatus(null))
    }
    const first = window.setTimeout(check, 0)
    const timer = window.setInterval(check, REFRESH_MS)
    window.addEventListener('focus', check)
    return () => {
      window.clearTimeout(first)
      window.clearInterval(timer)
      window.removeEventListener('focus', check)
    }
  }, [])

  if (status === undefined) return null

  if (status === null || status.loggedIn === null) {
    return <Badge dot="bg-gray-600" text="text-gray-500" label="CLI 로그인 확인 못 함" title={`${WHY}\n${HOW}`} />
  }
  if (!status.loggedIn) {
    return (
      <Badge
        dot="bg-danger"
        text="text-danger"
        label="CLI 로그인 풀림 — claude auth login"
        title={`${WHY}\n${HOW}`}
      />
    )
  }

  const ends = status.expiresAt ? Date.parse(status.expiresAt) : NaN
  const days = Number.isNaN(ends) ? null : Math.max(0, Math.floor((ends - now) / DAY_MS))
  const until = Number.isNaN(ends) ? '' : `\n만료: ${new Date(ends).toLocaleString()}`
  const soon = days !== null && days <= WARN_DAYS
  return (
    <Badge
      dot={soon ? 'bg-amber-400' : 'bg-on'}
      text={soon ? 'text-amber-300' : 'text-gray-500'}
      label={days === null ? 'CLI 로그인' : `CLI 로그인 · ${days === 0 ? '오늘 만료' : `${days}일 남음`}`}
      title={`${WHY}${until}\n${HOW}`}
    />
  )
}

function Badge({ dot, text, label, title }: { dot: string; text: string; label: string; title: string }) {
  return (
    // 탭 글자와 같은 높이에 오게 아래에 붙이고 탭의 아래 여백(글자 크기 차이 포함)만큼 띄운다
    <span title={title} className={`ml-auto flex items-center gap-1.5 self-end pb-2.5 text-xs ${text}`}>
      <span className={`h-2 w-2 shrink-0 rounded-full ${dot}`} />
      {label}
    </span>
  )
}
