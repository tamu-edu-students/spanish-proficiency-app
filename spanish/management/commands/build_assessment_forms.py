"""Build the fixed assessment forms (Pre 1–3, Practice 1–3, Post 1–3) with the app's own
generators, at B2, to the blueprint in assessments.py.

    python manage.py build_assessment_forms              # every form not built yet
    python manage.py build_assessment_forms --only pre_2 --force

Writes spanish/assessments/forms/<id>.json and spanish/assessments/audio/<id>_L<n>.mp3.
Review the JSON (an instructor can edit any item) before committing: these are the tests.
"""
import base64
import json
import random
import re

from django.core.management.base import BaseCommand, CommandError

from spanish import assessments as A
from spanish import gemini_service, grading_service, listening_service
from spanish.views import call_with_retry

LEVEL = 'B2'
LISTENING_TYPES = ('dialogue', 'narrative', 'informational')
READING_PASSAGES = 3
READING_QUESTIONS = 5

# One topic per reading passage across the nine forms (form order: pre, practice, post ×
# versions 1–3, three passages each). Left to itself the generator keeps writing the same
# "diversity in Texas classrooms" essay; the BTLPT's reading selections are varied authentic
# materials relevant to the bilingual classroom and school environment.
READING_TOPICS = [
    # pre_1
    'the water cycle and drought in Texas, as a science article for teachers',
    'a school district notice to families about a new dual-language program',
    'the life and work of the poet Gabriela Mistral, the first Latin American Nobel laureate in literature',
    # pre_2
    'how early childhood play supports language development',
    'the history of the Spanish missions of San Antonio',
    'the monarch butterfly migration between Mexico and Texas',
    # pre_3
    'nutrition and school lunch programs',
    'the Day of the Dead tradition and how schools teach it respectfully',
    'formative assessment strategies that teachers use in the classroom',
    # practice_1
    'the influence of social media on public opinion',
    'summer reading and how it prevents learning loss',
    'renewable wind and solar energy in Texas',
    # practice_2
    'the scientist Ellen Ochoa, the first Hispanic woman in space',
    'homework policies and how they affect families',
    'the Maya civilization and its contributions to mathematics and astronomy',
    # practice_3
    'urban growth in Texas metropolitan areas',
    'parent-teacher conferences: preparing for and conducting them well',
    'hurricanes on the Gulf Coast and how schools prepare for emergencies',
    # post_1
    'online learning platforms in elementary school',
    'the muralist Diego Rivera and public art',
    'the importance of sleep for students\' learning and health',
    # post_2
    'human capital and the economic value of education',
    'the revitalization of indigenous languages in Latin America',
    'the Rio Grande ecosystem and its wildlife',
    # post_3
    'building a culture of reading at home and at school',
    'artificial intelligence tools in the classroom: benefits and risks',
    'the history and music of the mariachi tradition',
]
SECTION_NAMES = ('listening', 'reading', 'oral', 'writing')

