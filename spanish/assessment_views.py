"""API for the Pre / Practice / Post assessments (logic lives in assessments.py)."""
import base64
from pathlib import Path

from django.http import FileResponse
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from . import assessments as A
from .models import AssessmentAttempt, AssessmentResponse
from .views import get_session_id, _upload_error


def _netid(request):
    user = getattr(request, 'user', None)
    return user.username if user is not None and user.is_authenticated else ''


def _summary(attempt):
    return {
        'id': attempt.id,
        'form_id': attempt.form_id,
        'started_at': attempt.started_at.isoformat(),
        'finished': attempt.finished_at is not None,
        'overall': A.score(attempt)['overall'] if attempt.finished_at else None,
    }


def _state(attempt):
    """What the test runner needs to show the current section (also used to resume)."""
    form = A.load_form(attempt.form_id)
    return {
        'id': attempt.id,
        'kind': attempt.kind,
        'form_id': attempt.form_id,
        'section': attempt.section,
        'sections': list(A.SECTIONS),
        'seconds_left': A.seconds_left(attempt),
        'time_multiplier': attempt.time_multiplier,
        'finished': attempt.finished_at is not None,
        'form': A.public_form(form),
        'answers': attempt.answers,
        'recorded': list(attempt.responses.filter(item__startswith='O_').values_list('item', flat=True)),
    }


def _own_attempt(request, attempt_id):
    """The caller's attempt, brought up to date with the clock; None if it isn't theirs."""
    attempt = AssessmentAttempt.objects.filter(pk=attempt_id, session_id=get_session_id(request)).first()
    return A.sync(attempt) if attempt else None


def _not_found():
    return Response({'error': 'Assessment not found'}, status=status.HTTP_404_NOT_FOUND)


@api_view(['GET'])
def overview_view(request):
    """The student's Pre, Practice 1–3 and Post, with status and scores."""
    attempts = [A.sync(a) for a in AssessmentAttempt.objects.filter(session_id=get_session_id(request))]
    first = {kind: next((a for a in reversed(attempts) if a.kind == kind), None) for kind in ('pre', 'post')}
    pre_done = bool(first['pre'] and first['pre'].finished_at)
    return Response({
        'pre': {'available': any(A.available(f) for f in A.form_ids('pre')),
                'attempt': first['pre'] and _summary(first['pre'])},
        'practice': [{
            'version': n,
            'available': A.available(f'practice_{n}'),
            'attempts': [_summary(a) for a in attempts if a.form_id == f'practice_{n}'],
        } for n in A.VERSIONS],
        'post': {'available': any(A.available(f) for f in A.form_ids('post')),
                 'locked': not pre_done,
                 'attempt': first['post'] and _summary(first['post'])},
        'minutes': A.TOTAL_MINUTES,
    })


@api_view(['POST'])
def start_view(request):
    """Start (or, for Pre/Post, resume) an assessment. Pre and Post are one attempt each and
    get a random version; Practice 1–3 are chosen by the student and can be retaken."""
    session_id = get_session_id(request)
    kind = request.data.get('kind')
    if kind not in A.KINDS:
        return Response({'error': 'kind must be pre, practice or post'}, status=status.HTTP_400_BAD_REQUEST)

    mine = AssessmentAttempt.objects.filter(session_id=session_id)
    if kind == 'practice':
        try:
            form_id = f"practice_{int(request.data.get('version'))}"
        except (TypeError, ValueError):
            form_id = ''
        if not A.available(form_id):
            return Response({'error': 'Unknown practice assessment'}, status=status.HTTP_400_BAD_REQUEST)
        resume = mine.filter(form_id=form_id, finished_at__isnull=True).first()
        if resume and A.sync(resume).finished_at is None:
            return Response(_state(resume))
        return Response(_state(A.start_attempt(session_id, _netid(request), kind, form_id)))

    existing = mine.filter(kind=kind).order_by('started_at').first()
    if existing:
        return Response(_state(A.sync(existing)))
    if kind == 'post' and not mine.filter(kind='pre', finished_at__isnull=False).exists():
        return Response({'error': 'Finish the Pre-assessment first.'}, status=status.HTTP_403_FORBIDDEN)
    form_id = A.pick_form(kind)
    if not form_id:
        return Response({'error': 'This assessment is not available yet.'}, status=status.HTTP_404_NOT_FOUND)
    return Response(_state(A.start_attempt(session_id, _netid(request), kind, form_id)))


@api_view(['GET'])
def state_view(request, attempt_id):
    attempt = _own_attempt(request, attempt_id)
    return Response(_state(attempt)) if attempt else _not_found()


