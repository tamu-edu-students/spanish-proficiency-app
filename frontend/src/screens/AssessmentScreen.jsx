import { useState, useEffect, useRef, useCallback } from 'react'
import axios from 'axios'
import { strings } from '../i18n'
import { fetchSpeech, playBuffer, stopSpeech, newAudioContext } from '../googleVoice'
import { formatTime, sleep, beep, clipExtension } from '../timing'
import { Results as GradedResult, AccentBar, TaskBody, MarkdownLite } from './GradingScreen'

// Pre / Practice / Post assessments in the BTLPT Spanish exam's format (TX190 prep manual):
// the exam's rules and per-item timings, with fewer items (~87 min). Sections run
// Listening → Oral → Reading → Writing. The server owns the clock and the answer key
// (spanish/assessments.py); this screen only paces items and saves answers as they happen.

const API = '/api/assessments'
const MAROON = '#500000'
const LETTERS = ['A', 'B', 'C', 'D']

// Prep manual timings, in seconds. Review/prep/answer windows stretch with the student's
// extended-time multiplier; recordings and audio don't.
const LISTEN_PREVIEW = 40
const LISTEN_ANSWER = 20
const ORAL = {
  conversation: { review: 30, turn: 20 },
  qa:           { review: 15, prepare: 60, answer: 60 },
  presentation: { review: 45, prepare: 120, answer: 120 },
  situation:    { review: 60, prepare: 120, answer: 120 },
}
// Writing minimums from the prep manual (letter/memo/email 50; essay and lesson plan 150).
const WORD_MIN = { correspondence: 50, opinion: 150, lesson_plan: 150 }
const DOMAIN_WEIGHTS = { listening: 21, oral: 29, reading: 26, writing: 24 }
const POLL_MS = 5000

const card = { background: '#fff', border: '1px solid #e0e0e0', padding: '18px 20px', marginBottom: '14px' }
const label = { fontFamily: "'Oswald', sans-serif", textTransform: 'uppercase', letterSpacing: '0.08em', fontSize: '13px', color: '#666', margin: '0 0 6px' }
const heading = { fontFamily: "'Oswald', sans-serif", textTransform: 'uppercase', letterSpacing: '0.06em', color: MAROON, fontSize: '18px', margin: '0 0 8px' }
const primary = (enabled = true) => ({
  padding: '12px 28px', background: enabled ? MAROON : '#ccc', color: '#fff', border: 'none',
  fontFamily: "'Oswald', sans-serif", textTransform: 'uppercase', letterSpacing: '0.08em', fontSize: '15px',
  cursor: enabled ? 'pointer' : 'not-allowed', minHeight: '44px',
})
const outline = { ...primary(), background: '#fff', color: MAROON, border: `1px solid ${MAROON}` }

const fill = (text, n) => text.replace('{n}', n)
const wordCount = text => (text.trim().match(/\S+/g) || []).length

function api(sessionId) {
  return {
    get: url => axios.get(`${API}/${url}`, { params: { session_id: sessionId } }),
    post: (url, data) => axios.post(`${API}/${url}`, { session_id: sessionId, ...data }),
  }
}

// ── Shared bits ──────────────────────────────────────────────────────────────

// Seconds left on a countdown that started now; calls onExpire once at zero. Keyed by the
// caller (a new countdown per section / per item), so it never needs resetting.
function useCountdown(seconds, onExpire) {
  const [left, setLeft] = useState(seconds)
  const expireRef = useRef(onExpire)
  useEffect(() => { expireRef.current = onExpire })
  useEffect(() => {
    const end = Date.now() + seconds * 1000
    const id = setInterval(() => {
      const remaining = Math.max(0, Math.ceil((end - Date.now()) / 1000))
      setLeft(remaining)
      if (remaining === 0) {
        clearInterval(id)
        expireRef.current?.()
      }
    }, 250)
    return () => clearInterval(id)
  }, [seconds])
  return left
}

// The section clock (Reading, Writing), with spoken warnings at 5 and 1 minutes left.
function SectionTimer({ seconds, onExpire, t }) {
  const left = useCountdown(seconds, onExpire)
  const warning = left <= 60 ? t.asmtOneMin : left <= 300 ? t.asmtFiveMin : ''
  return (
    <div style={{ textAlign: 'right' }}>
      <span style={{ ...label, margin: 0 }}>{t.asmtTimeLeft} </span>
      <span style={{ fontSize: '20px', fontWeight: 700, color: left <= 60 ? '#b00' : MAROON }}>{formatTime(left)}</span>
      <p role="status" className="sr-only">{warning}</p>
    </div>
  )
}

// One step's countdown bar (preview, prepare, speak, answer).
function StepClock({ left, total, recording }) {
  const color = recording ? '#b00' : MAROON
  return (
    <div style={{ marginTop: '10px' }}>
      <span style={{ fontSize: '22px', fontWeight: 700, color }}>{formatTime(left)}</span>
      <div style={{ height: '6px', background: '#eee', borderRadius: '3px', marginTop: '6px' }}>
        <div style={{ height: '100%', width: `${total ? (left / total) * 100 : 0}%`, background: color, borderRadius: '3px', transition: 'width 0.25s linear' }} />
      </div>
    </div>
  )
}

function Choices({ question, value, onChoose, disabled }) {
  return (
    <div role="radiogroup" aria-label={question.question} lang="es" style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
      {question.options.map((option, i) => {
        const on = value === option
        return (
          <button
            key={option}
            role="radio"
            aria-checked={on}
            disabled={disabled}
            onClick={() => onChoose(option)}
            style={{ padding: '12px 14px', background: on ? '#f9f0f0' : '#fff', border: `${on ? 2 : 1}px solid ${on ? MAROON : '#8a8a8a'}`, color: '#333', fontSize: '15px', textAlign: 'left', cursor: disabled ? 'default' : 'pointer', display: 'flex', gap: '10px', alignItems: 'center' }}
          >
            <span aria-hidden="true" style={{ width: '24px', height: '24px', borderRadius: '50%', flexShrink: 0, background: on ? MAROON : '#f0f0f0', color: on ? '#fff' : '#666', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: '13px' }}>
              {LETTERS[i]}
            </span>
            {option}
          </button>
        )
      })}
    </div>
  )
}

