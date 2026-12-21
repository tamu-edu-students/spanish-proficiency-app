"""Assessments: answer secrecy, timing, scoring, Pre→Post gating and background grading.
Uses a tiny fake form in a temp dir; Gemini is never called."""
import json
import shutil
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone

from . import assessments as A
from .management.commands import build_assessment_forms as build
from .management.commands.build_assessment_forms import second_writing_type
from .models import AssessmentAttempt, UserProgress

SID = 'student-1'


def mc(answer, *others):
    return {'question': '¿?', 'options': [answer, *others], 'answer': answer,
            'explanation': 'porque', 'explanation_english': 'because'}


def task(text):
    return {'spanish': text, 'english': text, 'instructions': text, 'content': ''}


def fake_form(form_id):
    return {
        'id': form_id, 'kind': form_id.rsplit('_', 1)[0], 'level': 'B2',
        'listening': [{'title': 'Sel', 'script': [{'speaker': 'Ana', 'text': 'Hola'}], 'audio': 'x.mp3',
                       'audio_mime': 'audio/mpeg', 'questions': [mc('a', 'b', 'c', 'd'), mc('e', 'f', 'g', 'h')]}],
        'reading': [{'passage': 'Texto', 'questions': [mc('a', 'b', 'c', 'd'), mc('e', 'f', 'g', 'h')]}],
        'oral': [{'type': t, 'task': task(t)} for t in A.ORAL_TYPES],
        'writing': [{'type': 'correspondence', 'task': task('carta')}, {'type': 'opinion', 'task': task('ensayo')}],
    }


GRADE = {'scores': {'task_completion': 3, 'topic_development': 2, 'language_use': 1},
         'feedback': 'ok', 'feedback_spanish': 'ok', 'confidence_scores': {}, 'overall_confidence': 1.0}
QA_GRADE = {'questions': [GRADE, GRADE], 'transcription': 't', 'overall_confidence': 1.0}


