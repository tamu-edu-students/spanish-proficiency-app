"""Pre / Practice / Post assessments: fixed BTLPT-style forms, scaled to ~87 minutes.

Each form is a JSON file in assessments/forms/ (built once by `manage.py build_assessment_forms`,
then reviewed and committed), with its listening audio as mp3s in assessments/audio/.
Mechanics and per-item timings follow the TX190 BTLPT Spanish prep manual; only the number
of items is scaled down. Sections run in the manual's order: Listening, Oral, Reading, Writing.

Answers never leave the server until the attempt is finished: `public_form` strips them,
and multiple-choice items are scored here, not in the browser.
"""
import base64
import json
import os
import random
import tempfile
import threading
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from django.db import connection
from django.db.models import Q
from django.utils import timezone

from . import grading_service
from .models import AssessmentAttempt, AssessmentResponse, UserProgress

ROOT = Path(__file__).resolve().parent / 'assessments'
FORMS_DIR = ROOT / 'forms'
AUDIO_DIR = ROOT / 'audio'

KINDS = ('pre', 'practice', 'post')
VERSIONS = (1, 2, 3)
SECTIONS = ('listening', 'oral', 'reading', 'writing')

# Section time limits in seconds, before the student's time multiplier. Reading and Writing
# are timed as a whole, as on the exam. Listening and Oral are paced item by item in the
# browser (manual timings); their limit is only a backstop for an abandoned section.
SECTION_SECONDS = {'listening': 25 * 60, 'oral': 25 * 60, 'reading': 20 * 60, 'writing': 30 * 60}
# Expected length when Listening (~17 min) and Oral (~20 min) run at the manual's pace.
TOTAL_MINUTES = 87
GRACE_SECONDS = 60          # network slack after a deadline before answers are refused

# The exam's domain weights (prep manual, "Domains and Competencies").
DOMAIN_WEIGHTS = {'listening': 21, 'reading': 26, 'oral': 29, 'writing': 24}

ORAL_TYPES = ('conversation', 'qa', 'presentation', 'situation')
CONVERSATION_TURNS = grading_service.CONVERSATION_TURNS

# A grader that started this long ago without finishing is presumed lost (instance restart).
STALE_GRADING = timedelta(minutes=5)


# ── Forms ────────────────────────────────────────────────────────────────────

def form_ids(kind):
    return [f'{kind}_{n}' for n in VERSIONS]


@lru_cache(maxsize=None)
def load_form(form_id):
    with open(FORMS_DIR / f'{form_id}.json', encoding='utf-8') as f:
        return json.load(f)


def available(form_id):
    return (FORMS_DIR / f'{form_id}.json').exists()


def listening_id(s, q):
    return f'L{s}_{q}'


def reading_id(p, q):
    return f'R{p}_{q}'


def writing_id(n):
    return f'W{n}'


def oral_id(oral_type):
    return f'O_{oral_type}'


def public_form(form):
    """The form as the browser may see it during the test: no answers, explanations or
    listening scripts (the selections are audio-only)."""
    def mc(questions):
        return [{'question': q['question'], 'options': q['options']} for q in questions]

    return {
        'id': form['id'],
        'kind': form['kind'],
        'listening': [{'title': s['title'], 'questions': mc(s['questions'])} for s in form['listening']],
        'reading': [{'passage': p['passage'], 'questions': mc(p['questions'])} for p in form['reading']],
        'oral': form['oral'],          # the conversation turns are read aloud, so the browser needs them
        'writing': form['writing'],
    }


def item_ids(form, section):
    if section == 'listening':
        return [listening_id(s, q) for s, sel in enumerate(form['listening'], 1) for q in range(1, len(sel['questions']) + 1)]
    if section == 'reading':
        return [reading_id(p, q) for p, pas in enumerate(form['reading'], 1) for q in range(1, len(pas['questions']) + 1)]
    if section == 'writing':
        return [writing_id(n) for n in range(1, len(form['writing']) + 1)]
    return [oral_id(o['type']) for o in form['oral']]


def section_of(item):
    return {'L': 'listening', 'R': 'reading', 'W': 'writing', 'O': 'oral'}.get(item[:1])