// A wait the runner can watch tick by: resolves after `seconds`, or early via skipRef.
function useStepClock(cancelledRef) {
  const [clock, setClock] = useState({ left: 0, total: 0 })
  const skipRef = useRef(null)
  const wait = useCallback(seconds => new Promise(resolve => {
    const end = Date.now() + seconds * 1000
    setClock({ left: Math.ceil(seconds), total: seconds })
    const done = () => { clearInterval(id); skipRef.current = null; resolve() }
    const id = setInterval(() => {
      const left = Math.max(0, Math.ceil((end - Date.now()) / 1000))
      setClock({ left, total: seconds })
      if (left === 0 || cancelledRef.current) done()
    }, 250)
    skipRef.current = done
  }), [cancelledRef])
  return { clock, wait, skip: () => skipRef.current?.() }
}

// ── Listening ────────────────────────────────────────────────────────────────

function ListeningSection({ attempt, save, onDone, sessionId, t }) {
  const selections = attempt.form.listening
  const mult = attempt.time_multiplier
  const [answers, setAnswers] = useState(attempt.answers)
  const [view, setView] = useState({ step: 'intro', sel: 0, q: 0, progress: 0 })
  const [error, setError] = useState('')
  const cancelledRef = useRef(false)
  const audioRef = useRef(null)
  const { clock, wait, skip } = useStepClock(cancelledRef)

  useEffect(() => () => { cancelledRef.current = true; audioRef.current?.pause() }, [])

  const unanswered = s => selections[s].questions.some((_, q) => !answers[`L${s + 1}_${q + 1}`])

  function play(url) {
    return new Promise(resolve => {
      const audio = audioRef.current
      audio.src = url
      audio.ontimeupdate = () => audio.duration && setView(v => ({ ...v, progress: audio.currentTime / audio.duration }))
      audio.onended = () => resolve(true)
      audio.onerror = () => resolve(false)
      audio.play().catch(() => resolve(false))
    })
  }

  async function run() {
    // the same element for every play: once started by this click, later plays aren't blocked
    audioRef.current = new Audio()
    // on resume, continue with the first selection that still has unanswered questions
    const first = selections.findIndex((_, s) => unanswered(s))
    // Each clip is downloaded once and played from memory both times, so a slow network or
    // a server without range requests can't stall the second listening. The next clip
    // downloads while this one plays.
    const download = s => s < selections.length
      ? axios.get(`${API}/${attempt.id}/listening/${s + 1}/`, { params: { session_id: sessionId }, responseType: 'blob' })
          .then(res => URL.createObjectURL(res.data)).catch(() => null)
      : null
    let next = first === -1 ? null : download(first)
    for (let s = Math.max(first, 0); first !== -1 && s < selections.length; s++) {
      const url = await next
      next = download(s + 1)
      if (s > first) {
        setView({ step: 'gap', sel: s, q: 0, progress: 0 })
        await sleep(3000)
      }
      for (const step of ['play1', 'preview', 'play2']) {
        if (cancelledRef.current) return
        setView({ step, sel: s, q: 0, progress: 0 })
        if (step === 'preview') {
          await wait(LISTEN_PREVIEW * mult)
        } else if (!url || !(await play(url))) {
          setError(t.listeningAudioFailed)
        }
      }
      for (let q = 0; q < selections[s].questions.length; q++) {
        if (cancelledRef.current) return
        setView({ step: 'answer', sel: s, q, progress: 0 })
        await wait(LISTEN_ANSWER * mult)
      }
    }
    if (!cancelledRef.current) onDone()
  }

  function choose(item, option) {
    setAnswers(a => ({ ...a, [item]: option }))
    save(item, option)
  }

  const selection = selections[view.sel]
  const { step } = view
  return (
    <div>
      <div style={card}>
        <p style={label}>{t.asmtSelection} {view.sel + 1} {t.of} {selections.length}</p>
        {step === 'intro' ? (
          <>
            <p style={{ lineHeight: 1.6, margin: '0 0 14px' }}>{t.asmtListeningDirections}</p>
            <button onClick={() => { setView(v => ({ ...v, step: 'play1' })); run() }} style={primary()}>{t.asmtStartSection}</button>
          </>
        ) : (
          <div role="status" aria-live="polite">
            <p style={{ fontSize: '18px', fontWeight: 600, color: MAROON, margin: 0 }}>
              {step === 'gap' && t.asmtNextSelection}
              {step === 'play1' && `🔊 ${t.asmtFirstListening}`}
              {step === 'preview' && t.asmtPreview}
              {step === 'play2' && `🔊 ${t.asmtSecondListening}`}
              {step === 'answer' && `${t.question} ${view.q + 1} ${t.of} ${selection.questions.length}`}
            </p>
          </div>
        )}
        {(step === 'play1' || step === 'play2') && (
          <div style={{ height: '6px', background: '#eee', borderRadius: '3px', marginTop: '12px' }}>
            <div style={{ height: '100%', width: `${view.progress * 100}%`, background: MAROON, borderRadius: '3px', transition: 'width 0.25s linear' }} />
          </div>
        )}
        {(step === 'preview' || step === 'answer') && <StepClock left={clock.left} total={clock.total} />}
        {error && <p role="alert" style={{ color: '#b00', marginTop: '10px' }}>{error}</p>}
      </div>

      {step === 'preview' && selection.questions.map((q, i) => (
        <div key={i} style={card}>
          <p style={label}>{t.question} {i + 1}</p>
          <p lang="es" style={{ margin: '0 0 8px', fontSize: '16px' }}>{q.question}</p>
          <ul lang="es" style={{ margin: 0, paddingLeft: '20px', color: '#444' }}>
            {q.options.map((o, j) => <li key={o}>{LETTERS[j]}. {o}</li>)}
          </ul>
        </div>
      ))}

      {step === 'answer' && (() => {
        const item = `L${view.sel + 1}_${view.q + 1}`
        const q = selection.questions[view.q]
        return (
          <div style={card}>
            {/* keyed per question: each one mounts fresh and takes focus, so a screen reader
                lands on the new question when the clock moves on */}
            <p key={item} ref={el => el?.focus()} tabIndex={-1} lang="es" style={{ fontSize: '17px', margin: '0 0 12px', lineHeight: 1.5 }}>{q.question}</p>
            <Choices question={q} value={answers[item]} onChoose={o => choose(item, o)} />
            <button onClick={skip} disabled={!answers[item]} style={{ ...primary(!!answers[item]), marginTop: '14px' }}>{t.nextQuestion}</button>
          </div>
        )
      })()}
    </div>
  )
}

