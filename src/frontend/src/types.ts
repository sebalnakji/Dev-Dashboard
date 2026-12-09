/**
 * 백엔드 API 응답 타입.
 *
 * 화면 계약을 그대로 옮긴 것이라, 백엔드 페이로드가 바뀌면
 * 여기부터 고쳐야 컴파일이 통과한다. 그게 이 파일을 두는 이유다.
 */

export type ServerStatus = 'connecting' | 'online' | 'error'

export interface GpuSummary {
  index: number
  /** nvidia-smi 가 [N/A] 를 내놓는 환경이 있어 null 이 올 수 있다. */
  utilization_percent: number | null
  memory_percent: number | null
  /** 아래 셋은 카드에만 온다. 차트의 점마다 반복될 필요가 없다. */
  name?: string
  memory_used_bytes?: number
  memory_total_bytes?: number
}

export interface DiskSummary {
  mount: string
  percent: number | null
  /** 아래 둘은 카드에만 온다. */
  used_bytes?: number
  total_bytes?: number
}

export interface ContainerCounts {
  running: number
  stopped: number
}

export interface ServerSummary {
  id: string
  label: string
  status: ServerStatus
  /** SSH 연결이나 자원 수집이 실패한 이유. */
  error: string | null
  /** SSH 는 멀쩡한데 docker 명령만 실패한 경우. */
  docker_error: string | null
  /** 이 값이 언제 것인지(epoch 초). 아직 수집 전이면 null. */
  ts: number | null
  cpu_percent: number | null
  /** 스펙 줄에 쓴다. 수집 전이면 null. */
  cpu_model: string | null
  cpu_cores: number | null
  mem_percent: number | null
  mem_used_bytes: number | null
  mem_total_bytes: number | null
  /** 가장 많이 찬 파티션 하나. */
  disk: DiskSummary | null
  gpus: GpuSummary[]
  containers: ContainerCounts | null
  /** 초기 로드에만 담겨 온다. 이후에는 브라우저가 들고 있으면서 이어붙인다. */
  cpu_spark?: (number | null)[]
}

/** 상세 차트의 한 점. */
export interface SamplePoint {
  ts: number
  cpu_percent: number | null
  mem_percent: number | null
  mem_used_bytes: number
  disks: DiskSummary[]
  net_rx_bps: number | null
  net_tx_bps: number | null
  gpus: GpuSummary[]
}

export interface SamplesResponse {
  server_id: string
  /** 점마다 반복되지 않도록 봉투에 한 번만 담겨 온다. */
  mem_total_bytes: number | null
  samples: SamplePoint[]
}

export interface ContainerRow {
  id: string
  name: string
  image: string
  state: string
  /** "Up 3 hours (healthy)" 처럼 사람이 읽는 문구. */
  status: string
  ports: string
  cpu_percent: number | null
  mem_used_bytes: number | null
}

export interface ContainersResponse {
  server_id: string
  ts: number | null
  containers: ContainerRow[]
}

/* --- Claude 세션 칸 · PC 메모리 칸 --- */

/**
 * on       백그라운드로 켜져 있음        off      꺼짐
 * terminal 터미널에서 연 세션(끌 수 없음)  starting · stopping · deleting  바뀌는 중
 */
export type SessionState = 'on' | 'off' | 'terminal' | 'starting' | 'stopping' | 'deleting'