@api_view(['POST'])
def answer_view(request, attempt_id):
    """Autosave one multiple-choice choice or essay draft for the current section."""
    attempt = _own_attempt(request, attempt_id)
    if not attempt:
        return _not_found()
    item = str(request.data.get('item') or '')
    section = A.section_of(item)
    form = A.load_form(attempt.form_id)
    if section not in ('listening', 'reading', 'writing') or item not in A.item_ids(form, section):
        return Response({'error': 'Unknown item'}, status=status.HTTP_400_BAD_REQUEST)
    if not A.accepting(attempt, section):
        return Response({'error': 'This section is closed.', 'section': attempt.section},
                        status=status.HTTP_409_CONFLICT)
    value = request.data.get('value')
    if not isinstance(value, str) or len(value) > 20000:
        return Response({'error': 'Invalid answer'}, status=status.HTTP_400_BAD_REQUEST)
    attempt.answers[item] = value
    attempt.save(update_fields=['answers'])
    return Response({'saved': item, 'seconds_left': A.seconds_left(attempt)})


@api_view(['POST'])
def audio_view(request, attempt_id):
    """One oral task's recording (the Simulated Conversation sends audio_1 … audio_4).
    Graded in the background; the student moves straight on, as on the exam."""
    attempt = _own_attempt(request, attempt_id)
    if not attempt:
        return _not_found()
    item = str(request.data.get('item') or '')
    if item not in A.item_ids(A.load_form(attempt.form_id), 'oral'):
        return Response({'error': 'Unknown item'}, status=status.HTTP_400_BAD_REQUEST)
    if not A.accepting(attempt, 'oral'):
        return Response({'error': 'This section is closed.', 'section': attempt.section},
                        status=status.HTTP_409_CONFLICT)
    if attempt.responses.filter(item=item).exists():
        return Response({'error': 'Already recorded'}, status=status.HTTP_409_CONFLICT)

    keys = [f'audio_{i}' for i in range(1, A.CONVERSATION_TURNS + 1)] if item == A.oral_id('conversation') else ['audio']
    uploads = [request.FILES.get(k) for k in keys]
    for upload in uploads:
        error = _upload_error(upload)
        if error:
            return Response({'error': error}, status=status.HTTP_400_BAD_REQUEST)

    clips = [{'ext': Path(u.name).suffix.lower().lstrip('.'), 'data': base64.b64encode(u.read()).decode()} for u in uploads]
    AssessmentResponse.objects.create(attempt=attempt, item=item, audio=clips)
    A.grade_pending(attempt)
    return Response({'saved': item, 'seconds_left': A.seconds_left(attempt)})


@api_view(['POST'])
def next_view(request, attempt_id):
    """Close the current section. `section` must name it, so a double click or a retried
    request can't skip the section after it."""
    attempt = _own_attempt(request, attempt_id)
    if not attempt:
        return _not_found()
    if attempt.section and request.data.get('section') == attempt.section:
        A.close_section(attempt)
    A.grade_pending(attempt)
    return Response(_state(attempt))


@api_view(['GET'])
def listening_audio_view(request, attempt_id, number):
    attempt = _own_attempt(request, attempt_id)
    if not attempt:
        return _not_found()
    # during the test only while Listening is the current section; afterwards for review
    if attempt.finished_at is None and attempt.section != 'listening':
        return Response({'error': 'This section is closed.'}, status=status.HTTP_409_CONFLICT)
    selections = A.load_form(attempt.form_id)['listening']
    if not 1 <= number <= len(selections):
        return _not_found()
    selection = selections[number - 1]
    return FileResponse(open(A.AUDIO_DIR / selection['audio'], 'rb'), content_type=selection.get('audio_mime', 'audio/mpeg'))


@api_view(['GET'])
def results_view(request, attempt_id):
    attempt = _own_attempt(request, attempt_id)
    if not attempt:
        return _not_found()
    if attempt.finished_at is None:
        return Response({'error': 'This assessment is still in progress.'}, status=status.HTTP_409_CONFLICT)
    A.grade_pending(attempt)   # re-runs any grader lost to a restart
    payload = {**_summary(attempt), 'kind': attempt.kind, **A.score(attempt), **A.review(attempt)}
    if attempt.kind == 'post':
        pre = AssessmentAttempt.objects.filter(session_id=attempt.session_id, kind='pre',
                                               finished_at__isnull=False).first()
        payload['pre'] = pre and {'form_id': pre.form_id, **A.score(pre)}
    return Response(payload)