# ── Timing ───────────────────────────────────────────────────────────────────

def time_multiplier(session_id):
    progress = UserProgress.objects.filter(session_id=session_id).first()
    return progress.time_multiplier if progress and progress.time_multiplier > 0 else 1.0


def deadline(attempt):
    seconds = SECTION_SECONDS[attempt.section] * attempt.time_multiplier
    return attempt.section_started_at + timedelta(seconds=seconds)


def seconds_left(attempt, now=None):
    if not attempt.section:
        return 0
    return max(0, int((deadline(attempt) - (now or timezone.now())).total_seconds()))


def accepting(attempt, section, now=None):
    """Answers for `section` are taken only while it is the current one (plus grace)."""
    now = now or timezone.now()
    return attempt.section == section and now <= deadline(attempt) + timedelta(seconds=GRACE_SECONDS)


def start_attempt(session_id, netid, kind, form_id):
    return AssessmentAttempt.objects.create(
        session_id=session_id, netid=netid, kind=kind, form_id=form_id,
        section=SECTIONS[0], section_started_at=timezone.now(),
        time_multiplier=time_multiplier(session_id),
    )


def close_section(attempt, next_started_at=None):
    """End the current section and start the next one (or finish the attempt). Essays become
    graded responses here: until the Writing section closes they are only autosaved drafts."""
    if attempt.section == 'writing':
        form = load_form(attempt.form_id)
        for n in range(1, len(form['writing']) + 1):
            AssessmentResponse.objects.get_or_create(
                attempt=attempt, item=writing_id(n),
                defaults={'text': (attempt.answers.get(writing_id(n)) or '').strip()},
            )
    i = SECTIONS.index(attempt.section)
    if i + 1 < len(SECTIONS):
        attempt.section = SECTIONS[i + 1]
        attempt.section_started_at = next_started_at or timezone.now()
    else:
        attempt.section = ''
        attempt.finished_at = next_started_at or timezone.now()
    attempt.save()


def sync(attempt, now=None):
    """Close every section whose time ran out while nobody was calling us. The next section
    starts at the old deadline, not now: walking away from the test doesn't stop its clock."""
    now = now or timezone.now()
    while attempt.section and now > deadline(attempt) + timedelta(seconds=GRACE_SECONDS):
        close_section(attempt, next_started_at=deadline(attempt))
    return attempt


# ── Grading ──────────────────────────────────────────────────────────────────

def _run_in_background(fn):
    # ponytail: a thread per response, like prompt_pool.refill_async. Cloud Run runs with
    # --no-cpu-throttling so it keeps working after the request; one lost to an instance
    # restart is picked up again by the next results poll (STALE_GRADING).
    def run():
        try:
            fn()
        finally:
            connection.close()   # the thread's own DB connection
    threading.Thread(target=run, daemon=True).start()


def _task_for(form, item):
    if item.startswith('W'):
        w = form['writing'][int(item[1:]) - 1]
        return w['task'], w['type']
    oral_type = item[2:]
    return next(o['task'] for o in form['oral'] if o['type'] == oral_type), oral_type


def _grade(response):
    form = load_form(response.attempt.form_id)
    task, task_type = _task_for(form, response.item)
    service = grading_service.service
    if response.item.startswith('W'):
        if not response.text:
            # nothing written → nothing to grade; scored as zero
            return {'scores': {'task_completion': 0, 'topic_development': 0, 'language_use': 0},
                    'feedback': 'No response was submitted.', 'feedback_spanish': 'No se entregó ninguna respuesta.',
                    'confidence_scores': {}, 'overall_confidence': 1.0, 'word_count': 0, 'blank': True}
        return service.grade_essay(response.text, task, task_type)

    paths = []
    try:
        for clip in response.audio:
            with tempfile.NamedTemporaryFile(suffix='.' + clip['ext'], delete=False) as tmp:
                tmp.write(base64.b64decode(clip['data']))
                paths.append(tmp.name)
        if task_type == 'conversation':
            return service.grade_conversation(paths, task)
        if task_type == 'qa':
            return service.grade_audio_qa(paths[0], task)
        return service.grade_audio(paths[0], task)
    finally:
        for path in paths:
            os.unlink(path)