// ── Oral ─────────────────────────────────────────────────────────────────────

function OralSection({ attempt, onDone, sessionId, t }) {
  const mult = attempt.time_multiplier
  const tasks = attempt.form.oral
  const [view, setView] = useState({ step: 'intro', task: tasks.findIndex(o => !attempt.recorded.includes(`O_${o.type}`)), line: '' })
  const [uploadError, setUploadError] = useState(null)   // { retry } when a recording failed to save
  const [micError, setMicError] = useState('')
  const cancelledRef = useRef(false)
  const streamRef = useRef(null)
  const ctxRef = useRef(null)
  const sourceRef = useRef(null)
  const recorderRef = useRef(null)
  const { clock, wait } = useStepClock(cancelledRef)

  function release() {
    stopSpeech(sourceRef)
    if (recorderRef.current && recorderRef.current.state !== 'inactive') recorderRef.current.stop()
    streamRef.current?.getTracks().forEach(track => track.stop())
    ctxRef.current?.close().catch(() => {})
  }
  useEffect(() => () => { cancelledRef.current = true; release() }, [])

  // Speak a line in the Google voice (prefetched), or show it if no voice could be loaded.
  async function say(buffer, text) {
    if (buffer) {
      await playBuffer(ctxRef.current, buffer, sourceRef)
    } else {
      setView(v => ({ ...v, line: text }))
      await sleep(Math.max(4000, text.length * 70))
      setView(v => ({ ...v, line: '' }))
    }
  }

  // Record for `seconds`. One recorder per task, paused between answers, so the two
  // Q&A answers arrive as one recording (as the grader expects). `fresh` starts a new one.
  async function record(seconds, fresh) {
    let recorder = recorderRef.current
    if (fresh || !recorder || recorder.state === 'inactive') {
      const chunks = []
      recorder = new MediaRecorder(streamRef.current)
      recorder.ondataavailable = e => chunks.push(e.data)
      recorder.finished = new Promise(resolve => {
        recorder.onstop = () => resolve(new Blob(chunks, { type: recorder.mimeType || 'audio/webm' }))
      })
      recorderRef.current = recorder
      recorder.start()
    } else {
      recorder.resume()
    }
    await wait(seconds)
    if (recorder.state === 'recording') recorder.pause()
    return recorder
  }

  async function finishRecording(recorder) {
    if (recorder.state !== 'inactive') recorder.stop()
    return recorder.finished
  }

  async function upload(item, clips) {
    const form = new FormData()
    form.append('session_id', sessionId)
    form.append('item', item)
    if (clips.length > 1) clips.forEach((clip, i) => form.append(`audio_${i + 1}`, clip, `turn-${i + 1}.${clipExtension(clip.type)}`))
    else form.append('audio', clips[0], `recording.${clipExtension(clips[0].type)}`)
    for (let tries = 0; tries < 3; tries++) {
      try {
        await axios.post(`${API}/${attempt.id}/audio/`, form)
        return true
      } catch (e) {
        if (e.response?.status === 409 || e.response?.status === 400) return true   // already saved / section over
        await sleep(2000 * (tries + 1))
      }
    }
    return false
  }

  async function runTask(task) {
    const timing = ORAL[task.type]
    const step = (name, extra = {}) => setView(v => ({ ...v, step: name, ...extra }))
    let clips
    if (task.type === 'conversation') {
      step('review')
      const voices = fetchSpeech(ctxRef.current, task.turns, undefined, task.shown || task.task.spanish).catch(() => null)
      await wait(timing.review * mult)
      const buffers = (await voices)?.buffers
      clips = []
      for (let i = 0; i < task.turns.length; i++) {
        if (cancelledRef.current) return
        step('listen', { turn: i })
        await say(buffers?.[i], task.turns[i])
        await beep(ctxRef.current)
        step('speak', { turn: i })
        clips.push(await finishRecording(await record(timing.turn, true)))
        await beep(ctxRef.current)
      }
    } else if (task.type === 'qa') {
      step('review')
      const voices = fetchSpeech(ctxRef.current, task.questions, undefined, task.shown || task.task.spanish).catch(() => null)
      await wait(timing.review * mult)
      const buffers = (await voices)?.buffers
      let recorder = null
      for (let i = 0; i < task.questions.length; i++) {
        if (cancelledRef.current) return
        step('listen', { turn: i })
        await say(buffers?.[i], task.questions[i])
        step('prepare', { turn: i })
        await wait(timing.prepare * mult)
        step('listen', { turn: i })
        await say(buffers?.[i], task.questions[i])
        await beep(ctxRef.current)
        step('speak', { turn: i })
        recorder = await record(timing.answer, i === 0)
        await beep(ctxRef.current)
      }
      clips = [await finishRecording(recorder)]
    } else {
      step('review')
      await wait(timing.review * mult)
      step('prepare')
      await wait(timing.prepare * mult)
      await beep(ctxRef.current)
      step('speak')
      const recorder = await record(timing.answer, true)
      await beep(ctxRef.current)
      clips = [await finishRecording(recorder)]
    }
    return clips
  }

  async function start() {
    setMicError('')
    try {
      streamRef.current = await navigator.mediaDevices.getUserMedia({ audio: true })
    } catch {
      setMicError(t.micDenied)
      return
    }
    ctxRef.current = newAudioContext()   // created in the click, so it may play sound
    const uploads = []
    for (let i = view.task; i >= 0 && i < tasks.length; i++) {
      if (cancelledRef.current) return
      if (attempt.recorded.includes(`O_${tasks[i].type}`)) continue
      setView({ step: 'review', task: i, line: '', turn: 0 })
      const clips = await runTask(tasks[i])
      if (!clips) return
      // saved in the background while the next task runs, as the exam moves straight on
      uploads.push({ item: `O_${tasks[i].type}`, clips, done: upload(`O_${tasks[i].type}`, clips) })
    }
    release()
    setView(v => ({ ...v, step: 'saving' }))
    await finishUploads(uploads)
  }

  async function finishUploads(uploads) {
    const failed = []
    for (const u of uploads) if (!(await u.done)) failed.push(u)
    if (failed.length) {
      setUploadError({ retry: () => {
        setUploadError(null)
        finishUploads(failed.map(u => ({ ...u, done: upload(u.item, u.clips) })))
      } })
      return
    }
    if (!cancelledRef.current) onDone()
  }

  if (view.task === -1) {
    // every task already recorded (resumed after the last one)
    return (
      <div style={card}>
        <button onClick={onDone} style={primary()}>{t.asmtFinishSection}</button>
      </div>
    )
  }

  const task = tasks[view.task]
  const recording = view.step === 'speak'
  const status = {
    review: t.asmtReviewInfo, prepare: t.asmtPrepare, listen: `🔊 ${t.asmtListenNow}`,
    speak: `🎙 ${t.asmtSpeakNow}`, saving: t.asmtUploading,
  }[view.step]
  const turnLabel = task.type === 'conversation' ? `${t.asmtTurn} ${(view.turn ?? 0) + 1} ${t.of} ${task.turns.length}`
    : task.type === 'qa' ? `${t.question} ${(view.turn ?? 0) + 1} ${t.of} 2` : ''

  return (
    <div>
      {view.step === 'intro' ? (
        <div style={card}>
          <p style={{ lineHeight: 1.6, margin: '0 0 14px' }}>{t.asmtOralDirections}</p>
          <button onClick={start} style={primary()}>{t.asmtMicStart}</button>
          {micError && <p role="alert" style={{ color: '#b00', marginTop: '10px' }}>{micError}</p>}
        </div>
      ) : (
        <>
          <div style={{ ...card, border: `2px solid ${recording ? '#b00' : MAROON}` }}>
            <p style={label}>{t.asmtOralTypes[task.type]} · {view.task + 1} {t.of} {tasks.length}</p>
            <div role="status" aria-live="polite">
              <p style={{ fontSize: '18px', fontWeight: 600, color: recording ? '#b00' : MAROON, margin: 0 }}>
                {status}{turnLabel && (view.step === 'listen' || view.step === 'speak' || view.step === 'prepare') ? ` · ${turnLabel}` : ''}
              </p>
            </div>
            {['review', 'prepare', 'speak'].includes(view.step) && <StepClock left={clock.left} total={clock.total} recording={recording} />}
            {view.line && <p lang="es" style={{ marginTop: '10px', color: MAROON, fontSize: '17px' }}>{view.line}</p>}
          </div>
          {view.step !== 'saving' && (
            <div style={card}>
              <p style={{ lineHeight: 1.6, margin: '0 0 12px', color: '#444' }}>{t.asmtOralTaskDirections[task.type]}</p>
              {task.shown != null
                ? <MarkdownLite lang="es" text={task.shown} style={{ color: MAROON }} />
                : <TaskBody task={task.task} t={t} style={{ color: MAROON }} />}
            </div>
          )}
        </>
      )}
      {uploadError && (
        <div role="alert" style={{ ...card, borderColor: '#b00' }}>
          <p style={{ color: '#b00', margin: '0 0 10px' }}>{t.asmtUploadFailed}</p>
          <button onClick={uploadError.retry} style={primary()}>{t.asmtRetry}</button>
        </div>
      )}
    </div>
  )
}