/** 백그라운드 세션 한 줄. id 는 claude agents 의 목록 번호 (/clear 해도 그대로). */
export interface SessionRow {
  id: string
  /** Claude 쪽 이름. 비었으면 '폴더 이름 · 번호 앞 8자리' */
  name: string
  /** Claude 쪽 이름이 있는가 */
  named: boolean
  /** Claude 목록에서 이름을 잃어(번호로 나옴) 대화 기록의 이름을 보인다 */
  lostName: boolean
  /** null 이면 "분류 안 됨" */
  group: string | null
  order: number | null
  cwd: string
  state: SessionState
  /** 컨텍스트에 든 토큰 수 (마지막 답 기준). 기록이 없으면 null */
  tokens: number | null
  /** 대화를 압축한 횟수 */
  compactions: number
  /** 이 세션 기록이 주인인 작업용 복사본(worktree) 경로. claude rm 은 변경이 없으면 이 폴더까지 지운다 */
  worktree?: string
  /** 같은 작업용 복사본을 주인으로 가진 다른 세션 이름들 */
  worktreeShared?: string[]
  /** 숨겨 둔 같은 세션의 옛 세대 줄 (목록 번호, 새 것부터). [삭제]하면 함께 지운다 */
  olderGenerations?: string[]
  /** 실패했을 때 그 이유. 뒤늦게 알게 되므로 목록 갱신에 실려 온다. */
  error?: string
  /** 같은 실패를 한 번만 띄우려고 함께 오는 실패 시각. */
  errorAt?: number
}

export interface SessionGroup {
  name: string
  collapsed: boolean
}

/** 터미널에서 연 세션. 목록 번호가 없어 보이기만 한다. */
export interface InteractiveSession {
  sessionId: string
  name: string
  cwd: string
  state: 'terminal'
  tokens: number | null
  compactions: number
}

/** [삭제]한 세션의 복원 정보 (30일). */
export interface DeletedSession {
  id: string
  name: string
  group: string | null
  cwd: string
  sessionId: string
  /** 초 (유닉스 시각) */
  deletedAt: number
  /** 대화 기록 파일이 남아 있어 복원할 수 있는가 */
  restorable: boolean
  restoring: boolean
}

export interface SessionsView {
  groups: SessionGroup[]
  sessions: SessionRow[]
  interactive: InteractiveSession[]
  deleted: DeletedSession[]
  /** 줄이 없는 실패 (복원 실패 등) */
  failures: { error: string; errorAt: number }[]
}

/** Claude Code 호환 시험 (devdash check-claude) */
export interface CompatStatus {
  /** 지금 깔린 Claude Code 버전. 못 읽으면 null */
  version: string | null
  /** 마지막으로 모든 항목을 통과한 버전 */
  passedVersion: string | null
  lastRun: { version: string | null; at: string; passed: boolean } | null
  /** 호환 시험이 지금 돌고 있다 (자동이든 손으로든) */
  running?: boolean
  /** setup 에서 '버전이 바뀌면 자동으로 호환 시험' 을 켰다 */
  auto?: boolean
  /** 지금 버전에서 실패한 항목 */
  failures?: { num: number; title: string; reason: string }[]
  /** 자동 시험을 시작하지 못한 이유 (시험 폴더 신뢰 등) */
  autoError?: string | null
  /** 마치지 못한 이유 — 도중에 claude 실행 파일이 사라짐 (자동 업데이트). 자동 시험은 몇 분 뒤 다시 한다 */
  unfinished?: string | null
}

/** 이 PC 의 Claude CLI 로그인 (claude auth status). 대시보드가 띄우는 세션은 이 로그인을 쓴다 */
export interface LoginStatus {
  /** null 이면 읽지 못했다 (claude 를 못 찾음 등) */
  loggedIn: boolean | null
  /** claude.ai · 로그아웃이면 none */
  method: string | null
  /** 로그인이 끝나는 시각 (ISO). 다시 로그인해야 하는 때 */
  expiresAt: string | null
}

/** 새 세션의 폴더 후보. project 는 프로젝트 탭에 등록된 폴더 */
export interface FolderChoice {
  path: string
  project: boolean
}

/** 버튼 동작의 응답. 확인이 필요하면 confirm 의 말을 물어보고 force 로 다시 보낸다. */
export interface ActionResult {
  ok?: true
  error?: string
  confirm?: string
}

export interface PcMemory {
  total: number
  avail: number
  /** 메모리를 많이 쓰는 앱 순. 같은 앱의 프로세스는 합쳐져 있다. */
  apps: { name: string; bytes: number }[]
}

