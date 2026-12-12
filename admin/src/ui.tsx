import { useEffect, useId, useRef, type ReactNode } from 'react'
import { AlertCircle, Check, Copy, Inbox, LoaderCircle, X } from 'lucide-react'
import { useState } from 'react'

export const num = (value: number) => value == null ? '—' : Number(value).toLocaleString('zh-CN')
const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  hour12: false, timeZone: 'Asia/Shanghai',
})
export const time = (value?: number | null) => value && Number.isFinite(+value) ? dateFormat.format(+value * 1000) : '—'

export function Modal({title, onClose, wide, children}: {
  title: string; onClose: () => void; wide?: boolean; children: ReactNode
}) {
  const id = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const el = dialog.current!
    el.showModal()
    return () => el.close()
  }, [])
  return <dialog ref={dialog} aria-labelledby={id} className={wide ? 'wide' : ''}
    onCancel={e => {e.preventDefault(); onClose()}}>
    <div className="modal-head"><h2 id={id}>{title}</h2>
      <button type="button" className="ghost icon" onClick={onClose} aria-label="关闭"><X/></button>
    </div>
    <div className="modal-content">{children}</div>
  </dialog>
}

type Tone = 'green' | 'blue' | 'amber' | 'red' | 'gray' | 'purple'
export function Badge({tone = 'gray', children}: {tone?: Tone; children: ReactNode}) {
  return <span className={'badge ' + tone}>{children}</span>
}
export function State({loading, error, empty, retry}: {
  loading: boolean; error: string; empty?: boolean; retry: () => void
}) {
  if (!loading && !error && !empty) return null
  return <div className="query-state" role="status">{loading ? <><LoaderCircle className="spin"/>正在读取…</> :
    error ? <><AlertCircle/><span className="error">{error}</span><button onClick={retry}>重试</button></> :
    <><Inbox/>暂无匹配记录</>}</div>
}
export function CopyButton({value}: {value: string}) {
  const [label, setLabel] = useState('复制')
  return <button type="button" className="ghost icon" title={label} aria-label={label} onClick={async () => {
    try { await navigator.clipboard.writeText(value); setLabel('已复制') }
    catch { setLabel('请手动复制') }
    setTimeout(() => setLabel('复制'), 1800)
  }}>{label === '已复制' ? <Check/> : <Copy/>}</button>
}
export function Fields({items}: {items: [string, ReactNode][]}) {
  return <dl className="fields">{items.map(([title, value]) => <div key={title}><dt>{title}</dt><dd>{value ?? '—'}</dd></div>)}</dl>
}
export function Pager({total, limit, offset, setOffset}: {total: number; limit: number; offset: number; setOffset: (n:number) => void}) {
  return <div className="pagination"><span>共 {num(total)} 条</span><div className="actions">
    <button disabled={!offset} onClick={() => setOffset(Math.max(offset - limit, 0))}>上一页</button>
    <span>{1 + Math.floor(offset / limit)} / {Math.max(1, Math.ceil(total / limit))}</span>
    <button disabled={offset + limit >= total} onClick={() => setOffset(offset + limit)}>下一页</button>
  </div></div>
}
export function Details({title, value}: {title: string; value: unknown}) {
  return <details><summary>{title}</summary><pre>{typeof value === 'string' ? value : JSON.stringify(value, null, 2)}</pre></details>
}
