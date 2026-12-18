import { useEffect, useState } from 'react'
import { api, type DailyNote as Note } from '../api'
import { ShowButton } from '../showOnGraph'
import { useStore } from '../store'
import { CloseIcon } from './icons'

const DISMISSED_KEY = 'daily-note-dismissed' // the date of the note that was closed, so it stays closed that day

function dismissedOn(): string | null {
  try {
    return localStorage.getItem(DISMISSED_KEY)
  } catch {
    return null
  }
}

/** "Your daily anime", over the graph until it's closed for the day. Nothing shows if there's no note. */
export function DailyNote() {
  const username = useStore((s) => s.me?.username)
  const [shown, setShown] = useState<{ date: string; note: Note } | null>(null)
  useEffect(() => {
    if (!username) return
    let live = true
    api
      .dailyNote()
      .then((r) => {
        if (live && r.note && dismissedOn() !== r.date) setShown({ date: r.date, note: r.note })
      })
      .catch(() => {}) // the note is extra, so a failure just leaves it out
    return () => {
      live = false
    }
  }, [username])
  if (!shown) return null
  const { date, note } = shown
  const close = () => {
    try {
      localStorage.setItem(DISMISSED_KEY, date)
    } catch {
      /* storage blocked: it comes back on the next visit */
    }
    setShown(null)
  }
  return (
    <section className="daily-note float-panel" aria-labelledby="daily-note-title">
      <div className="daily-note-head">
        <span className="muted small-text">Your daily anime</span>
        <button className="toast-close" onClick={close} aria-label="Close today's note">
          <CloseIcon size={14} />
        </button>
      </div>
      <h2 id="daily-note-title">{note.title}</h2>
      <p>{note.text}</p>
      <div>
        <ShowButton load={() => api.subgraph(note.refs)} select={`Anime:${note.anime}`} />
      </div>
    </section>
  )
}