// ── Reading ──────────────────────────────────────────────────────────────────

function ReadingSection({ attempt, save, onFinish, t }) {
  const passages = attempt.form.reading
  const [answers, setAnswers] = useState(attempt.answers)
  const [flags, setFlags] = useState({})
  const [current, setCurrent] = useState(0)
  const ids = passages.flatMap((p, i) => p.questions.map((_, q) => `R${i + 1}_${q + 1}`))
  const unanswered = ids.filter(id => !answers[id]).length

  function choose(item, option) {
    setAnswers(a => ({ ...a, [item]: option }))
    save(item, option)
  }

  function finish() {
    const msg = unanswered ? fill(t.asmtConfirmUnanswered, unanswered) : t.asmtConfirmFinish
    if (window.confirm(msg)) onFinish()
  }

  const passage = passages[current]
  return (
    <div>
      <div style={{ ...card, display: 'flex', justifyContent: 'space-between', gap: '12px', flexWrap: 'wrap', alignItems: 'center' }}>
        <p style={{ margin: 0, lineHeight: 1.6, flex: '1 1 300px' }}>{t.asmtReadingDirections}</p>
        <SectionTimer seconds={attempt.seconds_left} onExpire={onFinish} t={t} />
      </div>

      {/* Navigator: passages, with answered/flagged counts */}
      <nav aria-label={t.asmtPassage} style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', marginBottom: '14px' }}>
        {passages.map((p, i) => {
          const pid = p.questions.map((_, q) => `R${i + 1}_${q + 1}`)
          const done = pid.filter(id => answers[id]).length
          const flagged = pid.some(id => flags[id])
          return (
            <button key={i} onClick={() => setCurrent(i)} aria-current={current === i ? 'true' : undefined}
              style={{ ...outline, background: current === i ? MAROON : '#fff', color: current === i ? '#fff' : MAROON, padding: '8px 14px' }}>
              {t.asmtPassage} {i + 1} · {done}/{pid.length}{flagged ? ' ⚑' : ''}
            </button>
          )
        })}
      </nav>

      <div style={{ display: 'flex', gap: '16px', flexWrap: 'wrap', alignItems: 'flex-start' }}>
        <article lang="es" style={{ ...card, flex: '1 1 380px', lineHeight: 1.75, fontSize: '16px', maxHeight: '75vh', overflowY: 'auto' }} tabIndex={0} aria-label={`${t.asmtPassage} ${current + 1}`}>
          {passage.passage.split(/\n+/).map((para, i) => <p key={i} style={{ margin: '0 0 12px' }}>{para}</p>)}
        </article>
        <div style={{ flex: '1 1 340px' }}>
          {passage.questions.map((q, i) => {
            const item = `R${current + 1}_${i + 1}`
            return (
              <div key={item} style={card}>
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: '8px' }}>
                  <p style={label}>{t.question} {i + 1}</p>
                  <button onClick={() => setFlags(f => ({ ...f, [item]: !f[item] }))} aria-pressed={!!flags[item]}
                    style={{ background: 'none', border: 'none', color: MAROON, cursor: 'pointer', fontSize: '14px', textDecoration: 'underline', minHeight: '24px' }}>
                    {flags[item] ? `⚑ ${t.asmtFlagged}` : t.asmtFlag}
                  </button>
                </div>
                <p lang="es" style={{ margin: '0 0 10px', fontSize: '16px', lineHeight: 1.5 }}>{q.question}</p>
                <Choices question={q} value={answers[item]} onChoose={o => choose(item, o)} />
              </div>
            )
          })}
          <p style={{ color: '#666', fontSize: '14px' }}>{ids.length - unanswered}/{ids.length} {t.asmtAnswered}</p>
          <button onClick={finish} style={primary()}>{t.asmtFinishSection}</button>
        </div>
      </div>
    </div>
  )
}