def grade_response(response_id):
    """Grade one response if nobody else is. Safe to call twice: the claim is atomic."""
    from .views import call_with_retry
    now = timezone.now()
    claimed = AssessmentResponse.objects.filter(pk=response_id, result__isnull=True).filter(
        Q(claimed_at__isnull=True) | Q(claimed_at__lt=now - STALE_GRADING)
    ).update(claimed_at=now)
    if not claimed:
        return
    response = AssessmentResponse.objects.select_related('attempt').get(pk=response_id)
    try:
        result = call_with_retry(lambda: _grade(response))
        AssessmentResponse.objects.filter(pk=response_id).update(result=result, audio=[], error='')
    except Exception as e:
        print(f"Assessment grading error ({response}): {e}")
        # claimed_at stays set, so it's retried once it goes stale
        AssessmentResponse.objects.filter(pk=response_id).update(error=str(e)[:500])


def grade_pending(attempt):
    """Start a grader for every response that has no result and no live grader."""
    stale = timezone.now() - STALE_GRADING
    pending = attempt.responses.filter(result__isnull=True).filter(
        Q(claimed_at__isnull=True) | Q(claimed_at__lt=stale)
    ).values_list('pk', flat=True)
    for pk in pending:
        _run_in_background(lambda pk=pk: grade_response(pk))


# ── Scoring ──────────────────────────────────────────────────────────────────

def _rubric_points(result):
    """(earned, possible) for one graded response; 3 points per scored dimension."""
    blocks = result['questions'] if 'questions' in result else [result]
    earned = sum(sum(b['scores'].values()) for b in blocks)
    possible = sum(3 * len(b['scores']) for b in blocks)
    return earned, possible


def _percent(earned, possible):
    return round(100 * earned / possible, 1) if possible else None


def score(attempt):
    """Per-domain scores and the weighted overall %. A domain with responses still being
    graded has percent None, and so does the overall until every domain is in."""
    form = load_form(attempt.form_id)
    domains = {}
    for section, blocks, make_id in (('listening', form['listening'], listening_id),
                                     ('reading', form['reading'], reading_id)):
        correct = total = 0
        for i, block in enumerate(blocks, 1):
            for q, question in enumerate(block['questions'], 1):
                total += 1
                correct += attempt.answers.get(make_id(i, q)) == question['answer']
        domains[section] = {'earned': correct, 'possible': total, 'percent': _percent(correct, total), 'pending': 0}

    responses = {r.item: r for r in attempt.responses.all()}
    for section in ('oral', 'writing'):
        earned = possible = pending = 0
        for item in item_ids(form, section):
            r = responses.get(item)
            if r is None:
                # never recorded (time ran out / skipped): zero out of the full rubric
                dims = 6 if item == oral_id('qa') else 3
                possible += 3 * dims
            elif r.result is None:
                pending += 1
            else:
                e, p = _rubric_points(r.result)
                earned += e
                possible += p
        domains[section] = {'earned': earned, 'possible': possible, 'pending': pending,
                            'percent': None if pending else _percent(earned, possible)}

    if all(d['percent'] is not None for d in domains.values()):
        weighted = sum(DOMAIN_WEIGHTS[k] * d['percent'] for k, d in domains.items()) / sum(DOMAIN_WEIGHTS.values())
        overall = round(weighted, 1)
    else:
        overall = None
    return {'domains': domains, 'overall': overall}


def review(attempt):
    """Everything for the results page: the full form with answers, what the student chose,
    and each graded response."""
    form = load_form(attempt.form_id)
    responses = {r.item: r for r in attempt.responses.all()}
    return {
        'form': form,
        'answers': attempt.answers,
        'responses': {
            item: {'text': r.text, 'result': r.result, 'grading': r.result is None, 'error': bool(r.error)}
            for item, r in responses.items()
        },
    }


def pick_form(kind):
    """A random version of a Pre/Post form, among those built."""
    ids = [f for f in form_ids(kind) if available(f)]
    return random.choice(ids) if ids else None