export interface ContainerLogs {
  server_id: string
  container_id: string
  name: string
  tail: number
  text: string
}

// --- 프로젝트 탭 — 백엔드 devdash/records.py 와 1:1 ---

export type TaskStatus = 'todo' | 'doing' | 'done'

export interface ProjectRow {
  key: string
  name: string
  root: string
  /** 진행 중 할 일 수 (프로젝트 이름 옆에 보인다) */
  doing: number
}

export interface ProjectCandidate {
  root: string
  name: string
  /** 그 폴더에서 일하는 세션 이름들 */
  sessions: string[]
}

export interface FileRow {
  path: string
  /** 훅의 변경 기록에서만 — devdash 이전에 생긴 파일은 없다 */
  createdTask?: string | null
  lastTask?: string | null
  changes?: number
  /** git 에 올리지 않는 파일 (.env · CLAUDE.local.md …). 트리에 흐리게 'git 제외'로 보인다 */
  ignored?: boolean
}

/** [파일] 의 폴더 줄 */
export interface FolderRow {
  path: string
  /** git 에 올리지 않는 폴더 (logs/ · .claude/ 등) */
  ignored?: boolean
}
/** 폴더 하나의 바로 아래 */
export interface FolderListing {
  folders: FolderRow[]
  files: FileRow[]
  /** 이 폴더에 바로 든 항목이 상한(5,000)을 넘어 앞부분만 */
  truncated: boolean
}
/** 펼친 폴더들 (경로 → 바로 아래). 맨 위는 '' . 없어진 폴더는 빠진다 */
export interface FoldersResponse {
  folders: Record<string, FolderListing>
}
/** 폴더 전체의 파일 수와 .md 목록 (탭의 숫자 · 문서 속 링크 찾기). 몇 분 기억한 값일 수 있다 */
export interface FileIndex {
  count: number
  md: string[]
  mdTruncated: boolean
}

export interface ProjectSession {
  id: string
  name: string
  group: string
  state: SessionState
  /** 켜진 세션이 지금 하는 일 (claude agents 의 state). 꺼졌으면 null */
  activity: 'working' | 'blocked' | 'done' | null
  /** 컨텍스트 토큰 수 · 압축 횟수 (모니터링 탭의 세션 칸과 같은 값) */
  tokens: number | null
  compactions: number
  /** 최근 질문 20개에 대한 답이 끝난 시각들 (오래된 것부터). 새 답 수를 셀 때 쓴다 */
  replies: string[]
  lastAt: string | null
}

export interface SessionChoice {
  id: string
  name: string
  group: string
  member: boolean
  /** 다른 프로젝트 소속 (사람이 정했거나 작업 폴더가 그쪽). 고르면 이쪽으로 옮겨진다 */
  elsewhere: boolean
  /** 작업 폴더가 이 프로젝트라 자동으로 소속되는 세션 */
  auto: boolean
}

export interface TaskRow {
  number: number
  /** 같은 번호가 둘일 수 있어 화면은 파일 이름으로 가른다 */
  file: string
  title: string
  status: TaskStatus | ''
  session: string
  problems: string[]
}

export interface TaskDetail {
  number: number
  file: string
  title: string
  status: TaskStatus | ''
  session: string
  created: string
  sections: Record<'목표' | '한 일' | '남은 일', string>
  problems: string[]
  files: { path: string; created: boolean; changes: number }[]
}

export interface GitCommit {
  /** 전체 번호 (40자). 화면에는 앞 7자만 */
  hash: string
  at: string
  author: string
  subject: string
  tasks: number[]
  /** 원격에는 있고 아직 pull 하지 않은 커밋 (동료가 올린 것 등) */
  incoming: boolean
}

export interface GitHistory {
  git: boolean
  commits: GitCommit[]
  changes: { status: string; path: string }[]
  /** 내 가지가 따라가는 원격 가지 (예: origin/main). 없으면 null. git 이 아니면 오지 않는다 */
  upstream?: string | null
  /** 마지막 fetch 결과. 원격이 없으면 null (화면이 [갱신]을 감춘다) */
  fetch?: { at: string | null; error: string | null } | null
}