// ── Writing ──────────────────────────────────────────────────────────────────

function WritingSection({ attempt, save, onFinish, t }) {
  const tasks = attempt.form.writing
  const [texts, setTexts] = useState(() => Object.fromEntries(tasks.map((_, i) => [`W${i + 1}`, attempt.answers[`W${i + 1}`] || ''])))
  const [current, setCurrent] = useState(0)
  const [saving, setSaving] = useState('')        // '' | 'saving' | 'saved'
  const timersRef = useRef({})
  const latestRef = useRef(texts)
  const areaRef = useRef(null)
  const item = `W${current + 1}`

  // autosave each task 1.5 s after typing stops
  function update(value) {
    setTexts(prev => {
      const next = { ...prev, [item]: value }
      latestRef.current = next
      return next
    })
    setSaving('saving')
    clearTimeout(timersRef.current[item])
    timersRef.current[item] = setTimeout(() => flushOne(item), 1500)
  }

  async function flushOne(id) {
    clearTimeout(timersRef.current[id])
    delete timersRef.current[id]
    await save(id, latestRef.current[id])
    if (!Object.keys(timersRef.current).length) setSaving('saved')
  }

  async function flush() {
    await Promise.all(Object.keys(timersRef.current).map(flushOne))
  }

  useEffect(() => () => Object.values(timersRef.current).forEach(clearTimeout), [])

  async function finish(confirmFirst) {
    if (confirmFirst && !window.confirm(t.asmtConfirmFinish)) return
    await flush()
    onFinish()
  }

  const task = tasks[current]
  const words = wordCount(texts[item])
  const min = WORD_MIN[task.type]
  return (
    <div>
      <div style={{ ...card, display: 'flex', justifyContent: 'space-between', gap: '12px', flexWrap: 'wrap', alignItems: 'center' }}>
        <p style={{ margin: 0, lineHeight: 1.6, flex: '1 1 300px' }}>{t.asmtWritingDirections}</p>
        <SectionTimer seconds={attempt.seconds_left} onExpire={() => finish(false)} t={t} />
      </div>

      <nav aria-label={t.asmtTask} style={{ display: 'flex', gap: '8px', flexWrap: 'wrap', marginBottom: '14px' }}>
        {tasks.map((w, i) => (
          <button key={i} onClick={() => setCurrent(i)} aria-current={current === i ? 'true' : undefined}
            style={{ ...outline, background: current === i ? MAROON : '#fff', color: current === i ? '#fff' : MAROON, padding: '8px 14px' }}>
            {t.asmtTask} {i + 1}: {t.asmtWritingTypes[w.type]}
          </button>
        ))}
      </nav>

      <div style={card}>
        <TaskBody task={task.task} t={t} style={{ color: MAROON }} fieldGrid={task.type === 'lesson_plan'} />
      </div>
      <div style={card}>
        <AccentBar t={t} targetRef={areaRef} onInsert={update} />
        <textarea
          ref={areaRef}
          lang="es"
          value={texts[item]}
          onChange={e => update(e.target.value)}
          aria-label={`${t.asmtTask} ${current + 1}: ${t.asmtWritingTypes[task.type]}`}
          rows={16}
          spellCheck={false}
          style={{ width: '100%', padding: '12px', border: '1px solid #c8c8c8', fontSize: '16px', lineHeight: 1.6, fontFamily: 'inherit', resize: 'vertical', boxSizing: 'border-box' }}
        />
        <div style={{ display: 'flex', justifyContent: 'space-between', color: '#666', fontSize: '14px', marginTop: '6px' }}>
          <span style={{ color: words < min ? '#7B2323' : '#085041' }}>{words} {t.asmtWords} ({t.asmtMinimum} {min})</span>
          <span role="status">{saving === 'saving' ? t.asmtSaving : saving === 'saved' ? t.asmtSaved : ''}</span>
        </div>
      </div>
      <button onClick={() => finish(true)} style={primary()}>{t.asmtFinishSection}</button>
    </div>
  )
}

// ── Runner ───────────────────────────────────────────────────────────────────

