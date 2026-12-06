import { useEffect, useLayoutEffect, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'

export function PageHeading({ title, children, aside }: { title: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <div className="page-heading">
      <div>
        <h1>{title}</h1>
        <p>{children}</p>
      </div>
      {aside}
    </div>
  )
}

export function DocumentExcerpt({ text, start, end, quote }: {
  text: string; start?: number; end?: number; quote?: string;
}) {
  const highlight = useRef<HTMLElement>(null)
  const container = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const box = container.current
    const mark = highlight.current
    if (box && mark) {
      box.scrollTop += mark.getBoundingClientRect().top - box.getBoundingClientRect().top - 32
    }
  }, [text, start, end])

  const chars = Array.from(text)
  const located = start !== undefined && end !== undefined && start >= 0 && start < end &&
    end <= chars.length && (!quote || chars.slice(start, end).join('') === quote)

  return (
    <div className="document-excerpt" ref={container} tabIndex={0} aria-label="原文摘录">
      {located ? (
        <>
          {chars.slice(0, start).join('')}
          <mark ref={highlight}>{chars.slice(start, end).join('')}</mark>
          {chars.slice(end).join('')}
        </>
      ) : quote ? <mark>{quote}</mark> : text}
    </div>
  )
}

export function Dialog({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => { ref.current?.showModal() }, [])

  return (
    <dialog
      ref={ref}
      className="workbench-dialog"
      aria-label={title}
      onCancel={(event) => { event.preventDefault(); onClose() }}
    >
      <div className="panel-heading">
        <h2>{title}</h2>
        <button className="icon-button" type="button" onClick={onClose} aria-label="关闭">
          <X size={18} />
        </button>
      </div>
      <div className="panel-body">{children}</div>
    </dialog>
  )
}
