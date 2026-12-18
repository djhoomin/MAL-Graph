import { useState } from 'react'
import { errorText, type GraphPayload, type ListStatus } from './api'
import { useStore } from './store'
import { navigate } from './useHashRoute'

/** Put a set of nodes on the graph by itself, then go and look at it. The filters are opened up for every kind of
 *  node and connection in it, since the graph hides staff credits and characters by default. The graph is opened
 *  first and the nodes added once its canvas exists, so they're laid out on a canvas that has its size. */
export async function showOnGraph(load: () => Promise<GraphPayload>, select?: string) {
  const payload = await load()
  const { clear, setFilter, filters } = useStore.getState()
  const labels = { ...filters.labels }
  const rels = { ...filters.rels }
  const statuses = { ...filters.statuses }
  for (const n of payload.nodes) {
    labels[n.label] = true
    if (n.label === 'Anime') statuses[(n.list_status ?? 'none') as ListStatus] = true
  }
  for (const e of payload.edges) rels[e.type] = true
  setFilter({ labels, rels, statuses })
  clear()
  navigate('')
  setTimeout(() => {
    useStore.getState().mergePayload(payload)
    if (select) useStore.getState().select(select)
  }, 150)
}

/** A button that does that, and says so if it fails. */
export function ShowButton({ load, select }: { load: () => Promise<GraphPayload>; select?: string }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  return (
    <>
      <button
        onClick={() => {
          setBusy(true)
          setError(null)
          showOnGraph(load, select)
            .then(() => setBusy(false)) // for a button that stays on screen, like the daily note's
            .catch((e) => {
              setError(errorText(e))
              setBusy(false)
            })
        }}
        disabled={busy}
      >
        {busy ? 'Loading…' : 'Show on the graph'}
      </button>
      {error && <span className="error small-text">{error}</span>}
    </>
  )
}