# Every other item gets its own subject too, for the same reason (without them, 3 of 9 forms
# had a head-lice notice, 5 had the same "Dr. Alejandro Morales", every presentation was for
# 11th grade). Nine per list, one per form, in the same pre/practice/post order. Grades are
# elementary, like the prep manual's samples.
LISTENING_SITUATIONS = {
    'dialogue': [
        'a parent and the teacher discussing the child\'s reading progress in Spanish and English',
        'two teachers planning a joint field trip to a science museum',
        'the school nurse calling a parent about a student\'s fever and allergy medicine',
        'a newly arrived parent asking the front office about enrollment documents and the bus route',
        'a teacher and the librarian choosing bilingual books for the classroom library',
        'a teacher and a parent arranging tutoring after a drop in math grades',
        'the principal and a teacher discussing a student\'s frequent tardiness',
        'the counselor and a teacher discussing a student who seems withdrawn after moving from another country',
        'two teachers organizing the school\'s family literacy night',
    ],
    'narrative': [
        'a teacher recounting how she learned English as a child after immigrating',
        'a grandmother telling students how her family makes tamales for the holidays',
        'a retired teacher remembering the first bilingual classroom she taught in the 1980s',
        'a former student telling how a school science fair changed his career',
        'a parent describing the family\'s move from Monterrey to Houston and the first weeks of school',
        'a teacher telling about a class trip to a farm where something unexpected happened',
        'an author telling how she wrote her first picture book for bilingual children',
        'a coach recounting how the school soccer team overcame a losing season',
        'a volunteer describing the community garden that students and families built',
    ],
    'informational': [
        'the principal\'s morning announcement about a schoolwide reading challenge',
        'a district podcast explaining how students are identified for bilingual services',
        'a science lesson explaining how plants make their food through photosynthesis',
        'the librarian\'s announcement about new library hours and the book fair',
        'a health talk for families about screen time and children\'s eyesight',
        'a 4th-grade social studies lesson about the Texas Revolution and the Alamo',
        'an announcement about fire drill and severe weather safety procedures',
        'a museum guide\'s talk about the dinosaurs that lived in Texas',
        'a district message to families about free summer meals and reading programs',
    ],
}
ORAL_TOPICS = {
    'conversation': [
        'a mother who wants to know why her son was moved to a different reading group',
        'the principal interviewing the student for a 2nd-grade dual-language teaching position',
        'a colleague asking for help planning bilingual math centers',
        'a father worried that his daughter has too much homework',
        'the school counselor asking about a student who cries every morning at drop-off',
        'a first-year teacher asking for advice on classroom management',
        'the PTA president asking the student to help organize the spring cultural festival',
        'an instructional coach giving feedback after observing the student\'s science lesson',
        'a parent asking how to help their child with English reading at home',
    ],
    'qa': [
        'the student\'s proposal to start a school vegetable garden',
        'the student\'s plan for 5th graders to tutor 2nd graders in reading',
        'a field trip the student is organizing to the Texas State Capitol',
        'the student\'s idea for monthly family math nights',
        'a pen-pal project with a school in Mexico',
        'using tablets for reading practice in 1st grade',
        'a bilingual school newspaper written by students',
        'a new positive-behavior reward system for the student\'s class',
        'a career day with parents as presenters',
    ],
    'presentation': [
        '3rd grade, science: the life cycle of the butterfly',
        '4th grade, social studies: the regions of Texas',
        '5th grade, science: the solar system',
        '2nd grade, health: healthy eating and the food groups',
        '1st grade, social studies: community helpers',
        '4th grade, science: simple machines',
        '5th grade, social studies: the U.S. Constitution and citizens\' rights',
        '3rd grade, mathematics: fractions in everyday life',
        'Kindergarten, science: the five senses',
    ],
    'situation': [
        'holding parent-teacher conferences in person or by video call',
        'grouping students for reading by language proficiency or in mixed groups',
        'spending this year\'s budget on new laptops or on more library books',
        'scheduling recess before lunch or after lunch',
        'assigning homework every night or as one weekly packet',
        'holding the end-of-year celebration at school or at a city park',
        'sending family communication through a mobile app or as printed notes',
        'starting kindergarten dual language with a 50/50 model or a 90/10 model',
        'offering tutoring before school or after school',
    ],
}
WRITING_TOPICS = {
    'correspondence': [
        'a parent asking why her daughter\'s science grades dropped (to a 5th-grade teacher)',
        'the principal asking teachers for ideas for Hispanic Heritage Month events',
        'a parent upset that their child is being teased at recess (to a 3rd-grade teacher)',
        'a colleague asking to share resources for teaching fractions in Spanish',
        'the district bilingual coordinator asking for input on new bilingual textbooks',
        'a parent asking whether their child should repeat 1st grade',
        'the public library inviting the class to a bilingual storytelling program',
        'a parent asking how to support a child who refuses to speak Spanish at home (to a 2nd-grade teacher)',
        'the PTA asking teachers to volunteer at a fundraising fair',
    ],
    # the 150-word task: an opinion essay or a lesson plan, by form (see second_writing_type)
    'second': [
        'whether elementary schools should require students to learn a third language',
        '2nd grade, mathematics: telling time to the hour and half hour',
        'whether standardized test scores should be used to evaluate teachers',
        '3rd grade, language arts: identifying the main idea of a text',
        'whether schools should move to a year-round calendar',
        'Kindergarten, social studies: family traditions',
        'whether elementary schools should replace letter grades with standards-based report cards',
        '4th grade, science: properties of magnets',
        'whether schools should reduce physical education time to add more academic instruction',
    ],
}
ATTEMPTS = 3

TURN_ES = re.compile(r'^\s*Turno\s*(\d)\s*[:.]\s*(.+)$', re.I)
TURN_EN = re.compile(r'^\s*Turn\s*(\d)\s*[:.]\s*(.+)$', re.I)
QUESTION_ES = re.compile(r'^\s*Pregunta\s*(\d)\s*[:.]\s*(.+)$', re.I)
QUESTION_EN = re.compile(r'^\s*Question\s*(\d)\s*[:.]\s*(.+)$', re.I)


