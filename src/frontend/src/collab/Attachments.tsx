import { collabImageUrl } from '../api/client'

/** 작은 미리보기 줄. 누르면 새 탭에서 크게, ✕ 로 뺀다 (onRemove 가 있을 때) */
export function Thumbs({
  meetingId,
  names,
  onRemove,
}: {
  meetingId: string
  names: string[]
  onRemove?: (name: string) => void
}) {
  if (names.length === 0) return null
  return (
    <div className="mb-2 flex flex-wrap gap-2">
      {names.map((name) => (
        <span key={name} className="relative">
          <a href={collabImageUrl(meetingId, name)} target="_blank" rel="noreferrer">
            <img
              src={collabImageUrl(meetingId, name)}
              alt="첨부 이미지"
              className="h-16 w-24 rounded border border-edge object-cover"
            />
          </a>
          {onRemove && (
            <button
              type="button"
              title="빼기"
              onClick={() => onRemove(name)}
              className="absolute -top-1.5 -right-1.5 h-5 w-5 rounded-full border border-edge bg-btn text-xs leading-none text-gray-200 hover:bg-btn-hover"
            >
              ✕
            </button>
          )}
        </span>
      ))}
    </div>
  )
}