/** 커밋을 누르면. status: A 추가 · M 수정 · D 삭제 · R 이름 바꿈 … */
export interface CommitFile {
  status: string
  path: string
  /** 이름을 바꾼 파일의 옛 이름 */
  old?: string
  /** 글이 아닌 파일은 null */
  added: number | null
  deleted: number | null
}

export interface CommitDetail {
  hash: string
  author: string
  at: string
  subject: string
  body: string
  tasks: number[]
  files: CommitFile[]
}

/** 커밋 AI 요약. 아직 만들지 않았으면 text 가 null */
export interface CommitSummary {
  text: string | null
  model: string | null
  at: string | null
}

/** 파일 하나의 변경 덩어리. lines 는 [종류, 글] — ' ' 양쪽 같음 · '-' 이전에만 · '+' 이후에만 */
export interface DiffHunk {
  oldStart: number
  oldLines: number
  newStart: number
  newLines: number
  lines: [' ' | '-' | '+', string][]
}

export interface FileDiff {
  binary: boolean
  tooLarge: boolean
  hunks: DiffHunk[]
  /** 스냅샷 비교: 고친 뒤 내용을 뜨지 못했다 (셸 명령 뒤 git 시간 초과 등) — 비교할 것이 없다 */
  afterUnknown?: boolean
}

/** 작업 문서의 바뀐 파일 비교. 무엇을 합친 비교인지: [T-n] 커밋들(짧은 번호, 오래된 것부터) + 커밋 안 된 변경.
 * 둘 다 없으면 비교할 것이 없다 — 화면이 [파일] 보기로 연다 */
export interface TaskFileDiff extends FileDiff {
  /** 훅이 남긴 스냅샷으로 만든 비교 (그 작업이 고치기 직전 → 마지막으로 고친 직후) */
  snapshot: boolean
  /** 직전 내용을 알 수 없어 지금 내용만 보인다 (셸로 고친 파일 중 되돌리지 못한 것) */
  beforeUnknown: boolean
  /** 스냅샷이 없는 옛 기록: [T-번호] 커밋으로 찾은 비교 */
  commits: string[]
  uncommitted: boolean
}

/** [파일] 보기: 고른 파일을 바꾼 할 일 (최근 순). 할 일 없이 고친 변경은 task 가 null. */
export interface FileHistoryRow {
  task: string | null
  changes: number
  created: boolean
  last: string | null
}

/** [파일] 보기에서 고른 문서의 내용 (등록된 프로젝트 폴더 안의 1MB 이하 UTF-8 글 파일). */
export interface FileContent {
  path: string
  text: string
}

/** [세션] 보기의 대화 한 칸. 도구 사용은 숨기고 답마다 이름별 횟수만 온다. */
export interface ChatMessage {
  role: 'user' | 'assistant'
  text: string
  at: string | null
  tools?: Record<string, number>
  /** 그 차례(질문 하나와 그 답)의 번호 — 훅의 변경 기록 · 스냅샷과 같은 번호 */
  prompt?: string | null
  /** 그 차례에 이 프로젝트의 파일을 고쳤으면 작업 상자 (프로젝트를 함께 물었을 때만) */
  work?: ChatWork
}

/** 대화 한 차례에서 고친 파일들 — 훅의 변경 기록과 스냅샷으로 만든다 (대화 기록의 도구 결과는 쓰지 않는다). */
export interface ChatWork {
  prompt: string
  /** 그 차례가 붙은 할 일 (변경 기록에 없으면 null) */
  task: { number: number; title: string } | null
  files: ChatWorkFile[]
}