function Runner({ initial, sessionId, onFinished, t, lang }) {
  const [attempt, setAttempt] = useState(initial)
  const [error, setError] = useState('')
  const closingRef = useRef(false)
  const client = api(sessionId)

  const reload = useCallback(async () => {
    const res = await api(sessionId).get(`${initial.id}/`)
    setAttempt(res.data)
    if (res.data.finished) onFinished(res.data.id)
  }, [initial.id, sessionId, onFinished])

  async function save(item, value) {
    try {
      await client.post(`${attempt.id}/answer/`, { item, value })
    } catch (e) {
      if (e.response?.status === 409) reload()   // section already closed by the clock
      else setError(t.asmtUploadFailed)
    }
  }

  async function closeSection() {
    if (closingRef.current) return
    closingRef.current = true
    try {
      const res = await client.post(`${attempt.id}/next/`, { section: attempt.section })
      setAttempt(res.data)
      if (res.data.finished) onFinished(res.data.id)
    } catch {
      setError(t.asmtUploadFailed)
    } finally {
      closingRef.current = false
    }
  }

  const index = attempt.sections.indexOf(attempt.section)
  const props = { attempt, save, sessionId, t, lang }
  return (
    <div>
      <div style={{ marginBottom: '14px' }}>
        <p style={label}>{t.asmtSection} {index + 1} {t.of} {attempt.sections.length}</p>
        <h2 key={attempt.section} ref={el => el?.focus()} tabIndex={-1} style={heading}>{t.asmtSections[attempt.section]}</h2>
        <div style={{ display: 'flex', gap: '4px' }} aria-hidden="true">
          {attempt.sections.map((s, i) => (
            <div key={s} style={{ flex: 1, height: '5px', background: i <= index ? MAROON : '#e5dada' }} />
          ))}
        </div>
      </div>
      {error && <p role="alert" style={{ color: '#b00' }}>{error}</p>}
      {attempt.section === 'listening' && <ListeningSection key="l" {...props} onDone={closeSection} />}
      {attempt.section === 'oral' && <OralSection key="o" {...props} onDone={closeSection} />}
      {attempt.section === 'reading' && <ReadingSection key="r" {...props} onFinish={closeSection} />}
      {attempt.section === 'writing' && <WritingSection key="w" {...props} onFinish={closeSection} />}
    </div>
  )
}

// ── Results ──────────────────────────────────────────────────────────────────

const pct = v => (v == null ? '—' : `${Math.round(v)}%`)

function McReview({ blocks, prefix, answers, t, renderSource }) {
  return blocks.map((block, i) => (
    <details key={i} style={{ ...card, padding: '12px 16px' }}>
      <summary style={{ cursor: 'pointer', color: MAROON, fontWeight: 600 }}>
        {renderSource.title(block, i)} · {block.questions.filter((q, j) => answers[`${prefix}${i + 1}_${j + 1}`] === q.answer).length}/{block.questions.length}
      </summary>
      <div style={{ marginTop: '10px' }}>{renderSource.body(block, i)}</div>
      {block.questions.map((q, j) => {
        const mine = answers[`${prefix}${i + 1}_${j + 1}`]
        const right = mine === q.answer
        return (
          <div key={j} style={{ borderTop: '1px solid #f0e8e8', paddingTop: '10px', marginTop: '10px' }}>
            <p lang="es" style={{ margin: '0 0 6px', fontWeight: 600 }}>{j + 1}. {q.question}</p>
            <p lang="es" style={{ margin: '0 0 4px', color: right ? '#085041' : '#7B2323' }}>
              <span aria-hidden="true">{right ? '✓' : '✗'} </span>{t.asmtYourAnswer}: {mine || t.asmtNoAnswer}
              <span className="sr-only">{right ? t.correct : t.incorrect}</span>
            </p>
            {!right && <p lang="es" style={{ margin: '0 0 4px', color: '#085041' }}>{t.asmtCorrectAnswer}: {q.answer}</p>}
            {q.explanation && <p lang="es" style={{ margin: 0, color: '#555', fontSize: '14px' }}>{q.explanation}</p>}
          </div>
        )
      })}
    </details>
  ))
}