class AssessmentTests(TestCase):

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / 'forms').mkdir()
        (self.dir / 'audio').mkdir()
        (self.dir / 'audio' / 'x.mp3').write_bytes(b'ID3')
        for form_id in ('pre_1', 'practice_1', 'post_1'):
            (self.dir / 'forms' / f'{form_id}.json').write_text(json.dumps(fake_form(form_id)))
        for p in (patch.object(A, 'FORMS_DIR', self.dir / 'forms'),
                  patch.object(A, 'AUDIO_DIR', self.dir / 'audio'),
                  # grade inline instead of in a thread
                  patch.object(A, '_run_in_background', lambda fn: fn())):
            p.start()
            self.addCleanup(p.stop)
        A.load_form.cache_clear()
        self.addCleanup(A.load_form.cache_clear)
        self.addCleanup(shutil.rmtree, self.dir)

    def post(self, url, data=None, **kw):
        return self.client.post(f'/api/assessments/{url}', {'session_id': SID, **(data or {})},
                                content_type='application/json', **kw)

    def get(self, url):
        return self.client.get(f'/api/assessments/{url}', {'session_id': SID})

    def start(self, kind='practice', **data):
        res = self.post('start/', {'kind': kind, 'version': 1, **data})
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def answer(self, attempt_id, item, value):
        return self.post(f'{attempt_id}/answer/', {'item': item, 'value': value})

    def finish(self, state):
        """Close every section, in order."""
        for section in A.SECTIONS:
            state = self.post(f"{state['id']}/next/", {'section': section}).json()
        return state

    def test_start_hides_answers_explanations_and_scripts(self):
        state = self.start()
        sent = json.dumps(state['form'])
        self.assertNotIn('"answer"', sent)
        self.assertNotIn('explanation', sent)
        self.assertNotIn('script', sent)
        self.assertEqual(state['section'], 'listening')
        self.assertEqual(state['form']['listening'][0]['questions'][0]['options'], ['a', 'b', 'c', 'd'])

    def test_multiple_choice_is_scored_on_the_server(self):
        state = self.start()
        aid = state['id']
        self.assertEqual(self.answer(aid, 'L1_1', 'a').status_code, 200)    # right
        self.answer(aid, 'L1_2', 'f')                                       # wrong
        self.post(f'{aid}/next/', {'section': 'listening'})
        self.post(f'{aid}/next/', {'section': 'oral'})
        self.answer(aid, 'R1_1', 'a')
        self.answer(aid, 'R1_2', 'e')
        self.finish({'id': aid})
        with patch.object(A.grading_service.service, 'grade_essay', return_value=GRADE):
            result = self.get(f'{aid}/results/').json()
        self.assertEqual(result['domains']['listening']['percent'], 50.0)
        self.assertEqual(result['domains']['reading']['percent'], 100.0)
        # results reveal the key once the attempt is over
        self.assertEqual(result['form']['listening'][0]['questions'][0]['answer'], 'a')

    def test_answers_for_a_closed_section_are_refused(self):
        aid = self.start()['id']
        self.post(f'{aid}/next/', {'section': 'listening'})
        res = self.answer(aid, 'L1_1', 'a')
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()['section'], 'oral')

    def test_answer_after_the_deadline_is_refused_and_the_clock_keeps_running(self):
        aid = self.start()['id']
        attempt = AssessmentAttempt.objects.get(pk=aid)
        listening = A.SECTION_SECONDS['listening'] + A.GRACE_SECONDS + 1
        attempt.section_started_at = timezone.now() - timedelta(seconds=listening)
        attempt.save()
        self.assertEqual(self.answer(aid, 'L1_1', 'a').status_code, 409)
        attempt.refresh_from_db()
        # Oral started when Listening's time ran out, not when the student came back
        self.assertEqual(attempt.section, 'oral')
        self.assertAlmostEqual(
            (timezone.now() - attempt.section_started_at).total_seconds(), A.GRACE_SECONDS + 1, delta=5)

    def test_next_with_a_stale_section_name_does_not_skip_ahead(self):
        aid = self.start()['id']
        self.post(f'{aid}/next/', {'section': 'listening'})
        state = self.post(f'{aid}/next/', {'section': 'listening'}).json()   # double click
        self.assertEqual(state['section'], 'oral')

    def test_time_multiplier_extends_the_deadline(self):
        UserProgress.objects.create(session_id=SID, time_multiplier=1.5)
        state = self.start()
        self.assertAlmostEqual(state['seconds_left'], A.SECTION_SECONDS['listening'] * 1.5, delta=3)
        self.assertEqual(state['time_multiplier'], 1.5)

    def test_post_is_locked_until_the_pre_assessment_is_finished(self):
        self.assertEqual(self.post('start/', {'kind': 'post'}).status_code, 403)
        overview = self.get('').json()
        self.assertTrue(overview['post']['locked'])
        pre = self.start('pre')
        self.assertEqual(self.post('start/', {'kind': 'post'}).status_code, 403)
        with patch.object(A.grading_service.service, 'grade_essay', return_value=GRADE):
            self.finish(pre)
        self.assertFalse(self.get('').json()['post']['locked'])
        self.assertEqual(self.start('post')['form_id'], 'post_1')

    def test_pre_is_one_attempt_that_resumes(self):
        first = self.start('pre')
        again = self.start('pre')
        self.assertEqual(first['id'], again['id'])

    def test_writing_and_oral_are_graded_and_weighted(self):
        state = self.start()
        aid = state['id']
        self.post(f'{aid}/next/', {'section': 'listening'})
        audio = lambda name: SimpleUploadedFile(name, b'fake', content_type='audio/webm')
        with patch.object(A.grading_service.service, 'grade_audio_qa', return_value=QA_GRADE) as qa:
            res = self.client.post(f'/api/assessments/{aid}/audio/',
                                   {'session_id': SID, 'item': 'O_qa', 'audio': audio('qa.webm')})
        self.assertEqual(res.status_code, 200, res.content)
        qa.assert_called_once()
        # no second recording of the same task
        res = self.client.post(f'/api/assessments/{aid}/audio/',
                               {'session_id': SID, 'item': 'O_qa', 'audio': audio('qa.webm')})
        self.assertEqual(res.status_code, 409)
        self.post(f'{aid}/next/', {'section': 'oral'})
        self.post(f'{aid}/next/', {'section': 'reading'})
        self.answer(aid, 'W1', 'Estimada Sra. López: …')
        with patch.object(A.grading_service.service, 'grade_essay', return_value=GRADE) as essay:
            self.post(f'{aid}/next/', {'section': 'writing'})
        essay.assert_called_once()          # W2 was left blank: zero, not sent to Gemini
        result = self.get(f'{aid}/results/').json()
        oral = result['domains']['oral']
        # qa earned 12/18; the three oral tasks never recorded count 0/9 each
        self.assertEqual((oral['earned'], oral['possible']), (12, 18 + 27))
        writing = result['domains']['writing']
        self.assertEqual((writing['earned'], writing['possible']), (6, 18))
        self.assertIsNotNone(result['overall'])
        self.assertTrue(result['finished'])

    def test_results_wait_for_pending_grading(self):
        aid = self.start()['id']
        with patch.object(A, 'grade_pending'):     # graders never run
            self.answer(aid, 'L1_1', 'a')
            for section in A.SECTIONS:
                self.post(f'{aid}/next/', {'section': section})
            result = self.get(f'{aid}/results/').json()
        self.assertEqual(result['domains']['writing']['pending'], 2)
        self.assertIsNone(result['overall'])

    def test_another_students_attempt_is_not_visible(self):
        aid = self.start()['id']
        res = self.client.get(f'/api/assessments/{aid}/', {'session_id': 'someone-else'})
        self.assertEqual(res.status_code, 404)

    def test_listening_audio_only_during_listening(self):
        aid = self.start()['id']
        self.assertEqual(self.client.get(f'/api/assessments/{aid}/listening/1/', {'session_id': SID}).status_code, 200)
        self.post(f'{aid}/next/', {'section': 'listening'})
        self.assertEqual(self.client.get(f'/api/assessments/{aid}/listening/1/', {'session_id': SID}).status_code, 409)

    def test_writing_alternates_opinion_and_lesson_plan(self):
        kinds = {kind: {second_writing_type(f) for f in A.form_ids(kind)} for kind in A.KINDS}
        for kind, types in kinds.items():
            self.assertEqual(types, {'opinion', 'lesson_plan'}, kind)

    def test_every_form_has_its_own_topics_and_they_match_the_task(self):
        forms = [f for kind in A.KINDS for f in A.form_ids(kind)]
        lists = [*build.LISTENING_SITUATIONS.values(), *build.ORAL_TOPICS.values(), *build.WRITING_TOPICS.values()]
        for topics in lists:
            self.assertEqual(len(topics), len(forms))
            self.assertEqual(len(set(topics)), len(topics))
        self.assertEqual(len(set(build.READING_TOPICS)), len(forms) * build.READING_PASSAGES)
        # the 150-word slot alternates opinion / lesson plan: its topic must be the right kind
        for form_id, topic in zip(forms, build.WRITING_TOPICS['second']):
            is_opinion = topic.startswith('whether')
            self.assertEqual(second_writing_type(form_id) == 'opinion', is_opinion, form_id)