def second_writing_type(form_id):
    """Writing is always a letter/memo/email plus one 150-word task that alternates between
    the Opinion essay and the Lesson Plan across the nine forms, so each kind of assessment
    (Pre, Practice, Post) has both."""
    kind, n = form_id.rsplit('_', 1)
    index = A.KINDS.index(kind) * len(A.VERSIONS) + int(n) - 1
    return 'opinion' if index % 2 == 0 else 'lesson_plan'


def _key(text):
    return re.sub(r'\W+', ' ', (text or '').lower()).strip()[:80]


def _lines(text, pattern):
    return [m.group(2).strip() for m in map(pattern.match, (text or '').split('\n')) if m]


def _without(text, pattern):
    kept = [line for line in (text or '').split('\n') if not pattern.match(line)]
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(kept)).strip()


class Command(BaseCommand):
    help = 'Build the fixed Pre/Practice/Post assessment forms with Gemini.'

    def add_arguments(self, parser):
        parser.add_argument('--only', nargs='*', help='form ids to build, e.g. pre_1 practice_3')
        parser.add_argument('--force', action='store_true', help='rebuild forms that already exist')
        parser.add_argument('--sections', nargs='*', choices=SECTION_NAMES,
                            help='rebuild only these sections of existing forms, keeping the rest')

    def handle(self, *args, only=None, force=False, sections=None, **options):
        all_ids = [f for kind in A.KINDS for f in A.form_ids(kind)]
        wanted = only or all_ids
        unknown = set(wanted) - set(all_ids)
        if unknown:
            raise CommandError(f'Unknown form ids: {", ".join(sorted(unknown))}')
        A.FORMS_DIR.mkdir(parents=True, exist_ok=True)
        A.AUDIO_DIR.mkdir(parents=True, exist_ok=True)

        # topics already used by other forms, so no two forms share a selection or prompt
        self.seen = set()
        for form_id in all_ids:
            if A.available(form_id) and (form_id not in wanted or not force):
                self._remember(A.load_form(form_id))

        for form_id in wanted:
            if sections:
                if not A.available(form_id):
                    raise CommandError(f'{form_id} does not exist yet; build it whole first')
                self.stdout.write(f'{form_id}: rebuilding {", ".join(sections)}…')
                form = A.load_form(form_id)
                self._forget(form, sections)
                form = {**form, **self.build(form_id, sections)}
            elif A.available(form_id) and not force:
                self.stdout.write(f'{form_id}: exists, skipped (use --force to rebuild)')
                continue
            else:
                self.stdout.write(f'{form_id}: building…')
                form = self.build(form_id)
            with open(A.FORMS_DIR / f'{form_id}.json', 'w', encoding='utf-8') as f:
                json.dump(form, f, ensure_ascii=False, indent=2)
            A.load_form.cache_clear()
            self._remember(form)
            self.stdout.write(self.style.SUCCESS(f'{form_id}: done'))

    # ── helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _keys(form, sections=SECTION_NAMES):
        keys = {
            'listening': [_key(s['title']) for s in form['listening']],
            'reading': [_key(p['passage']) for p in form['reading']],
            'oral': [_key(o['task'].get('content') or o['task']['spanish']) for o in form['oral']],
            'writing': [_key(w['task'].get('content') or w['task']['spanish']) for w in form['writing']],
        }
        return [k for section in sections for k in keys[section]]

    def _remember(self, form):
        self.seen.update(self._keys(form))

    def _forget(self, form, sections):
        self.seen.difference_update(self._keys(form, sections))

    def _fresh(self, make, key_of, what):
        """make() until it returns something whose key no other form uses (or we give up and
        keep the last one, with a warning — the human review catches near-duplicates anyway)."""
        item = None
        for _ in range(ATTEMPTS):
            try:
                item = call_with_retry(make)
            except Exception as e:   # malformed output or a dropped connection: try again
                self.stderr.write(f'  {what}: rejected ({str(e)[:120]}), retrying')
                continue
            key = key_of(item)
            if key not in self.seen:
                self.seen.add(key)
                return item
            self.stderr.write(f'  {what}: topic already used, regenerating')
        if item is None:
            raise CommandError(f'Could not generate {what}')
        self.stderr.write(self.style.WARNING(f'  {what}: kept a possible duplicate — check it'))
        return item

    def build(self, form_id, sections=SECTION_NAMES):
        kind, n = form_id.rsplit('_', 1)
        slot = (A.KINDS.index(kind) * len(A.VERSIONS) + int(n) - 1) * READING_PASSAGES
        form_slot = slot // READING_PASSAGES
        makers = {
            'listening': lambda: [self.listening(form_id, i, t, LISTENING_SITUATIONS[t][form_slot])
                                  for i, t in enumerate(LISTENING_TYPES, 1)],
            'reading': lambda: [self.reading(f'{form_id} reading {i}', READING_TOPICS[slot + i - 1])
                                for i in range(1, READING_PASSAGES + 1)],
            'oral': lambda: [self.oral(t, f'{form_id} oral {t}', ORAL_TOPICS[t][form_slot]) for t in A.ORAL_TYPES],
            'writing': lambda: [
                self.writing('correspondence', f'{form_id} writing correspondence', WRITING_TOPICS['correspondence'][form_slot]),
                self.writing(second_writing_type(form_id), f'{form_id} writing {second_writing_type(form_id)}',
                             WRITING_TOPICS['second'][form_slot]),
            ],
        }
        return {'id': form_id, 'kind': kind, 'level': LEVEL,
                **{section: makers[section]() for section in sections}}

    def listening(self, form_id, n, selection_type, situation):
        sel = self._fresh(lambda: listening_service.generate_selection(LEVEL, selection_type, situation),
                          lambda s: _key(s['title']), f'{form_id} listening {n}')
        if sel['audio_mime'] != 'audio/mpeg':
            # WAV is ~6x the size; these files are committed to the repo
            raise CommandError('MP3 encoder missing: pip install -r requirements.txt (lameenc)')
        name = f'{form_id}_L{n}.mp3'
        (A.AUDIO_DIR / name).write_bytes(base64.b64decode(sel.pop('audio')))
        return {**sel, 'situation': situation, 'audio': name}

    def reading(self, what, topic):
        def make():
            quiz = gemini_service.parse_reading_quiz(
                gemini_service.generate_reading_quiz(LEVEL, READING_QUESTIONS, topic=topic))
            questions = quiz['questions']
            if len(questions) != READING_QUESTIONS:
                raise ValueError(f'expected {READING_QUESTIONS} questions, got {len(questions)}')
            for q in questions:
                options = [o.strip() for o in q.get('options', [])]
                if len(options) != 4 or len(set(options)) != 4 or q.get('answer', '').strip() not in options:
                    raise ValueError('a question needs 4 distinct options containing the answer')
                random.shuffle(options)        # the model tends to put the answer first
                q['options'], q['answer'] = options, q['answer'].strip()
            return {'topic': topic, 'passage': quiz['passage'].strip(), 'questions': questions}
        return self._fresh(make, lambda p: _key(p['passage']), what)

    def oral(self, oral_type, what, topic):
        def make():
            task = grading_service.service.generate_task('audio', LEVEL, 'opinion', oral_type, topic=topic)
            item = {'type': oral_type, 'topic': topic, 'task': task}
            content, content_en = task.get('content', ''), task.get('content_english', '')
            if oral_type == 'conversation':
                turns = _lines(content, TURN_ES)
                if len(turns) != A.CONVERSATION_TURNS:
                    raise ValueError(f'expected {A.CONVERSATION_TURNS} turns, got {len(turns)}')
                # the lines are heard, not read: the screen shows the scenario only
                item.update(turns=turns, turns_english=_lines(content_en, TURN_EN),
                            shown=_without(content, TURN_ES), shown_english=_without(content_en, TURN_EN))
            elif oral_type == 'qa':
                questions = _lines(content, QUESTION_ES)
                if len(questions) != 2:
                    raise ValueError(f'expected 2 questions, got {len(questions)}')
                item.update(questions=questions, questions_english=_lines(content_en, QUESTION_EN),
                            shown=_without(content, QUESTION_ES), shown_english=_without(content_en, QUESTION_EN))
            return item
        return self._fresh(make, lambda o: _key(o['task'].get('content') or o['task']['spanish']), what)

    def writing(self, essay_type, what, topic):
        def make():
            task = grading_service.service.generate_task('essay', LEVEL, essay_type, topic=topic)
            return {'type': essay_type, 'topic': topic, 'task': task}
        return self._fresh(make, lambda w: _key(w['task'].get('content') or w['task']['spanish']), what)
