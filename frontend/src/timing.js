// Small timing/audio helpers shared by the graded Speaking tasks and the assessments.

export function formatTime(totalSeconds) {
  const m = Math.floor(totalSeconds / 60)
  const s = totalSeconds % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}

export const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))

// A short tone: "start speaking" / "stop speaking", as on the exam.
export function beep(ctx) {
  const osc = ctx.createOscillator()
  const gain = ctx.createGain()
  osc.frequency.value = 880
  gain.gain.value = 0.2
  osc.connect(gain).connect(ctx.destination)
  osc.start()
  osc.stop(ctx.currentTime + 0.3)
  return sleep(400)
}

// The backend picks the audio MIME type from the file extension.
export const clipExtension = mimeType => (mimeType.includes('mp4') ? 'mp4' : mimeType.includes('ogg') ? 'ogg' : 'webm')