function ResultsView({ attemptId, sessionId, onBack, t, lang }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let timer
    let stopped = false
    async function load() {
      try {
        const res = await api(sessionId).get(`${attemptId}/results/`)
        if (stopped) return
        setData(res.data)
        if (Object.values(res.data.domains).some(d => d.pending)) timer = setTimeout(load, POLL_MS)
      } catch {
        if (!stopped) setError(t.asmtLoadFailed)
      }
    }
    load()
    return () => { stopped = true; clearTimeout(timer) }
  }, [attemptId, sessionId, t])

  if (error) return <p role="alert" style={{ color: '#b00' }}>{error}</p>
  if (!data) return <p role="status">{t.asmtLoading}</p>

  const { form, answers, responses, domains, pre } = data
  const grading = Object.values(domains).some(d => d.pending)
  const order = ['listening', 'oral', 'reading', 'writing']
  const th = { textAlign: 'left', padding: '8px', borderBottom: `2px solid ${MAROON}`, fontFamily: "'Oswald', sans-serif", textTransform: 'uppercase', letterSpacing: '0.06em', fontSize: '13px' }
  const td = { padding: '8px', borderBottom: '1px solid #eee' }
  const kindName = { pre: t.asmtPre, post: t.asmtPost, practice: t.asmtPractice }[data.kind]

  return (
    <div>
      <button onClick={onBack} style={{ ...outline, padding: '6px 14px', marginBottom: '14px' }}>← {t.asmtBackHome}</button>
      <h2 style={heading}>{t.asmtResultsTitle}: {kindName}{data.kind === 'practice' ? ` ${data.form_id.split('_')[1]}` : ''}</h2>

      <div style={card}>
        <p style={label}>{t.asmtOverall}</p>
        <p style={{ fontSize: '36px', fontWeight: 700, color: MAROON, margin: '0 0 8px' }}>{pct(data.overall)}</p>
        {grading && <p role="status" style={{ color: '#666', margin: '0 0 8px' }}>{t.asmtGrading}</p>}
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '15px' }}>
          <thead>
            <tr>
              <th scope="col" style={th}>{t.asmtSection}</th>
              <th scope="col" style={th}>{t.asmtWeight}</th>
              <th scope="col" style={th}>{t.asmtScore}</th>
              {pre && <th scope="col" style={th}>{t.asmtPreColumn}</th>}
              {pre && <th scope="col" style={th}>{t.asmtChange}</th>}
            </tr>
          </thead>
          <tbody>
            {order.map(key => {
              const d = domains[key]
              const before = pre?.domains[key]?.percent
              const change = d.percent != null && before != null ? Math.round(d.percent - before) : null
              return (
                <tr key={key}>
                  <th scope="row" style={{ ...td, textAlign: 'left', fontWeight: 400 }}>{t.asmtSections[key]}</th>
                  <td style={td}>{DOMAIN_WEIGHTS[key]}%</td>
                  <td style={td}>{d.pending ? t.asmtGradingItem : `${pct(d.percent)} (${d.earned}/${d.possible})`}</td>
                  {pre && <td style={td}>{pct(before)}</td>}
                  {pre && <td style={td}>{change == null ? '—' : `${change > 0 ? '+' : ''}${change}`}</td>}
                </tr>
              )
            })}
            {pre && (
              <tr>
                <th scope="row" style={{ ...td, textAlign: 'left' }}>{t.asmtOverall}</th>
                <td style={td}>100%</td>
                <td style={td}>{pct(data.overall)}</td>
                <td style={td}>{pct(pre.overall)}</td>
                <td style={td}>{data.overall != null && pre.overall != null ? `${data.overall - pre.overall > 0 ? '+' : ''}${Math.round(data.overall - pre.overall)}` : '—'}</td>
              </tr>
            )}
          </tbody>
        </table>
        <p style={{ color: '#666', fontSize: '13px', margin: '12px 0 0', lineHeight: 1.5 }}>{t.asmtScoreNote}</p>
      </div>

      <h3 style={heading}>{t.asmtSections.listening}</h3>
      <McReview blocks={form.listening} prefix="L" answers={answers} t={t} renderSource={{
        title: (s, i) => `${t.asmtSelection} ${i + 1}: ${s.title}`,
        body: (s, i) => (
          <>
            <audio controls preload="none" src={`${API}/${data.id}/listening/${i + 1}/?session_id=${encodeURIComponent(sessionId)}`} style={{ width: '100%' }} />
            <details style={{ marginTop: '8px' }}>
              <summary style={{ cursor: 'pointer', color: MAROON }}>{t.asmtTranscript}</summary>
              <div lang="es" style={{ marginTop: '8px', lineHeight: 1.6 }}>
                {s.script.map((line, j) => <p key={j} style={{ margin: '0 0 6px' }}><strong>{line.speaker}:</strong> {line.text}</p>)}
              </div>
            </details>
          </>
        ),
      }} />

      <h3 style={heading}>{t.asmtSections.oral}</h3>
      {form.oral.map(o => {
        const r = responses[`O_${o.type}`]
        return (
          <details key={o.type} style={{ ...card, padding: '12px 16px' }}>
            <summary style={{ cursor: 'pointer', color: MAROON, fontWeight: 600 }}>{t.asmtOralTypes[o.type]}</summary>
            <TaskBody task={o.task} t={t} style={{ color: MAROON, marginTop: '10px' }} />
            <ResponseResult r={r} t={t} lang={lang} />
          </details>
        )
      })}

      <h3 style={heading}>{t.asmtSections.reading}</h3>
      <McReview blocks={form.reading} prefix="R" answers={answers} t={t} renderSource={{
        title: (p, i) => `${t.asmtPassage} ${i + 1}`,
        body: p => <div lang="es" style={{ lineHeight: 1.7 }}>{p.passage.split(/\n+/).map((para, i) => <p key={i}>{para}</p>)}</div>,
      }} />

      <h3 style={heading}>{t.asmtSections.writing}</h3>
      {form.writing.map((w, i) => {
        const r = responses[`W${i + 1}`]
        return (
          <details key={i} style={{ ...card, padding: '12px 16px' }}>
            <summary style={{ cursor: 'pointer', color: MAROON, fontWeight: 600 }}>{t.asmtTask} {i + 1}: {t.asmtWritingTypes[w.type]}</summary>
            <TaskBody task={w.task} t={t} style={{ color: MAROON, marginTop: '10px' }} fieldGrid={w.type === 'lesson_plan'} />
            {r?.text && (
              <>
                <p style={{ ...label, marginTop: '12px' }}>{t.asmtYourResponse}</p>
                <p lang="es" style={{ whiteSpace: 'pre-wrap', lineHeight: 1.6 }}>{r.text}</p>
              </>
            )}
            <ResponseResult r={r} t={t} lang={lang} />
          </details>
        )
      })}
    </div>
  )
}

function ResponseResult({ r, t, lang }) {
  if (!r) return <p style={{ color: '#7B2323' }}>{t.asmtNotRecorded}</p>
  if (r.grading) return <p role="status" style={{ color: '#666' }}>{r.error ? t.asmtGradingRetry : t.asmtGradingItem}</p>
  if (r.result.blank) return <p style={{ color: '#7B2323' }}>{t.asmtNotRecorded}</p>
  return <GradedResult result={r.result} t={t} uiLang={lang} />
}

// ── Home ─────────────────────────────────────────────────────────────────────

function AssessmentCard({ title, description, status, actions }) {
  return (
    <div style={{ ...card, display: 'flex', justifyContent: 'space-between', gap: '16px', flexWrap: 'wrap', alignItems: 'center' }}>
      <div style={{ flex: '1 1 280px' }}>
        <h3 style={{ ...heading, fontSize: '17px', margin: '0 0 4px' }}>{title}</h3>
        <p style={{ margin: '0 0 4px', color: '#444', lineHeight: 1.5 }}>{description}</p>
        {status && <p style={{ margin: 0, color: '#666', fontSize: '14px' }}>{status}</p>}
      </div>
      <div style={{ display: 'flex', gap: '8px', flexWrap: 'wrap' }}>{actions}</div>
    </div>
  )
}