export interface ChatWorkFile {
  /** 프로젝트 기준 경로 */
  path: string
  op: 'create' | 'edit'
  /** 더한 줄 · 지운 줄. 스냅샷이 없거나 글이 아니면 null */
  added: number | null
  deleted: number | null
  /** 그 차례의 스냅샷이 있어 비교를 열 수 있다 (이 기능 전의 옛 차례는 false) */
  diff: boolean
  /** 셸 명령(sed 등)으로 고쳤다 */
  shell: boolean
  /** 하위 작업(서브에이전트)만 고쳤다 — 작게 보인다 */
  agent: boolean
  /** 고친 뒤 내용을 뜨지 못했다 — 줄 수 · 비교가 없다 */
  afterUnknown?: boolean
}

export interface ChatResponse {
  messages: ChatMessage[]
  /** 더 이전 질문이 있나 ([더 보기]) */
  more: boolean
  /** 셸 명령으로 고친 파일도 잡히나 (git 저장소만). 프로젝트를 함께 물었을 때만 온다 */
  shellTracked?: boolean
}

/** 이 OS 에서 되는 것. 윈도우가 아니면 터미널 창 열기 · 폴더 선택 창이 없다 */
export interface PcAbilities {
  terminal: boolean
  pickFolder: boolean
}

/** 화면분할 탭의 화면 하나. 칸은 늘 넷 — 2분할이면 앞의 둘만 보인다 */
export interface Screen {
  id: string
  name: string
  layout: 2 | 4
  /** 칸마다 세션의 목록 번호 (비었으면 null) */
  cells: (string | null)[]
}
export interface ScreensResponse {
  screens: Screen[]
  /** 방금 만든 화면 (추가할 때만) */
  made?: Screen
}
/** 화면분할 칸에 쓸 세션 줄 (백그라운드 세션만) */
export interface ScreenSession {
  id: string
  name: string
  group: string | null
  order: number | null
  state: SessionState
  activity: 'working' | 'blocked' | 'done' | null
  tokens: number | null
  compactions: number
  /** 파일 · 할 일 링크가 갈 프로젝트. 속하지 않으면 null (링크는 글자로) */
  project: string | null
}

/** 모델협업 탭: 역할 */
export type CollabRole = 'controller' | 'fable' | 'codex' | 'coder'
/** 협업 회의 목록의 한 줄 */
export interface CollabMeetingRow {
  id: string
  name: string
  project: string
  projectName: string
  busy: CollabRole[]
  /** 회의가 맡은 할 일 번호 */
  task: number | null
  closed: boolean
}
export interface CollabMeeting {
  id: string
  name: string
  project: string
  root: string
  createdAt: string
  codexModel: string
  /** 코더가 고칠 수 있는 곳. 없으면 branch */
  coderAccess?: 'branch' | 'project'
  /** 코더가 일하는 가지 (합치거나 버리기 전까지) */
  job: { branch: string; path: string; base: string } | null
  /** 회의 하나 = 프로젝트의 할 일 하나 */
  task: { number: number; file: string } | null
  /** [끝내기] 로 할 일을 완료로 닫았다 */
  closed?: boolean
}
/** 회의 기록 한 줄 */
export interface CollabEntry {
  id: string
  at: string
  role: 'user' | 'system' | CollabRole
  /** chat · reply · summary · review · opinion_request · opinion · code_request · report · branch · merge · discard · error */
  kind: string
  text: string
  /** 컨트롤러가 낸 질문안 · 작업 지시 · 관리(새로 시작 · 압축) */
  actions?: { opinion?: string; code?: string; manage?: CollabManage[] }
  /** 의견이 답한 질문 (opinion_request 의 id) */
  request?: string
  model?: string
  /** 붙인 이미지 이름 (사용자 메시지 · 질문 · 작업 지시) */
  images?: string[]
}
export interface CollabManage {
  action: 'reset' | 'compact'
  role: CollabRole
}
/** 역할의 컨텍스트. 압축 횟수를 모르면(Codex) null */
export interface CollabContext {
  tokens: number | null
  compactions: number | null
}
export interface CollabView {
  meeting: CollabMeeting
  log: CollabEntry[]
  busy: CollabRole[]
  /** 아직 대화가 없는 역할은 null */
  context: Record<CollabRole, CollabContext | null>
}
