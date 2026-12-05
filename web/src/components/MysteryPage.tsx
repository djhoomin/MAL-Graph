import { useCallback, useEffect, useRef, useState } from 'react'
import { api, errorText, mysteryApi, type GNode, type GraphPayload, type Mystery } from '../api'
import { navigate } from '../useHashRoute'
import { FieldBars, GameCard, HowTo } from './GameBits'
import { ShowButton } from '../showOnGraph'

const SAME = { va: 'same voice actor', creator: 'same creator', studio: 'same studio', season: 'same season' }

type Mode = 'today' | 'mine'
const MODE_KEY = 'malgraph.mystery.mode'

function loadMode(): Mode {
  try {
    return localStorage.getItem(MODE_KEY) === 'mine' ? 'mine' : 'today'
  } catch {
    return 'today'
  }
}

/** Mystery character: guess a character from clues revealed one at a time. Today's is the same for everyone, and
 *  there are endless ones from your own list. */
export function MysteryPage() {
  const [mode, setMode] = useState<Mode>(loadMode)
  const change = (m: Mode) => {
    setMode(m)
    try {
      localStorage.setItem(MODE_KEY, m)
    } catch {
      /* storage blocked: the choice lasts until reload */
    }
  }

  return (
    <div className="doc-page">
      <header className="doc-head">
        <button className="link" onClick={() => navigate('')}>
          ← Back to the graph
        </button>
      </header>
      <div className="kmk-page mystery">
        <h1>Mystery character</h1>
        <p className="muted">Guess the character. Each wrong guess shows another clue, and fewer clues is better.</p>
        <HowTo id="mystery">
          <p>Today's character is the same for everyone. You start with one clue, and the clues get more specific as they go, from how many anime the character is in down to the anime's title.</p>
          <p>To guess, type a character's name and pick them from the list. If you know the anime but not the name, type the anime's title instead and pick it, and you can choose from its characters, main characters first.</p>
          <p>Once you guess someone from the right anime, the clues switch from the anime to the character, to tell them apart from the rest of the cast.</p>
          <p>A wrong guess from another anime can still be close. If your guess shares a Japanese voice actor, an original creator, a studio or an anime season with the character, you're told which, and the name, so you know where to look next.</p>
          <p>A wrong guess shows the next clue. You can also ask for the next clue without guessing, but your score is the number of clues you saw, so guessing early costs nothing. A wrong guess on the last clue ends the game, and so does giving up.</p>
          <p>A new character comes at midnight UTC. Once you're done, you can see how many clues everyone else needed, and you can show the character on the graph with what their clues came from and how your guesses connect to them.</p>
          <p>From your list picks a main character from anime you've watched, so you're more likely to know them. You can play as many of those as you like, and they don't count towards today's scores.</p>
        </HowTo>
        <div className="segmented game-mode" role="group" aria-label="Which character">
          <button className={mode === 'today' ? 'on' : ''} aria-pressed={mode === 'today'} onClick={() => change('today')}>
            Today's character
          </button>
          <button className={mode === 'mine' ? 'on' : ''} aria-pressed={mode === 'mine'} onClick={() => change('mine')}>
            From your list
          </button>
        </div>
        {mode === 'today' ? <Game key="today" /> : <Game key="mine" mine />}
      </div>
    </div>
  )
}