function Home({ overview, onStart, onResults, t }) {
  const statusOf = a => !a ? '' : a.finished
    ? `${t.asmtCompleted} · ${t.asmtScore} ${pct(a.overall)}`
    : t.asmtInProgress
  const actionsFor = (a, start, locked) => {
    if (locked) return <span style={{ color: '#666', fontSize: '14px' }}>🔒 {locked}</span>
    if (!a) return <button onClick={start} style={primary()}>{t.asmtStart}</button>
    if (!a.finished) return <button onClick={start} style={primary()}>{t.asmtResume}</button>
    return <button onClick={() => onResults(a.id)} style={outline}>{t.asmtViewResults}</button>
  }

  const { pre, post, practice } = overview
  return (
    <div>
      <h2 style={heading}>{t.asmtTitle}</h2>
      <p style={{ lineHeight: 1.6, margin: '0 0 16px', maxWidth: '760px' }}>{fill(t.asmtIntro, overview.minutes)}</p>

      <AssessmentCard title={t.asmtPre} description={t.asmtPreDesc} status={statusOf(pre.attempt)}
        actions={actionsFor(pre.attempt, () => onStart('pre'), !pre.available && t.asmtNotAvailable)} />

      {practice.map(p => {
        const latest = p.attempts[0]
        const best = p.attempts.filter(a => a.overall != null).map(a => a.overall)
        return (
          <AssessmentCard key={p.version} title={`${t.asmtPractice} ${p.version}`} description={t.asmtPracticeDesc}
            status={latest ? `${statusOf(latest)}${best.length > 1 ? ` · max ${pct(Math.max(...best))}` : ''}` : ''}
            actions={!p.available ? <span style={{ color: '#666', fontSize: '14px' }}>{t.asmtNotAvailable}</span> : (
              <>
                {latest?.finished && <button onClick={() => onResults(latest.id)} style={outline}>{t.asmtViewResults}</button>}
                <button onClick={() => onStart('practice', p.version)} style={primary()}>
                  {!latest ? t.asmtStart : latest.finished ? t.asmtRetake : t.asmtResume}
                </button>
              </>
            )} />
        )
      })}

      <AssessmentCard title={t.asmtPost} description={t.asmtPostDesc} status={statusOf(post.attempt)}
        actions={actionsFor(post.attempt, () => onStart('post'),
          !post.available ? t.asmtNotAvailable : post.locked ? t.asmtLocked : '')} />
    </div>
  )
}

function BeforeYouBegin({ kindTitle, minutes, onBegin, onBack, busy, error, t }) {
  return (
    <div style={card}>
      <h2 style={heading}>{kindTitle}</h2>
      <p style={label}>{t.asmtBeforeTitle}</p>
      <ul style={{ lineHeight: 1.7, paddingLeft: '20px' }}>
        {t.asmtBeforeList.map(line => <li key={line}>{line}</li>)}
      </ul>
      <ol style={{ lineHeight: 1.7, paddingLeft: '20px', color: '#444' }}>
        <li>{t.asmtSections.listening} (~17 min)</li>
        <li>{t.asmtSections.oral} (~20 min)</li>
        <li>{t.asmtSections.reading} (20 min)</li>
        <li>{t.asmtSections.writing} (30 min)</li>
      </ol>
      <p style={{ color: '#666' }}>≈ {minutes} min</p>
      {error && <p role="alert" style={{ color: '#b00' }}>{error}</p>}
      <div style={{ display: 'flex', gap: '10px', flexWrap: 'wrap' }}>
        <button onClick={onBegin} disabled={busy} style={primary(!busy)}>{t.asmtBegin}</button>
        <button onClick={onBack} style={outline}>{t.asmtBack}</button>
      </div>
    </div>
  )
}

// ── Screen ───────────────────────────────────────────────────────────────────

function AssessmentScreen({ sessionId, lang }) {
  const t = strings(lang)
  const [view, setView] = useState({ name: 'home' })
  const [overview, setOverview] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const loadOverview = useCallback(async () => {
    try {
      const res = await api(sessionId).get('')
      setOverview(res.data)
      setError('')
    } catch {
      setError(t.asmtLoadFailed)
    }
  }, [sessionId, t])

  useEffect(() => { loadOverview() }, [loadOverview])

  const showResults = useCallback(id => setView({ name: 'results', id }), [])

  async function begin({ kind, version }) {
    setBusy(true)
    setError('')
    try {
      const res = await api(sessionId).post('start/', { kind, version })
      setView(res.data.finished ? { name: 'results', id: res.data.id } : { name: 'run', attempt: res.data })
    } catch (e) {
      setError(e.response?.data?.error || t.asmtLoadFailed)
    } finally {
      setBusy(false)
    }
  }

  function home() {
    setView({ name: 'home' })
    loadOverview()
  }

  return (
    <div style={{ padding: '16px', maxWidth: '1100px' }}>
      {view.name === 'home' && (
        overview
          ? <Home overview={overview} t={t} onResults={showResults}
              onStart={(kind, version) => {
                const resuming = kind === 'practice'
                  ? overview.practice.find(p => p.version === version)?.attempts[0]?.finished === false
                  : overview[kind].attempt
                return resuming ? begin({ kind, version }) : setView({ name: 'before', kind, version })
              }} />
          : <p role={error ? 'alert' : 'status'} style={{ color: error ? '#b00' : '#666' }}>{error || t.asmtLoading}</p>
      )}
      {view.name === 'before' && (
        <BeforeYouBegin
          kindTitle={{ pre: t.asmtPre, post: t.asmtPost, practice: `${t.asmtPractice} ${view.version}` }[view.kind]}
          minutes={overview.minutes} busy={busy} error={error} t={t}
          onBegin={() => begin(view)} onBack={home} />
      )}
      {view.name === 'run' && <Runner initial={view.attempt} sessionId={sessionId} onFinished={showResults} t={t} lang={lang} />}
      {view.name === 'results' && <ResultsView attemptId={view.id} sessionId={sessionId} onBack={home} t={t} lang={lang} />}
    </div>
  )
}

export default AssessmentScreen
