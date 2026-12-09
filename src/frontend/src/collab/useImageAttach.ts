import { useState, type ClipboardEvent, type DragEvent } from 'react'
import { uploadCollabImage } from '../api/client'

const TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp']

/** 붙여넣기 · 끌어다 놓기로 이미지를 올리고, 보낼 이름 목록을 들고 있는다 */
export function useImageAttach(meetingId: string) {
  const [names, setNames] = useState<string[]>([])
  const [uploading, setUploading] = useState(0)
  const [error, setError] = useState<string | null>(null)

  async function add(files: File[]) {
    const images = files.filter((f) => TYPES.includes(f.type))
    if (images.length === 0) return false
    setError(null)
    setUploading((n) => n + images.length)
    for (const file of images) {
      const r = await uploadCollabImage(meetingId, file).catch(() => ({ error: '이미지를 올리지 못했습니다' }))
      setUploading((n) => n - 1)
      if ('name' in r && r.name) setNames((x) => [...x, r.name as string])
      else setError(('error' in r && r.error) || '이미지를 올리지 못했습니다')
    }
    return true
  }

  return {
    names,
    uploading: uploading > 0,
    error,
    remove: (name: string) => setNames((x) => x.filter((n) => n !== name)),
    clear: () => setNames([]),
    /** 클립보드에 이미지가 있으면 올리고 true (글자 붙여넣기는 그대로 둔다) */
    paste: (e: ClipboardEvent) => {
      const files = Array.from(e.clipboardData.files)
      if (!files.some((f) => TYPES.includes(f.type))) return
      e.preventDefault()
      void add(files)
    },
    drop: (e: DragEvent) => {
      if (!e.dataTransfer.files.length) return
      e.preventDefault()
      void add(Array.from(e.dataTransfer.files))
    },
  }
}