/** One game. Today's comes from the server's daily state, and one from your list starts fresh each time. */
function Game({ mine = false }: { mine?: boolean }) {
  const [game, setGame] = useState<Mystery | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [miss, setMiss] = useState<GNode | null>(null) // the last wrong guess

  const load = useCallback(() => {
    setGame(null)
    setError(null)
    setMiss(null)
    ;(mine ? mysteryApi.mine() : mysteryApi.daily()).then(setGame, (e) => setError(errorText(e)))
  }, [mine])
  useEffect(load, [load])

  const close = (g: GNode) => g.key != null && !!game?.right_anime?.includes(g.key)
  const ties = (g: GNode) => game?.ties?.[String(g.key)] ?? []
  const tag = (g: GNode) => (close(g) ? ['right anime'] : ties(g).map((t) => SAME[t.kind]))

  const move = async (action: 'clue' | 'guess' | 'give_up', guess?: GNode) => {
    if (!game) return
    setBusy(true)
    setError(null)
    setMiss(null)
    try {
      const g = guess?.key ?? undefined
      const next = game.token ? await mysteryApi.moveMine(game.token, action, g) : await mysteryApi.move(action, g)
      setGame(next)
      if (action === 'guess' && next.correct === false && guess) setMiss(guess)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      {!game && !error && <p className="muted" role="status">{mine ? 'Picking a character from your list…' : "Loading today's clues…"}</p>}
      {game && (
        <>
          <ol className="mystery-clues">
            {game.clues.map((c, i) => (
              <li key={i} className={`${i === game.clues.length - 1 && !game.done ? 'new' : ''} ${game.done && i >= game.used ? 'unseen' : ''} ${i === game.branch ? 'branch-start' : ''}`}>
                {i === game.branch && <div className="mystery-branch">You have the anime. Now find the character.</div>}
                {c}
              </li>
            ))}
          </ol>
          {!game.done && (
            <>
              <div className="muted small-text">
                Clue {game.clues.length} of {game.total}
              </div>
              <GuessBox disabled={busy} exclude={new Set(game.guesses.map((g) => g.id))} onGuess={(n) => void move('guess', n)} />
              {miss && (
                <p className={close(miss) || ties(miss).length ? 'warn' : 'bad'}>
                  It isn't {miss.name}{close(miss) ? ', but the anime is right.' : '.'} {ties(miss).map((t) => t.text).join(' ')}
                </p>
              )}
              <div className="kmk-actions">
                <button onClick={() => void move('clue')} disabled={busy || game.clues.length >= game.total}>
                  Show another clue
                </button>
                <button className="link" onClick={() => void move('give_up')} disabled={busy}>
                  Give up
                </button>
              </div>
            </>
          )}
          {game.guesses.length > 0 && !game.solved && (
            <div className="mystery-guesses muted small-text">
              Guessed so far: {game.guesses.map((g) => (tag(g).length ? `${g.name} (${tag(g).join(' and ')})` : g.name)).join(', ')}
            </div>
          )}
          {game.done && game.answer && <Result game={game} onAnother={mine ? load : undefined} />}
        </>
      )}
      {error && (
        <>
          <p className="error" role="alert">{error}</p>
          {mine && game && (
            <button onClick={load} disabled={busy}>
              New character
            </button>
          )}
        </>
      )}
    </>
  )
}

function Result({ game, onAnother }: { game: Mystery; onAnother?: () => void }) {
  const used = game.solved ? game.used : null
  return (
    <div className="game-done mystery-done">
      <GameCard card={game.answer!} className={game.solved ? 'odd-answer' : ''} />
      <div>
        <h2>{game.solved ? `You got it with ${used} ${used === 1 ? 'clue' : 'clues'}` : `It was ${game.answer!.character.name}`}</h2>
        {game.summary && game.summary.players > 1 && (
          <>
            <p className="muted small-text">
              {game.summary.solved} of {game.summary.players} players got it today. Clues they needed:
            </p>
            <FieldBars rows={game.summary.by_clues} label={(v) => `${v} ${v === 1 ? 'clue' : 'clues'}`} mine={used} />
          </>
        )}
        <div className="kmk-actions">
          {onAnother && (
            <button className="primary" onClick={onAnother}>
              Another character
            </button>
          )}
          {game.graph && <ShowButton load={() => api.subgraph(game.graph!)} />}
        </div>
        {!onAnother && <p className="muted small-text">A new character comes at midnight UTC.</p>}
      </div>
    </div>
  )
}

/** Search box for a guess. It finds characters, and anime too: picking an anime lists its characters, main
 *  characters first, for when you know the show but not the name. Picking a character makes the guess. */
function GuessBox({ onGuess, disabled, exclude }: { onGuess: (n: GNode) => void; disabled: boolean; exclude: Set<string> }) {
  const [q, setQ] = useState('')
  const [results, setResults] = useState<{ characters: GNode[]; anime: GNode[] }>({ characters: [], anime: [] })
  const [show, setShow] = useState<{ anime: GNode; cast: GNode[] | null } | null>(null) // an anime picked from the search
  const [castError, setCastError] = useState<string | null>(null)
  const [active, setActive] = useState(0)
  const seq = useRef(0)
  const input = useRef<HTMLInputElement>(null)
  const wasDisabled = useRef(disabled)
  // A guess disables the box while it's checked. Put the cursor back afterwards, so the next guess can be typed.
  useEffect(() => {
    if (wasDisabled.current && !disabled) input.current?.focus()
    wasDisabled.current = disabled
  }, [disabled])

  useEffect(() => {
    const term = q.trim()
    if (show || term.length < 2) {
      setResults({ characters: [], anime: [] })
      return
    }
    const mine = ++seq.current
    const t = setTimeout(() => {
      api.search(term, 6, ['Character', 'Anime']).then(
        (r) => mine === seq.current && (setResults({ characters: r.results.Character ?? [], anime: r.results.Anime ?? [] }), setActive(0)),
        () => mine === seq.current && setResults({ characters: [], anime: [] }),
      )
    }, 200)
    return () => clearTimeout(t)
  }, [q, show])

  const openAnime = async (anime: GNode) => {
    setShow({ anime, cast: null })
    setCastError(null)
    setQ('')
    setActive(0)
    input.current?.focus()
    const castOf = (p: GraphPayload) => {
      const role = new Map(p.edges.filter((e) => e.type === 'HAS_CHARACTER').map((e) => [e.source === anime.id ? e.target : e.source, e.props.role]))
      return p.nodes.filter((n) => n.label === 'Character' && role.has(n.id))
        // Main characters first, then the best-known by MyAnimeList favourites
        .sort((a, b) => Number(role.get(b.id) === 'Main') - Number(role.get(a.id) === 'Main') || Number(b.props.favorites ?? 0) - Number(a.props.favorites ?? 0))
    }
    try {
      let cast = castOf(await api.neighbors(anime.id, { rels: ['HAS_CHARACTER'], limit: 300 }))
      if (!cast.length) cast = castOf(await api.expand(anime.id)) // not fetched from MyAnimeList yet
      setShow({ anime, cast })
    } catch (e) {
      setCastError(errorText(e))
    }
  }
  const back = () => {
    setShow(null)
    setCastError(null)
    input.current?.focus()
  }

  // In an anime's cast, typing filters the cast. Otherwise characters come first, then anime.
  const term = q.trim().toLowerCase()
  const items: { node: GNode; anime?: boolean }[] = show
    ? (show.cast ?? []).filter((n) => !exclude.has(n.id) && (!term || n.name.toLowerCase().includes(term))).map((node) => ({ node }))
    : [...results.characters.filter((n) => !exclude.has(n.id)).map((node) => ({ node })), ...results.anime.map((node) => ({ node, anime: true }))]

  const pick = (item: { node: GNode; anime?: boolean }) => {
    if (item.anime) {
      void openAnime(item.node)
      return
    }
    setQ('')
    setShow(null)
    setResults({ characters: [], anime: [] })
    onGuess(item.node)
  }

  return (
    <div className="guess-box">
      {show && (
        <div className="guess-show">
          <span>
            Characters in <strong>{show.anime.name}</strong>
          </span>
          <button className="link" onClick={back}>
            Back to search
          </button>
        </div>
      )}
      <input
        ref={input}
        type="search"
        role="combobox"
        aria-autocomplete="list"
        aria-expanded={items.length > 0}
        aria-controls="guess-list"
        aria-activedescendant={items[active] ? `guess-${active}` : undefined}
        placeholder={show ? 'Filter by name' : 'Name a character or an anime'}
        value={q}
        disabled={disabled}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown') setActive((a) => Math.min(a + 1, items.length - 1))
          else if (e.key === 'ArrowUp') setActive((a) => Math.max(a - 1, 0))
          else if (e.key === 'Enter' && items[active]) pick(items[active])
          else if (e.key === 'Escape' && show) back()
          else return
          e.preventDefault()
        }}
        aria-label="Guess a character"
      />
      {show && !show.cast && !castError && <p className="muted small-text" role="status">Loading the characters…</p>}
      {show && show.cast && !items.length && <p className="muted small-text">{show.cast.length ? 'No character by that name.' : 'No characters are listed for this anime.'}</p>}
      {castError && <p className="error" role="alert">{castError}</p>}
      {items.length > 0 && (
        <ul id="guess-list" role="listbox" aria-label="Matches" className={`guess-results ${show ? 'inline' : ''}`}>
          {items.map((it, i) => (
            <li key={it.node.id} role="none">
              <button id={`guess-${i}`} role="option" aria-selected={i === active} tabIndex={-1} className={i === active ? 'on' : ''} onClick={() => pick(it)}>
                {it.node.image_url ? <img src={it.node.image_url} alt="" /> : <span className="noimg" />}
                <span className="guess-name">{it.node.name}</span>
                {it.anime && <span className="guess-kind">Anime · see characters</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
